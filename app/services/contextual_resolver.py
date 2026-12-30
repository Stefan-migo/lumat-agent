"""Deterministic contextual resolution in observation mode (F1-E1 S3).

The resolver investigates whether an inbound message is a verifiable response to
a concrete notification context, following the closed I2-D10 policy:

- explicit reference with verifiable identity (quoted wamid matching a known
  notification attempt) is the strongest evidence;
- option selection is differentiated evidence, but a button/option without
  identity is never enough;
- no recency tie-break and no automatic association from the mere presence of a
  notification (`context vigente != active conversational expectation`);
- unverifiable references never descend to another context;
- temporal admissibility is judged with the message receipt instant (never the
  processing instant) and the action-side revalidation belongs to execution;
- AC-27: independent, verifiable, unambiguous evidence of receipt of the
  concrete question can admit a pending context even without provider
  confirmation, only when temporal sufficiency can also be established.

E1 runs in OBSERVATION MODE: it only records a `contextual_resolutions` row
(plus the internal lifecycle invalidation of a notification context). It never
changes appointments, cases, conversations, messages or notification operations
and never emits notifications/responses. With the feature flag off the function
returns immediately without writing anything.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    ContextualResolution,
    Conversation,
    ConversationState,
    Message,
    MessageDirection,
    NotificationAttempt,
    NotificationContext,
    NotificationOperation,
)
from app.services import contextual_contexts, vigencias
from app.services.vigencia_catalog import get_spec, validate_vigencia_value

logger = logging.getLogger(__name__)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _payload_evidence(message: Message) -> tuple[str | None, str | None]:
    payload = message.payload if isinstance(message.payload, dict) else {}
    quoted_wamid = None
    context = payload.get("context")
    if isinstance(context, dict) and isinstance(context.get("id"), str):
        quoted_wamid = context["id"]
    option_id = None
    interactive = payload.get("interactive")
    if isinstance(interactive, dict):
        detail = interactive.get("button_reply") or interactive.get("list_reply")
        if isinstance(detail, dict):
            option_id = detail.get("id") or detail.get("title")
    button = payload.get("button")
    if option_id is None and isinstance(button, dict):
        option_id = button.get("payload") or button.get("text")
    return quoted_wamid, option_id


def _decision(
    decision: str,
    *,
    reason_code: str | None = None,
    evidence_type: str | None = None,
    matched_context_id: int | None = None,
    details: dict | None = None,
) -> dict:
    return {
        "decision": decision,
        "reason_code": reason_code,
        "evidence_type": evidence_type,
        "matched_context_id": matched_context_id,
        "details": details or {},
    }


def _context_details(
    context: NotificationContext,
    *,
    entry: dict | None,
    spec,
    received_at: datetime,
    extra: dict | None = None,
) -> dict:
    details = {
        "context_id": context.id,
        "vigencia_id": context.vigencia_id,
        "context_state": context.state,
        "received_at": _iso(received_at),
        "activated_at": _iso(context.activated_at),
        "expires_at": _iso(context.expires_at),
        "anchor_at": _iso(context.anchor_at),
        "cap_at": _iso(context.cap_at),
    }
    if entry is not None:
        details["policy_value"] = entry.get("value")
        details["policy_unit"] = entry.get("unit")
        details["policy_origin"] = entry.get("origin")
        details["policy_catalog_revision"] = entry.get("catalog_revision")
        details["policy_settings_key"] = entry.get("settings_key")
    if spec is not None:
        details["anchor"] = spec.anchor
        details["cap"] = spec.cap
    if extra:
        details.update(extra)
    return details


def _evaluate_context(
    session: Session,
    *,
    context: NotificationContext,
    operation: NotificationOperation,
    entry: dict | None,
    received_at: datetime,
    evaluated_at: datetime,
) -> dict:
    spec = get_spec(context.vigencia_id)
    if spec is None or operation.policy_snapshot is None or entry is None:
        return {
            "kind": "policy_unavailable",
            "reason_code": "policy_snapshot_missing",
            "context": context,
        }
    spec, mismatch = contextual_contexts.frozen_policy_spec(
        operation.policy_snapshot, entry, spec
    )
    if spec is None:
        return {
            "kind": "policy_unavailable",
            "reason_code": mismatch or "snapshot_semantics_mismatch",
            "context": context,
        }
    try:
        value = validate_vigencia_value(spec, entry.get("value"))
    except ValueError:
        return {
            "kind": "policy_unavailable",
            "reason_code": "invalid_policy_value",
            "context": context,
        }

    # Stored invalidated/cancelled states are terminal and never revive.
    if context.state in ("invalidated", "cancelled"):
        return {
            "kind": "context_invalidated",
            "reason_code": context.invalidation_reason or context.state,
            "context": context,
            "entry": entry,
            "spec": spec,
        }

    # Domain invalidation against current state AND monotonic evidence.
    invalidation = contextual_contexts.evaluate_and_persist_invalidation(
        session, context, now=evaluated_at, operation=operation
    )
    if invalidation is not None:
        return {
            "kind": "context_invalidated",
            "reason_code": invalidation,
            "context": context,
            "entry": entry,
            "spec": spec,
        }

    if context.state == "active":
        if context.activated_at is None or context.expires_at is None:
            return {
                "kind": "temporal_evidence_insufficient",
                "reason_code": "window_missing",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at < context.activated_at:
            return {
                "kind": "context_not_yet_active",
                "reason_code": "received_before_activation",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at >= context.expires_at:
            return {
                "kind": "context_expired",
                "reason_code": "received_at_at_or_after_expiry",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        return {
            "kind": "context_resolved",
            "reason_code": None,
            "context": context,
            "entry": entry,
            "spec": spec,
        }

    if context.state == "expired":
        # A stored expired state alone is not enough to reject: temporal
        # admissibility is decided by the original receipt instant when the
        # window is known. Observation never revives or mutates the context.
        if context.activated_at is None or context.expires_at is None:
            return {
                "kind": "context_expired",
                "reason_code": "expired",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at < context.activated_at:
            return {
                "kind": "context_not_yet_active",
                "reason_code": "received_before_activation",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at >= context.expires_at:
            return {
                "kind": "context_expired",
                "reason_code": "expired",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        return {
            "kind": "context_resolved",
            "reason_code": None,
            "context": context,
            "entry": entry,
            "spec": spec,
        }

    if context.state == "pending_activation":
        # AC-27 independent receipt evidence can only admit a pending context
        # when the temporal window is also established.
        if spec.anchor == "acceptance":
            acceptance = operation.delivered_at
            if acceptance is None:
                return {
                    "kind": "temporal_evidence_insufficient",
                    "reason_code": "acceptance_unknown",
                    "context": context,
                    "entry": entry,
                    "spec": spec,
                }
            expires = contextual_contexts.compute_expires_at(
                context, spec, value, accepted_at=acceptance
            )
            if expires is None:
                return {
                    "kind": "temporal_evidence_insufficient",
                    "reason_code": "window_missing",
                    "context": context,
                    "entry": entry,
                    "spec": spec,
                }
            if received_at < acceptance:
                return {
                    "kind": "context_not_yet_active",
                    "reason_code": "received_before_activation",
                    "context": context,
                    "entry": entry,
                    "spec": spec,
                }
            if received_at >= expires:
                return {
                    "kind": "context_expired",
                    "reason_code": "received_at_at_or_after_expiry",
                    "context": context,
                    "entry": entry,
                    "spec": spec,
                }
            return {
                "kind": "context_resolved_independent_receipt",
                "reason_code": "ac27_independent_receipt",
                "context": context,
                "entry": entry,
                "spec": spec,
                "extra": {
                    "ac27_independent_receipt": True,
                    "projected_expires_at": _iso(expires),
                },
            }
        if context.anchor_at is None:
            return {
                "kind": "temporal_evidence_insufficient",
                "reason_code": "anchor_unknown",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        expires = contextual_contexts.compute_expires_at(
            context, spec, value, accepted_at=evaluated_at
        )
        if expires is None:
            return {
                "kind": "temporal_evidence_insufficient",
                "reason_code": "anchor_unknown",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at < context.anchor_at:
            return {
                "kind": "context_not_yet_active",
                "reason_code": "received_before_anchor",
                "context": context,
                "entry": entry,
                "spec": spec,
            }
        if received_at >= expires:
            return {
                "kind": "context_expired",
                "reason_code": "received_at_at_or_after_expiry",
                "context": context,
                "entry": entry,
                "spec": spec,
                "extra": {"projected_expires_at": _iso(expires)},
            }
        return {
            "kind": "context_resolved_independent_receipt",
            "reason_code": "ac27_independent_receipt",
            "context": context,
            "entry": entry,
            "spec": spec,
            "extra": {
                "ac27_independent_receipt": True,
                "projected_expires_at": _iso(expires),
            },
        }

    return {
        "kind": "context_invalidated",
        "reason_code": context.state,
        "context": context,
        "entry": entry,
        "spec": spec,
    }


def _resolve_reference(
    session: Session,
    *,
    customer_id: int,
    quoted_wamid: str,
    option_id: str | None,
    evidence_type: str,
    received_at: datetime,
    evaluated_at: datetime,
) -> dict:
    attempt = session.scalar(
        select(NotificationAttempt)
        .where(NotificationAttempt.external_id == quoted_wamid)
        .order_by(NotificationAttempt.id.desc())
        .limit(1)
    )
    if attempt is None:
        return _decision(
            "no_context",
            reason_code="unknown_reference",
            evidence_type=evidence_type,
            details={"quoted_wamid": quoted_wamid},
        )
    operation = session.get(NotificationOperation, attempt.operation_id)
    if operation is None:
        return _decision(
            "no_context",
            reason_code="operation_missing",
            evidence_type=evidence_type,
            details={"quoted_wamid": quoted_wamid},
        )
    contexts = session.scalars(
        select(NotificationContext)
        .where(NotificationContext.operation_id == operation.id)
        .order_by(NotificationContext.id)
    ).all()
    if not contexts:
        return _decision(
            "no_context",
            reason_code="operation_without_context",
            evidence_type=evidence_type,
            details={"quoted_wamid": quoted_wamid, "operation_id": operation.id},
        )
    owning = [context for context in contexts if context.customer_id == customer_id]
    if not owning:
        return _decision(
            "no_context",
            reason_code="reference_other_customer",
            evidence_type=evidence_type,
            details={"quoted_wamid": quoted_wamid},
        )

    snapshot = operation.policy_snapshot if isinstance(operation.policy_snapshot, dict) else {}
    entries = {
        entry["vigencia_id"]: entry
        for entry in snapshot.get("entries", [])
        if isinstance(entry, dict) and isinstance(entry.get("vigencia_id"), str)
    }
    results = [
        _evaluate_context(
            session,
            context=context,
            operation=operation,
            entry=entries.get(context.vigencia_id),
            received_at=received_at,
            evaluated_at=evaluated_at,
        )
        for context in owning
    ]
    resolved = [
        result
        for result in results
        if result["kind"] in ("context_resolved", "context_resolved_independent_receipt")
    ]
    common_extra = {"quoted_wamid": quoted_wamid, "operation_id": operation.id}
    for meta_key in ("schema_version", "catalog_revision", "snapshot_at"):
        if meta_key in snapshot:
            common_extra[f"policy_snapshot_{meta_key}"] = snapshot[meta_key]
    if option_id is not None:
        common_extra["option_id"] = option_id

    if len(resolved) > 1:
        return _decision(
            "ambiguous_context",
            reason_code="multiple_contexts_without_contract",
            evidence_type=evidence_type,
            details={
                **common_extra,
                "resolved_context_ids": [r["context"].id for r in resolved],
            },
        )
    if len(resolved) == 1:
        result = resolved[0]
        context = result["context"]
        if result["kind"] == "context_resolved_independent_receipt":
            # Observation mode does not mutate the context lifecycle here.
            pass
        extra = dict(common_extra)
        extra.update(result.get("extra", {}))
        details = _context_details(
            context,
            entry=result.get("entry"),
            spec=result.get("spec"),
            received_at=received_at,
            extra=extra,
        )
        return _decision(
            result["kind"],
            reason_code=result.get("reason_code"),
            evidence_type=evidence_type,
            matched_context_id=context.id,
            details=details,
        )

    priority = (
        "policy_unavailable",
        "context_invalidated",
        "context_expired",
        "temporal_evidence_insufficient",
        "context_not_yet_active",
    )
    chosen = None
    for kind in priority:
        for result in results:
            if result["kind"] == kind:
                chosen = result
                break
        if chosen is not None:
            break
    assert chosen is not None
    context = chosen["context"]
    matched = (
        context.id
        if chosen["kind"] in ("context_invalidated", "context_expired", "context_not_yet_active")
        else None
    )
    extra = dict(common_extra)
    extra.update(chosen.get("extra", {}))
    details = _context_details(
        context,
        entry=chosen.get("entry"),
        spec=chosen.get("spec"),
        received_at=received_at,
        extra=extra,
    )
    return _decision(
        chosen["kind"],
        reason_code=chosen.get("reason_code"),
        evidence_type=evidence_type,
        matched_context_id=matched,
        details=details,
    )


def observe_inbound_message(
    session: Session,
    message: Message | None,
    *,
    now: datetime | None = None,
    flag_enabled: bool | None = None,
) -> ContextualResolution | None:
    """Observe one inbound message; idempotent per message id.

    Returns None when the feature flag is off, the message is not inbound or
    lacks its conversation. Observation never changes business entities.
    ``flag_enabled`` lets the ingestion hook pass the flag it already read
    inside its SAVEPOINT, avoiding a second exception-swallowing read.
    """
    if message is None or message.direction is not MessageDirection.INBOUND:
        return None
    if flag_enabled is None:
        if not vigencias.is_contextual_engine_enabled(session):
            return None
    elif not flag_enabled:
        return None
    quoted_wamid, option_id = _payload_evidence(message)
    evidence_type = (
        "option_selection"
        if option_id is not None
        else ("explicit_reference" if quoted_wamid is not None else None)
    )
    existing = session.scalar(
        select(ContextualResolution).where(
            ContextualResolution.message_id == message.id
        )
    )
    if existing is not None:
        # Bounded reconciliation: an immediate reply can arrive before the
        # provider attempt external_id is committed, leaving a transient
        # unknown_reference row. Once the reference becomes visible, a retry
        # of the same message updates that same row in place (never a second
        # row, never a business mutation). Any other stored decision is final.
        if (
            existing.decision != "no_context"
            or existing.reason_code != "unknown_reference"
            or quoted_wamid is None
            or message.received_at is None
        ):
            return existing
        conversation = session.get(Conversation, message.conversation_id)
        if conversation is None or conversation.state in (
            ConversationState.HUMAN,
            ConversationState.CLOSED,
        ):
            # The reference was not evaluated (HUMAN/CLOSED short-circuits
            # resolution before the quoted wamid lookup); leave the transient
            # row reconcilable for a later BOT retry.
            return existing
        evaluated_at = now or datetime.now(timezone.utc)
        outcome = _evaluate_outcome(
            session,
            message=message,
            conversation=conversation,
            quoted_wamid=quoted_wamid,
            option_id=option_id,
            evidence_type=evidence_type,
            evaluated_at=evaluated_at,
        )
        if (
            outcome["decision"] == "no_context"
            and outcome["reason_code"] == "unknown_reference"
        ):
            return existing
        existing.evaluated_at = evaluated_at
        existing.decision = outcome["decision"]
        existing.reason_code = outcome["reason_code"]
        existing.evidence_type = evidence_type
        existing.matched_context_id = outcome["matched_context_id"]
        existing.details = outcome["details"]
        session.flush()
        return existing
    conversation = session.get(Conversation, message.conversation_id)
    if conversation is None:
        return None
    evaluated_at = now or datetime.now(timezone.utc)
    customer_id = conversation.customer_id
    received_at = message.received_at
    outcome = _evaluate_outcome(
        session,
        message=message,
        conversation=conversation,
        quoted_wamid=quoted_wamid,
        option_id=option_id,
        evidence_type=evidence_type,
        evaluated_at=evaluated_at,
    )
    row = ContextualResolution(
        message_id=message.id,
        conversation_id=message.conversation_id,
        customer_id=customer_id,
        received_at=received_at,
        evaluated_at=evaluated_at,
        decision=outcome["decision"],
        reason_code=outcome["reason_code"],
        evidence_type=evidence_type,
        matched_context_id=outcome["matched_context_id"],
        details=outcome["details"],
    )
    session.add(row)
    session.flush()
    return row


def _evaluate_outcome(
    session: Session,
    *,
    message: Message,
    conversation: Conversation,
    quoted_wamid: str | None,
    option_id: str | None,
    evidence_type: str | None,
    evaluated_at: datetime,
) -> dict:
    customer_id = conversation.customer_id
    received_at = message.received_at
    if conversation.state is ConversationState.HUMAN:
        outcome = _decision(
            "human_owned",
            reason_code="conversation_state_human",
            details={"conversation_state": conversation.state.value},
        )
    elif conversation.state is ConversationState.CLOSED:
        outcome = _decision(
            "conversation_closed",
            reason_code="conversation_state_closed",
            details={"conversation_state": conversation.state.value},
        )
    elif received_at is None:
        outcome = _decision(
            "temporal_evidence_insufficient",
            reason_code="missing_received_at",
            evidence_type=evidence_type,
            details={"received_at": None},
        )
    elif quoted_wamid is not None:
        outcome = _resolve_reference(
            session,
            customer_id=customer_id,
            quoted_wamid=quoted_wamid,
            option_id=option_id,
            evidence_type=evidence_type,
            received_at=received_at,
            evaluated_at=evaluated_at,
        )
    else:
        # No verifiable reference. Options/buttons without identity and generic
        # text never auto-associate with a notification by presence/recency.
        candidate_count = int(
            session.scalar(
                select(func.count(NotificationContext.id)).where(
                    NotificationContext.customer_id == customer_id,
                    NotificationContext.state.in_(("active", "pending_activation")),
                )
            )
            or 0
        )
        extra = {"candidate_count": candidate_count}
        if option_id is not None:
            extra["option_id"] = option_id
            outcome = _decision(
                "insufficient_evidence",
                reason_code="option_without_identity",
                evidence_type="option_selection",
                details=extra,
            )
        elif candidate_count > 0:
            outcome = _decision(
                "insufficient_evidence",
                reason_code="no_verifiable_reference",
                details=extra,
            )
        else:
            outcome = _decision(
                "no_context",
                reason_code="no_context_for_customer",
                details=extra,
            )

    if outcome["decision"] in ("policy_unavailable", "temporal_evidence_insufficient"):
        logger.warning(
            "contextual resolution fail-closed decision=%s reason=%s message=%s",
            outcome["decision"],
            outcome["reason_code"],
            message.id,
        )
    return outcome
