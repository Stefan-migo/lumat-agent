"""Shared operational impact query (F3 U3; P-05).

One read-only, side-effect-free aggregation of the commitments attached to one
entity (customer, user or conversation):

    open_cases, future_visits, active_conversations,
    pending_commitments, pending_notifications, pending_automations

Informational warnings only
---------------------------

This module produces **informational warnings** that an adapter may show before
an administrative operation (archive, deactivate, delete, role change, close).
It is **not** a gate: it never decides whether an operation is blocked, never
cancels or reassigns a commitment, and never replaces the validation each
operation performs when it actually executes. Irreversible operations keep
their own explicit integrity rules.

Single domain definition
------------------------

Every count reuses the canonical domain predicate instead of re-implementing a
rule locally:

* open cases: ``cases.case_is_open_expr()`` (NULL status or not in the closing set);
* simulated rows: ``cases.not_simulated_expr()`` for the models that carry a
  ``simulated`` flag (``Case`` and ``Conversation``); visits and commitments
  linked to a simulated case/conversation are excluded too, so test data never
  leaks into an operational warning;
* future visits: ``Appointment.status == BOOKED`` and ``Appointment.starts_at >= now``;
* active conversations: ``Conversation.state != closed``;
* pending commitments: ``Commitment.status == "pendiente"``;
* pending notifications: ``NotificationOperation.status in ("pending", "retryable")``;
* pending automations: ``DomainEvent.status == "pending"``.

The query runs a fixed set of aggregated scalar counts in a single round trip;
it only issues ``SELECT`` statements (no add/flush/commit, no audit rows). The
caller owns authorization and actor isolation; services receive only an id.
Missing (or operationally hidden simulated) entities raise
``ImpactEntityNotFound`` without revealing their existence or contents.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from app.errors import DomainError, ErrorCode
from app.models import (
    Appointment,
    AppointmentStatus,
    Case,
    Commitment,
    Conversation,
    ConversationState,
    Customer,
    DomainEvent,
    NotificationOperation,
    PanelNotification,
    User,
)
from app.services.cases import case_is_open_expr, not_simulated_expr

IMPACT_ENTITIES = ("customer", "user", "conversation")
IMPACT_FIELDS = (
    "open_cases",
    "future_visits",
    "active_conversations",
    "pending_commitments",
    "pending_notifications",
    "pending_automations",
)
PENDING_COMMITMENT_STATUS = "pendiente"
# Same pending set the notification service, ops health and automation
# cancellation use: both "pending" and "retryable" are outstanding work.
PENDING_NOTIFICATION_STATUSES = ("pending", "retryable")
PENDING_AUTOMATION_STATUS = "pending"
# Entity kinds whose events are resolved by the id-filtered branches below, which
# apply the canonical simulated filters. Payload references on these kinds must
# never bypass that filter.
_CHILD_EVENT_ENTITY_TYPES = ("case", "appointment", "conversation")

_ENTITY_ERROR_MESSAGE = "entity must be one of: customer, user, conversation"


class InvalidImpactEntity(DomainError):
    """The requested impact entity kind is not part of the shared contract."""

    code = ErrorCode.INVALID_PAYLOAD
    http_status = 422


class ImpactEntityNotFound(DomainError):
    """The target entity does not exist (or is operationally hidden)."""

    code = ErrorCode.NOT_FOUND
    http_status = 404


def empty_impact() -> dict[str, int]:
    """Return the exact impact shape with every count at zero."""
    return {field: 0 for field in IMPACT_FIELDS}


def validate_impact_entity(entity: str) -> str:
    """Validate the entity kind without echoing caller input into the message."""
    if not isinstance(entity, str) or entity not in IMPACT_ENTITIES:
        raise InvalidImpactEntity(_ENTITY_ERROR_MESSAGE)
    return entity


# ---------------------------------------------------------------------------
# Canonical predicates (one definition per rule, reused by every entity query)
# ---------------------------------------------------------------------------


def open_case_conditions():
    return (case_is_open_expr(), not_simulated_expr(Case))


def future_visit_conditions(now: datetime):
    return (
        Appointment.status == AppointmentStatus.BOOKED,
        Appointment.starts_at >= now,
    )


def active_conversation_conditions():
    return (
        Conversation.state != ConversationState.CLOSED,
        not_simulated_expr(Conversation),
    )


def pending_commitment_conditions():
    return (Commitment.status == PENDING_COMMITMENT_STATUS,)


def pending_notification_conditions():
    return (NotificationOperation.status.in_(PENDING_NOTIFICATION_STATUSES),)


def pending_automation_conditions():
    return (DomainEvent.status == PENDING_AUTOMATION_STATUS,)


# ---------------------------------------------------------------------------
# Aggregated count builders
# ---------------------------------------------------------------------------


def _open_cases_statement(*criteria):
    return select(func.count(Case.id)).where(*open_case_conditions(), *criteria)


def _future_visits_statement(now: datetime, *criteria):
    return (
        select(func.count(Appointment.id))
        .select_from(Appointment)
        .join(Case, Case.id == Appointment.case_id)
        .where(*future_visit_conditions(now), not_simulated_expr(Case), *criteria)
    )


def _active_conversations_statement(*criteria):
    return select(func.count(Conversation.id)).where(
        *active_conversation_conditions(), *criteria
    )


def _pending_commitments_statement(*criteria):
    return (
        select(func.count(Commitment.id))
        .select_from(Commitment)
        .outerjoin(Conversation, Conversation.id == Commitment.conversation_id)
        .where(
            *pending_commitment_conditions(),
            or_(
                Commitment.conversation_id.is_(None),
                not_simulated_expr(Conversation),
            ),
            *criteria,
        )
    )


def _pending_notifications_statement(*criteria):
    return select(func.count(NotificationOperation.id)).where(
        *pending_notification_conditions(), *criteria
    )


def _pending_automations_statement(*criteria):
    return select(func.count(DomainEvent.id)).where(
        *pending_automation_conditions(), *criteria
    )


def _execute_counts(session: Session, queries: dict) -> dict[str, int]:
    """Run every count as one aggregated SELECT; never mutates the session."""
    if tuple(queries) != IMPACT_FIELDS:
        raise ValueError("impact count queries must follow IMPACT_FIELDS order")
    statement = select(
        *(query.scalar_subquery().label(field) for field, query in queries.items())
    )
    row = session.execute(statement).one()
    return {field: int(getattr(row, field) or 0) for field in IMPACT_FIELDS}


def _moment(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _require_customer(session: Session, customer_id: int) -> None:
    if session.scalar(select(Customer.id).where(Customer.id == customer_id)) is None:
        raise ImpactEntityNotFound("customer not found")


def _require_user(session: Session, user_id: int) -> None:
    if session.scalar(select(User.id).where(User.id == user_id)) is None:
        raise ImpactEntityNotFound("user not found")


def _require_conversation(session: Session, conversation_id: int) -> ConversationState:
    row = session.execute(
        select(Conversation.state).where(
            Conversation.id == conversation_id,
            not_simulated_expr(Conversation),
        )
    ).first()
    if row is None:
        raise ImpactEntityNotFound("conversation not found")
    return row[0]


def _id_strings(column, *criteria):
    return select(cast(column, String)).where(*criteria)


def _case_id_strings(*criteria):
    """Non-simulated case ids matching `criteria` (canonical simulated filter)."""
    return _id_strings(Case.id, not_simulated_expr(Case), *criteria)


def _appointment_id_strings(*criteria):
    """Non-simulated appointment ids matching `criteria`, via their case."""
    return (
        select(cast(Appointment.id, String))
        .join(Case, Case.id == Appointment.case_id)
        .where(not_simulated_expr(Case), *criteria)
    )


def _conversation_id_strings(*criteria):
    """Non-simulated conversation ids matching `criteria`."""
    return _id_strings(Conversation.id, not_simulated_expr(Conversation), *criteria)


# ---------------------------------------------------------------------------
# Public impact queries
# ---------------------------------------------------------------------------


def impact_for_customer(
    session: Session,
    customer_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Aggregate commitments attached to one customer (read-only)."""
    _require_customer(session, customer_id)
    moment = _moment(now)

    case_ids = _case_id_strings(Case.customer_id == customer_id)
    appointment_ids = _appointment_id_strings(Appointment.customer_id == customer_id)
    conversation_ids = _conversation_id_strings(Conversation.customer_id == customer_id)
    customer_events = or_(
        and_(
            DomainEvent.entity_type == "customer",
            DomainEvent.entity_id == str(customer_id),
        ),
        and_(DomainEvent.entity_type == "case", DomainEvent.entity_id.in_(case_ids)),
        and_(
            DomainEvent.entity_type == "appointment",
            DomainEvent.entity_id.in_(appointment_ids),
        ),
        and_(
            DomainEvent.entity_type == "conversation",
            DomainEvent.entity_id.in_(conversation_ids),
        ),
        and_(
            DomainEvent.payload["customer_id"].as_string() == str(customer_id),
            DomainEvent.entity_type.notin_(_CHILD_EVENT_ENTITY_TYPES),
        ),
    )
    event_for_customer = select(DomainEvent.id).where(customer_events)
    notification_link = or_(
        and_(
            NotificationOperation.source_entity == "customer",
            NotificationOperation.source_id == str(customer_id),
        ),
        and_(
            NotificationOperation.source_entity == "case",
            NotificationOperation.source_id.in_(case_ids),
        ),
        and_(
            NotificationOperation.source_entity == "appointment",
            NotificationOperation.source_id.in_(appointment_ids),
        ),
        and_(
            NotificationOperation.source_entity == "conversation",
            NotificationOperation.source_id.in_(conversation_ids),
        ),
        NotificationOperation.event_id.in_(event_for_customer),
    )

    return _execute_counts(
        session,
        {
            "open_cases": _open_cases_statement(Case.customer_id == customer_id),
            "future_visits": _future_visits_statement(
                moment, Appointment.customer_id == customer_id
            ),
            "active_conversations": _active_conversations_statement(
                Conversation.customer_id == customer_id
            ),
            "pending_commitments": _pending_commitments_statement(
                Commitment.customer_id == customer_id
            ),
            "pending_notifications": _pending_notifications_statement(
                notification_link
            ),
            "pending_automations": _pending_automations_statement(customer_events),
        },
    )


def impact_for_user(
    session: Session,
    user_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Aggregate work assigned to one panel user (read-only).

    Commitments follow the conversation they belong to (their responsible user);
    notifications follow ``NotificationOperation.user_id`` or a panel notice
    addressed to the user; pending automations are pending domain events for
    cases/appointments/conversations the user is responsible for, plus pending
    events whose entity is the user row itself.
    """
    _require_user(session, user_id)
    moment = _moment(now)

    case_ids = _case_id_strings(Case.responsible_id == user_id)
    appointment_ids = _appointment_id_strings(Appointment.technician_id == user_id)
    conversation_ids = _conversation_id_strings(Conversation.responsible_id == user_id)
    user_events = or_(
        and_(DomainEvent.entity_type == "user", DomainEvent.entity_id == str(user_id)),
        and_(DomainEvent.entity_type == "case", DomainEvent.entity_id.in_(case_ids)),
        and_(
            DomainEvent.entity_type == "appointment",
            DomainEvent.entity_id.in_(appointment_ids),
        ),
        and_(
            DomainEvent.entity_type == "conversation",
            DomainEvent.entity_id.in_(conversation_ids),
        ),
    )
    panel_operations = select(PanelNotification.operation_id).where(
        PanelNotification.user_id == user_id
    )
    notification_link = or_(
        NotificationOperation.user_id == user_id,
        NotificationOperation.id.in_(panel_operations),
    )

    return _execute_counts(
        session,
        {
            "open_cases": _open_cases_statement(Case.responsible_id == user_id),
            "future_visits": _future_visits_statement(
                moment, Appointment.technician_id == user_id
            ),
            "active_conversations": _active_conversations_statement(
                Conversation.responsible_id == user_id
            ),
            "pending_commitments": _pending_commitments_statement(
                Conversation.responsible_id == user_id
            ),
            "pending_notifications": _pending_notifications_statement(
                notification_link
            ),
            "pending_automations": _pending_automations_statement(user_events),
        },
    )


def impact_for_conversation(
    session: Session,
    conversation_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Aggregate commitments attached to one conversation (read-only).

    Simulated conversations are operationally hidden, so they raise
    ``ImpactEntityNotFound`` like a missing row. ``active_conversations`` is 1
    while this conversation is open (bot/human) and 0 once it is closed.
    """
    _require_conversation(session, conversation_id)
    moment = _moment(now)

    case_ids = _case_id_strings(Case.conversation_id == conversation_id)
    # An Appointment has no conversation_id column, so scope it through its case.
    appointment_id_strings = _appointment_id_strings(
        Case.conversation_id == conversation_id
    )
    conversation_events = or_(
        and_(
            DomainEvent.entity_type == "conversation",
            DomainEvent.entity_id == str(conversation_id),
        ),
        and_(DomainEvent.entity_type == "case", DomainEvent.entity_id.in_(case_ids)),
        and_(
            DomainEvent.entity_type == "appointment",
            DomainEvent.entity_id.in_(appointment_id_strings),
        ),
        and_(
            DomainEvent.payload["conversation_id"].as_string() == str(conversation_id),
            DomainEvent.entity_type.notin_(_CHILD_EVENT_ENTITY_TYPES),
        ),
    )
    event_for_conversation = select(DomainEvent.id).where(conversation_events)
    notification_link = or_(
        and_(
            NotificationOperation.source_entity == "conversation",
            NotificationOperation.source_id == str(conversation_id),
        ),
        and_(
            NotificationOperation.source_entity == "case",
            NotificationOperation.source_id.in_(case_ids),
        ),
        and_(
            NotificationOperation.source_entity == "appointment",
            NotificationOperation.source_id.in_(appointment_id_strings),
        ),
        NotificationOperation.event_id.in_(event_for_conversation),
    )

    return _execute_counts(
        session,
        {
            "open_cases": _open_cases_statement(Case.conversation_id == conversation_id),
            "future_visits": _future_visits_statement(
                moment, Case.conversation_id == conversation_id
            ),
            "active_conversations": _active_conversations_statement(
                Conversation.id == conversation_id
            ),
            "pending_commitments": _pending_commitments_statement(
                Commitment.conversation_id == conversation_id
            ),
            "pending_notifications": _pending_notifications_statement(
                notification_link
            ),
            "pending_automations": _pending_automations_statement(conversation_events),
        },
    )


def impact_for(
    session: Session,
    entity: str,
    entity_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Dispatch one validated entity kind to its shared impact query."""
    normalized = validate_impact_entity(entity)
    if normalized == "customer":
        return impact_for_customer(session, entity_id, now=now)
    if normalized == "user":
        return impact_for_user(session, entity_id, now=now)
    return impact_for_conversation(session, entity_id, now=now)
