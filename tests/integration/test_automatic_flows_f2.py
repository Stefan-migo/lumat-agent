"""F2 T7 — automatic WhatsApp/chat flows (S17 policy, S19 audit).

Real PostgreSQL integration coverage for the approved automatic policy:
- simple contact/courtesy and ambiguous inbound never reopen or create work
- confirmed new need reopens atomically with one audited auto_new_need cause
- postventa known intent keeps lineage/classification without new states
- emergency reopens with auto_emergency cause, preserving safety/alerts without
  duplicate work or alerts on retries
- handoff transfer alone does not reopen; opening/reusing a case audits auto_handoff
- confirmed chat booking reopens with auto_chat_booking; availability inquiries
  and failed bookings do not reopen or create work
- inbound contact auto-unarchives archived closed customers without reopening
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.nodes import classify_intent as classify_node
from app.chat.nodes.booking import booking
from app.chat.nodes.emergency import emergency
from app.chat.nodes.handoff import handoff
from app.chat.state import ConversationState as ChatState
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    ConversationEvent,
    ConversationState as ConvModelState,
    Customer,
    CustomerState,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import customers, scheduling
from app.services.settings import set_setting

TEST_NOW = datetime.now(timezone.utc)


def _user(session, *, role="tecnico") -> User:
    user = User(
        username=f"f2-auto-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(
    session,
    *,
    state: CustomerState = CustomerState.FINALIZADO,
    archived_at: datetime | None = None,
) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().int % 10**8:08d}",
        name="Cliente Auto F2",
        state=state,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_conversation(session, *, customer: Customer) -> Conversation:
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    return conversation


def _seed_case(
    session,
    *,
    customer: Customer,
    conversation_id: int | None = None,
    status: str | None = "abierto",
    service: str = "Visita técnica",
    notified_at: datetime | None = None,
) -> Case:
    closing = status in {"cerrado", "closed", "finalizado", "cancelado"}
    case = Case(
        customer_id=customer.id,
        conversation_id=conversation_id,
        service=service,
        status=status,
        closed_at=datetime.now(timezone.utc) if closing else None,
        notified_at=notified_at,
    )
    session.add(case)
    session.flush()
    return case


def _state(
    customer_id: int,
    conversation_id: int,
    phone: str,
    text: str,
    **overrides,
) -> ChatState:
    return ChatState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone=phone,
        window=[
            {
                "id": 1,
                "direction": "inbound",
                "msg_type": "text",
                "text": text,
            }
        ],
        **overrides,
    )


def _audits(session, action: str, entity_id: int | str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == str(entity_id))
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _cases(session, customer_id: int) -> list[Case]:
    return list(
        session.scalars(
            select(Case).where(Case.customer_id == customer_id).order_by(Case.id)
        ).all()
    )


def _appointments(session, customer_id: int) -> list[Appointment]:
    return list(
        session.scalars(
            select(Appointment)
            .where(Appointment.customer_id == customer_id)
            .order_by(Appointment.id)
        ).all()
    )


def _assert_reopen_audit(
    audit: AuditLog,
    *,
    before: str,
    after: str,
    actor: str,
    channel: str,
    reason: str,
    operation: str,
    relation: dict,
) -> None:
    assert audit.before == {"state": before}
    assert audit.after["state"] == after
    assert audit.after["before_state"] == before
    assert audit.after["after_state"] == after
    assert audit.actor == actor
    assert audit.after["channel"] == channel
    assert audit.after["reason"] == reason
    assert audit.after["operation"] == operation
    assert audit.after["relation"]["case_id"] == relation["case_id"]
    for key, value in relation.items():
        assert audit.after["relation"][key] == value


# ---------------------------------------------------------------------------
# Classification automatic paths (S17 6.1-6.3, S18, S19)
# ---------------------------------------------------------------------------


def test_courtesy_on_closed_customer_does_not_reopen_or_create_work(
    migrated_db, mock_openai_chat
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    update = classify_node.classify_intent(
        _state(customer_id, conversation_id, phone, "gracias")
    )
    assert update["intent"] == "smalltalk"

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO
        rows = _cases(reader, customer_id)
        assert [row.id for row in rows] == [old_case_id]
        assert rows[0].status == "cerrado"
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_ambiguous_inbound_on_closed_customer_records_marker_without_reopen_or_work(
    migrated_db, mock_openai_chat
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    update = classify_node.classify_intent(
        _state(customer_id, conversation_id, phone, "xyz qwerty incomprensible")
    )
    assert update["intent"] == "unknown"

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.FINALIZADO
        rows = _cases(reader, customer_id)
        assert [row.id for row in rows] == [old_case_id]
        assert rows[0].status == "cerrado"
        marker = reader.scalar(
            select(ConversationEvent).where(
                ConversationEvent.conversation_id == conversation_id,
                ConversationEvent.event == "possible_new_cycle",
            )
        )
        assert marker is not None
        assert marker.cause == "ambiguous_inbound_after_customer_closure"
        assert marker.actor == "rule"
        assert _audits(reader, "customer.state_derived", customer_id) == []


def test_confirmed_new_need_reopens_with_audit_relation_lineage_and_is_retry_safe(
    migrated_db, mock_openai_chat
):
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    state = _state(customer_id, conversation_id, phone, "mi calefont no enciende")
    first = classify_node.classify_intent(state)
    assert first["intent"] == "calefont"
    second = classify_node.classify_intent(state)
    assert second["intent"] == "calefont"

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = _cases(reader, customer_id)
        assert len(rows) == 2
        old_row, new_row = rows
        assert old_row.id == old_case_id
        assert old_row.status == "cerrado"
        assert old_row.closed_at is not None
        assert new_row.id != old_case_id
        assert new_row.status == "abierto"
        assert new_row.service == "calefont"
        assert new_row.origin_case_id == old_case_id
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        _assert_reopen_audit(
            audits[0],
            before="finalizado",
            after="pendiente",
            actor="system",
            channel="auto_new_need",
            reason="classified_new_need",
            operation="whatsapp.classify_intent",
            relation={"case_id": new_row.id},
        )


def test_postventa_known_intent_reopens_with_lineage_and_no_new_states(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        classify_node,
        "_llm_classify",
        lambda *_args, **_kwargs: {
            "intent": "postventa",
            "intents": ["postventa"],
            "service": "postventa",
            "priority": "media",
            "status": "abierto",
            "injection": False,
            "fields": {},
            "template_id": None,
        },
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.POSTVENTA)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    update = classify_node.classify_intent(
        _state(customer_id, conversation_id, phone, "garantia por la reparacion de ayer")
    )
    assert update["intent"] == "postventa"

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = _cases(reader, customer_id)
        assert len(rows) == 2
        assert rows[0].id == old_case_id and rows[0].status == "cerrado"
        assert rows[1].origin_case_id == old_case_id
        assert rows[1].service == "postventa"
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        _assert_reopen_audit(
            audits[0],
            before="postventa",
            after="pendiente",
            actor="system",
            channel="auto_new_need",
            reason="classified_new_need",
            operation="whatsapp.classify_intent",
            relation={"case_id": rows[1].id},
        )
        assert {state.value for state in CustomerState} == {
            "nuevo",
            "contactado",
            "pendiente",
            "agendado",
            "en_evaluacion",
            "finalizado",
            "cancelado",
            "postventa",
        }


# ---------------------------------------------------------------------------
# Emergency (S17 6.4, S19)
# ---------------------------------------------------------------------------


def test_emergency_reopens_closed_customer_with_cause_and_dedupes_retry_alerts(
    migrated_db, mock_meta_send, monkeypatch
):
    from app.services import notifications

    def _dispatch(operation_ids=None, **kwargs):
        # Merged contract: the emergency enqueue is durable and delivered after
        # commit; deliver deterministically here instead of a background thread.
        with SessionLocal() as session:
            notifications.process_emergency_operations(
                session, operation_ids=operation_ids
            )
            session.commit()

    monkeypatch.setattr(notifications, "dispatch_emergency_operations", _dispatch)
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56911112222")
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session,
            customer=customer,
            conversation_id=conversation.id,
            status="cerrado",
            notified_at=None,
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    state = _state(customer_id, conversation_id, phone, "hay fuga de gas en la cocina")
    first = emergency(state)
    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in first["replies"])

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.state is CustomerState.PENDIENTE
        rows = _cases(reader, customer_id)
        assert len(rows) == 1
        case = rows[0]
        assert case.id == old_case_id
        assert case.emergency is True
        assert case.status == "escalado"
        assert case.notified_at is not None
        assert reader.get(Conversation, conversation_id).state is ConvModelState.HUMAN
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        _assert_reopen_audit(
            audits[0],
            before="finalizado",
            after="pendiente",
            actor="system",
            channel="auto_emergency",
            reason="emergency_case",
            operation="chat.emergency",
            relation={"case_id": old_case_id},
        )
        assert len(_audits(reader, "notification.sent")) == 1

    sent_calls = len(mock_meta_send.calls)
    assert sent_calls == 1

    again = emergency(state)
    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in again["replies"])

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = _cases(reader, customer_id)
        assert len(rows) == 1 and rows[0].id == old_case_id
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1
        assert len(_audits(reader, "notification.sent")) == 1
    assert len(mock_meta_send.calls) == sent_calls


# ---------------------------------------------------------------------------
# Handoff (S17 6.5, S19)
# ---------------------------------------------------------------------------


def test_handoff_reuses_closed_case_and_reopens_with_auto_handoff_audit(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: "resumen de handoff",
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        old_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="cerrado"
        )
        session.commit()
        customer_id, conversation_id, old_case_id, phone = (
            customer.id,
            conversation.id,
            old_case.id,
            customer.phone_e164,
        )

    state = _state(
        customer_id,
        conversation_id,
        phone,
        "quiero hablar con una persona",
        escalate_reason="persona",
    )
    result = handoff(state)
    assert result["replies"]

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        rows = _cases(reader, customer_id)
        assert len(rows) == 1
        case = rows[0]
        assert case.id == old_case_id
        assert case.status == "escalado"
        assert case.summary == "resumen de handoff"
        assert case.bundle["escalate_reason"] == "persona"
        assert case.escalated_at is not None
        assert reader.get(Conversation, conversation_id).state is ConvModelState.HUMAN
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        _assert_reopen_audit(
            audits[0],
            before="finalizado",
            after="pendiente",
            actor="rule",
            channel="auto_handoff",
            reason="handoff_case",
            operation="chat.handoff",
            relation={"case_id": old_case_id},
        )
        assert len(_audits(reader, "conversation.handoff")) == 1


def test_handoff_transfer_alone_on_already_open_case_does_not_reopen_closed_customer(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        "app.chat.nodes.handoff.generate_summary",
        lambda state, customer: "resumen de handoff",
    )
    with SessionLocal() as session:
        customer = _seed_customer(session, state=CustomerState.FINALIZADO)
        conversation = _seed_conversation(session, customer=customer)
        open_case = _seed_case(
            session, customer=customer, conversation_id=conversation.id, status="abierto"
        )
        session.commit()
        customer_id, conversation_id, open_case_id, phone = (
            customer.id,
            conversation.id,
            open_case.id,
            customer.phone_e164,
        )

    handoff(
        _state(
            customer_id,
            conversation_id,
            phone,
            "quiero hablar con una persona",
            escalate_reason="persona",
        )
    )

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        rows = _cases(reader, customer_id)
        assert [row.id for row in rows] == [open_case_id]
        assert rows[0].status == "escalado"
        assert _audits(reader, "customer.state_derived", customer_id) == []


# ---------------------------------------------------------------------------
# Chat booking (S17 6.6, S19)
# ---------------------------------------------------------------------------


def _seed_booking_scenario(session, *, with_offer: bool = True):
    customer = _seed_customer(session, state=CustomerState.FINALIZADO)
    conversation = _seed_conversation(session, customer=customer)
    case = _seed_case(
        session,
        customer=customer,
        conversation_id=conversation.id,
        status="cerrado",
        service="Visita técnica",
    )
    technician = _user(session, role="tecnico")
    set_setting(session, "hours.timezone", "UTC")
    now = datetime.now(timezone.utc)
    slot_start = (now + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    if with_offer:
        # F3 U5 (S4): the prebuilt chat offer belongs to an active configured
        # technician; an unconfigured technician has no bookable availability.
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=slot_start,
            ends_at=slot_start + timedelta(hours=3),
        )
        slot = {
            "technician_id": technician.id,
            "date": slot_start.date().isoformat(),
            "time": slot_start.time().isoformat(),
        }
        conversation.captured_data = {
            "_booking_offer": {
                "slots": [slot],
                "universe": [slot],
                "shown": 1,
                "created_at": now.isoformat(),
                "attempts": 0,
            }
        }
    return customer, conversation, case, technician, slot_start


def test_confirmed_chat_booking_reopens_closed_customer_and_duplicate_does_not_rebook(
    migrated_db,
):
    with SessionLocal() as session:
        customer, conversation, case, technician, slot_start = _seed_booking_scenario(
            session
        )
        session.commit()
        customer_id, conversation_id, case_id, phone = (
            customer.id,
            conversation.id,
            case.id,
            customer.phone_e164,
        )

    state = _state(customer_id, conversation_id, phone, "1")
    result = booking(state)
    assert result["next_step"] == "summary"

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.AGENDADO
        appointments = _appointments(reader, customer_id)
        assert len(appointments) == 1
        appointment = appointments[0]
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.case_id == case_id
        assert appointment.starts_at == slot_start
        audits = _audits(reader, "customer.state_derived", customer_id)
        assert len(audits) == 1
        _assert_reopen_audit(
            audits[0],
            before="finalizado",
            after="agendado",
            actor="assistant",
            channel="auto_chat_booking",
            reason="chat_confirmed_new_visit",
            operation="chat.booking",
            relation={"case_id": case_id, "appointment_id": appointment.id},
        )
        assert reader.get(Conversation, conversation_id).captured_data.get(
            "_booking_offer"
        ) is None

    duplicate = booking(_state(customer_id, conversation_id, phone, "1"))
    assert duplicate["replies"]

    with SessionLocal() as reader:
        assert len(_appointments(reader, customer_id)) == 1
        assert len(_audits(reader, "customer.state_derived", customer_id)) == 1
        assert reader.get(Customer, customer_id).state is CustomerState.AGENDADO


def test_chat_booking_availability_inquiry_does_not_reopen_closed_customer(
    migrated_db,
):
    with SessionLocal() as session:
        customer, conversation, case, technician, slot_start = _seed_booking_scenario(
            session, with_offer=False
        )
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=slot_start,
            ends_at=slot_start + timedelta(hours=3),
        )
        session.commit()
        customer_id, conversation_id, phone = (
            customer.id,
            conversation.id,
            customer.phone_e164,
        )

    result = booking(
        _state(customer_id, conversation_id, phone, "hay disponibilidad?")
    )
    assert result["replies"]

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _appointments(reader, customer_id) == []
        assert _audits(reader, "customer.state_derived", customer_id) == []


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: scheduling.AppointmentConflict("slot taken"),
        lambda: scheduling.Unavailable("technician unavailable"),
        lambda: ValueError("invalid scheduling input"),
    ],
    ids=["conflict", "unavailable", "validation"],
)
def test_failed_chat_booking_on_closed_customer_does_not_reopen_work_or_audit(
    migrated_db, monkeypatch, error_factory
):
    with SessionLocal() as session:
        customer, conversation, case, technician, slot_start = _seed_booking_scenario(
            session
        )
        session.commit()
        customer_id, conversation_id, case_id, phone = (
            customer.id,
            conversation.id,
            case.id,
            customer.phone_e164,
        )

    def _raise(*_args, **_kwargs):
        raise error_factory()

    monkeypatch.setattr("app.chat.nodes.booking.scheduling.book", _raise)
    state = _state(customer_id, conversation_id, phone, "1")
    if isinstance(error_factory(), ValueError) and not isinstance(
        error_factory(), (scheduling.AppointmentConflict, scheduling.Unavailable)
    ):
        with pytest.raises(ValueError):
            booking(state)
    else:
        booking(state)

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.FINALIZADO
        assert _appointments(reader, customer_id) == []
        rows = _cases(reader, customer_id)
        assert len(rows) == 1 and rows[0].id == case_id and rows[0].status == "cerrado"
        assert _audits(reader, "customer.state_derived", customer_id) == []
        assert _audits(reader, "appointment.booked") == []


def test_inbound_contact_keeps_archived_closed_customer_without_auto_unarchive(
    migrated_db,
):
    """F3 U9 / D-1: inbound identity resolution preserves the archive and history."""
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SessionLocal() as session:
        customer = _seed_customer(
            session, state=CustomerState.FINALIZADO, archived_at=archived_at
        )
        session.commit()
        customer_id, phone = customer.id, customer.phone_e164

    with SessionLocal() as session:
        returned = customers.get_or_create_customer(session, phone)
        session.commit()
        assert returned.id == customer_id

    with SessionLocal() as reader:
        customer = reader.get(Customer, customer_id)
        assert customer.archived_at == archived_at
        assert customer.state is CustomerState.FINALIZADO
        assert _audits(reader, "customer.auto_unarchived", customer_id) == []
        assert _audits(reader, "customer.state_change", customer_id) == []
        assert _audits(reader, "customer.state_derived", customer_id) == []
        assert _cases(reader, customer_id) == []
        assert reader.scalar(func.count(Customer.id)) == 1


def test_followup_skips_archived_customers_idle_and_overdue_commitments(
    migrated_db, monkeypatch
):
    """F3 U9 / S3: follow-up sweeps never reach or record archived customers."""
    from app.models import Commitment, ConversationEvent
    from app.services import followup
    from app.services.settings import set_setting

    now = datetime.now(timezone.utc)
    sent = []
    monkeypatch.setattr(
        "app.services.followup.notify.send_template",
        lambda *args, **kwargs: sent.append((args, kwargs)) or "wamid.test",
    )
    with SessionLocal() as session:
        customer = _seed_customer(
            session, archived_at=now - timedelta(days=1)
        )
        conversation = _seed_conversation(session, customer=customer)
        session.add(Message(
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="Consulta pendiente",
            status=MessageStatus.PROCESSED,
            created_at=now - timedelta(hours=30),
        ))
        session.add(Commitment(
            conversation_id=conversation.id,
            customer_id=customer.id,
            promise_text="Le confirmo",
            actor="operador",
            due_at=now - timedelta(days=2),
            status="pendiente",
        ))
        set_setting(session, "followup.idle_enabled", True)
        set_setting(session, "followup.idle_template_name", "idle_followup")
        conversation_id = conversation.id
        session.commit()

    with SessionLocal() as session:
        assert followup.detect_pending(session, now=now) == []
        assert followup.sweep_followup(session, now=now) == 0
        session.commit()

    assert sent == []
    with SessionLocal() as reader:
        assert reader.scalar(
            select(func.count(ConversationEvent.id)).where(
                ConversationEvent.conversation_id == conversation_id
            )
        ) == 0
