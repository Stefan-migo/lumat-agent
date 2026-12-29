from datetime import datetime, time, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.state import get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    Appointment, AppointmentHistory, AppointmentStatus, AuditLog, Case, Conversation,
    Customer, Message, MessageDirection, MessageStatus, MessageType, User, UserRole,
)
from app.services import scheduling
from app.services.customers import get_or_create_customer
from app.services.settings import (
    MESSAGE_DEFAULTS,
    REPLY_TEXT_DEFAULTS,
    REPLY_TEXTS_KEY,
    set_setting,
)
from _testdb import admin_database_url


_WEEKDAY_NAMES = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")


def _day(moment) -> str:
    """S5 (agenda-horarios): the format the customer reads, stated independently."""
    return f"{_WEEKDAY_NAMES[moment.isoweekday() - 1]} {moment:%d/%m}"


def _when(moment) -> str:
    return f"{_day(moment)} a las {moment:%H:%M}"

@pytest.fixture(autouse=True)


def clean_manage_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, audit_log, conversation_events, cases, messages, "
            "conversations, customers, users RESTART IDENTITY CASCADE"
        )


def _seed_conversation():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conversation = get_or_create_conversation(session, customer, customer.phone_e164)
        case = Case(conversation_id=conversation.id, customer_id=customer.id, service="Visita técnica")
        technician = User(username="manage-technician", password_hash="test", role=UserRole.TECNICO)
        session.add_all([case, technician])
        session.flush()
        # F3 U5 (S4): a bookable technician must be active and configured.
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=datetime.now(timezone.utc) - timedelta(days=1),
            ends_at=datetime.now(timezone.utc) + timedelta(days=30),
        )
        appointment = scheduling.book(
            session, service="Visita técnica", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=(datetime.now(timezone.utc) + timedelta(days=2)).date(),
            local_time=datetime.now(timezone.utc).time().replace(minute=0, second=0, microsecond=0),
            timezone_name="UTC", duration_minutes=60, actor="test",
        )
        # chat-rafagas S3: the seeded message is an already-answered turn, so the
        # turn the test invokes next is turn 2 and gets no first-contact greeting.
        conversation.turn_count = 1
        inbound = Message(
            wamid="wamid.manage.seed", conversation_id=conversation.id,
            direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="quiero cancelar mi visita", status=MessageStatus.RECEIVED,
        )
        session.add(inbound)
        session.commit()
        return conversation.id, customer.id, appointment.id


def _add_message(conv_id, text, wamid):
    with SessionLocal() as session:
        message = Message(
            wamid=wamid, conversation_id=conv_id, direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT, text=text, status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        return message.id


def _invoke(conv_id, message_id):
    with SessionLocal() as session:
        replies = run_conversation(session, session.get(Message, message_id))
        session.commit()
        return replies


def test_customer_confirms_cancellation_through_graph(mock_openai_chat, monkeypatch):
    from app.chat.nodes import classify_intent

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda text, message_id, conversation="": {"intent": "cancelar_visita", "service": None, "priority": None, "status": None, "injection": False},
    )
    conv_id, customer_id, appointment_id = _seed_conversation()
    offer = _invoke(conv_id, _add_message(conv_id, "quiero cancelar mi visita", "wamid.manage.ask"))
    assert any("confirm" in reply.lower() for reply in offer)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert session.get(Appointment, appointment_id).status is AppointmentStatus.BOOKED

    replies = _invoke(conv_id, _add_message(conv_id, "sí, confirmo", "wamid.manage.confirm"))
    assert any("cancel" in reply.lower() or "anulad" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment.status is AppointmentStatus.CANCELLED
        assert appointment.history[-1].actor == "assistant"
        assert session.query(AuditLog).filter_by(action="appointment.cancelled").count() == 1


def _classify_cancel(monkeypatch):
    from app.chat.nodes import classify_intent

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda text, message_id, conversation="": {"intent": "cancelar_visita", "service": None, "priority": None, "status": None, "injection": False},
    )


def _classify_reschedule(monkeypatch):
    from app.chat.nodes import classify_intent

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda text, message_id, conversation="": {"intent": "reagendar_visita", "service": None, "priority": None, "status": None, "injection": False},
    )


def _add_reschedule_availability():
    with SessionLocal() as session:
        technician = session.scalar(select(User).where(User.username == "manage-technician"))
        start = datetime.now(timezone.utc) + timedelta(days=1)
        start = start.replace(hour=9, minute=0, second=0, microsecond=0)
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=start,
            ends_at=start + timedelta(days=2),
        )
        session.commit()
        return technician.id


def test_customer_reschedules_through_graph(mock_openai_chat, monkeypatch):
    _classify_reschedule(monkeypatch)
    conv_id, customer_id, appointment_id = _seed_conversation()
    technician_id = _add_reschedule_availability()
    offered = _invoke(conv_id, _add_message(conv_id, "quiero reagendar mi visita", "wamid.manage.reschedule.ask"))
    assert any("1." in reply and "horario" in reply.lower() for reply in offered)
    with SessionLocal() as session:
        original_start = session.get(Appointment, appointment_id).starts_at
        offer = session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert offer["mode"] == "reschedule"
        assert offer["slots"][0]["technician_id"] == technician_id
    replies = _invoke(conv_id, _add_message(conv_id, "1", "wamid.manage.reschedule.select"))
    assert any("reagendada" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert appointment.starts_at != original_start
        assert appointment.technician_id == technician_id
        assert appointment.history[-1].actor == "assistant"
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 1
        assert "_manage_offer" not in session.get(Conversation, conv_id).captured_data
        from app.models import DomainEvent
        assert session.query(DomainEvent).filter_by(
            event_type="appointment.rescheduled", entity_id=str(appointment_id)
        ).count() == 1


def test_reschedule_confirmation_after_technician_deactivation_does_not_fail(
    mock_openai_chat, monkeypatch
):
    """F3 U5 (S4/S16): revoking the technician between offer and confirm is handled.

    The confirmation revalidates eligibility (the chatbot never uses the manual
    exception); the refusal must degrade into a fresh offer/handoff, never an
    uncaught domain error, and the visit must stay untouched.
    """
    _classify_reschedule(monkeypatch)
    conv_id, customer_id, appointment_id = _seed_conversation()
    technician_id = _add_reschedule_availability()
    offered = _invoke(
        conv_id,
        _add_message(conv_id, "quiero reagendar mi visita", "wamid.manage.race.ask"),
    )
    assert any("1." in reply and "horario" in reply.lower() for reply in offered)
    with SessionLocal() as session:
        original_start = session.get(Appointment, appointment_id).starts_at
        technician = session.get(User, technician_id)
        technician.active = False
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "1", "wamid.manage.race.select"))
    assert replies
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert appointment.starts_at == original_start
        assert appointment.technician_id == technician_id
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_filters_requested_day_and_formats_slots(mock_openai_chat, monkeypatch):
    from app.chat import slot_window

    _classify_reschedule(monkeypatch)
    conv_id, _, _ = _seed_conversation()
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/Santiago")).date()
    requested_day = today + timedelta(days=4)
    technician_id = _add_reschedule_availability()
    observed = {}

    def slots_for_assignment(session, **kwargs):
        observed.update(kwargs)
        return [(technician_id, requested_day, time(10, 0))]

    monkeypatch.setattr(scheduling, "open_slots_for_assignment", slots_for_assignment)
    reply = _invoke(
        conv_id,
        _add_message(
            conv_id,
            requested_day.strftime("el %d/%m"),
            "wamid.manage.reschedule.preference",
        ),
    )

    assert observed["window"] == slot_window.SlotWindow(day=requested_day)
    assert "1. " + _day(requested_day) + " a las 10:00" in reply[0]
    # The ISO form is what confused the measured customer (`2026-10-28 10:00:00`).
    assert requested_day.isoformat() not in reply[0]


def test_reschedule_fallback_notifies_when_requested_window_is_empty(mock_openai_chat, monkeypatch):
    from app.chat import slot_window

    _classify_reschedule(monkeypatch)
    conv_id, _, _ = _seed_conversation()
    from zoneinfo import ZoneInfo

    requested_day = datetime.now(ZoneInfo("America/Santiago")).date() + timedelta(days=1)
    fallback_day = requested_day + timedelta(days=1)
    technician_id = _add_reschedule_availability()
    calls = []

    def slots_for_assignment(session, **kwargs):
        calls.append(kwargs["window"])
        if kwargs["window"] == slot_window.SlotWindow(day=requested_day):
            return []
        return [(technician_id, fallback_day, time(11, 0))]

    monkeypatch.setattr(scheduling, "open_slots_for_assignment", slots_for_assignment)
    reply = _invoke(
        conv_id,
        _add_message(conv_id, "mañana", "wamid.manage.reschedule.fallback"),
    )

    assert calls == [slot_window.SlotWindow(day=requested_day), slot_window.SlotWindow(day=fallback_day)]
    assert "Para el" in reply[0] and "no me quedan horarios" in reply[0]
    assert _day(fallback_day) + " a las 11:00" in reply[0]


def _business_today():
    from zoneinfo import ZoneInfo

    from app.services.settings import get_hours_timezone

    with SessionLocal() as session:
        zone = ZoneInfo(get_hours_timezone(session))
    return datetime.now(timezone.utc).astimezone(zone).date()


def _add_reschedule_availability_block(spans):
    """Open availability over whole local days, given as inclusive offsets.

    The reschedule offer only survives if the day the customer names has real
    capacity, so these blocks reach a week past the visit under test.
    """
    from zoneinfo import ZoneInfo

    from app.services.settings import get_hours_timezone

    with SessionLocal() as session:
        zone = ZoneInfo(get_hours_timezone(session))
        today = datetime.now(timezone.utc).astimezone(zone).date()
        technician = session.scalar(select(User).where(User.username == "manage-technician"))
        for first, last in spans:
            start = datetime.combine(today + timedelta(days=first), time.min, tzinfo=zone)
            end = datetime.combine(today + timedelta(days=last + 1), time.min, tzinfo=zone)
            scheduling.add_availability(
                session, technician_id=technician.id, starts_at=start, ends_at=end,
            )
        session.commit()
        return technician.id


def _seed_reschedule_visit(day_offset, local_time):
    """Seed a conversation whose booked visit sits on a known local day and time."""
    from zoneinfo import ZoneInfo

    from app.services.settings import get_hours_timezone

    with SessionLocal() as session:
        zone = ZoneInfo(get_hours_timezone(session))
        local_day = datetime.now(timezone.utc).astimezone(zone).date() + timedelta(days=day_offset)
        customer = get_or_create_customer(session, "+56912345678")
        conversation = get_or_create_conversation(session, customer, customer.phone_e164)
        case = Case(conversation_id=conversation.id, customer_id=customer.id, service="Visita técnica")
        technician = User(username="manage-technician", password_hash="test", role=UserRole.TECNICO)
        session.add_all([case, technician])
        session.flush()
        # F3 U5 (S4): configure the seeded visit technician for the seeded local day.
        day_start = datetime.combine(local_day, time(0), tzinfo=zone)
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=day_start.astimezone(timezone.utc),
            ends_at=(day_start + timedelta(days=1)).astimezone(timezone.utc),
        )
        appointment = scheduling.book(
            session, service="Visita técnica", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=local_day, local_time=local_time,
            timezone_name=str(zone), duration_minutes=60, actor="test",
        )
        conversation.turn_count = 1
        session.add(Message(
            wamid="wamid.manage.visit.seed", conversation_id=conversation.id,
            direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="quiero cancelar mi visita", status=MessageStatus.RECEIVED,
        ))
        session.commit()
        return conversation.id, customer.id, appointment.id, local_day


def test_reschedule_offer_rebuilds_for_the_day_the_customer_names(mock_openai_chat, monkeypatch):
    # S5-1: production case 48, turn 3. The day resolves; the offer has to follow it
    # instead of asking for a number again.
    _classify_reschedule(monkeypatch)
    conv_id, _, appointment_id, visit_day = _seed_reschedule_visit(2, time(10, 30))
    _add_reschedule_availability_block([(1, 4), (5, 12)])
    _invoke(conv_id, _add_message(conv_id, "quiero reagendar mi visita", "wamid.manage.day.ask"))
    today = _business_today()
    expected_day = today + timedelta(days=(1 - today.isoweekday()) % 7 or 7)

    replies = _invoke(conv_id, _add_message(
        conv_id, "Puede ser para la próxima semana? Lunes quizás en la mañana?",
        "wamid.manage.day.reply",
    ))

    assert all("no pude identificar" not in reply.lower() for reply in replies)
    assert _day(expected_day) in replies[0]
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert offer["slots"]
        assert {slot["date"] for slot in offer["slots"]} == {expected_day.isoformat()}
        assert all(
            time(9, 0) <= time.fromisoformat(slot["time"]) < time(13, 0)
            for slot in offer["slots"]
        )
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.local_start.date() == visit_day
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_relative_week_keeps_the_day_and_franja_of_the_visit(mock_openai_chat, monkeypatch):
    # S5-2: production case 48, turn 5, and conversation 42. "Próxima semana" with no
    # day named keeps the day and franja the visit already has, one week forward.
    _classify_reschedule(monkeypatch)
    conv_id, _, appointment_id, visit_day = _seed_reschedule_visit(2, time(10, 30))
    _add_reschedule_availability_block([(1, 4), (5, 12)])
    _invoke(conv_id, _add_message(conv_id, "quiero reagendar mi visita", "wamid.manage.week.ask"))
    expected_day = visit_day + timedelta(days=7)

    replies = _invoke(conv_id, _add_message(
        conv_id, "No me sirve el horario que diste, necesito reagendar para la próxima semana",
        "wamid.manage.week.reply",
    ))

    assert all("no pude identificar" not in reply.lower() for reply in replies)
    assert all("asesor" not in reply.lower() for reply in replies)
    assert _day(expected_day) in replies[0]
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert offer["slots"]
        assert {slot["date"] for slot in offer["slots"]} == {expected_day.isoformat()}
        assert all(
            time(9, 0) <= time.fromisoformat(slot["time"]) < time(13, 0)
            for slot in offer["slots"]
        )
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.local_start.date() == visit_day
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_rejection_without_a_day_offers_later_options(mock_openai_chat, monkeypatch):
    # S5-3: "no me sirve ... necesito otro día" is a request for other options, not
    # an ambiguous answer, and it must not spend the single clarification.
    _classify_reschedule(monkeypatch)
    conv_id, _, appointment_id, visit_day = _seed_reschedule_visit(2, time(10, 30))
    _add_reschedule_availability_block([(1, 4), (5, 12)])
    _invoke(conv_id, _add_message(conv_id, "quiero reagendar mi visita", "wamid.manage.more.ask"))
    with SessionLocal() as session:
        before = session.get(Conversation, conv_id).captured_data["_manage_offer"]["slots"]

    replies = _invoke(conv_id, _add_message(
        conv_id, "Ninguno me sirve, necesito otro día", "wamid.manage.more.reply",
    ))

    assert all("no pude identificar" not in reply.lower() for reply in replies)
    assert all("asesor" not in reply.lower() for reply in replies)
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert offer["attempts"] == 0
        assert offer["slots"]
        last_offered = (before[-1]["date"], before[-1]["time"])
        assert all(
            (slot["date"], slot["time"]) > last_offered for slot in offer["slots"]
        )
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.local_start.date() == visit_day
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_ambiguous_slot_reasks_once_then_hands_off(mock_openai_chat, monkeypatch):
    _classify_reschedule(monkeypatch)
    conv_id, _, appointment_id = _seed_conversation()
    _add_reschedule_availability()
    _invoke(conv_id, _add_message(conv_id, "reagendar", "wamid.manage.reschedule.ambask"))
    clarification = _invoke(conv_id, _add_message(conv_id, "mmm no entiendo", "wamid.manage.reschedule.amb"))
    assert any("no pude identificar" in reply.lower() for reply in clarification)
    final = _invoke(conv_id, _add_message(conv_id, "no sé", "wamid.manage.reschedule.amb2"))
    assert any("asesor" in reply.lower() for reply in final)
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).history[-1].action == "booked"
        assert "_manage_offer" not in session.get(Conversation, conv_id).captured_data
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_never_offers_another_customers_appointment(mock_openai_chat, monkeypatch):
    _classify_reschedule(monkeypatch)
    conv_id, customer_id, appointment_id = _seed_conversation()
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        appointment.customer_id = get_or_create_customer(session, "+56922222222").id
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "reagendar", "wamid.manage.reschedule.owner"))
    # S11 of captura-pregunta: a derivation caused by an explicit change request
    # acknowledges it first. "reagendar" is exactly that request.
    assert replies == [
        REPLY_TEXT_DEFAULTS["handoff_booking_change_ack"]
        + REPLY_TEXT_DEFAULTS["handoff_booking_unavailable"]
    ]
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).status is AppointmentStatus.BOOKED
        assert session.get(Conversation, conv_id).captured_data.get("_manage_offer") is None
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_blocks_started_appointment_at_offer_time(mock_openai_chat, monkeypatch):
    _classify_reschedule(monkeypatch)
    conv_id, _, appointment_id = _seed_conversation()
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        appointment.starts_at, appointment.ends_at = past, past + timedelta(hours=1)
        appointment.local_start = past.replace(tzinfo=None)
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "reagendar", "wamid.manage.reschedule.past"))
    # S11 of captura-pregunta: a derivation caused by an explicit change request
    # acknowledges it first. "reagendar" is exactly that request.
    assert replies == [
        REPLY_TEXT_DEFAULTS["handoff_booking_change_ack"]
        + REPLY_TEXT_DEFAULTS["handoff_booking_unavailable"]
    ]
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.history[-1].action == "booked"
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled").count() == 0


def test_reschedule_selects_appointment_before_offering_slots(mock_openai_chat, monkeypatch):
    _classify_reschedule(monkeypatch)
    conv_id, customer_id, first_id = _seed_conversation()
    technician_id = _add_reschedule_availability()
    with SessionLocal() as session:
        first = session.get(Appointment, first_id)
        second = Appointment(
            service="Mantención", customer_id=customer_id, case_id=first.case_id,
            technician_id=first.technician_id, local_start=first.local_start + timedelta(days=1),
            timezone=first.timezone, starts_at=first.starts_at + timedelta(days=1),
            ends_at=first.ends_at + timedelta(days=1), duration_minutes=first.duration_minutes,
        )
        session.add(second)
        session.commit()
        second_id = second.id
    listing = _invoke(conv_id, _add_message(conv_id, "reagendar una visita", "wamid.manage.reschedule.list"))
    assert any("1." in reply and "2." in reply for reply in listing)
    slots = _invoke(conv_id, _add_message(conv_id, "2", "wamid.manage.reschedule.pick"))
    assert any("horario" in reply.lower() for reply in slots)
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_manage_offer"]
        assert offer["appointment_id"] == second_id
        assert offer["slots"][0]["technician_id"] == technician_id
    _invoke(conv_id, _add_message(conv_id, "1", "wamid.manage.reschedule.slot"))
    with SessionLocal() as session:
        assert session.get(Appointment, first_id).history[-1].action == "booked"
        assert session.get(Appointment, second_id).history[-1].action == "rescheduled"


def test_negative_confirmation_keeps_appointment_booked(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    conv_id, _, appointment_id = _seed_conversation()
    _invoke(conv_id, _add_message(conv_id, "quiero cancelar", "wamid.manage.noask"))
    replies = _invoke(conv_id, _add_message(conv_id, "no", "wamid.manage.no"))
    assert any("mantendremos" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).status is AppointmentStatus.BOOKED
        assert session.query(AuditLog).filter_by(action="appointment.cancelled").count() == 0


def test_configured_manage_texts_are_used(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    with SessionLocal() as session:
        set_setting(
            session,
            REPLY_TEXTS_KEY,
            {**REPLY_TEXT_DEFAULTS, "manage_kept": "Listo, no cancelamos nada."},
            actor="test",
        )
        session.commit()
    conv_id, _, _ = _seed_conversation()
    _invoke(conv_id, _add_message(conv_id, "quiero cancelar", "wamid.custom.manage.ask"))

    replies = _invoke(conv_id, _add_message(conv_id, "no", "wamid.custom.manage.no"))

    assert replies == ["Listo, no cancelamos nada."]


@pytest.mark.parametrize(
    "captured",
    [{}, {"availability": "unknown"}],
    ids=["slot-missing", "slot-skipped"],
)
def test_preset_answer_with_an_empty_slot_is_not_sent(mock_openai_chat, monkeypatch, captured):
    # S9: an empty slot must never reach the customer as incomplete text
    # ("Hola , atendemos de ."). The preset is skipped and the regular answer
    # path takes the turn.
    from app.chat.nodes import classify_intent
    from app.chat.nodes.respond import CANNOT_ANSWER_REPLY
    from app.services.settings import MESSAGE_TEMPLATES_KEY, set_setting

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda text, message_id, conversation="": {
            "intent": "consulta", "service": None, "priority": None, "status": None,
            "injection": False, "template_id": "horarios",
        },
    )
    monkeypatch.setattr("app.services.kb.retrieve", lambda *a, **k: [])
    conv_id, _, _ = _seed_conversation()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        conversation.captured_data = dict(captured)
        set_setting(
            session,
            MESSAGE_TEMPLATES_KEY,
            [{"id": "horarios", "text": "Hola {{nombre}}, atendemos de {{disponibilidad}}."}],
        )
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "a qué hora abren", "wamid.t9.empty"))

    assert not any("atendemos de" in reply.lower() for reply in replies)
    assert all("{{" not in reply for reply in replies)
    # D18: the miss that follows the unusable preset offers the two paths.
    assert replies[0] == MESSAGE_DEFAULTS["kb_miss_offer"]


def test_ambiguous_confirmation_hands_off_without_cancelling(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    conv_id, _, appointment_id = _seed_conversation()
    _invoke(conv_id, _add_message(conv_id, "quiero cancelar", "wamid.manage.ambask"))
    clarification = _invoke(conv_id, _add_message(conv_id, "tal vez", "wamid.manage.ambiguous"))
    assert any("responde sí" in reply.lower() for reply in clarification)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).captured_data["_manage_offer"]["attempts"] == 1
    with SessionLocal() as session:
        message = Message(
            wamid="wamid.manage.ambiguous2", conversation_id=conv_id,
            direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="quizás", status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        message_id = message.id
    _invoke(conv_id, message_id)
    with SessionLocal() as session:
        assert session.get(Appointment, appointment_id).status is AppointmentStatus.BOOKED
        assert "_manage_offer" not in session.get(Conversation, conv_id).captured_data
        assert session.query(AuditLog).filter_by(action="appointment.cancelled").count() == 0


def test_other_customers_appointment_is_never_offered(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    conv_id, customer_id, _ = _seed_conversation()
    with SessionLocal() as session:
        appointment = session.query(Appointment).filter_by(customer_id=customer_id).one()
        other = get_or_create_customer(session, "+56922222222")
        appointment.customer_id = other.id
        session.commit()
        other_appointment_id = appointment.id
    replies = _invoke(conv_id, _add_message(conv_id, "quiero cancelar", "wamid.manage.owner"))
    assert replies == ["No tienes visitas próximas para cancelar."]
    with SessionLocal() as session:
        assert session.get(Appointment, other_appointment_id).status is AppointmentStatus.BOOKED
        assert "_manage_offer" not in session.get(Conversation, conv_id).captured_data
        assert session.query(AuditLog).filter_by(action="appointment.cancelled").count() == 0


def test_started_appointment_is_not_cancellable(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    conv_id, customer_id, appointment_id = _seed_conversation()
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        appointment.starts_at = past
        appointment.ends_at = past + timedelta(hours=1)
        appointment.local_start = past.replace(tzinfo=None)
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "quiero cancelar", "wamid.manage.past"))
    assert replies == ["No tienes visitas próximas para cancelar."]
    with SessionLocal() as session:
        appointment = session.get(Appointment, appointment_id)
        assert appointment.customer_id == customer_id
        assert appointment.status is AppointmentStatus.BOOKED
        assert appointment.history[-1].action == "booked"
        assert session.query(AuditLog).filter_by(action="appointment.cancelled").count() == 0


def test_customer_selects_numbered_appointment_before_confirmation(mock_openai_chat, monkeypatch):
    _classify_cancel(monkeypatch)
    conv_id, customer_id, first_id = _seed_conversation()
    with SessionLocal() as session:
        first = session.get(Appointment, first_id)
        second_start = first.starts_at + timedelta(days=1)
        second = Appointment(
            service="Mantención", customer_id=customer_id, case_id=first.case_id,
            technician_id=first.technician_id, local_start=first.local_start + timedelta(days=1),
            timezone=first.timezone, starts_at=second_start,
            ends_at=first.ends_at + timedelta(days=1), duration_minutes=first.duration_minutes,
        )
        session.add(second)
        session.commit()
        second_id = second.id
    offered = _invoke(conv_id, _add_message(conv_id, "quiero cancelar una visita", "wamid.manage.list"))
    assert any("1." in reply and "2." in reply for reply in offered)
    selected = _invoke(conv_id, _add_message(conv_id, "2", "wamid.manage.select"))
    assert any("confirm" in reply.lower() and "mantención" in reply.lower() for reply in selected)
    _invoke(conv_id, _add_message(conv_id, "sí", "wamid.manage.selectedconfirm"))
    with SessionLocal() as session:
        assert session.get(Appointment, first_id).status is AppointmentStatus.BOOKED
        assert session.get(Appointment, second_id).status is AppointmentStatus.CANCELLED


def test_preset_answer_preempts_the_kb_miss_path(mock_openai_chat, monkeypatch):
    # T5/D13: a preset the classifier picked answers a retrieval turn with the
    # real slots filled, even when the KB would miss — no handoff.
    from app.chat.nodes import classify_intent
    from app.services.settings import MESSAGE_TEMPLATES_KEY, set_setting

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda text, message_id, conversation="": {
            "intent": "consulta", "service": None, "priority": None, "status": None,
            "injection": False, "template_id": "horarios",
        },
    )
    monkeypatch.setattr("app.services.kb.retrieve", lambda *a, **k: [])
    conv_id, _, _ = _seed_conversation()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        conversation.captured_data = {"availability": "lunes a viernes"}
        set_setting(
            session,
            MESSAGE_TEMPLATES_KEY,
            [{"id": "horarios", "text": "Atendemos de {{disponibilidad}}."}],
        )
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "a qué hora abren", "wamid.t5.preset"))
    assert replies == ["Atendemos de lunes a viernes."]
