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

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.chat.state import ConversationState
from app.models import Case, Conversation, Customer, Message, User
from app.services.audit import record_audit
from app.services.events import publish_event

CLOSING_CASE_STATUSES = frozenset({"closed", "cerrado", "finalizado", "cancelado"})
# Canonical vocabulary consumed by the assistant's case writes (D1). The panel and
# historical rows are not constrained by these sets: reads still return legacy values.
CASE_STATUS_VALUES = frozenset({
    "abierto", "pendiente", "en_evaluacion", "escalado",
    "cerrado", "closed", "finalizado", "cancelado",
})
CASE_PRIORITY_VALUES = frozenset({"baja", "media", "alta", "urgente"})
# Case.amount is Numeric and the panel serializes it through float; the exact
# integer range preserved by an IEEE-754 double is the real technical bound (D3).
MAX_CLP_AMOUNT = 2**53 - 1
ACTOR_IDENTIFIER_MAX_LENGTH = 100


class CaseValidationError(ValueError):
    """A case write value is outside the canonical domain contract."""


def validate_case_status(value) -> str:
    if not isinstance(value, str) or value not in CASE_STATUS_VALUES:
        raise CaseValidationError(
            "status must be one of: " + ", ".join(sorted(CASE_STATUS_VALUES))
        )
    return value


def validate_case_priority(value) -> str:
    if not isinstance(value, str) or value not in CASE_PRIORITY_VALUES:
        raise CaseValidationError(
            "priority must be one of: " + ", ".join(sorted(CASE_PRIORITY_VALUES))
        )
    return value


def validate_clp_amount(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CaseValidationError("amount must be an integer number of CLP")
    if value < 0:
        raise CaseValidationError("amount must be zero or greater")
    if value > MAX_CLP_AMOUNT:
        raise CaseValidationError(f"amount must not exceed {MAX_CLP_AMOUNT} CLP")
    return value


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
    return value


def validate_case_responsible(session: Session, responsible_id, *, actor=None) -> int | None:
    if responsible_id is None:
        return None
    if isinstance(responsible_id, bool) or not isinstance(responsible_id, int) or responsible_id <= 0:
        raise CaseValidationError("responsible_id must be a positive integer")
    from app.services import users

    user = users.eligible_responsible_user(
        session, domain="cases", user_id=responsible_id, actor=actor
    )
    if user is None:
        raise CaseValidationError("responsible user is not eligible for cases")
    return responsible_id


def get_case(session: Session, case_id: int) -> Case | None:
    return session.get(Case, case_id)


def get_current_case(session: Session, case_id: int) -> Case | None:
    """Read one case row with current persisted data, without locking it."""
    return session.scalar(
        select(Case).where(Case.id == case_id).execution_options(populate_existing=True)
    )


def lock_customer(session: Session, customer_id: int) -> Customer | None:
    """Lock one customer row and reload it. Global lock order: customer before case."""
    return session.scalar(
        select(Customer)
        .where(Customer.id == customer_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def lock_case(session: Session, case_id: int) -> Case | None:
    """Lock one case row and reload it so a write revalidates current committed data.

    `populate_existing` refreshes the Session identity map, so a concurrent committed
    change is seen instead of the copy loaded when the approval was issued.
    """
    return session.scalar(
        select(Case)
        .where(Case.id == case_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def current_case_responsible(session: Session, responsible_id, *, actor=None):
    """Lock and revalidate a case responsible against current persisted data.

    The user row is refreshed with `populate_existing` before the eligibility check
    because `session.get` would otherwise answer from a stale identity map and miss a
    concurrent deactivation or identity change. It is also locked `FOR UPDATE` until the
    caller's transaction commits, so a deactivation or role change cannot interleave
    between validation and the case write.

    Callers must already hold the case lock, and the customer lock when the write
    recalculates customer state. Global lock order is Customer -> Case -> User: this is
    consistent with `merge_customers` (Customer before Case) and `delete_user` (Case bulk
    updates before the User row delete at flush), and no path locks User before Case.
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
    if case.acknowledged_at is not None:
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


def case_is_open_expr():
    """Canonical predicate for an open case, including NULL-status cases."""
    return or_(Case.status.is_(None), Case.status.not_in(CLOSING_CASE_STATUSES))


def case_is_open(case: Case) -> bool:
    return case.status is None or case.status not in CLOSING_CASE_STATUSES


def set_case_status(case: Case, status: str | None) -> None:
    """Set status and synchronize the closure timestamp; NULL status is open."""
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
) -> Case:
    """Create an open case entered by an operator, without a conversation (T4/S4 lineage)."""
    amount = validate_case_amount(amount)
    case = Case(
        conversation_id=None,
        customer_id=customer_id,
        service=service,
        summary=summary,
        amount=amount,
        origin_case_id=_latest_case_origin(session, customer_id),
    )
    session.add(case)
    session.flush()
    customer = session.get(Customer, customer_id)
    if customer is not None:
        from app.services.customers import recalculate_customer_state
        # Recalculation needs the persisted customer record, not the event recipient
        # returned by session.get (which may be a lightweight phone-only proxy).
        persisted_customer = session.scalar(select(Customer).where(Customer.id == customer_id))
        if persisted_customer is not None:
            recalculate_customer_state(session, persisted_customer, confirmed_new_cycle=True)
    publish_event(
        session, event_type="case.created", entity_type="case", entity_id=case.id,
        payload={
            "customer_id": customer_id,
            "conversation_id": None,
            **({"recipient": customer.phone_e164} if customer and customer.phone_e164 else {}),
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
    """Escalate the conversation's case with the deriva bundle (HH-2)."""
    case = get_or_create_case(session, state.conversation_id, state.customer_id)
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
    customer = session.get(Customer, case.customer_id)
    publish_event(
        session, event_type="case.updated", entity_type="case", entity_id=case.id,
        payload={
            "customer_id": case.customer_id,
            "conversation_id": case.conversation_id,
            "status": case.status,
            **({"recipient": customer.phone_e164} if customer and customer.phone_e164 else {}),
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
    """Record the explicit, audited start of evaluation for an open case."""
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
    customer = session.get(Customer, case.customer_id)
    if customer is not None:
        from app.services.customers import recalculate_customer_state
        recalculate_customer_state(session, customer, actor=actor)
    return case


_UNSET = object()  # sentinel: distinguish "keep" from "explicitly clear"


def set_case_priority(session: Session, case: Case, priority: str | None, *, actor: str) -> Case:
    """Write the case priority under the audited contract `update_case` uses (SH-5).

    `update_case` owns status/responsible/amount only, and its snapshot would not name a
    priority change, so the field gets its own `case.updated` entry instead of a silent write.
    """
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
    amount: float | None | object = _UNSET,
    actor: str = "system",
) -> Case:
    """AP-5: change case state, responsible user, and/or service amount; audited.

    `status=None` keeps the current value; `responsible_id=None` (explicit)
    CLEARS the assignment (the sentinel default means "keep"). Every change
    writes an audit snapshot (SH-5). For `amount`, omission keeps the current
    value and explicit `null` clears it. The caller commits.
    """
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
    record_audit(
        session,
        actor=actor,
        action="case.updated",
        entity="case",
        entity_id=str(case.id),
        before=before,
        after={
            "status": case.status,
            "responsible_id": case.responsible_id,
            "amount": float(case.amount) if case.amount is not None else None,
        },
    )
    session.flush()
    customer = session.get(Customer, case.customer_id)
    if case.status == "cerrado" or case.status == "closed":
        customer = session.get(Customer, case.customer_id)
        if customer is not None:
            from app.services.customers import recalculate_customer_state
            recalculate_customer_state(session, customer)
    publish_event(
        session, event_type="case.updated", entity_type="case", entity_id=case.id,
        payload={
            "status": case.status,
            "responsible_id": case.responsible_id,
            "amount": float(case.amount) if case.amount is not None else None,
            **({"recipient": customer.phone_e164} if customer and customer.phone_e164 else {}),
        },
        dedupe_key=f"case:{case.id}:updated:{case.status}:{case.responsible_id}:{case.amount}",
    )
    return case
