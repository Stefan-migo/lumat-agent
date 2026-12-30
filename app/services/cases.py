"""Cases service (HH-2 deriva; design: app/services/cases.py).

Formal replacement for the T3.4 minimal get-or-create bridge
(`classify_intent._get_or_create_case`, ponytail debt): one place owns the
case row lifecycle and the deriva bundle.

- `get_or_create_case` — the conversation's latest case, creating a bare row
  when none exists (classification writes service/priority/status; the
  handoff node escalates it).
- `build_deriva_bundle` — HH-2 snapshot: full conversation history, summary,
  customer ficha data, captured fields and escalation context. The panel
  (HH-4/T5.3) renders the bundle without re-joining live rows, so the case
  stays self-contained even after the conversation/customer evolve.
- `create_handoff_case` — escalate the case: summary + status + escalated_at
  + the bundle snapshot (HH-2 "Handoff bundle complete"). The same summary is
  synchronized onto `Conversation.summary` (F6b/S3) so the bot keeps the
  handoff context if the panel returns the conversation to it.

All functions take an explicit session; the caller commits (matches
app/services/customers.py / audit.py style).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import inspect as sa_inspect, or_, select
from sqlalchemy.orm import Session

from app.chat.state import ConversationState
from app.errors import ErrorCode
from app.models import Case, Conversation, Customer, Message, User
from app.services.audit import record_audit
from app.services.events import publish_event

CLOSING_CASE_STATUSES = frozenset({"closed", "cerrado", "finalizado", "cancelado"})
CUSTOMER_REPLY_ACTOR = "customer_reply"
# Canonical vocabulary consumed by the assistant's case writes (D1). The panel and
# historical rows are not constrained by these sets: reads still return legacy values.
CASE_STATUS_VALUES = frozenset({
    "abierto", "pendiente", "en_evaluacion", "escalado",
    "cerrado", "closed", "finalizado", "cancelado",
})
CASE_PRIORITY_VALUES = frozenset({"baja", "media", "alta", "urgente"})
# Statuses the classifier may write: the non-closing canonical ones (P-08, U2).
# Closing a case is a business transition owned by handoff, the operator or the
# assistant, so `cerrado`/`closed`/`finalizado`/`cancelado` are never written by
# a classification even though they are canonical. `closed` and `cerrado` stay
# both canonical and equivalent for the closing set; U2 does not merge them.
NON_CLOSING_CASE_STATUSES = frozenset(CASE_STATUS_VALUES - CLOSING_CASE_STATUSES)
# Case.service is VARCHAR(100) free text with no approved catalog (design G.4).
CASE_SERVICE_MAX_LENGTH = 100
# Case.amount is Numeric and the panel serializes it through float; the exact
# integer range preserved by an IEEE-754 double is the real technical bound (D3).
MAX_CLP_AMOUNT = 2**53 - 1
ACTOR_IDENTIFIER_MAX_LENGTH = 100


class CaseValidationError(ValueError):
    """A case write value is outside the canonical domain contract.

    `code` lets the HTTP adapter map the refusal onto the U0 error catalog while
    every existing consumer keeps catching the exception by type.
    """

    def __init__(self, message: str, *, code: ErrorCode = ErrorCode.INVALID_PAYLOAD) -> None:
        super().__init__(message)
        self.code = code


def validate_case_status(value) -> str:
    """Accept a canonical status after trim + lowercase; reject anything else.

    `en_atencion` is readable on historical rows but is never writable, and no
    semantic alias is accepted.
    """
    if not isinstance(value, str):
        raise CaseValidationError(
            "status must be one of: " + ", ".join(sorted(CASE_STATUS_VALUES)),
            code=ErrorCode.INVALID_CASE_STATUS,
        )
    normalized = value.strip().lower()
    if normalized not in CASE_STATUS_VALUES:
        raise CaseValidationError(
            "status must be one of: " + ", ".join(sorted(CASE_STATUS_VALUES)),
            code=ErrorCode.INVALID_CASE_STATUS,
        )
    return normalized


def validate_case_priority(value) -> str:
    """Accept a canonical priority after trim + lowercase; reject anything else.

    `normal` is not an official priority: `"Normal"` normalizes to `"normal"`
    and is rejected. It is never converted to `media` (owner decision L6).
    NULL (no priority) is a caller-level value, not a priority string.
    """
    if not isinstance(value, str):
        raise CaseValidationError(
            "priority must be one of: " + ", ".join(sorted(CASE_PRIORITY_VALUES)),
            code=ErrorCode.INVALID_CASE_PRIORITY,
        )
    normalized = value.strip().lower()
    if normalized not in CASE_PRIORITY_VALUES:
        raise CaseValidationError(
            "priority must be one of: " + ", ".join(sorted(CASE_PRIORITY_VALUES)),
            code=ErrorCode.INVALID_CASE_PRIORITY,
        )
    return normalized


def validate_clp_amount(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CaseValidationError(
            "amount must be an integer number of CLP", code=ErrorCode.INVALID_AMOUNT
        )
    if value < 0:
        raise CaseValidationError(
            "amount must be zero or greater", code=ErrorCode.INVALID_AMOUNT
        )
    if value > MAX_CLP_AMOUNT:
        raise CaseValidationError(
            f"amount must not exceed {MAX_CLP_AMOUNT} CLP", code=ErrorCode.INVALID_AMOUNT
        )
    return value


def validate_case_service(value) -> str:
    """Trim and bound the free-text service; never truncate, never invent a catalog."""
    if not isinstance(value, str):
        raise CaseValidationError(
            "service must be a non-empty string", code=ErrorCode.INVALID_SERVICE
        )
    normalized = value.strip()
    if not normalized:
        raise CaseValidationError(
            "service must not be empty", code=ErrorCode.INVALID_SERVICE
        )
    if len(normalized) > CASE_SERVICE_MAX_LENGTH:
        raise CaseValidationError(
            f"service must not exceed {CASE_SERVICE_MAX_LENGTH} characters",
            code=ErrorCode.INVALID_SERVICE,
        )
    return normalized


def validate_case_amount(value) -> int | None:
    if value is None:
        return None
    return validate_clp_amount(value)


def validate_actor_identifier(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseValidationError("actor identifier must be a non-empty string")
    if len(value) > ACTOR_IDENTIFIER_MAX_LENGTH:
        raise CaseValidationError(
            f"actor identifier must not exceed {ACTOR_IDENTIFIER_MAX_LENGTH} characters"
        )
    if value == CUSTOMER_REPLY_ACTOR:
        raise CaseValidationError("actor identifier is reserved for customer receipts")
    return value


def validate_case_responsible(session: Session, responsible_id, *, actor=None) -> int | None:
    if responsible_id is None:
        return None
    if isinstance(responsible_id, bool) or not isinstance(responsible_id, int) or responsible_id <= 0:
        raise CaseValidationError(
            "responsible_id must be a positive integer",
            code=ErrorCode.INELIGIBLE_RESPONSIBLE,
        )
    from app.services import users

    user = users.eligible_responsible_user(
        session, domain="cases", user_id=responsible_id, actor=actor
    )
    if user is None:
        raise CaseValidationError(
            "responsible user is not eligible for cases",
            code=ErrorCode.INELIGIBLE_RESPONSIBLE,
        )
    return responsible_id


def get_case(session: Session, case_id: int) -> Case | None:
    return session.get(Case, case_id)


def get_current_case(session: Session, case_id: int) -> Case | None:
    """Read one case row with current persisted data, without locking it."""
    return session.scalar(
        select(Case).where(Case.id == case_id).execution_options(populate_existing=True)
    )


def _capture_pending_column_values(session: Session, model, object_id) -> dict:
    """Snapshot this session's unflushed column edits for one identity.

    Only column attributes whose history already carries an added value are
    captured. With `autoflush=False` this lets a locked refresh reload committed
    state for every other attribute without dropping local caller intent.
    """
    if object_id is None:
        return {}
    existing = session.identity_map.get((model, (object_id,), None))
    if existing is None:
        existing = session.identity_map.get((model, (object_id,)))
    if existing is None or not session.is_modified(
        existing, include_collections=False
    ):
        return {}
    state = sa_inspect(existing)
    pending: dict = {}
    for attribute in state.mapper.column_attrs:
        history = state.attrs[attribute.key].history
        if history.has_changes() and history.added:
            pending[attribute.key] = history.added[-1]
    return pending


def _reapply_pending_column_values(instance, pending: dict) -> None:
    for key, value in pending.items():
        setattr(instance, key, value)


def lock_customer(session: Session, customer_id: int) -> Customer | None:
    """Lock one customer row and refresh it from current committed data.

    Every locked row reflects committed state for all attributes except the ones
    this same session explicitly edited before the lock: those pending local
    values are caller intent, are re-applied after the refresh, and win any
    conflict on the same attribute. The `FOR UPDATE` lock still serializes
    against concurrent writers; global lock order stays Customer -> Case -> User.
    """
    pending = _capture_pending_column_values(session, Customer, customer_id)
    customer = session.scalar(
        select(Customer)
        .where(Customer.id == customer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if customer is not None:
        _reapply_pending_column_values(customer, pending)
    return customer


def lock_case(session: Session, case_id: int) -> Case | None:
    """Lock one case row and refresh it from current committed data.

    Every locked row reflects committed state for all attributes except the ones
    this same session explicitly edited before the lock: those pending local
    values are caller intent, are re-applied after the refresh, and win any
    conflict on the same attribute. The `FOR UPDATE` lock still serializes
    against concurrent writers, so a write revalidates current committed data.
    """
    pending = _capture_pending_column_values(session, Case, case_id)
    case = session.scalar(
        select(Case)
        .where(Case.id == case_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if case is not None:
        _reapply_pending_column_values(case, pending)
    return case


def current_case_responsible(session: Session, responsible_id, *, actor=None):
    """Lock and revalidate a case responsible against current persisted data.

    The user row is refreshed with `populate_existing` before the eligibility check
    because `session.get` would otherwise answer from a stale identity map and miss a
    concurrent deactivation or identity change. It is also locked `FOR UPDATE` until the
    caller's transaction commits, so a deactivation or role change cannot interleave
    between validation and the case write.

    Callers must already hold the customer lock (and the case lock once the case
    exists). Global lock order is Customer -> Case -> User: this is consistent with
    `merge_customers` (Customer before Case) and `delete_user` (Case bulk updates before
    the User row delete at flush), and no path locks User before Case.
    """
    if responsible_id is None:
        return None
    if isinstance(responsible_id, bool) or not isinstance(responsible_id, int) or responsible_id <= 0:
        return validate_case_responsible(session, responsible_id, actor=actor)
    session.scalar(
        select(User)
        .where(User.id == responsible_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    validate_case_responsible(session, responsible_id, actor=actor)
    from app.services import users

    return users.eligible_responsible_user(
        session, domain="cases", user_id=responsible_id, actor=actor
    )


def assert_case_archivable(case: Case) -> Case:
    if case_is_open(case):
        raise CaseValidationError("only closed cases can be archived")
    return case


def assert_case_unarchivable(case: Case) -> Case:
    if case.archived_at is None:
        raise CaseValidationError("case is not archived")
    return case


def assert_case_acknowledgeable(case: Case) -> Case:
    if not case.emergency:
        raise CaseValidationError("only emergency cases can be acknowledged")
    if (
        case.acknowledged_at is not None
        and getattr(case, "ack_by", None) != CUSTOMER_REPLY_ACTOR
    ):
        raise CaseValidationError("case is already acknowledged")
    if not case_is_open(case):
        raise CaseValidationError("only open emergency cases can be acknowledged")
    if not case_acknowledgeable_by_team(case):
        raise CaseValidationError("case is already acknowledged")
    return case


def assert_case_evaluation_startable(case: Case) -> Case:
    if not case_is_open(case):
        raise CaseValidationError("only open cases can start evaluation")
    if case.evaluation_started_at is not None:
        raise CaseValidationError("case evaluation has already started")
    return case


def archive_case(session: Session, case: Case, actor: str = "system") -> Case:
    assert_case_archivable(case)
    if case.archived_at is None:
        case.archived_at = datetime.now(timezone.utc)
        record_audit(session, actor=actor, action="case.archived", entity="case",
                     entity_id=str(case.id), before={"archived_at": None},
                     after={"archived_at": case.archived_at.isoformat()})
    return case


def unarchive_case(session: Session, case: Case, actor: str = "system") -> Case:
    if case.archived_at is not None:
        archived_at = case.archived_at
        case.archived_at = None
        record_audit(session, actor=actor, action="case.unarchived", entity="case",
                     entity_id=str(case.id), before={"archived_at": archived_at.isoformat()},
                     after={"archived_at": None})
    return case


def not_simulated_expr(model):
    """Canonical SQL predicate for rows visible to operational surfaces."""
    return model.simulated.is_(False)


def case_is_open_expr(entity=Case):
    """Canonical predicate for an open case, including NULL-status cases."""
    return or_(
        entity.status.is_(None), entity.status.not_in(CLOSING_CASE_STATUSES)
    )


def case_is_open(case: Case) -> bool:
    return case.status is None or case.status not in CLOSING_CASE_STATUSES


def pending_emergency_expr(entity=Case):
    """Canonical predicate for an open emergency without team acknowledgement."""
    return (
        entity.emergency.is_(True)
        & case_is_open_expr(entity)
        & entity.acknowledged_at.is_(None)
    )


def is_pending_emergency(case: Case) -> bool:
    return bool(
        case.emergency
        and case_is_open(case)
        and case.acknowledged_at is None
    )


def case_acknowledgeable_by_team(case: Case) -> bool:
    return bool(
        case.emergency
        and case_is_open(case)
        and (
            case.acknowledged_at is None
            or getattr(case, "ack_by", None) == CUSTOMER_REPLY_ACTOR
        )
    )


def set_case_status(case: Case, status: str | None) -> None:
    """Set status and synchronize the closure timestamp; NULL status is open.

    A non-NULL status is validated against the canonical vocabulary first, so no
    write path can bypass the rule by calling this setter directly.
    """
    if status is not None:
        status = validate_case_status(status)
    was_closing = case.status in CLOSING_CASE_STATUSES
    is_closing = status in CLOSING_CASE_STATUSES
    case.status = status
    if is_closing and not was_closing and case.closed_at is None:
        case.closed_at = datetime.now(timezone.utc)
    elif not is_closing:
        case.closed_at = None


def _latest_case_origin(session: Session, customer_id: int) -> int | None:
    """T4/S4: declare the customer's latest prior case without reopening it."""
    previous = session.scalar(
        select(Case)
        .where(Case.customer_id == customer_id)
        .order_by(Case.created_at.desc(), Case.id.desc())
        .limit(1)
    )
    return previous.id if previous is not None else None


def is_emergency_case(session: Session, conversation_id: int) -> bool:
    """Return whether this conversation's latest case is marked as emergency.

    `case.emergency` is written by the emergency node and, before this reader, nothing
    read it (S5). The flag is what keeps `capture` from resuming the questionnaire when
    the conversation comes back to the bot with the emergency still open — the panel can
    hand it back while the case stays escalated.

    The latest case is the conversation's current one (`get_or_create_case` returns the
    same row every escalation), so one read answers for the whole thread.
    """
    emergency = session.scalar(
        select(Case.emergency)
        .where(Case.conversation_id == conversation_id, case_is_open_expr())
        .order_by(Case.id.desc())
        .limit(1)
    )
    return bool(emergency)


def get_or_create_case(
    session: Session, conversation_id: int, customer_id: int, *, force_new: bool = False
) -> Case:
    """Return the conversation's latest case, creating a bare one if needed."""
    case = None if force_new else session.scalar(
        select(Case)
        .where(Case.conversation_id == conversation_id)
        .order_by(Case.id.desc())
        .limit(1)
    )
    if case is None:
        conversation = session.get(Conversation, conversation_id)
        case = Case(
            conversation_id=conversation_id,
            customer_id=customer_id,
            origin_case_id=_latest_case_origin(session, customer_id),
            simulated=bool(conversation and conversation.simulated),
        )
        session.add(case)
        session.flush()
        customer = session.get(Customer, customer_id)
        publish_event(
            session, event_type="case.created", entity_type="case", entity_id=case.id,
            payload={
                "customer_id": customer_id,
                "conversation_id": conversation_id,
                **({"recipient": customer.phone_e164} if customer and customer.phone_e164 else {}),
            },
            dedupe_key=f"case:{case.id}:created",
        )
    return case


def create_manual_case(
    session: Session,
    customer_id: int,
    service: str,
    *,
    summary: str | None = None,
    amount: int | None = None,
    priority: str | None = None,
    responsible_id: int | None = None,
    status: str | None = None,
    actor: str | None = None,
    actor_id: str | int | None = None,
    operation: str | None = None,
    request_id: str | None = None,
    confirm_new_cycle: bool = False,
    new_cycle=None,
    request_meta: dict | None = None,
) -> Case:
    """Create an open case entered by an operator, without a conversation (T4/S4 lineage).

    Centralizes the F2 domain contract: advisory request_id lock + success replay
    before mutations, locked customer, archived block, explicit new-cycle
    authorization/challenge for closed customers, one `case.created` audit and
    atomic recalculation of the resulting state.
    """
    from app.services import customers, idempotency

    service = validate_case_service(service)
    amount = validate_case_amount(amount)
    if priority is not None:
        priority = validate_case_priority(priority)
    if status is not None:
        status = validate_case_status(status)
    if request_meta:
        request_id = request_id or request_meta.get("request_id")
        if actor_id is None:
            actor_id = request_meta.get("actor_id")
        if actor is None:
            actor = request_meta.get("actor") or request_meta.get("actor_username")
        if operation is None:
            operation = request_meta.get("operation")
    operation = operation or "cases.create"
    effective_actor = actor or (
        new_cycle.actor if new_cycle is not None else "system"
    )
    actor_key = actor_id if actor_id is not None else effective_actor
    base_args = {
        "customer_id": customer_id,
        "service": service,
        "summary": summary,
        "amount": amount,
        "priority": priority,
        "responsible_id": responsible_id,
        "status": status,
    }
    success_digest = idempotency.success_args_digest({
        **base_args, "confirm_new_cycle": confirm_new_cycle,
    })
    challenge_digest = idempotency.challenge_args_digest(base_args)
    if request_id:
        idempotency.acquire_panel_operation_lock(
            session,
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
        )
        replay = idempotency.find_success_audit(
            session,
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
            args_digest=success_digest,
            success_actions=("case.created",),
        )
        if replay is not None:
            replay_case_id = (replay.after or {}).get("case_id")
            if replay_case_id is None and replay.entity_id is not None:
                replay_case_id = int(replay.entity_id)
            existing = session.get(Case, int(replay_case_id))
            if existing is not None:
                return existing
            raise CaseValidationError("replayed case not found")
        idempotency.assert_challenge_args_compatible(
            session,
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
            base_args_digest=challenge_digest,
        )

    if responsible_id is not None:
        responsible_id = validate_case_responsible(
            session, responsible_id, actor=effective_actor
        )
    customer = customers.lock_customer(session, customer_id)
    if customer is None:
        raise CaseValidationError("customer not found")
    if responsible_id is not None:
        # Reuse the same User FOR UPDATE lock the update path takes, after the
        # customer lock (Customer -> User) so a concurrent deactivation cannot
        # interleave between validation and the case insert.
        current_case_responsible(session, responsible_id, actor=effective_actor)
    authorization = None
    if new_cycle is not None:
        authorization = customers.authorize_closed_customer_work(
            customer, operation=operation, authorization=new_cycle
        )
    elif customer.archived_at is not None:
        raise customers.CustomerArchivedError(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            archived_at=customer.archived_at,
        )
    elif customer.state in customers.CLOSED_CUSTOMER_STATES:
        authorization = idempotency.authorize_panel_new_cycle(
            session,
            actor_id=actor_key,
            actor=effective_actor,
            operation=operation,
            request_id=request_id,
            confirm_new_cycle=confirm_new_cycle,
            base_args_digest=challenge_digest,
            customer=customer,
        )

    case = Case(
        conversation_id=None,
        customer_id=customer_id,
        service=service,
        summary=summary,
        amount=amount,
        priority=priority,
        status=status,
        responsible_id=responsible_id,
        origin_case_id=_latest_case_origin(session, customer_id),
    )
    session.add(case)
    session.flush()
    if authorization is not None:
        authorization = customers.authorization_with_relation(
            authorization, case_id=case.id
        )
    customers.recalculate_customer_state(
        session,
        customer,
        actor=authorization.actor if authorization is not None else effective_actor,
        new_cycle=authorization,
    )
    audit_after = {
        "customer_id": customer_id,
        "service": case.service,
        "summary": case.summary,
        "status": case.status,
        "priority": case.priority,
        "amount": float(case.amount) if case.amount is not None else None,
        "responsible_id": case.responsible_id,
    }
    if authorization is not None:
        audit_after.update({
            "channel": authorization.channel,
            "reason": authorization.reason,
            "operation": authorization.operation,
            "approved_customer_id": authorization.approved_customer_id,
        })
    if request_id:
        audit_after["request"] = idempotency.request_metadata(
            actor_id=actor_key,
            actor=effective_actor,
            operation=operation,
            request_id=request_id,
            args_digest=success_digest,
        )
    record_audit(
        session,
        actor=effective_actor,
        action="case.created",
        entity="case",
        entity_id=str(case.id),
        after=audit_after,
    )
    # H4 event-recipient contract: the recipient comes from the `session.get` customer
    # lookup, so a lookup that carries no phone omits it instead of inventing one.
    recipient_customer = session.get(Customer, customer_id)
    publish_event(
        session, event_type="case.created", entity_type="case", entity_id=case.id,
        payload={
            "customer_id": customer_id,
            "conversation_id": None,
            **(
                {"recipient": recipient_customer.phone_e164}
                if recipient_customer and recipient_customer.phone_e164 else {}
            ),
        },
        dedupe_key=f"case:{case.id}:created",
    )
    return case


def build_deriva_bundle(
    session: Session,
    state: ConversationState,
    *,
    summary_text: str | None,
    reason: str,
) -> dict:
    """HH-2 snapshot: history + summary + customer ficha + captured fields."""
    messages = session.scalars(
        select(Message)
        .where(Message.conversation_id == state.conversation_id)
        .order_by(Message.id)
    ).all()
    customer = session.get(Customer, state.customer_id)
    history = [
        {
            "direction": m.direction.value,
            "msg_type": m.msg_type.value,
            "text": m.text,
            "media_url": m.media_url,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in messages
    ]
    return {
        "history": history,
        "summary": summary_text,
        "customer": {
            "id": customer.id if customer else None,
            "name": customer.name if customer else None,
            "phone_e164": customer.phone_e164 if customer else state.phone,
            "email": customer.email if customer else None,
            "comuna": customer.comuna if customer else None,
            "address": customer.address if customer else None,
        },
        "captured": dict(state.captured or {}),
        "emergency": {"hit": state.emergency_hit, "flag": state.emergency},
        "escalate_reason": reason,
        "conversation_id": state.conversation_id,
        "customer_id": state.customer_id,
    }


def create_handoff_case(
    session: Session,
    state: ConversationState,
    *,
    summary_text: str | None,
    reason: str,
) -> Case:
    """Escalate the conversation's case with the deriva bundle (HH-2).

    Locks Customer -> Case; reuses the conversation's existing case (no
    duplicate cases). A transfer that only updates an already-open case does
    not start a new cycle. When handoff creates or reopens work for a closed
    customer, the resulting open case reopens the customer atomically under the
    explicit auto_handoff authorization and one state-derived audit.
    """
    from app.services import customers

    customer = customers.lock_customer(session, state.customer_id)
    was_closed = bool(
        customer is not None and customer.state in customers.CLOSED_CUSTOMER_STATES
    )
    existing = session.scalar(
        select(Case)
        .where(Case.conversation_id == state.conversation_id)
        .order_by(Case.id.desc())
        .limit(1)
    )
    created = existing is None
    case = get_or_create_case(session, state.conversation_id, state.customer_id)
    locked_case = lock_case(session, case.id)
    if locked_case is not None:
        case = locked_case
    opened_work = created or not case_is_open(case)
    case.summary = summary_text
    conversation = session.get(Conversation, state.conversation_id)
    if conversation is not None:
        # F6b/S3: handoff owns the conversation summary too, including the
        # deterministic fallback (cost-blocked or failed LLM), so a later
        # human -> bot return rebuilds ConversationState.summary consistently
        # and never keeps a stale previous summary.
        conversation.summary = summary_text
    set_case_status(case, "escalado")
    case.escalated_at = datetime.now(timezone.utc)
    case.bundle = build_deriva_bundle(
        session, state, summary_text=summary_text, reason=reason
    )
    session.flush()
    if was_closed and opened_work and customer is not None:
        authorization = customers.NewCycleAuthorization(
            expected_state=customer.state,
            actor="rule",
            channel="auto_handoff",
            reason="handoff_case",
            operation="chat.handoff",
            approved_customer_id=customer.id,
        )
        authorization = customers.authorization_with_relation(
            authorization, case_id=case.id
        )
        customers.recalculate_customer_state(
            session,
            customer,
            actor=authorization.actor,
            new_cycle=authorization,
        )
    event_customer = customer if customer is not None else session.get(
        Customer, case.customer_id
    )
    publish_event(
        session, event_type="case.updated", entity_type="case", entity_id=case.id,
        payload={
            "customer_id": case.customer_id,
            "conversation_id": case.conversation_id,
            "status": case.status,
            **(
                {"recipient": event_customer.phone_e164}
                if event_customer and event_customer.phone_e164 else {}
            ),
        },
        dedupe_key=f"case:{case.id}:handoff",
    )
    return case


# ---------------------------------------------------------------------------
# Panel operations (T5.3; HH-4, AP-5)
# ---------------------------------------------------------------------------


def list_open_cases(session: Session, limit: int = 100) -> list[Case]:
    """HH-4: pending/escalated cases (open, not closed), escalated first.

    The panel needs the customer next to each case, so rows are joined with
    the customer record (the template renders name + phone).
    """
    return list(
        session.execute(
            select(Case, Customer)
            .join(Customer, Case.customer_id == Customer.id)
            .where(case_is_open_expr(), not_simulated_expr(Case))
            .order_by(
                Case.escalated_at.desc().nulls_last(),
                Case.created_at.desc(),
                Case.id.desc(),
            )
            .limit(limit)
        ).all()
    )


def list_cases_for_customer(session: Session, customer_id: int, limit: int) -> list[Case]:
    """Return a bounded customer case history, including closed cases."""
    return list(
        session.scalars(
            select(Case)
            .where(Case.customer_id == customer_id)
            .order_by(Case.created_at.desc(), Case.id.desc())
            .limit(limit)
        ).all()
    )


def start_case_evaluation(session: Session, case: Case, *, actor: str) -> Case:
    """Record the explicit, audited start of evaluation for an open case.

    Locks Customer -> Case and revalidates the open status under the lock: the
    evaluation recalculation writes the customer row, and a concurrent close must
    not let a stale open read record evaluation on an already-closed case.
    """
    from app.services import customers

    customer = customers.lock_customer(session, case.customer_id)
    locked_case = lock_case(session, case.id)
    if locked_case is not None:
        case = locked_case
    if not case_is_open(case):
        raise CaseValidationError("only open cases can start evaluation")
    actor = validate_actor_identifier(actor)
    if case.evaluation_started_at is not None:
        return case
    now = datetime.now(timezone.utc)
    case.evaluation_started_at = now
    case.evaluation_started_by = actor
    record_audit(
        session, actor=actor, action="case.evaluation_started", entity="case",
        entity_id=str(case.id), after={"evaluation_started_at": now.isoformat(),
                                      "evaluation_started_by": actor},
    )
    if customer is not None:
        customers.recalculate_customer_state(session, customer, actor=actor)
    return case


_UNSET = object()  # sentinel: distinguish "keep" from "explicitly clear"


def _digest_variants(
    digest: str, base_args: dict, amount, confirm_new_cycle: bool, *, success: bool
) -> list[str]:
    """Accepted digests for one request: canonical first, then the pre-U1 panel one.

    Before U1 the panel typed `amount` as float, so a JSON integer 1500 was hashed
    as 1500.0. A request in flight across the deploy must keep replaying and keep
    its pending confirmation challenge under that earlier digest.
    """
    digests = [digest]
    if isinstance(amount, int) and not isinstance(amount, bool):
        from app.services import idempotency

        legacy = {**base_args, "amount": float(amount)}
        if success:
            digests.append(idempotency.success_args_digest(
                {**legacy, "confirm_new_cycle": confirm_new_cycle}
            ))
        else:
            digests.append(idempotency.challenge_args_digest(legacy))
    return digests


def _find_replay_audit(session, *, digests, actor_id, operation, request_id, success_actions):
    """Replay across every accepted digest; raise reuse only when none matches."""
    from app.services import idempotency

    reused = None
    for digest in digests:
        try:
            replay = idempotency.find_success_audit(
                session, actor_id=actor_id, operation=operation,
                request_id=request_id, args_digest=digest,
                success_actions=success_actions,
            )
        except idempotency.RequestIdReusedError as exc:
            reused = exc
            continue
        if replay is not None:
            return replay
    if reused is not None:
        raise reused
    return None


def _assert_challenge_args_compatible(session, *, digests, actor_id, operation, request_id):
    """Same tolerance for a pending confirmation challenge recorded pre-U1."""
    from app.services import idempotency

    reused = None
    for digest in digests:
        try:
            idempotency.assert_challenge_args_compatible(
                session, actor_id=actor_id, operation=operation,
                request_id=request_id, base_args_digest=digest,
            )
        except idempotency.RequestIdReusedError as exc:
            reused = exc
            continue
        return
    if reused is not None:
        raise reused


def set_case_priority(session: Session, case: Case, priority: str | None, *, actor: str) -> Case:
    """Write the case priority under the audited contract `update_case` uses (SH-5).

    `update_case` owns status/responsible/amount only, and its snapshot would not name a
    priority change, so the field gets its own `case.updated` entry instead of a silent write.
    """
    if priority is not None:
        priority = validate_case_priority(priority)
    if case.priority == priority:
        return case
    before = case.priority
    case.priority = priority
    record_audit(
        session,
        actor=actor,
        action="case.updated",
        entity="case",
        entity_id=str(case.id),
        before={"priority": before},
        after={"priority": priority},
    )
    session.flush()
    return case


def update_case(
    session: Session,
    case: Case,
    *,
    status: str | None = None,
    responsible_id: int | None | object = _UNSET,
    amount: int | None | object = _UNSET,
    actor: str = "system",
    new_cycle=None,
    operation: str | None = None,
    actor_id: str | int | None = None,
    request_id: str | None = None,
    confirm_new_cycle: bool = False,
    request_meta: dict | None = None,
    request_args: dict | None = None,
    priority: str | None | object = _UNSET,
    _already_locked: bool = False,
) -> Case:
    """AP-5: change case state, responsible user, and/or service amount; audited.

    `status=None` keeps the current value; `responsible_id=None` (explicit)
    CLEARS the assignment (the sentinel default means "keep"). Every change
    writes an audit snapshot (SH-5). For `amount`, omission keeps the current
    value and explicit `null` clears it. The caller commits.

    Any transition involving a canonical closing status locks Customer -> Case,
    recalculates the customer, and rejects a silent closed-case reopen unless an
    explicit `new_cycle` authorization (or a bound panel confirmation challenge)
    is supplied. Updates that do not reopen a closing case never ask for a new
    cycle confirmation.
    """
    from app.services import customers, idempotency

    # Validate every provided field before any lock, digest or write: one mixed
    # update is one transaction and must never persist its valid half.
    if status is not None:
        status = validate_case_status(status)
    if amount is not _UNSET:
        amount = validate_case_amount(amount)
    if priority is not _UNSET and priority is not None:
        priority = validate_case_priority(priority)
    if request_meta:
        request_id = request_id or request_meta.get("request_id")
        if actor_id is None:
            actor_id = request_meta.get("actor_id")
        if actor is None or actor == "system":
            actor = (
                request_meta.get("actor")
                or request_meta.get("actor_username")
                or actor
            )
        if operation is None:
            operation = request_meta.get("operation")
    operation = operation or "cases.update"
    effective_actor = actor or (
        new_cycle.actor if new_cycle is not None else "system"
    )
    actor_key = actor_id if actor_id is not None else effective_actor
    # `request_args` comes first so a caller-supplied echo of a field can never
    # override the canonical (already normalized/validated) value in the digest:
    # `" MEDIA "` and `"media"` must replay as the same request.
    base_args = {
        **(request_args or {}),
        "customer_id": case.customer_id,
        "case_id": case.id,
        "status": status,
        "responsible_id": (
            "unchanged" if responsible_id is _UNSET else responsible_id
        ),
        "amount": "unchanged" if amount is _UNSET else amount,
        "priority": "unchanged" if priority is _UNSET else priority,
    }
    success_digest = idempotency.success_args_digest({
        **base_args, "confirm_new_cycle": confirm_new_cycle,
    })
    challenge_digest = idempotency.challenge_args_digest(base_args)
    if request_id:
        idempotency.acquire_panel_operation_lock(
            session,
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
        )
        replay = _find_replay_audit(
            session,
            digests=_digest_variants(
                success_digest, base_args, amount, confirm_new_cycle, success=True
            ),
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
            success_actions=("case.updated",),
        )
        if replay is not None:
            replay_case_id = (replay.after or {}).get("case_id")
            if replay_case_id is None and replay.entity_id is not None:
                replay_case_id = int(replay.entity_id)
            existing = (
                session.get(Case, int(replay_case_id))
                if replay_case_id is not None
                else None
            )
            if existing is None:
                raise CaseValidationError("replayed case not found")
            return existing
        _assert_challenge_args_compatible(
            session,
            digests=_digest_variants(
                challenge_digest, base_args, amount, confirm_new_cycle, success=False
            ),
            actor_id=actor_key,
            operation=operation,
            request_id=request_id,
        )

    peeked_status = case.status
    target_status = status if status is not None else peeked_status
    needs_lock = (
        status is not None
        or peeked_status in CLOSING_CASE_STATUSES
        or target_status in CLOSING_CASE_STATUSES
    )
    responsible_change = responsible_id is not _UNSET
    preliminary_reopening = (
        status is not None
        and peeked_status in CLOSING_CASE_STATUSES
        and target_status not in CLOSING_CASE_STATUSES
    )
    preliminary_recalc = (
        target_status in CLOSING_CASE_STATUSES
        or peeked_status in CLOSING_CASE_STATUSES
    )
    customer = None
    if needs_lock:
        if _already_locked and not (preliminary_reopening or preliminary_recalc):
            locked_case = case
        elif _already_locked:
            customer = customers.lock_customer(session, case.customer_id)
            locked_case = lock_case(session, case.id)
        else:
            customer = customers.lock_customer(session, case.customer_id)
            locked_case = lock_case(session, case.id)
        if locked_case is not None:
            case = locked_case
    elif responsible_change and not _already_locked:
        # Responsible-only panel update: lock Case before User (Customer is not
        # involved because the customer row is not written).
        locked_case = lock_case(session, case.id)
        if locked_case is not None:
            case = locked_case
    if responsible_change:
        # Validate and lock the target User FOR UPDATE before any write or
        # confirmation side effect; current_case_responsible refreshes the row
        # from committed data so a concurrent deactivation/role change is seen.
        current_case_responsible(session, responsible_id, actor=None)

    old_status = case.status
    target_status = status if status is not None else case.status
    reopening_case = (
        status is not None
        and old_status in CLOSING_CASE_STATUSES
        and target_status not in CLOSING_CASE_STATUSES
    )
    recalc_needed = (
        target_status in CLOSING_CASE_STATUSES
        or old_status in CLOSING_CASE_STATUSES
    )
    authorization = None
    if reopening_case:
        if customer is None:
            customer = session.get(Customer, case.customer_id)
        if customer is not None:
            if customer.archived_at is not None:
                raise customers.CustomerArchivedError(
                    customer_id=customer.id,
                    state=customer.state,
                    operation=operation,
                    archived_at=customer.archived_at,
                )
            if new_cycle is not None:
                authorization = customers.validate_new_cycle_authorization(
                    customer, new_cycle, operation=operation
                )
            elif customer.state in customers.CLOSED_CUSTOMER_STATES:
                authorization = idempotency.authorize_panel_new_cycle(
                    session,
                    actor_id=actor_key,
                    actor=effective_actor,
                    operation=operation,
                    request_id=request_id,
                    confirm_new_cycle=confirm_new_cycle,
                    base_args_digest=challenge_digest,
                    customer=customer,
                    context={
                        "case_id": case.id,
                        "case_status": old_status,
                    },
                )

    before = {
        "status": case.status,
        "responsible_id": case.responsible_id,
        "amount": float(case.amount) if case.amount is not None else None,
    }
    if status is not None:
        set_case_status(case, status)
    if responsible_id is not _UNSET:
        case.responsible_id = responsible_id
    if amount is not _UNSET:
        case.amount = amount
    session.flush()
    audit_after = {
        "status": case.status,
        "responsible_id": case.responsible_id,
        "amount": float(case.amount) if case.amount is not None else None,
    }
    if authorization is not None:
        audit_after.update({
            "channel": authorization.channel,
            "reason": authorization.reason,
            "operation": authorization.operation,
            "approved_customer_id": authorization.approved_customer_id,
            "reopen": True,
        })
    if request_id:
        audit_after["request"] = idempotency.request_metadata(
            actor_id=actor_key,
            actor=effective_actor,
            operation=operation,
            request_id=request_id,
            args_digest=success_digest,
        )
    record_audit(
        session,
        actor=effective_actor,
        action="case.updated",
        entity="case",
        entity_id=str(case.id),
        before=before,
        after=audit_after,
    )
    event_customer = customer or session.get(Customer, case.customer_id)
    if recalc_needed and customer is not None:
        effective_auth = authorization if reopening_case else None
        if effective_auth is not None:
            effective_auth = customers.authorization_with_relation(
                effective_auth, case_id=case.id
            )
        customers.recalculate_customer_state(
            session,
            customer,
            actor=(
                effective_auth.actor
                if effective_auth is not None
                else effective_actor
            ),
            new_cycle=effective_auth,
        )
    publish_event(
        session, event_type="case.updated", entity_type="case", entity_id=case.id,
        payload={
            "status": case.status,
            "responsible_id": case.responsible_id,
            "amount": float(case.amount) if case.amount is not None else None,
            **(
                {"recipient": event_customer.phone_e164}
                if event_customer and event_customer.phone_e164 else {}
            ),
        },
        dedupe_key=f"case:{case.id}:updated:{case.status}:{case.responsible_id}:{case.amount}",
    )
    # The priority writer runs inside the same idempotent gate: a matching
    # request_id replay returned above before touching the priority or its audit,
    # so a retried priority-bearing update cannot overwrite a newer priority.
    if priority is not _UNSET:
        set_case_priority(session, case, priority, actor=effective_actor)
    return case
