"""Customer records service (CR-1..CR-6; design: app/services/customers.py).

One ficha per person, deduplicated by normalized E.164 phone (CR-2):

- CR-1: auto-ficha — unknown phone -> customer row created (state `nuevo`)
- CR-2: get-or-create by E.164; `+56 9...` / `+569...` / `9...` collapse
- CR-3: lifecycle states (customer_state enum) with transition validation;
        every change audited (actor, before/after)
- CR-4: internal staff notes (author + timestamp), staff-only table
- CR-5: history query (conversations / cases / messages, chronological)
- CR-6: captured data (name/email/comuna/address) + consent on the ficha

All functions take an explicit session; the caller commits (matches
app/services/audit.py style).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from sqlalchemy import func, inspect as sa_inspect, or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Case,
    Conversation,
    Customer,
    CustomerNote,
    CustomerEquipment,
    CustomerState,
    AppointmentStatus,
    Message,
    MessageType,
    Appointment,
    Memory,
    MemoryObservation,
    MemoryRelation,
)
from app.services.audit import record_audit
from app.services.captured_fields import normalize_captured

# CR-3 lifecycle. Every customer moves through these states; a transition not
# listed is invalid and is REJECTED (spec scenario: nuevo -> postventa).
# postventa/cancelado are terminal; postventa is reachable only from finalizado.
_OPEN_CUSTOMER_STATES = frozenset({
    CustomerState.NUEVO,
    CustomerState.CONTACTADO,
    CustomerState.PENDIENTE,
    CustomerState.AGENDADO,
    CustomerState.EN_EVALUACION,
})
CUSTOMER_STATE_TRANSITIONS: dict[CustomerState, set[CustomerState]] = {
    state: (set(_OPEN_CUSTOMER_STATES - {state}) | {CustomerState.FINALIZADO, CustomerState.CANCELADO})
    for state in _OPEN_CUSTOMER_STATES
}
CUSTOMER_STATE_TRANSITIONS.update({
    CustomerState.FINALIZADO: {CustomerState.POSTVENTA, CustomerState.CANCELADO},
    CustomerState.CANCELADO: set(),
    CustomerState.POSTVENTA: set(),
})

CLOSED_CUSTOMER_STATES = frozenset({
    CustomerState.FINALIZADO,
    CustomerState.POSTVENTA,
    CustomerState.CANCELADO,
})

# F3 U9 (S3/P-03, D-1): explicit archived-operation catalog. Services enforce
# these rules at the write point; panel/assistant adapters only serialize the
# refusal. Archive never deletes history, cancels commitments or reactivates
# the customer implicitly.
ARCHIVED_BLOCKED_OPERATIONS = frozenset({
    "create_case",
    "reopen_case",
    "book_appointment",
    "reschedule_appointment",
    "send_operator_message",
    "send_operator_reply",
    "send_operator_template",
    "retry_message",
    "merge_as_survivor",
    "commercial_automation",
    "commercial_notification",
})
ARCHIVED_ALLOWED_OPERATIONS = frozenset({
    "read_customer",
    "read_history",
    "notes",
    "equipment",
    "consent",
    "memory",
    # Administrative state changes keep their current CR-3 validation; archiving
    # does not freeze the ficha's administrative lifecycle.
    "set_customer_state",
    # Conversation state transitions stay subject to the U7 gateway matrix.
    "conversation_state",
    "unarchive_customer",
})


# ---------------------------------------------------------------------------
# F2 domain contract: typed errors, explicit new-cycle authorization
# ---------------------------------------------------------------------------


class CustomerArchivedError(ValueError):
    """New work cannot be created on an archived customer (S2)."""

    code = "customer_archived"

    def __init__(
        self,
        message: str | None = None,
        *,
        customer_id: int | None = None,
        state: CustomerState | None = None,
        operation: str | None = None,
        archived_at: datetime | None = None,
    ) -> None:
        self.customer_id = customer_id
        self.state = state
        self.operation = operation
        self.archived_at = archived_at
        self.code = type(self).code
        super().__init__(
            message
            or (
                f"customer {customer_id} is archived; unarchive it explicitly before new work"
                + (f" ({operation})" if operation else "")
            )
        )


class NewCycleConfirmationRequired(ValueError):
    """A closed customer needs an explicit new-cycle confirmation (S1/S12)."""

    code = "new_cycle_confirmation_required"

    def __init__(
        self,
        message: str | None = None,
        *,
        customer_id: int | None = None,
        state: CustomerState | None = None,
        operation: str | None = None,
        request_id: str | None = None,
        stale: bool = False,
        code: str | None = None,
    ) -> None:
        self.customer_id = customer_id
        self.state = state
        self.operation = operation
        self.request_id = request_id
        self.stale = stale
        self.code = code or type(self).code
        state_label = state.value if hasattr(state, "value") else state
        super().__init__(
            message
            or (
                f"customer {customer_id} cycle is {state_label}; "
                "explicit new-cycle confirmation is required"
                + (f" ({operation})" if operation else "")
            )
        )


class NewCycleAuthorizationInvalid(NewCycleConfirmationRequired):
    """The supplied new-cycle authorization does not match the locked customer."""

    code = "new_cycle_authorization_invalid"

    def __init__(
        self,
        message: str | None = None,
        *,
        customer_id: int | None = None,
        state: CustomerState | None = None,
        operation: str | None = None,
        reason: str | None = None,
        **kwargs,
    ) -> None:
        self.reason = reason
        super().__init__(
            message
            or (
                "new-cycle authorization is invalid"
                + (f": {reason}" if reason else "")
                + (f" (customer {customer_id}, operation {operation})" if customer_id is not None else "")
            ),
            customer_id=customer_id,
            state=state,
            operation=operation,
            code=type(self).code,
            **kwargs,
        )


class RequestIdReusedError(ValueError):
    """A panel request_id was reused with incompatible arguments (S13)."""

    code = "request_id_reused"

    def __init__(
        self,
        message: str = "request_id has already been used with incompatible arguments",
        *,
        actor_id: str | int | None = None,
        operation: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.actor_id = actor_id
        self.operation = operation
        self.request_id = request_id
        self.code = type(self).code
        super().__init__(message)


@dataclass(frozen=True)
class NewCycleAuthorization:
    """Explicit, bounded authorization to start a new cycle on a closed customer.

    It is bound to the observed customer state, the exact operation and the actor
    that authorized the reopen. Services validate it against the locked customer
    before writing anything; there is no generic boolean bypass.
    """

    expected_state: CustomerState
    actor: str
    channel: str
    reason: str
    operation: str
    approved_customer_id: int | None = None
    relation: dict | None = None


def validate_new_cycle_authorization(
    customer: Customer,
    authorization: NewCycleAuthorization | None,
    *,
    operation: str | None = None,
) -> NewCycleAuthorization:
    """Validate a supplied authorization against the locked customer state/identity."""
    if authorization is None or not isinstance(authorization, NewCycleAuthorization):
        raise NewCycleConfirmationRequired(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
        )
    if authorization.expected_state != customer.state:
        raise NewCycleAuthorizationInvalid(
            customer_id=customer.id,
            state=customer.state,
            operation=operation or authorization.operation,
            reason="expected_state_mismatch",
        )
    if (
        authorization.approved_customer_id is not None
        and authorization.approved_customer_id != customer.id
    ):
        raise NewCycleAuthorizationInvalid(
            customer_id=customer.id,
            state=customer.state,
            operation=operation or authorization.operation,
            reason="approved_customer_id_mismatch",
        )
    if operation is not None and authorization.operation != operation:
        raise NewCycleAuthorizationInvalid(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
            reason="operation_mismatch",
        )
    return authorization


def authorize_closed_customer_work(
    customer: Customer,
    *,
    operation: str,
    authorization: NewCycleAuthorization | None = None,
) -> NewCycleAuthorization | None:
    """Authorize new work on a locked customer: archived blocks, closed needs auth.

    Active customers proceed unchanged (None). Closed customers without a valid
    authorization raise NewCycleConfirmationRequired / NewCycleAuthorizationInvalid.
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
    if authorization is None:
        raise NewCycleConfirmationRequired(
            customer_id=customer.id,
            state=customer.state,
            operation=operation,
        )
    return validate_new_cycle_authorization(
        customer, authorization, operation=operation
    )


validate_new_work = authorize_closed_customer_work


def authorization_with_relation(
    authorization: NewCycleAuthorization, **relation
) -> NewCycleAuthorization:
    """Return a copy of an authorization carrying the concrete relation ids."""
    merged = dict(authorization.relation or {})
    merged.update({key: value for key, value in relation.items() if value is not None})
    return replace(authorization, relation=merged)


@dataclass(frozen=True)
class CustomerStateDerivation:
    state: CustomerState
    facts: dict[str, bool]
    closing_case_id: int | None = None


def derive_customer_state(
    facts: dict[str, bool], *, closing_case_id: int | None = None
) -> CustomerStateDerivation:
    """Apply the authoritative ordered customer-state derivation to current facts."""
    if facts.get("visita_futura", False):
        state = CustomerState.AGENDADO
    elif facts.get("evaluacion_iniciada", False):
        state = CustomerState.EN_EVALUACION
    elif facts.get("caso_abierto", False) or facts.get("visita_sin_resolver", False):
        state = CustomerState.PENDIENTE
    elif facts.get("cierre_de_ciclo", False):
        state = CustomerState.FINALIZADO
    elif facts.get("respuesta_aceptada", False):
        state = CustomerState.CONTACTADO
    else:
        state = CustomerState.NUEVO
    return CustomerStateDerivation(
        state=state,
        facts=dict(facts),
        closing_case_id=closing_case_id if state is CustomerState.FINALIZADO else None,
    )


class InvalidStateTransition(ValueError):
    """Raised when a customer state change violates the CR-3 lifecycle."""


class PhoneAlreadyExists(ValueError):
    """Raised when a panel create request uses an existing customer's phone."""

    def __init__(self, customer_id: int) -> None:
        self.customer_id = customer_id
        super().__init__(f"phone already belongs to customer {customer_id}")


# ---------------------------------------------------------------------------
# E.164 normalization (canonical location; ingest.py re-exports)
# ---------------------------------------------------------------------------


def normalize_phone_e164(wa_id: str) -> str:
    """Normalize a WhatsApp wa_id to E.164 (CR-2 dedup basis).

    Handles: full international "+56912345678", digits-only "56912345678",
    Chilean local mobile "912345678" (9XXXXXXXX -> +56 9...), and stray
    spaces/dashes. Unknown shapes fall back to a best-effort "+<digits>".
    """
    digits = re.sub(r"\D", "", wa_id or "")
    if not digits:
        return ""
    if digits.startswith("9") and len(digits) == 9:
        return "+56" + digits
    if digits.startswith("56") and len(digits) == 11:
        return "+" + digits
    return "+" + digits


# ---------------------------------------------------------------------------
# CR-1 / CR-2 — get-or-create by phone
# ---------------------------------------------------------------------------


def get_or_create_customer(session: Session, phone: str) -> Customer:
    """Return the ficha for `phone`, creating it on first contact (CR-1/CR-2).

    The phone is normalized to E.164 first, so any format of the same number
    hits the same UNIQUE(phone_e164) row — duplicates are impossible (CR-2).
    """
    phone_e164 = normalize_phone_e164(phone)
    if not phone_e164:
        raise ValueError("phone cannot be normalized to E.164")
    customer = session.scalar(select(Customer).where(Customer.phone_e164 == phone_e164))
    if customer is None:
        customer = Customer(phone_e164=phone_e164, state=CustomerState.NUEVO)
        session.add(customer)
        session.flush()
        record_audit(
            session,
            actor="system",
            action="customer.auto_created",
            entity="customer",
            entity_id=str(customer.id),
            after={"phone_e164": phone_e164, "channel": "whatsapp"},
        )
    elif customer.merged_into_customer_id is not None:
        customer = canonical_customer(session, customer)
    # D-1: inbound identity resolution preserves the archive. Reactivation is
    # exclusively explicit through `unarchive_customer`.
    return customer


def canonical_customer(session: Session, customer: Customer | None) -> Customer | None:
    """Follow `merged_into_customer_id` to the surviving customer.

    Canonical identity resolution shared by inbound phone lookup and by the
    domain-event/operation reference resolver: a merged-away row is an archived
    tombstone that keeps the historical attribution, never the live target.
    """
    seen: set[int] = set()
    while customer is not None and customer.merged_into_customer_id is not None:
        if customer.id in seen:
            raise ValueError("merged customer chain contains a cycle")
        seen.add(customer.id)
        customer = session.get(Customer, customer.merged_into_customer_id)
        if customer is None:
            raise ValueError("merged customer target not found")
    return customer


def resolve_customer_phone(session: Session, raw_phone: object) -> Customer | None:
    """Resolve one caller-supplied phone value to its surviving customer.

    Non-phone recipients (emails) and values that do not normalize to a phone are
    skipped instead of guessed: notification payloads carry email recipients on
    the `recipient` key, and `"cliente1@example.com"` must not be normalized into
    a phone that matches an unrelated customer. `normalize_phone_e164` is total
    for strings, so a malformed value returns "" and never raises.
    """
    if not isinstance(raw_phone, str):
        return None
    raw_phone = raw_phone.strip()
    if not raw_phone or "@" in raw_phone:
        return None
    phone_e164 = normalize_phone_e164(raw_phone)
    if not phone_e164:
        return None
    customer = session.scalar(
        select(Customer).where(Customer.phone_e164 == phone_e164)
    )
    if customer is None:
        return None
    try:
        return canonical_customer(session, customer)
    except ValueError:
        return None


def resolve_customer_reference(
    session: Session,
    *,
    entity_type: str | None = None,
    entity_id: str | int | None = None,
    payload: dict | None = None,
) -> Customer | None:
    """Resolve the customer a domain event/operation refers to, if any.

    Every reference — payload id, entity row, or phone — is canonicalized through
    the merge chain first (R1-001/R3-002): a merged tombstone is archived, and
    returning it would suppress the active survivor's automations and
    notifications. A broken chain leaves the reference unresolved instead of
    raising inside automation evaluation or notification claiming.
    """
    values = payload or {}
    raw_customer_id = values.get("customer_id")
    if raw_customer_id is not None and not isinstance(raw_customer_id, bool):
        try:
            customer = session.get(Customer, int(raw_customer_id))
        except (TypeError, ValueError):
            customer = None
        if customer is not None:
            return _canonical_reference(session, customer)

    numeric_id: int | None = None
    if entity_id is not None:
        try:
            numeric_id = int(entity_id)
        except (TypeError, ValueError):
            numeric_id = None

    customer = None
    if entity_type == "customer" and numeric_id is not None:
        customer = session.get(Customer, numeric_id)
    elif entity_type == "appointment" and numeric_id is not None:
        appointment = session.get(Appointment, numeric_id)
        if appointment is not None:
            customer = session.get(Customer, appointment.customer_id)
    elif entity_type == "case" and numeric_id is not None:
        case = session.get(Case, numeric_id)
        if case is not None:
            customer = session.get(Customer, case.customer_id)
    elif entity_type == "conversation" and numeric_id is not None:
        conversation = session.get(Conversation, numeric_id)
        if conversation is not None:
            customer = session.get(Customer, conversation.customer_id)
    elif entity_type == "message" and entity_id is not None:
        message = session.scalar(
            select(Message).where(Message.wamid == str(entity_id))
        )
        if message is None and numeric_id is not None:
            message = session.get(Message, numeric_id)
        if message is not None:
            conversation = session.get(Conversation, message.conversation_id)
            if conversation is not None:
                customer = session.get(Customer, conversation.customer_id)
    if customer is not None:
        return _canonical_reference(session, customer)

    for key in ("phone_e164", "phone", "recipient"):
        customer = resolve_customer_phone(session, values.get(key))
        if customer is not None:
            return customer
    return None


def _canonical_reference(session: Session, customer: Customer) -> Customer | None:
    """Resolve one reference to its survivor; a broken chain stays unresolved."""
    try:
        return canonical_customer(session, customer)
    except ValueError:
        return None


def archived_customer_for_event(session: Session, event) -> Customer | None:
    """The archived customer an event targets, or None when active/unknown."""
    customer = resolve_customer_reference(
        session,
        entity_type=getattr(event, "entity_type", None),
        entity_id=getattr(event, "entity_id", None),
        payload=getattr(event, "payload", None),
    )
    if customer is not None and customer.archived_at is not None:
        return customer
    return None


def record_archived_recontact(
    session: Session,
    customer: Customer,
    *,
    conversation_id: int,
    message_id: int | None = None,
) -> bool:
    """Audit one archived recontact per conversation, never duplicated."""
    if customer.archived_at is None:
        return False
    existing = session.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == "customer.recontact_on_archived",
            AuditLog.entity == "customer",
            AuditLog.entity_id == str(customer.id),
            AuditLog.after["conversation_id"].as_string() == str(conversation_id),
        )
        .limit(1)
    )
    if existing is not None:
        return False
    record_audit(
        session,
        actor="system",
        action="customer.recontact_on_archived",
        entity="customer",
        entity_id=str(customer.id),
        after={
            "customer_id": customer.id,
            "conversation_id": conversation_id,
            "archived_at": customer.archived_at.isoformat(),
            **({"message_id": message_id} if message_id is not None else {}),
        },
    )
    return True


def create_customer(
    session: Session,
    phone: str,
    *,
    name: str | None = None,
    email: str | None = None,
    comuna: str | None = None,
    address: str | None = None,
    actor: str,
) -> Customer:
    """Create a panel customer, rejecting phone identities already in use."""
    phone_e164 = normalize_phone_e164(phone)
    if not phone_e164:
        raise ValueError("phone cannot be normalized to E.164")
    existing = session.scalar(select(Customer).where(Customer.phone_e164 == phone_e164))
    if existing is not None:
        raise PhoneAlreadyExists(existing.id)

    customer = Customer(
        phone_e164=phone_e164,
        state=CustomerState.NUEVO,
        consent_status=False,
        name=name,
        email=email,
        comuna=comuna,
        address=address,
    )
    session.add(customer)
    session.flush()
    record_audit(
        session,
        actor=actor,
        action="customer.created",
        entity="customer",
        entity_id=str(customer.id),
        after={"phone_e164": phone_e164, "channel": "panel"},
    )
    return customer


# ---------------------------------------------------------------------------
# CR-3 — lifecycle transitions (validated + audited)
# ---------------------------------------------------------------------------


def customer_unresolved_work(session: Session, customer_id: int) -> dict[str, bool]:
    """Server facts about open work that blocks closing a customer."""
    from app.services.cases import case_is_open_expr

    has_open_case = session.scalar(
        select(Case.id).where(Case.customer_id == customer_id, case_is_open_expr()).limit(1)
    ) is not None
    has_booked_visit = session.scalar(
        select(Appointment.id).where(
            Appointment.customer_id == customer_id,
            Appointment.status == AppointmentStatus.BOOKED,
        ).limit(1)
    ) is not None
    return {"open_cases": has_open_case, "booked_visits": has_booked_visit}


def customer_has_unresolved_work(session: Session, customer_id: int) -> bool:
    return any(customer_unresolved_work(session, customer_id).values())


def _customer_has_unresolved_work(session: Session, customer_id: int) -> bool:
    return customer_has_unresolved_work(session, customer_id)


def validate_customer_transition(
    session: Session,
    customer: Customer,
    new_state: CustomerState,
    *,
    reason: str | None = None,
) -> CustomerState:
    """Validate one CR-3 transition, including unresolved work for closing states."""
    if new_state not in CUSTOMER_STATE_TRANSITIONS[customer.state]:
        raise InvalidStateTransition(
            f"invalid customer transition {customer.state.value} -> {new_state.value}"
            + (f" ({reason})" if reason else "")
        )
    if new_state in CLOSED_CUSTOMER_STATES and customer_has_unresolved_work(session, customer.id):
        raise InvalidStateTransition(
            "No se puede cerrar el cliente mientras existan casos abiertos o visitas reservadas sin resolver."
        )
    return new_state


def customers_with_unresolved_work(
    session: Session, customer_ids: Iterable[int]
) -> set[int]:
    """Which of these customers have open work blocking a close (two queries)."""
    from app.services.cases import case_is_open_expr

    ids = [customer_id for customer_id in customer_ids if customer_id is not None]
    if not ids:
        return set()
    open_cases = session.scalars(
        select(Case.customer_id)
        .where(Case.customer_id.in_(ids), case_is_open_expr())
        .distinct()
    )
    booked_visits = session.scalars(
        select(Appointment.customer_id)
        .where(
            Appointment.customer_id.in_(ids),
            Appointment.status == AppointmentStatus.BOOKED,
        )
        .distinct()
    )
    return set(open_cases) | set(booked_visits)


def _filtered_transitions(customer: Customer, blocking: bool) -> list[str]:
    transitions = [
        state.value for state in CUSTOMER_STATE_TRANSITIONS[customer.state]
    ]
    if blocking:
        closing = {state.value for state in CLOSED_CUSTOMER_STATES}
        transitions = [value for value in transitions if value not in closing]
    return transitions


def customer_allowed_transitions(session: Session, customer: Customer) -> list[str]:
    """Allowed CR-3 transitions, filtered by unresolved work (F3 U9 / G.3).

    Closing transitions stay unavailable while open cases or booked visits exist,
    matching `validate_customer_transition`, so the panel never offers a state the
    write path deterministically rejects.
    """
    blocking = customer.id is not None and customer_has_unresolved_work(
        session, customer.id
    )
    return _filtered_transitions(customer, blocking)


def customer_allowed_transitions_bulk(
    session: Session, customers: Iterable[Customer]
) -> dict[int, list[str]]:
    """`customer_allowed_transitions` for a whole page in a constant query count."""
    rows = list(customers)
    blocking = customers_with_unresolved_work(session, [row.id for row in rows])
    return {
        row.id: _filtered_transitions(row, row.id in blocking) for row in rows
    }


def new_cycle_authorization_identity(
    authorization: NewCycleAuthorization | None,
) -> dict | None:
    """Stable digest payload binding a replay to the exact explicit authorization."""
    if authorization is None:
        return None
    return {
        "expected_state": authorization.expected_state,
        "actor": authorization.actor,
        "channel": authorization.channel,
        "reason": authorization.reason,
        "operation": authorization.operation,
        "approved_customer_id": authorization.approved_customer_id,
        "relation": authorization.relation,
    }


def _capture_pending_column_values(session: Session, model, object_id) -> dict:
    """Snapshot this session's unflushed column edits for one identity.

    `autoflush=False` in this project means a caller may hold pending in-memory
    edits on the row a lock is about to take. Only column attributes whose
    history carries an added value are captured, so the locked refresh can reload
    committed state for every other attribute without dropping local intent.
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


def lock_customers(session: Session, customer_ids) -> dict[int, Customer]:
    """Lock customer rows in ascending id order (the global merge order) and refresh.

    Every row reflects committed state for all attributes except attributes this
    session explicitly edited on that same row; each row's own pending values are
    re-applied after the single multi-row refresh. `FOR UPDATE` still serializes
    against concurrent writers, and no extra per-row query is issued.
    """
    ordered = sorted(set(customer_ids))
    if not ordered:
        return {}
    pending = {
        customer_id: _capture_pending_column_values(session, Customer, customer_id)
        for customer_id in ordered
    }
    rows = session.scalars(
        select(Customer)
        .where(Customer.id.in_(ordered))
        .order_by(Customer.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    locked = {row.id: row for row in rows}
    for customer_id, values in pending.items():
        row = locked.get(customer_id)
        if row is not None and values:
            _reapply_pending_column_values(row, values)
    return locked


def set_customer_state(
    session: Session,
    customer: Customer,
    new_state: CustomerState,
    *,
    actor: str = "system",
    reason: str | None = None,
) -> Customer:
    """Transition a customer to `new_state`; reject invalid CR-3 transitions.

    Records who changed it and when (audit_log before/after snapshot). The
    caller commits. Locks the customer row first so close-vs-create races
    serialize in the global Customer -> Case -> User order.
    """
    if customer.id is not None:
        locked = lock_customer(session, customer.id)
        if locked is not None:
            customer = locked
    validate_customer_transition(session, customer, new_state, reason=reason)
    before = {"state": customer.state.value}
    customer.state = new_state
    record_audit(
        session,
        actor=actor,
        action="customer.state_change",
        entity="customer",
        entity_id=str(customer.id),
        before=before,
        after={"state": new_state.value, **({"reason": reason} if reason else {})},
    )
    return customer


def recalculate_customer_state(
    session: Session,
    customer: Customer,
    *,
    actor: str = "system",
    new_cycle: NewCycleAuthorization | None = None,
) -> CustomerStateDerivation:
    """Derive and audit state from current cases, visits, and accepted replies.

    Closed customers stay sticky without a valid `new_cycle` authorization. With
    one, the state is derived from the resulting work and a single reopen
    `customer.state_derived` audit records actor/channel/reason/operation/relation.
    """
    from app.services.cases import CLOSING_CASE_STATUSES, case_is_open_expr

    now = datetime.now(timezone.utc)
    cases = list(session.scalars(
        select(Case).where(Case.customer_id == customer.id)
        .order_by(Case.created_at.desc(), Case.id.desc())
    ))
    latest_case = cases[0] if cases else None
    open_case = any(case.status is None or case.status not in CLOSING_CASE_STATUSES for case in cases)
    booked_visits = list(session.scalars(select(Appointment).where(
        Appointment.customer_id == customer.id,
        Appointment.status == AppointmentStatus.BOOKED,
    )))
    accepted_reply = session.scalar(
        select(Message.id).join(Conversation, Message.conversation_id == Conversation.id)
        .where(Conversation.customer_id == customer.id,
               Message.direction == "outbound", Message.msg_type == MessageType.TEXT,
               Message.delivered_at.is_not(None))
        .limit(1)
    ) is not None
    closure = bool(
        latest_case is not None
        and latest_case.status in CLOSING_CASE_STATUSES
        and not open_case and not booked_visits
    )
    facts = {
        "visita_futura": any(visit.starts_at > now for visit in booked_visits),
        "evaluacion_iniciada": any(
            case.status not in CLOSING_CASE_STATUSES
            and case.evaluation_started_at is not None for case in cases
        ),
        "caso_abierto": open_case,
        "visita_sin_resolver": bool(booked_visits),
        "cierre_de_ciclo": closure,
        "respuesta_aceptada": accepted_reply,
    }
    result = derive_customer_state(facts, closing_case_id=latest_case.id if closure else None)
    was_closed = customer.state in CLOSED_CUSTOMER_STATES
    if was_closed:
        if new_cycle is None:
            return result
        validate_new_cycle_authorization(customer, new_cycle)
    if customer.state != result.state:
        before = {"state": customer.state.value}
        customer.state = result.state
        after: dict = {
            "state": result.state.value,
            "facts": result.facts,
            "closing_case_id": result.closing_case_id,
        }
        effective_actor = actor
        if was_closed and new_cycle is not None:
            effective_actor = new_cycle.actor
            after.update({
                "channel": new_cycle.channel,
                "reason": new_cycle.reason,
                "operation": new_cycle.operation,
                "trigger_operation": new_cycle.operation,
                "relation": new_cycle.relation,
                "before_state": before["state"],
                "after_state": result.state.value,
            })
        record_audit(
            session,
            actor=effective_actor,
            action="customer.state_derived",
            entity="customer",
            entity_id=str(customer.id),
            before=before,
            after=after,
        )
    return result


def _customer_activity_counts(session: Session, first: Customer, second: Customer) -> dict:
    activity_models = (Conversation, Case, Appointment, CustomerNote)
    return {
        customer.id: {
            model.__tablename__: session.scalar(
                select(func.count()).select_from(model).where(model.customer_id == customer.id)
            ) or 0
            for model in activity_models
        }
        for customer in (first, second)
    }


def resolve_customer_merge(session: Session, first: Customer, second: Customer):
    counts = _customer_activity_counts(session, first, second)
    if (first.archived_at is None) != (second.archived_at is None):
        survivor, loser = (first, second) if first.archived_at is None else (second, first)
    else:
        survivor, loser = sorted(
            (first, second),
            key=lambda row: (-sum(counts[row.id].values()), row.created_at, row.id),
        )
    return survivor, loser, counts


def _resolve_customer_merge(session: Session, first: Customer, second: Customer):
    return resolve_customer_merge(session, first, second)


def preview_customer_merge(session: Session, first: Customer, second: Customer) -> dict:
    if first.id == second.id:
        raise ValueError("cannot merge a customer into itself")
    if first.merged_into_customer_id is not None or second.merged_into_customer_id is not None:
        raise ValueError("cannot merge a customer tombstone")
    survivor, loser, _ = resolve_customer_merge(session, first, second)
    moved = {
        model.__tablename__: session.scalar(
            select(func.count()).select_from(model).where(model.customer_id == loser.id)
        ) or 0
        for model in (Conversation, Case, CustomerNote, CustomerEquipment, Appointment)
    }
    other_memories = list(session.scalars(select(Memory).where(
        Memory.scope == "customer", Memory.entity_id == str(loser.id)
    )))
    kept_memories = list(session.scalars(select(Memory).where(
        Memory.scope == "customer", Memory.entity_id == str(survivor.id)
    )))
    by_key = {(m.scope, m.topic_key): m for m in kept_memories}
    by_hash = {(m.scope, m.normalized_hash): m for m in kept_memories if m.normalized_hash}
    conflicts = 0
    for memory in other_memories:
        duplicate = by_key.get((memory.scope, memory.topic_key)) or (
            by_hash.get((memory.scope, memory.normalized_hash)) if memory.normalized_hash else None
        )
        if duplicate is not None and not all(
            (getattr(memory, field) == getattr(duplicate, field))
            for field in ("topic_key", "tipo", "titulo", "contenido", "embedding", "pin", "review_after", "status")
        ):
            conflicts += 1
    scalar_conflicts = [
        field for field in ("name", "email", "comuna", "address")
        if getattr(survivor, field) and getattr(loser, field)
        and getattr(survivor, field) != getattr(loser, field)
    ]
    return {"survivor_id": survivor.id, "loser_id": loser.id, "moved": moved,
            "memory_conflicts": conflicts, "scalar_conflicts": scalar_conflicts}


def _open_work_fingerprint(session: Session, customer_id: int) -> dict:
    """Exact fingerprint of open work currently owned by one customer."""
    from app.services.cases import case_is_open_expr

    case_rows = session.execute(
        select(Case.id, Case.status)
        .where(Case.customer_id == customer_id, case_is_open_expr())
        .order_by(Case.id)
    ).all()
    visit_rows = session.execute(
        select(Appointment.id, Appointment.starts_at)
        .where(
            Appointment.customer_id == customer_id,
            Appointment.status == AppointmentStatus.BOOKED,
        )
        .order_by(Appointment.id)
    ).all()
    return {
        "open_cases": [
            {"id": row[0], "status": row[1]} for row in case_rows
        ],
        "booked_visits": [
            {
                "id": row[0],
                "starts_at": row[1].isoformat() if row[1] is not None else None,
            }
            for row in visit_rows
        ],
        "has_open_work": bool(case_rows or visit_rows),
    }


def _merge_request_identity(
    *,
    actor: str,
    actor_id: str | int | None,
    operation: str,
    request_id: str | None,
    request_meta: dict | None,
) -> tuple[str | None, str | int, str]:
    if request_meta:
        request_id = request_id or request_meta.get("request_id")
        if actor_id is None:
            actor_id = request_meta.get("actor_id")
        if request_meta.get("operation"):
            operation = request_meta["operation"]
    return request_id, actor_id if actor_id is not None else actor, operation


def _merge_operation_digests(
    first_id: int,
    second_id: int,
    *,
    expected_survivor_id: int | None,
    confirm_new_cycle: bool,
    new_cycle: NewCycleAuthorization | None,
) -> tuple[list[int], str, str]:
    from app.services import idempotency

    pair = sorted((first_id, second_id))
    base_digest = idempotency.challenge_args_digest({
        "customer_ids": pair,
        "expected_survivor_id": expected_survivor_id,
    })
    success_digest = idempotency.success_args_digest({
        "customer_ids": pair,
        "expected_survivor_id": expected_survivor_id,
        "confirm_new_cycle": confirm_new_cycle,
        "new_cycle": new_cycle_authorization_identity(new_cycle),
    })
    return pair, base_digest, success_digest


def find_merge_replay(
    session: Session,
    first: Customer,
    second: Customer,
    *,
    actor: str,
    expected_survivor_id: int | None = None,
    new_cycle: NewCycleAuthorization | None = None,
    confirm_new_cycle: bool = False,
    request_id: str | None = None,
    actor_id: str | int | None = None,
    operation: str = "customers.merge",
    request_meta: dict | None = None,
) -> tuple[Customer, dict] | None:
    """Return the committed survivor and success audit for a merge replay.

    Acquires the same transaction-scoped advisory lock as `merge_customers` before
    looking up the audit, so a simultaneous retry waits for the first commit and
    then replays. Incompatible argument reuse raises `RequestIdReusedError` from
    `find_success_audit`. Callers run this before any tombstone/preview rejection.
    """
    request_id, actor_key, operation = _merge_request_identity(
        actor=actor,
        actor_id=actor_id,
        operation=operation,
        request_id=request_id,
        request_meta=request_meta,
    )
    if not request_id:
        return None
    pair, base_digest, success_digest = _merge_operation_digests(
        first.id,
        second.id,
        expected_survivor_id=expected_survivor_id,
        confirm_new_cycle=confirm_new_cycle,
        new_cycle=new_cycle,
    )
    from app.services import idempotency

    idempotency.acquire_panel_operation_lock(
        session, actor_id=actor_key, operation=operation, request_id=request_id
    )
    replay = idempotency.find_success_audit(
        session,
        actor_id=actor_key,
        operation=operation,
        request_id=request_id,
        args_digest=success_digest,
        success_actions=("customer.merged",),
    )
    if replay is None:
        # A challenge already issued for this request_id binds it to one merge
        # resolution/argument set even before a success audit exists.
        challenge_rows = session.scalars(
            select(AuditLog).where(
                AuditLog.action == idempotency.CONFIRMATION_CHALLENGE_ACTION,
                AuditLog.after["challenge"]["scope"].as_string() == "merge",
                AuditLog.after["challenge"]["actor_id"].as_string()
                == str(actor_key),
                AuditLog.after["challenge"]["operation"].as_string() == operation,
                AuditLog.after["challenge"]["request_id"].as_string() == request_id,
            )
        ).all()
        for entry in challenge_rows:
            challenge = (entry.after or {}).get("challenge") or {}
            if challenge.get("base_args_digest") != base_digest:
                raise RequestIdReusedError(
                    actor_id=actor_key,
                    operation=operation,
                    request_id=request_id,
                )
        return None
    after = dict(replay.after or {})
    survivor_id = after.get("survivor_id")
    if survivor_id is None and replay.entity_id is not None:
        survivor_id = replay.entity_id
    try:
        survivor_id = int(survivor_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("merge replay is missing its survivor") from exc
    if survivor_id not in pair:
        raise ValueError("merge replay survivor does not belong to the merged pair")
    survivor_row = session.scalar(
        select(Customer)
        .where(Customer.id == survivor_id)
        .execution_options(populate_existing=True)
    )
    if survivor_row is None:
        raise ValueError("customer not found")
    return survivor_row, after


def merge_customers(
    session: Session,
    first: Customer,
    second: Customer,
    *,
    actor: str,
    expected_survivor_id: int | None = None,
    new_cycle: NewCycleAuthorization | None = None,
    confirm_new_cycle: bool = False,
    request_id: str | None = None,
    actor_id: str | int | None = None,
    operation: str = "customers.merge",
    request_meta: dict | None = None,
) -> Customer:
    """Merge two customer records into the activity-selected survivor; caller commits.

    When the caller holds an approved resolution, `expected_survivor_id` makes the write
    use that resolution instead of recomputing it from live activity. If a closed
    survivor receives open work, an explicit `new_cycle` authorization or a valid panel
    merge confirmation challenge is required before any mutation; the reopen and merge
    form one transaction.
    """
    if first.id == second.id:
        raise ValueError("cannot merge a customer into itself")
    request_id, actor_key, operation = _merge_request_identity(
        actor=actor,
        actor_id=actor_id,
        operation=operation,
        request_id=request_id,
        request_meta=request_meta,
    )
    pair, merge_base_digest, merge_success_digest = _merge_operation_digests(
        first.id,
        second.id,
        expected_survivor_id=expected_survivor_id,
        confirm_new_cycle=confirm_new_cycle,
        new_cycle=new_cycle,
    )
    if request_id:
        replay = find_merge_replay(
            session,
            first,
            second,
            actor=actor,
            expected_survivor_id=expected_survivor_id,
            new_cycle=new_cycle,
            confirm_new_cycle=confirm_new_cycle,
            request_id=request_id,
            actor_id=actor_key,
            operation=operation,
        )
        if replay is not None:
            return replay[0]

    from app.services import idempotency

    pending = {
        customer_id: _capture_pending_column_values(session, Customer, customer_id)
        for customer_id in pair
    }
    rows = session.scalars(
        select(Customer).where(Customer.id.in_((first.id, second.id)))
        .order_by(Customer.id).with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    locked = {row.id: row for row in rows}
    if len(locked) != 2:
        raise ValueError("customer not found")
    for customer_id, values in pending.items():
        if values:
            _reapply_pending_column_values(locked[customer_id], values)
    first, second = locked[first.id], locked[second.id]
    if first.merged_into_customer_id is not None or second.merged_into_customer_id is not None:
        raise ValueError("cannot merge a customer tombstone")

    if expected_survivor_id is None:
        survivor, loser, counts = resolve_customer_merge(session, first, second)
    else:
        if expected_survivor_id not in locked:
            raise ValueError("merge survivor must be one of the merged customers")
        survivor = locked[expected_survivor_id]
        loser = locked[second.id if survivor.id == first.id else first.id]
        counts = _customer_activity_counts(session, first, second)
    if survivor.merged_into_customer_id is not None:
        raise ValueError("cannot merge into a customer tombstone")

    incoming_open_work = _open_work_fingerprint(session, loser.id)
    needs_reopen = (
        survivor.state in CLOSED_CUSTOMER_STATES
        and incoming_open_work["has_open_work"]
    )
    reopen_authorization: NewCycleAuthorization | None = None
    if needs_reopen:
        relation = {
            "customer_ids": pair,
            "survivor_id": survivor.id,
            "loser_id": loser.id,
        }
        if new_cycle is not None:
            validate_new_cycle_authorization(
                survivor, new_cycle, operation=operation
            )
            reopen_authorization = authorization_with_relation(
                new_cycle, **relation
            )
        else:
            reopen_authorization = idempotency.authorize_panel_merge_new_cycle(
                session,
                actor_id=actor_key,
                actor=actor,
                operation=operation,
                request_id=request_id,
                confirm_new_cycle=confirm_new_cycle,
                base_args_digest=merge_base_digest,
                survivor=survivor,
                resolution={
                    "survivor_id": survivor.id,
                    "loser_id": loser.id,
                },
                incoming_open_work=incoming_open_work,
                customer_ids=pair,
                channel="panel",
                reason="operator_confirmed_merge_new_cycle",
                relation=relation,
            )

    before = {"customer_ids": [first.id, second.id], "activity_counts": counts}
    scalar_conflicts = []
    for field in ("name", "email", "comuna", "address"):
        current, incoming = getattr(survivor, field), getattr(loser, field)
        if not current and incoming:
            setattr(survivor, field, incoming)
        elif current and incoming and current != incoming:
            scalar_conflicts.append({"field": field, "survivor": current, "loser": incoming})

    moved: dict[str, int] = {}
    for model in (Conversation, Case, CustomerNote, CustomerEquipment, Appointment):
        moved[model.__tablename__] = session.execute(
            update(model).where(model.customer_id == loser.id)
            .values(customer_id=survivor.id)
        ).rowcount

    memories = list(session.scalars(select(Memory).where(
        Memory.scope == "customer", Memory.entity_id == str(loser.id)
    )))
    survivor_memories = list(session.scalars(select(Memory).where(
        Memory.scope == "customer", Memory.entity_id == str(survivor.id)
    )))
    by_key = {(m.scope, m.entity_id, m.topic_key): m for m in survivor_memories}
    by_hash = {(m.scope, m.entity_id, m.normalized_hash): m for m in survivor_memories
               if m.normalized_hash is not None}
    memory_conflicts = []
    for memory in memories:
        key = (memory.scope, str(survivor.id), memory.topic_key)
        hash_key = (memory.scope, str(survivor.id), memory.normalized_hash)
        existing = by_key.get(key)
        duplicate = existing or (by_hash.get(hash_key) if memory.normalized_hash else None)
        if duplicate is not None:
            equivalent = all(
                (str(survivor.id) if field == "entity_id" else getattr(memory, field))
                == getattr(duplicate, field)
                for field in (
                    "scope", "entity_id", "topic_key", "tipo", "titulo", "contenido",
                    "embedding", "pin", "review_after", "status",
                )
            )
            if equivalent:
                session.execute(update(MemoryObservation).where(
                    MemoryObservation.memory_id == memory.id
                ).values(memory_id=duplicate.id))
                session.execute(update(MemoryRelation).where(
                    MemoryRelation.id_a == memory.id
                ).values(id_a=duplicate.id))
                session.execute(update(MemoryRelation).where(
                    MemoryRelation.id_b == memory.id
                ).values(id_b=duplicate.id))
                duplicate.duplicate_count += memory.duplicate_count
            else:
                memory_conflicts.append({"topic_key": memory.topic_key,
                                         "titulo": memory.titulo,
                                         "contenido": memory.contenido})
                session.execute(update(MemoryRelation).where(
                    MemoryRelation.id_a == memory.id
                ).values(id_a=duplicate.id))
                session.execute(update(MemoryRelation).where(
                    MemoryRelation.id_b == memory.id
                ).values(id_b=duplicate.id))
            session.delete(memory)
        else:
            memory.entity_id = str(survivor.id)
            by_key[key] = memory
            if memory.normalized_hash is not None:
                by_hash[hash_key] = memory
    session.execute(update(MemoryObservation).where(
        MemoryObservation.scope == "customer",
        MemoryObservation.entity_id == str(loser.id),
    ).values(entity_id=str(survivor.id)))

    archived_at = loser.archived_at
    if archived_at is None:
        archived_at = datetime.now(timezone.utc)
    loser.merged_into_customer_id = survivor.id
    loser.archived_at = archived_at
    session.flush()
    merge_after = {
        "customer_ids": [first.id, second.id],
        "survivor_id": survivor.id,
        "loser_id": loser.id,
        "moved": moved,
        "scalar_conflicts": scalar_conflicts,
        "memory_conflicts": memory_conflicts,
        "merged_into_customer_id": survivor.id,
        "archived_at": archived_at.isoformat(),
    }
    if request_id:
        merge_after["request"] = idempotency.request_metadata(
            actor_id=actor_key,
            actor=actor,
            operation=operation,
            request_id=request_id,
            args_digest=merge_success_digest,
        )
    record_audit(
        session, actor=actor, action="customer.merged", entity="customer",
        entity_id=str(survivor.id),
        before=before,
        after=merge_after,
    )
    if reopen_authorization is not None:
        recalculate_customer_state(
            session,
            survivor,
            actor=reopen_authorization.actor,
            new_cycle=reopen_authorization,
        )
    return survivor


# ---------------------------------------------------------------------------
# CR-4 — internal notes (staff only)
# ---------------------------------------------------------------------------


def add_note(session: Session, customer_id: int, note: str, actor: str) -> CustomerNote:
    """Store an internal staff note on a customer ficha (author + timestamp)."""
    entry = CustomerNote(customer_id=customer_id, note=note, author=actor)
    session.add(entry)
    session.flush()
    return entry


def update_note(session: Session, note: CustomerNote, text: str) -> CustomerNote:
    note.note = text
    session.flush()
    return note


def delete_note(session: Session, note: CustomerNote) -> None:
    session.delete(note)


def list_notes(session: Session, customer_id: int) -> list[CustomerNote]:
    """Internal notes in chronological order (CR-4 panel view)."""
    return list(
        session.scalars(
            select(CustomerNote)
            .where(CustomerNote.customer_id == customer_id)
            .order_by(CustomerNote.created_at, CustomerNote.id)
        )
    )


def _normalize_equipment_value(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    return None if not normalized or normalized.lower() == "unknown" else normalized


def _equipment_snapshot(equipment: CustomerEquipment) -> dict:
    return {
        field: getattr(equipment, field)
        for field in ("equipment_type", "brand", "model", "age", "details")
    }


def list_customer_equipment(
    session: Session, customer_id: int
) -> list[CustomerEquipment]:
    """List equipment on a customer ficha in creation order."""
    return list(
        session.scalars(
            select(CustomerEquipment)
            .where(
                CustomerEquipment.customer_id == customer_id,
                CustomerEquipment.merged_into_id.is_(None),
            )
            .order_by(CustomerEquipment.created_at, CustomerEquipment.id)
        )
    )


def create_customer_equipment(
    session: Session,
    customer_id: int,
    *,
    actor: str,
    equipment_type: str | None = None,
    brand: str | None = None,
    model: str | None = None,
    age: str | None = None,
    details: str | None = None,
) -> CustomerEquipment:
    """Create and audit a manually entered customer equipment record."""
    equipment = CustomerEquipment(
        customer_id=customer_id,
        equipment_type=_normalize_equipment_value(equipment_type),
        brand=_normalize_equipment_value(brand),
        model=_normalize_equipment_value(model),
        age=_normalize_equipment_value(age),
        details=_normalize_equipment_value(details),
        identification_status="confirmed",
    )
    session.add(equipment)
    session.flush()
    record_audit(
        session,
        actor=actor,
        action="customer.equipment_created",
        entity="customer_equipment",
        entity_id=str(equipment.id),
        after={"customer_id": customer_id, **_equipment_snapshot(equipment)},
    )
    return equipment


def update_customer_equipment(
    session: Session,
    equipment: CustomerEquipment,
    *,
    actor: str,
    **changes: str | None,
) -> CustomerEquipment:
    """Update supplied equipment fields and audit only actual changes."""
    before = _equipment_snapshot(equipment)
    for field, value in changes.items():
        if field in before:
            setattr(equipment, field, _normalize_equipment_value(value))
    after = _equipment_snapshot(equipment)
    changed_before = {field: value for field, value in before.items() if value != after[field]}
    if changed_before:
        record_audit(
            session,
            actor=actor,
            action="customer.equipment_updated",
            entity="customer_equipment",
            entity_id=str(equipment.id),
            before=changed_before,
            after={field: after[field] for field in changed_before},
        )
    return equipment


def delete_customer_equipment(
    session: Session, equipment: CustomerEquipment, *, actor: str
) -> None:
    """Delete an equipment record and audit its last values."""
    record_audit(
        session,
        actor=actor,
        action="customer.equipment_deleted",
        entity="customer_equipment",
        entity_id=str(equipment.id),
        before={"customer_id": equipment.customer_id, **_equipment_snapshot(equipment)},
    )
    session.delete(equipment)


def confirm_customer_equipment(
    session: Session, equipment: CustomerEquipment, *, actor: str
) -> CustomerEquipment:
    """Confirm an unverified equipment record and audit the operator action."""
    if equipment.merged_into_id is not None:
        raise ValueError("linked equipment cannot be confirmed")
    if equipment.identification_status == "confirmed":
        raise ValueError("equipment is already confirmed")
    before = equipment.identification_status
    equipment.identification_status = "confirmed"
    record_audit(
        session,
        actor=actor,
        action="customer.equipment_confirmed",
        entity="customer_equipment",
        entity_id=str(equipment.id),
        before={"identification_status": before},
        after={"identification_status": "confirmed"},
    )
    return equipment


def link_customer_equipment(
    session: Session,
    source: CustomerEquipment,
    target: CustomerEquipment,
    *,
    actor: str,
) -> CustomerEquipment:
    """Link a pending mention to a confirmed same-customer equipment without changing target."""
    if source.customer_id != target.customer_id:
        raise ValueError("equipment must belong to the same customer")
    if source.id == target.id:
        raise ValueError("equipment cannot be linked to itself")
    if target.identification_status != "confirmed":
        raise ValueError("target equipment must be confirmed")
    if target.merged_into_id is not None:
        raise ValueError("target equipment is already linked")
    if source.identification_status not in {"pending", "unverified"}:
        raise ValueError("source equipment must be pending or unverified")
    seen = set()
    cursor = source
    for _ in range(100):
        if cursor.id in seen:
            raise ValueError("equipment link would create a cycle")
        seen.add(cursor.id)
        if cursor.merged_into_id is None:
            break
        cursor = session.get(CustomerEquipment, cursor.merged_into_id)
        if cursor is None:
            raise ValueError("equipment link chain is invalid")
    else:
        raise ValueError("equipment link chain exceeds maximum depth")
    if source.merged_into_id is not None:
        raise ValueError("source equipment is already linked")
    seen = {source.id}
    cursor = target
    for _ in range(100):
        if cursor.id in seen:
            raise ValueError("equipment link would create a cycle")
        seen.add(cursor.id)
        if cursor.merged_into_id is None:
            break
        cursor = session.get(CustomerEquipment, cursor.merged_into_id)
        if cursor is None:
            raise ValueError("equipment link chain is invalid")
    else:
        raise ValueError("equipment link chain exceeds maximum depth")
    source.merged_into_id = target.id
    source.merged_by = actor
    record_audit(
        session,
        actor=actor,
        action="customer.equipment_linked",
        entity="customer_equipment",
        entity_id=str(source.id),
        before={"merged_into_id": None, "merged_by": None},
        after={"merged_into_id": target.id, "merged_by": actor},
    )
    return source


def list_linked_equipment_mentions(
    session: Session, equipment_id: int
) -> list[CustomerEquipment]:
    """Return retained source mentions linked to the confirmed equipment."""
    return list(session.scalars(
        select(CustomerEquipment)
        .where(CustomerEquipment.merged_into_id == equipment_id)
        .order_by(CustomerEquipment.created_at, CustomerEquipment.id)
    ))


def promote_captured_equipment(
    session: Session,
    customer: Customer,
    conversation_id: int,
    captured: dict,
) -> CustomerEquipment | None:
    """Promote D5 equipment capture verbatim, idempotently per conversation."""
    equipment_type = _normalize_equipment_value(captured.get("equipment_type"))
    details = _normalize_equipment_value(captured.get("equipment"))
    if equipment_type is None and details is None:
        return None

    # Only an unlinked pending mention for this conversation and this equipment type is
    # eligible to be refreshed. A confirmed row is never selected, so chatbot inference can
    # never rewrite what an operator verified, and a new mention is stored beside it.
    conditions = [
        CustomerEquipment.source_conversation_id == conversation_id,
        CustomerEquipment.identification_status == "pending",
        CustomerEquipment.merged_into_id.is_(None),
    ]
    if equipment_type is not None:
        # A specific capture refreshes the mention of that same device, or the earlier vague
        # mention of this conversation that still has no type.
        conditions.append(
            or_(
                func.coalesce(CustomerEquipment.equipment_type, "") == equipment_type,
                CustomerEquipment.equipment_type.is_(None),
            )
        )
    # A capture without a type has nothing to tell rows apart with, so it refreshes the
    # conversation's single pending mention and keeps whatever type an operator set there.
    equipment = session.scalar(
        select(CustomerEquipment).where(*conditions).order_by(CustomerEquipment.id.desc())
    )
    if equipment is None:
        equipment = CustomerEquipment(
            customer_id=customer.id,
            source_conversation_id=conversation_id,
            equipment_type=equipment_type,
            details=details,
            identification_status="pending",
        )
        session.add(equipment)
        session.flush()
        record_audit(
            session,
            actor="system",
            action="customer.equipment_promoted",
            entity="customer_equipment",
            entity_id=str(equipment.id),
            after={"customer_id": customer.id, "source_conversation_id": conversation_id,
                   "equipment_type": equipment_type, "details": details},
        )
        return equipment

    before = {"equipment_type": equipment.equipment_type, "details": equipment.details}
    equipment.customer_id = customer.id
    equipment.identification_status = "pending"
    if equipment_type is not None:
        equipment.equipment_type = equipment_type
    if details is not None:
        equipment.details = details
    after = {"equipment_type": equipment.equipment_type, "details": equipment.details}
    changed = {key: value for key, value in before.items() if value != after[key]}
    if changed:
        record_audit(
            session,
            actor="system",
            action="customer.equipment_promoted",
            entity="customer_equipment",
            entity_id=str(equipment.id),
            before=changed,
            after={key: after[key] for key in changed},
        )
    return equipment


# ---------------------------------------------------------------------------
# AP-3 — clients list / search (panel)
# ---------------------------------------------------------------------------


def search_customers(
    session: Session,
    query: str | None = None,
    limit: int = 100,
    *,
    include_archived: bool = False,
    only_archived: bool = False,
    consent: bool | None = None,
    sort: str = "created_desc",
) -> list[Customer]:
    """List customers, optionally filtered by name, phone, or consent (AP-3).

    `query` matches case-insensitively against the name, or as a digit
    substring against the E.164 phone ("3333" finds +56933334444). `sort`
    selects newest-first (`created_desc`) or oldest-first (`created_asc`).
    Used by the panel clients view.
    """
    ordering = {
        "created_desc": (Customer.created_at.desc(), Customer.id.desc()),
        "created_asc": (Customer.created_at.asc(), Customer.id.asc()),
    }
    if sort not in ordering:
        raise ValueError(f"Unknown customer sort: {sort}")
    statement = select(Customer).order_by(*ordering[sort])
    if only_archived:
        statement = statement.where(Customer.archived_at.is_not(None))
    elif not include_archived:
        statement = statement.where(Customer.archived_at.is_(None))
    if consent is not None:
        statement = statement.where(Customer.consent_status.is_(consent))
    q = (query or "").strip()
    if q:
        digits = "".join(ch for ch in q if ch.isdigit())
        name_clause = Customer.name.ilike(f"%{q}%")
        if digits:
            statement = statement.where(
                name_clause | Customer.phone_e164.contains(digits)
            )
        else:
            statement = statement.where(name_clause)
    return list(session.scalars(statement.limit(limit)))


def archive_customer_impact(session: Session, customer_id: int) -> dict[str, int]:
    """Informational impact exposed with archiving (F3 U9 / U3, P-05).

    Read-only: warns about open cases, future visits, active conversations and
    pending commitments/notifications/automations. It never blocks the archive
    and never cancels or reassigns those commitments.
    """
    from app.services.impact import impact_for_customer

    return impact_for_customer(session, customer_id)


def archive_customer(session: Session, customer: Customer, *, actor: str) -> Customer:
    """Archive a customer record once, retaining its first archive timestamp."""
    if customer.id is not None:
        locked = lock_customer(session, customer.id)
        if locked is not None:
            customer = locked
    if customer.archived_at is None:
        customer.archived_at = datetime.now(timezone.utc)
        record_audit(
            session,
            actor=actor,
            action="customer.archived",
            entity="customer",
            entity_id=str(customer.id),
            before={"archived_at": None},
            after={"archived_at": customer.archived_at.isoformat()},
        )
    return customer


def unarchive_customer(session: Session, customer: Customer, *, actor: str) -> Customer:
    """Restore a customer record once; an active record is left unchanged."""
    if customer.id is not None:
        locked = lock_customer(session, customer.id)
        if locked is not None:
            customer = locked
    if customer.archived_at is not None:
        archived_at = customer.archived_at
        customer.archived_at = None
        record_audit(
            session,
            actor=actor,
            action="customer.unarchived",
            entity="customer",
            entity_id=str(customer.id),
            before={"archived_at": archived_at.isoformat()},
            after={"archived_at": None},
        )
    return customer


# ---------------------------------------------------------------------------
# CR-5 — full history (ficha view)
# ---------------------------------------------------------------------------


def customer_history(
    session: Session, customer_id: int, messages_limit: int | None = None, *,
    include_archived_cases: bool = False,
    appointments_page: int = 1,
    appointments_page_size: int = 10,
    conversations_page: int = 1,
    conversations_page_size: int = 10,
) -> dict:
    """Complete linked history: conversations, cases, messages (CR-5).

    Returns dicts (not ORM objects) so the panel can render plain data.
    Messages are flattened across all the customer's conversations and sorted
    chronologically.
    """
    # Local import: a top-level `customers -> cases` import cycles through
    # `app.chat.state` (which imports `get_or_create_customer` from this module).
    from app.services.cases import case_is_open

    conversations_total = session.scalar(
        select(func.count(Conversation.id)).where(Conversation.customer_id == customer_id)
    ) or 0
    conversations = session.scalars(
        select(Conversation)
        .where(Conversation.customer_id == customer_id)
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        .offset((conversations_page - 1) * conversations_page_size)
        .limit(conversations_page_size)
    ).all()
    cases_query = select(Case).where(Case.customer_id == customer_id)
    if not include_archived_cases:
        cases_query = cases_query.where(Case.archived_at.is_(None))
    cases = session.scalars(cases_query.order_by(Case.id)).all()
    conversations_by_id = {conversation.id: conversation for conversation in conversations}
    messages_total = session.scalar(
        select(func.count(Message.id))
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(Conversation.customer_id == customer_id)
    )
    messages_query = (
        select(Message)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .where(Conversation.customer_id == customer_id)
    )
    if messages_limit is not None and messages_limit > 0:
        messages = list(
            session.scalars(
                messages_query.order_by(Message.created_at.desc(), Message.id.desc())
                .limit(messages_limit)
            )
        )
        messages.reverse()
    else:
        messages = list(
            session.scalars(messages_query.order_by(Message.created_at, Message.id))
        )
    appointments_total = session.scalar(
        select(func.count(Appointment.id)).where(Appointment.customer_id == customer_id)
    ) or 0
    appointments = session.scalars(
        select(Appointment)
        .where(Appointment.customer_id == customer_id)
        .order_by(Appointment.starts_at.desc(), Appointment.id.desc())
        .offset((appointments_page - 1) * appointments_page_size)
        .limit(appointments_page_size)
    ).all()
    now = datetime.now(timezone.utc)
    upcoming_appointments = session.scalars(
        select(Appointment)
        .where(
            Appointment.customer_id == customer_id,
            Appointment.status == AppointmentStatus.BOOKED,
            Appointment.starts_at > now,
        )
        .order_by(Appointment.starts_at, Appointment.id)
    ).all()
    return {
        "conversations_total": conversations_total,
        "conversations": [
            {
                "id": c.id,
                "state": c.state.value,
                "summary": c.summary,
                "created_at": c.created_at,
                "closed_at": c.closed_at,
            }
            for c in conversations
        ],
        "cases": [
            {
                "id": ca.id,
                "conversation_id": ca.conversation_id,
                "customer_id": ca.customer_id,
                "created_at": ca.created_at,
                "service": ca.service,
                "amount": float(ca.amount) if ca.amount is not None else None,
                "priority": ca.priority,
                "status": ca.status,
                "summary": ca.summary,
                "emergency": ca.emergency,
                "responsible_id": ca.responsible_id,
                "escalated_at": ca.escalated_at,
                "closed_at": ca.closed_at,
                "archived_at": ca.archived_at,
                "acknowledged_at": ca.acknowledged_at,
                "ack_by": ca.ack_by,
                "is_open": case_is_open(ca),
                # The panel decides whether to offer "Iniciar evaluación" from this row, so the
                # start has to travel with it; without it the action is offered forever.
                "evaluation_started_at": ca.evaluation_started_at,
                "evaluation_started_by": ca.evaluation_started_by,
                "captured": normalize_captured(
                    conversations_by_id[ca.conversation_id].captured_data
                ) if ca.conversation_id in conversations_by_id else None,
            }
            for ca in cases
        ],
        "messages": [
            {
                "id": m.id,
                "conversation_id": m.conversation_id,
                "direction": m.direction.value,
                "msg_type": m.msg_type.value,
                "text": m.text,
                "media_url": m.media_url,
                "created_at": m.created_at,
            }
            for m in messages
        ],
        "messages_total": messages_total,
        "appointments_total": appointments_total,
        "upcoming_appointments": [
            {
                "id": a.id,
                "case_id": a.case_id,
                "service": a.service,
                "technician_id": a.technician_id,
                "local_start": a.local_start,
                "timezone": a.timezone,
                "starts_at": a.starts_at,
                "ends_at": a.ends_at,
                "status": a.status.value,
                "calendar_status": a.calendar_sync.status if a.calendar_sync else None,
                "calendar_error": a.calendar_sync.error if a.calendar_sync else None,
            }
            for a in upcoming_appointments
        ],
        "appointments": [
            {
                "id": a.id,
                "case_id": a.case_id,
                "service": a.service,
                "technician_id": a.technician_id,
                "local_start": a.local_start,
                "timezone": a.timezone,
                "starts_at": a.starts_at,
                "ends_at": a.ends_at,
                "status": a.status.value,
                "calendar_status": a.calendar_sync.status if a.calendar_sync else None,
                "calendar_error": a.calendar_sync.error if a.calendar_sync else None,
            }
            for a in appointments
        ],
    }


# ---------------------------------------------------------------------------
# CR-6 — captured data + consent on the ficha
# ---------------------------------------------------------------------------


def update_captured_data(
    session: Session,
    customer: Customer,
    *,
    name: str | None = None,
    email: str | None = None,
    comuna: str | None = None,
    address: str | None = None,
    direccion_lat: float | None = None,
    direccion_lon: float | None = None,
) -> Customer:
    """Persist conversation-captured personal/contact data (CR-6, CM-2)."""
    if name is not None:
        customer.name = name
    if email is not None:
        customer.email = email
    if comuna is not None:
        customer.comuna = comuna
    if address is not None:
        customer.address = address
    if direccion_lat is not None and direccion_lon is not None:
        customer.direccion_lat = direccion_lat
        customer.direccion_lon = direccion_lon
    return customer


def record_consent(
    session: Session,
    customer: Customer,
    *,
    consent: bool,
    consent_at: datetime | None = None,
) -> Customer:
    """Record consent acceptance/withdrawal for data storage + service use."""
    customer.consent_status = consent
    if consent:
        customer.consent_at = consent_at or datetime.now(timezone.utc)
    else:
        customer.consent_at = None
    return customer
