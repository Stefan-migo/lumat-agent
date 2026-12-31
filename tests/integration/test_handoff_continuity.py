"""F3 U8 — conversation continuity and human attention (S2/P-02).

Covers the domain handoff (responsible, deterministic selection, safe
unassigned path, notification dedupe, audit), the handoff node wired to it, and
the close-with-open-cases contract (never blocked, cases/visits untouched,
open-case count audited).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.chat.nodes.handoff import handoff
from app.chat.state import ConversationState as ChatState
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    Commitment,
    DomainEvent,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationOperation,
    PanelNotification,
    User,
    UserRole,
)
from app.services import conversations, customers
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()
PHONE = "+56912345678"


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_attempts, panel_notifications, notification_operations, "
            "push_subscriptions, notification_preferences, appointment_history, appointments, "
            "commitments, domain_events, settings, audit_log, conversation_events, cases, "
            "messages, conversations, customer_notes, customers, users RESTART IDENTITY CASCADE"
        )
    yield


def _user(session, username: str, role: UserRole, *, active: bool = True) -> User:
    user = User(
        username=username,
        password_hash="unused",
        role=role,
        active=active,
    )
    session.add(user)
    session.flush()
    return user


def _seed_conversation(session, *, state: ConversationState = ConversationState.BOT, responsible_id=None) -> tuple[Customer, Conversation]:
    customer = Customer(phone_e164=PHONE, name="Cliente U8")
    session.add(customer)
    session.flush()
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=PHONE,
        state=state,
        responsible_id=responsible_id,
    )
    session.add(conversation)
    session.flush()
    return customer, conversation


def _audits(session, action: str, conversation_id: int) -> list[AuditLog]:
    return list(
        session.scalars(
            select(AuditLog)
            .where(
                AuditLog.action == action,
                AuditLog.entity_id == str(conversation_id),
            )
            .order_by(AuditLog.id)
        )
    )


def test_rule_handoff_assigns_first_active_admin_notifies_once_and_audits():
    with SessionLocal() as session:
        inactive_admin = _user(session, "admin-inactive", UserRole.ADMIN, active=False)
        first_admin = _user(session, "admin-first", UserRole.ADMIN)
        _user(session, "admin-second", UserRole.ADMIN)
        _user(session, "operator-active", UserRole.OPERADOR)
        _customer, conversation = _seed_conversation(session)
        conversation_id = conversation.id
        first_admin_id = first_admin.id
        assert inactive_admin.id < first_admin_id
        session.commit()

    with SessionLocal() as session:
        result = conversations.handoff_to_human(
            session,
            conversation_id,
            reason="persona",
            actor="rule",
        )
        session.commit()
        assert result.responsible_id == first_admin_id
        assert result.notified is True

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.HUMAN
        assert conversation.responsible_id == first_admin_id
        assert conversation.version == 1
        assert conversation.closed_at is None

        state_audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(state_audits) == 1
        assert state_audits[0].after["from"] == "bot"
        assert state_audits[0].after["to"] == "human"
        assert state_audits[0].after["cause"] == "handoff:persona"
        assert state_audits[0].after["responsible_id"] == first_admin_id

        handoff_audits = _audits(session, "conversation.handoff", conversation_id)
        assert len(handoff_audits) == 1
        after = handoff_audits[0].after
        assert after["reason"] == "persona"
        assert after["case_id"] is None
        assert after["responsible_id"] == first_admin_id
        assert after["notified"] is True
        assert _audits(session, "conversation.human_unassigned", conversation_id) == []

        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"panel:handoff:{conversation_id}:persona"
            )
        )
        assert operation is not None
        rows = list(
            session.scalars(
                select(PanelNotification).where(
                    PanelNotification.operation_id == operation.id
                )
            )
        )
        assert first_admin_id in {row.user_id for row in rows}
        rows_before = len(rows)
        operations_before = len(
            session.scalars(select(NotificationOperation)).all()
        )

    # A repeated handoff/turn must not duplicate notifications.
    with SessionLocal() as session:
        conversations.handoff_to_human(
            session,
            conversation_id,
            reason="persona",
            actor="rule",
        )
        session.commit()

    with SessionLocal() as session:
        assert len(
            session.scalars(select(NotificationOperation)).all()
        ) == operations_before
        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"panel:handoff:{conversation_id}:persona"
            )
        )
        rows = list(
            session.scalars(
                select(PanelNotification).where(
                    PanelNotification.operation_id == operation.id
                )
            )
        )
        assert len(rows) == rows_before
        assert session.get(Conversation, conversation_id).responsible_id == first_admin_id


def test_rule_handoff_keeps_a_valid_existing_responsible():
    with SessionLocal() as session:
        _user(session, "admin-lower", UserRole.ADMIN)
        operator = _user(session, "operator-owner", UserRole.OPERADOR)
        _customer, conversation = _seed_conversation(
            session, responsible_id=operator.id
        )
        conversation_id = conversation.id
        operator_id = operator.id
        session.commit()

    with SessionLocal() as session:
        conversations.handoff_to_human(
            session, conversation_id, reason="persona", actor="rule"
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.responsible_id == operator_id
        audit = _audits(session, "conversation.handoff", conversation_id)[0]
        assert audit.after["responsible_id"] == operator_id
        assert audit.after["notified"] is True


def test_rule_handoff_replaces_an_ineligible_responsible_with_an_eligible_admin():
    with SessionLocal() as session:
        technician = _user(session, "former-tech", UserRole.TECNICO)
        admin = _user(session, "active-admin", UserRole.ADMIN)
        _customer, conversation = _seed_conversation(
            session, responsible_id=technician.id
        )
        conversation_id = conversation.id
        admin_id = admin.id
        session.commit()

    with SessionLocal() as session:
        conversations.handoff_to_human(
            session, conversation_id, reason="persona", actor="rule"
        )
        session.commit()

    with SessionLocal() as session:
        assert session.get(Conversation, conversation_id).responsible_id == admin_id


def test_human_actor_handoff_assigns_that_actor_and_audits_them():
    with SessionLocal() as session:
        _user(session, "admin-other", UserRole.ADMIN)
        operator = _user(session, "operator-actor", UserRole.OPERADOR)
        _customer, conversation = _seed_conversation(session)
        conversation_id = conversation.id
        operator_id = operator.id
        session.commit()

    with SessionLocal() as session:
        actor = session.get(User, operator_id)
        conversations.handoff_to_human(
            session,
            conversation_id,
            reason="archived_recontact",
            actor=actor,
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.HUMAN
        assert conversation.responsible_id == operator_id
        assert conversation.version == 1
        state_audit = _audits(session, "conversation.state_changed", conversation_id)[0]
        assert state_audit.actor == "operator-actor"
        handoff_audit = _audits(session, "conversation.handoff", conversation_id)[0]
        assert handoff_audit.actor == "operator-actor"
        assert handoff_audit.after["responsible_id"] == operator_id
        assert handoff_audit.after["notified"] is True
        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"panel:handoff:{conversation_id}:archived_recontact"
            )
        )
        assert operation is not None
        rows = list(
            session.scalars(
                select(PanelNotification).where(
                    PanelNotification.operation_id == operation.id
                )
            )
        )
        assert operator_id in {row.user_id for row in rows}


def test_handoff_without_eligible_candidate_notifies_admins_and_audits_unassigned():
    with SessionLocal() as session:
        inactive_admin = _user(session, "admin-inactive-only", UserRole.ADMIN, active=False)
        _user(session, "operator-not-admin", UserRole.OPERADOR)
        _customer, conversation = _seed_conversation(session)
        conversation_id = conversation.id
        inactive_admin_id = inactive_admin.id
        session.commit()

    with SessionLocal() as session:
        result = conversations.handoff_to_human(
            session, conversation_id, reason="persona", actor="rule"
        )
        session.commit()
        assert result.responsible_id is None
        assert result.notified is True

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.HUMAN
        assert conversation.responsible_id is None
        assert conversation.version == 1

        handoff_audit = _audits(session, "conversation.handoff", conversation_id)[0]
        assert handoff_audit.after["reason"] == "persona"
        assert handoff_audit.after["responsible_id"] is None
        assert handoff_audit.after["notified"] is True

        unassigned = _audits(
            session, "conversation.human_unassigned", conversation_id
        )
        assert len(unassigned) == 1
        assert unassigned[0].after["reason"] == "persona"
        assert unassigned[0].after["responsible_id"] is None

        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"panel:handoff:{conversation_id}:persona"
            )
        )
        assert operation is not None
        rows = list(
            session.scalars(
                select(PanelNotification).where(
                    PanelNotification.operation_id == operation.id
                )
            )
        )
        assert inactive_admin_id in {row.user_id for row in rows}


def test_handoff_node_is_no_longer_silent_and_keeps_case_audit_fields(monkeypatch):
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: "resumen de handoff",
    )
    with SessionLocal() as session:
        admin = _user(session, "handoff-admin", UserRole.ADMIN)
        customer, conversation = _seed_conversation(session)
        conversation_id = conversation.id
        customer_id = customer.id
        admin_id = admin.id
        session.commit()

    state = ChatState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=PHONE,
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": "quiero hablar con una persona",
            }
        ],
        escalate_reason="persona",
    )
    handoff(state)

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.HUMAN
        assert conversation.responsible_id == admin_id
        assert conversation.version == 1
        case = session.scalar(
            select(Case).where(Case.conversation_id == conversation_id)
        )
        assert case is not None
        assert case.status == "escalado"
        audit = _audits(session, "conversation.handoff", conversation_id)[0]
        assert audit.after["reason"] == "persona"
        assert audit.after["case_id"] == case.id
        assert audit.after["responsible_id"] == admin_id
        assert audit.after["notified"] is True
        assert len(_audits(session, "conversation.state_changed", conversation_id)) == 1
        operations_before = len(
            session.scalars(select(NotificationOperation)).all()
        )
        rows_before = len(session.scalars(select(PanelNotification)).all())

    # Repeated turn on the already-human conversation: no duplicated notices.
    handoff(state)

    with SessionLocal() as session:
        assert len(
            session.scalars(select(NotificationOperation)).all()
        ) == operations_before
        assert len(session.scalars(select(PanelNotification)).all()) == rows_before


def test_close_with_open_case_succeeds_audits_count_and_leaves_case_and_visit_untouched():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer, conversation = _seed_conversation(session)
        technician = _user(session, "close-tech", UserRole.TECNICO)
        operator = _user(session, "close-operator", UserRole.OPERADOR)
        open_case = Case(
            customer_id=customer.id,
            conversation_id=conversation.id,
            service="calefont",
            status="abierto",
        )
        closed_case = Case(
            customer_id=customer.id,
            conversation_id=conversation.id,
            service="calefont",
            status="cerrado",
            closed_at=now,
        )
        simulated_open_case = Case(
            customer_id=customer.id,
            conversation_id=conversation.id,
            service="calefont",
            status="abierto",
            simulated=True,
        )
        session.add_all([open_case, closed_case, simulated_open_case])
        session.flush()
        appointment = Appointment(
            service="calefont",
            customer_id=customer.id,
            case_id=open_case.id,
            technician_id=technician.id,
            local_start=now.replace(tzinfo=None) + timedelta(days=1),
            timezone="UTC",
            starts_at=now + timedelta(days=1),
            ends_at=now + timedelta(days=1, hours=1),
            duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        session.add(appointment)
        session.flush()
        conversation_id = conversation.id
        open_case_id = open_case.id
        closed_case_id = closed_case.id
        appointment_id = appointment.id
        operator_id = operator.id
        session.commit()

    with SessionLocal() as session:
        operator = session.get(User, operator_id)
        conversations.change_state(
            session,
            conversation_id,
            operator,
            ConversationState.CLOSED,
            0,
            "close-with-open-case",
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.CLOSED
        assert conversation.closed_at is not None

        audits = _audits(session, "conversation.state_changed", conversation_id)
        assert len(audits) == 1
        assert audits[0].after["open_cases"] == 1
        assert audits[0].after["to"] == "closed"

        open_case = session.get(Case, open_case_id)
        assert open_case.status == "abierto"
        assert open_case.closed_at is None
        closed_case = session.get(Case, closed_case_id)
        assert closed_case.status == "cerrado"
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status == AppointmentStatus.BOOKED


def test_bot_close_audits_the_open_case_count_too():
    with SessionLocal() as session:
        customer, conversation = _seed_conversation(session)
        session.add(
            Case(
                customer_id=customer.id,
                conversation_id=conversation.id,
                service="calefont",
                status="pendiente",
            )
        )
        conversation_id = conversation.id
        session.commit()

    with SessionLocal() as session:
        conversations.apply_transition(
            session,
            conversation_id,
            ConversationState.CLOSED,
            cause="farewell",
            actor="bot",
        )
        session.commit()

    with SessionLocal() as session:
        audit = _audits(session, "conversation.state_changed", conversation_id)[0]
        assert audit.after["open_cases"] == 1
        assert audit.after["cause"] == "farewell"


def test_handoff_on_a_concurrently_closed_conversation_keeps_closure_and_skips_notice():
    """U7+U8 race: a close that already won is never flipped back by a late handoff."""
    admin = None
    with SessionLocal() as session:
        admin = _user(session, "admin-race", UserRole.ADMIN)
        _, conversation = _seed_conversation(session, state=ConversationState.CLOSED)
        conversation.closed_at = datetime.now(timezone.utc)
        closed_at = conversation.closed_at
        session.flush()
        conversation_id = conversation.id
        outcome = conversations.handoff_to_human(
            session, conversation_id, reason="persona", actor="rule"
        )
        assert outcome.conversation.state == ConversationState.CLOSED
        assert outcome.conversation.closed_at == closed_at
        assert outcome.notified is False
        assert outcome.responsible_id is None
        session.commit()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.CLOSED
        assert conversation.responsible_id is None
        handoff_audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "conversation.handoff")
        ).all()
        assert len(handoff_audits) == 1
        assert handoff_audits[0].after["notified"] is False
        assert handoff_audits[0].after["state"] == "closed"
        assert session.scalars(select(NotificationOperation)).all() == []
        assert session.scalars(select(PanelNotification)).all() == []


def test_archive_customer_exposes_impact_and_never_blocks_open_work():
    """F3 U9 / S3 / U3: archiving warns with the full impact and preserves every
    existing commitment (no automatic cancellation or reassignment)."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56912345001", name="Cliente Impacto")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=customer.phone_e164,
            state=ConversationState.HUMAN,
        )
        session.add(conversation)
        session.flush()
        case = Case(
            customer_id=customer.id,
            conversation_id=conversation.id,
            service="calefont",
            status="abierto",
        )
        technician = User(
            username="impact-tech",
            password_hash="unused",
            role=UserRole.TECNICO,
        )
        session.add_all([case, technician])
        session.flush()
        appointment = Appointment(
            service="calefont",
            customer_id=customer.id,
            case_id=case.id,
            technician_id=technician.id,
            local_start=(now + timedelta(days=2)).replace(tzinfo=None),
            timezone="UTC",
            starts_at=now + timedelta(days=2),
            ends_at=now + timedelta(days=2, hours=1),
            duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        session.add(appointment)
        session.add(Commitment(
            customer_id=customer.id,
            conversation_id=conversation.id,
            promise_text="Te confirmo",
            actor="operador",
            due_at=now,
            status="pendiente",
        ))
        session.add(DomainEvent(
            event_type="message.received",
            entity_type="customer",
            entity_id=str(customer.id),
            payload={"customer_id": customer.id},
            dedupe_key="impact:archived:event",
            status="pending",
        ))
        session.add(NotificationOperation(
            recipient=customer.phone_e164,
            channel="whatsapp",
            content="Recordatorio",
            source_entity="customer",
            source_id=str(customer.id),
            idempotency_key="impact:archived:operation",
            status="pending",
        ))
        session.flush()
        customer_id = customer.id
        case_id = case.id
        appointment_id = appointment.id
        conversation_id = conversation.id
        session.commit()

    with SessionLocal() as session:
        counts = customers.archive_customer_impact(session, customer_id)
        assert counts == {
            "open_cases": 1,
            "future_visits": 1,
            "active_conversations": 1,
            "pending_commitments": 1,
            "pending_notifications": 1,
            "pending_automations": 1,
        }
        archived = customers.archive_customer(
            session, session.get(Customer, customer_id), actor="oper"
        )
        assert archived.archived_at is not None
        session.commit()

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at is not None
        assert reader.get(Case, case_id).status == "abierto"
        assert reader.get(Appointment, appointment_id).status == AppointmentStatus.BOOKED
        assert reader.get(Conversation, conversation_id).state == ConversationState.HUMAN
