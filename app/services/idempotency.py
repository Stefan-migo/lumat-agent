"""Transactional panel-operation idempotency and new-cycle confirmation challenges.

`request_id` deduplication uses a transaction-scoped PostgreSQL advisory lock
(`pg_advisory_xact_lock(hashtext('panel-op:<actor>:<operation>:<request_id>'))`)
acquired before any row lock, and stores the durable success identity in the
append-only `audit_log` (never `domain_events`, which is not a permanent store).

Confirmation challenges are also append-only `audit_log` rows: a refresh appends
a new row when the observed context changes, and the latest row is authoritative.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
import hashlib
import json

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditLog
from app.services.audit import record_audit
from app.services.customers import (
    CLOSED_CUSTOMER_STATES,
    Customer,
    CustomerArchivedError,
    NewCycleAuthorization,
    NewCycleConfirmationRequired,
    RequestIdReusedError,
)

CONFIRMATION_CHALLENGE_ACTION = "panel.new_cycle_confirmation_requested"
REQUEST_METADATA_KEY = "request"
CHALLENGE_METADATA_KEY = "challenge"
PANEL_CHANNEL = "panel"
PANEL_NEW_CYCLE_REASON = "operator_confirmed_new_cycle"
PANEL_MERGE_NEW_CYCLE_REASON = "operator_confirmed_merge_new_cycle"


def request_lock_key(
    *, actor_id: str | int, operation: str, request_id: str
) -> str:
    return f"panel-op:{actor_id}:{operation}:{request_id}"


def conversation_creation_lock_key(*, customer_id: int | str) -> str:
    """Stable advisory-lock key for one customer's open conversation invariant."""
    return f"conversation-create:{customer_id}"


def acquire_conversation_creation_lock(
    session: Session, *, customer_id: int | str
) -> str:
    """Serialize open-conversation lookup/creation for one customer.

    Transaction-scoped, like `acquire_panel_operation_lock`: it is acquired before
    the open-conversation SELECT so concurrent inbound messages, retries or
    repeated deliveries for the same customer collapse into one open row.
    """
    key = conversation_creation_lock_key(customer_id=customer_id)
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
    )
    return key


def acquire_panel_operation_lock(
    session: Session,
    *,
    actor_id: str | int,
    operation: str,
    request_id: str,
) -> str:
    """Acquire the transaction-scoped advisory lock for a panel request.

    Must be called before any row lock so simultaneous retries serialize before
    they contend for customer/case rows.
    """
    key = request_lock_key(
        actor_id=actor_id, operation=operation, request_id=request_id
    )
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key}
    )
    return key


def _canonical(value):
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, Mapping):
        return {
            str(key): _canonical(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return str(value)


def args_digest(
    args: Mapping, *, include_confirm_new_cycle: bool = True
) -> str:
    """Stable sha256 of canonical JSON args, excluding request_id.

    The success digest includes `confirm_new_cycle`; the challenge digest excludes
    it so a rejected unconfirmed request and its confirmed retry share a identity.
    """
    payload = {
        str(key): _canonical(value)
        for key, value in args.items()
        if key not in {"request_id", "confirm_new_cycle"}
    }
    if include_confirm_new_cycle:
        payload["confirm_new_cycle"] = bool(args.get("confirm_new_cycle", False))
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def success_args_digest(args: Mapping) -> str:
    return args_digest(args, include_confirm_new_cycle=True)


def challenge_args_digest(args: Mapping) -> str:
    return args_digest(args, include_confirm_new_cycle=False)


def request_metadata(
    *,
    actor_id: str | int,
    actor: str,
    operation: str,
    request_id: str,
    args_digest: str,
) -> dict:
    return {
        "actor_id": str(actor_id),
        "actor": actor,
        "operation": operation,
        "request_id": request_id,
        "args_digest": args_digest,
    }


def find_success_audit(
    session: Session,
    *,
    actor_id: str | int,
    operation: str,
    request_id: str,
    args_digest: str,
    success_actions: tuple[str, ...] | list[str] | set[str],
) -> AuditLog | None:
    """Return the success audit matching this identity, or raise on incompatible args.

    Only the supplied success actions are considered, so rejection/prompt rows can
    never be mistaken for a completed operation.
    """
    entries = list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action.in_(tuple(success_actions)),
                AuditLog.after[REQUEST_METADATA_KEY]["request_id"].as_string()
                == request_id,
                AuditLog.after[REQUEST_METADATA_KEY]["operation"].as_string()
                == operation,
                AuditLog.after[REQUEST_METADATA_KEY]["actor_id"].as_string()
                == str(actor_id),
            )
            .order_by(AuditLog.id)
        ).all()
    )
    matching = [
        entry
        for entry in entries
        if ((entry.after or {}).get(REQUEST_METADATA_KEY) or {}).get("args_digest")
        == args_digest
    ]
    if matching:
        return matching[-1]
    if entries:
        raise RequestIdReusedError(
            actor_id=actor_id,
            operation=operation,
            request_id=request_id,
        )
    return None


def _challenge_entries(
    session: Session,
    *,
    scope: str,
    actor_id: str | int,
    operation: str,
    request_id: str | None = None,
    pair_key: str | None = None,
) -> list[AuditLog]:
    statement = select(AuditLog).where(
        AuditLog.action == CONFIRMATION_CHALLENGE_ACTION,
        AuditLog.after[CHALLENGE_METADATA_KEY]["scope"].as_string() == scope,
        AuditLog.after[CHALLENGE_METADATA_KEY]["actor_id"].as_string()
        == str(actor_id),
        AuditLog.after[CHALLENGE_METADATA_KEY]["operation"].as_string()
        == operation,
    )
    if scope == "merge":
        statement = statement.where(
            AuditLog.after[CHALLENGE_METADATA_KEY]["pair_key"].as_string()
            == pair_key
        )
    else:
        statement = statement.where(
            AuditLog.after[CHALLENGE_METADATA_KEY]["request_id"].as_string()
            == request_id
        )
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _challenge_body(entry: AuditLog) -> dict:
    return (entry.after or {}).get(CHALLENGE_METADATA_KEY) or {}


def assert_challenge_args_compatible(
    session: Session,
    *,
    actor_id: str | int,
    operation: str,
    request_id: str,
    base_args_digest: str,
) -> None:
    for entry in _challenge_entries(
        session,
        scope="customer",
        actor_id=actor_id,
        operation=operation,
        request_id=request_id,
    ):
        if _challenge_body(entry).get("base_args_digest") != base_args_digest:
            raise RequestIdReusedError(
                actor_id=actor_id,
                operation=operation,
                request_id=request_id,
            )


def assert_merge_challenge_args_compatible(
    session: Session,
    *,
    actor_id: str | int,
    operation: str,
    customer_ids: tuple[int, int] | list[int],
    base_args_digest: str,
) -> None:
    pair_key = _merge_pair_key(customer_ids)
    for entry in _challenge_entries(
        session,
        scope="merge",
        actor_id=actor_id,
        operation=operation,
        pair_key=pair_key,
    ):
        if _challenge_body(entry).get("base_args_digest") != base_args_digest:
            raise RequestIdReusedError(
                actor_id=actor_id,
                operation=operation,
            )


def _merge_pair_key(customer_ids: tuple[int, int] | list[int]) -> str:
    pair = sorted(int(customer_id) for customer_id in customer_ids)
    return f"{pair[0]}:{pair[1]}"


def _signature(payload: dict) -> str:
    return json.dumps(
        _canonical(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _write_challenge(
    session: Session,
    *,
    actor: str,
    actor_id: str | int,
    operation: str,
    scope: str,
    request_id: str | None,
    customer_id: int,
    state: str,
    base_args_digest: str,
    pair_key: str | None = None,
    resolution: dict | None = None,
    open_work: dict | None = None,
    context: Mapping | None = None,
    channel: str = PANEL_CHANNEL,
    reason: str = PANEL_NEW_CYCLE_REASON,
) -> AuditLog:
    challenge = {
        "scope": scope,
        "actor": actor,
        "actor_id": str(actor_id),
        "operation": operation,
        "request_id": request_id,
        "customer_id": customer_id,
        "state": state,
        "base_args_digest": base_args_digest,
        "channel": channel,
        "reason": reason,
    }
    if pair_key is not None:
        challenge["pair_key"] = pair_key
    if resolution is not None:
        challenge["resolution"] = _canonical(resolution)
    if open_work is not None:
        challenge["open_work"] = _canonical(open_work)
    if context is not None:
        challenge["context"] = _canonical(context)
    entry = record_audit(
        session,
        actor=actor,
        action=CONFIRMATION_CHALLENGE_ACTION,
        entity="customer",
        entity_id=str(customer_id),
        after={CHALLENGE_METADATA_KEY: challenge},
    )
    session.flush()
    return entry


def _challenge_matches(
    latest: AuditLog | None, expected: dict, *, ignored_keys: tuple[str, ...] = ()
) -> bool:
    if latest is None:
        return False
    stored = dict(_challenge_body(latest))
    wanted = dict(expected)
    for key in ignored_keys:
        stored.pop(key, None)
        wanted.pop(key, None)
    return _signature(stored) == _signature(wanted)


def _refresh_challenge_if_needed(
    session: Session,
    *,
    latest: AuditLog | None,
    expected: dict,
    write_kwargs: dict,
    ignored_keys: tuple[str, ...] = (),
) -> AuditLog:
    if latest is not None and _challenge_matches(
        latest, expected, ignored_keys=ignored_keys
    ):
        return latest
    return _write_challenge(session, **write_kwargs)


def authorize_panel_new_cycle(
    session: Session,
    *,
    actor_id: str | int | None,
    actor: str,
    operation: str,
    request_id: str | None,
    confirm_new_cycle: bool,
    base_args_digest: str,
    customer: Customer,
    context: Mapping | None = None,
    channel: str = PANEL_CHANNEL,
    reason: str = PANEL_NEW_CYCLE_REASON,
    relation: dict | None = None,
) -> NewCycleAuthorization | None:
    """Resolve a panel new-cycle authorization for a locked customer.

    Active customers return None and ignore confirmation. Closed customers write or
    refresh an append-only challenge and raise NewCycleConfirmationRequired until
    the same request_id confirms against the exact observed state. Archived
    customers raise CustomerArchivedError regardless of confirmation.
    """
    if customer.archived_at is not None:
        raise CustomerArchivedError(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            archived_at=customer.archived_at,
        )
    if customer.state not in CLOSED_CUSTOMER_STATES:
        return None

    actor_key = actor_id if actor_id is not None else actor
    if request_id is None:
        raise NewCycleConfirmationRequired(
            "explicit new-cycle confirmation requires request_id to bind the dialog",
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            request_id=None,
        )

    assert_challenge_args_compatible(
        session,
        actor_id=actor_key,
        operation=operation,
        request_id=request_id,
        base_args_digest=base_args_digest,
    )
    entries = _challenge_entries(
        session,
        scope="customer",
        actor_id=actor_key,
        operation=operation,
        request_id=request_id,
    )
    latest = entries[-1] if entries else None
    observed = {
        "scope": "customer",
        "actor": actor,
        "actor_id": str(actor_key),
        "operation": operation,
        "request_id": request_id,
        "customer_id": customer.id,
        "state": customer.state.value,
        "base_args_digest": base_args_digest,
        "channel": channel,
        "reason": reason,
    }
    if context is not None:
        observed["context"] = _canonical(context)
    matches = _challenge_matches(latest, observed)
    write_kwargs = {
        "actor": actor,
        "actor_id": actor_key,
        "operation": operation,
        "scope": "customer",
        "request_id": request_id,
        "customer_id": customer.id,
        "state": customer.state.value,
        "base_args_digest": base_args_digest,
        "channel": channel,
        "reason": reason,
    }
    if context is not None:
        write_kwargs["context"] = context
    if not confirm_new_cycle:
        _refresh_challenge_if_needed(
            session, latest=latest, expected=observed, write_kwargs=write_kwargs
        )
        raise NewCycleConfirmationRequired(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            request_id=request_id,
        )
    if not matches:
        _refresh_challenge_if_needed(
            session, latest=latest, expected=observed, write_kwargs=write_kwargs
        )
        raise NewCycleConfirmationRequired(
            f"customer {customer.id} changed since the confirmation was presented; "
            "request a new confirmation",
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            request_id=request_id,
            stale=True,
        )
    return NewCycleAuthorization(
        expected_state=customer.state,
        actor=actor,
        channel=channel,
        reason=reason,
        operation=operation,
        approved_customer_id=customer.id,
        relation=relation,
    )


def authorize_panel_merge_new_cycle(
    session: Session,
    *,
    actor_id: str | int | None,
    actor: str,
    operation: str = "customers.merge",
    request_id: str | None = None,
    confirm_new_cycle: bool,
    base_args_digest: str,
    survivor: Customer,
    resolution: dict,
    incoming_open_work: dict,
    customer_ids: tuple[int, int] | list[int],
    channel: str = PANEL_CHANNEL,
    reason: str = PANEL_MERGE_NEW_CYCLE_REASON,
    relation: dict | None = None,
) -> NewCycleAuthorization | None:
    """Resolve a panel merge new-cycle authorization keyed by the customer pair.

    The challenge binds the approved resolution (survivor) and the exact incoming
    open-work fingerprint; a change to either refreshes the challenge and raises
    NewCycleConfirmationRequired before any merge mutation.
    """
    if survivor.state not in CLOSED_CUSTOMER_STATES:
        return None
    normalized_resolution = _canonical(resolution)
    if int((normalized_resolution or {}).get("survivor_id", -1)) != survivor.id:
        raise NewCycleConfirmationRequired(
            "merge resolution does not match the locked survivor",
            customer_id=survivor.id,
            state=survivor.state,
            operation=operation,
            request_id=request_id,
            stale=True,
        )
    actor_key = actor_id if actor_id is not None else actor
    pair = sorted(int(customer_id) for customer_id in customer_ids)
    pair_key = _merge_pair_key(pair)
    assert_merge_challenge_args_compatible(
        session,
        actor_id=actor_key,
        operation=operation,
        customer_ids=pair,
        base_args_digest=base_args_digest,
    )
    entries = _challenge_entries(
        session,
        scope="merge",
        actor_id=actor_key,
        operation=operation,
        pair_key=pair_key,
    )
    latest = entries[-1] if entries else None
    observed = {
        "scope": "merge",
        "actor": actor,
        "actor_id": str(actor_key),
        "operation": operation,
        "request_id": request_id,
        "customer_id": survivor.id,
        "pair_key": pair_key,
        "state": survivor.state.value,
        "base_args_digest": base_args_digest,
        "channel": channel,
        "reason": reason,
        "resolution": normalized_resolution,
        "open_work": _canonical(incoming_open_work),
    }
    matches = _challenge_matches(
        latest, observed, ignored_keys=("request_id",)
    )
    write_kwargs = {
        "actor": actor,
        "actor_id": actor_key,
        "operation": operation,
        "scope": "merge",
        "request_id": request_id,
        "customer_id": survivor.id,
        "state": survivor.state.value,
        "base_args_digest": base_args_digest,
        "pair_key": pair_key,
        "resolution": resolution,
        "open_work": incoming_open_work,
        "channel": channel,
        "reason": reason,
    }
    if not confirm_new_cycle:
        _refresh_challenge_if_needed(
            session,
            latest=latest,
            expected=observed,
            write_kwargs=write_kwargs,
            ignored_keys=("request_id",),
        )
        raise NewCycleConfirmationRequired(
            customer_id=survivor.id,
            state=survivor.state,
            operation=operation,
            request_id=request_id,
        )
    if not matches:
        _refresh_challenge_if_needed(
            session,
            latest=latest,
            expected=observed,
            write_kwargs=write_kwargs,
            ignored_keys=("request_id",),
        )
        raise NewCycleConfirmationRequired(
            f"merge context for customer {survivor.id} changed since the confirmation "
            "was presented; request a new confirmation",
            customer_id=survivor.id,
            state=survivor.state,
            operation=operation,
            request_id=request_id,
            stale=True,
        )
    return NewCycleAuthorization(
        expected_state=survivor.state,
        actor=actor,
        channel=channel,
        reason=reason,
        operation=operation,
        approved_customer_id=survivor.id,
        relation=relation,
    )


__all__ = [
    "CONFIRMATION_CHALLENGE_ACTION",
    "RequestIdReusedError",
    "acquire_panel_operation_lock",
    "args_digest",
    "assert_challenge_args_compatible",
    "assert_merge_challenge_args_compatible",
    "authorize_panel_merge_new_cycle",
    "authorize_panel_new_cycle",
    "challenge_args_digest",
    "find_success_audit",
    "request_lock_key",
    "request_metadata",
    "success_args_digest",
]
