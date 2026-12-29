from datetime import date, datetime, time, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.state import get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    Appointment, AppointmentHistory, AuditLog, Case, Conversation, Customer,
    Message, MessageDirection, MessageStatus, MessageType, TechnicianAvailability,
    User, UserRole,
    TechnicianWeeklySchedule,
)
from app.services import scheduling
from app.services.settings import REPLY_TEXT_DEFAULTS, REPLY_TEXTS_KEY, set_setting
from app.services.customers import get_or_create_customer
from _testdb import admin_database_url


_WEEKDAY_NAMES = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")


def _day(moment) -> str:
    """S5 (agenda-horarios): the format the customer reads, stated independently."""
    return f"{_WEEKDAY_NAMES[moment.isoweekday() - 1]} {moment:%d/%m}"


def _when(moment) -> str:
    return f"{_day(moment)} a las {moment:%H:%M}"

@pytest.fixture(autouse=True)


def clean_booking_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, audit_log, conversation_events, cases, messages, "
            "conversations, customers, users RESTART IDENTITY CASCADE"
        )


def _seed_conversation(*, captured=None, service="Visita técnica", service_durations=None):
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, customer.phone_e164)
        conv.captured_data = captured or {
            "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
            "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
            "availability": "flexible", "_pending": "consent",
        }
        case = Case(conversation_id=conv.id, customer_id=customer.id, service=service)
        technician = User(
            username="booking-technician", password_hash="test", role=UserRole.TECNICO
        )
        session.add_all([case, technician])
        session.flush()
        set_setting(session, "hours.timezone", "UTC")
        if service_durations is not None:
            set_setting(session, "booking.service_durations", service_durations)
        conv_id, customer_id, case_id, technician_id = conv.id, customer.id, case.id, technician.id
        # chat-rafagas S3: the seeded message is an already-answered turn, so the
        # turn each test invokes next is turn 2 and gets no first-contact greeting.
        conv.turn_count = 1
        inbound = Message(
            wamid="wamid.booking.seed", conversation_id=conv.id,
            direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="quiero una visita", status=MessageStatus.RECEIVED,
        )
        session.add(inbound)
        session.commit()
        return conv_id, customer_id, case_id, technician_id, inbound.id


def _add_message(conv_id, text, wamid):
    with SessionLocal() as session:
        message = Message(
            wamid=wamid, conversation_id=conv_id,
            direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text=text, status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        return message.id


def _invoke(conv_id, message_id):
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        replies = run_conversation(session, message)
        session.commit()
        return replies


def _add_media(conv_id, media_type, wamid):
    with SessionLocal() as session:
        message = Message(
            wamid=wamid, conversation_id=conv_id,
            direction=MessageDirection.INBOUND, msg_type=media_type,
            status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        return message.id


def _available_slot(session, technician_id, now):
    starts = now + timedelta(days=2)
    starts = starts.replace(hour=9, minute=0, second=0, microsecond=0)
    scheduling.add_availability(
        session, technician_id=technician_id,
        starts_at=starts, ends_at=starts + timedelta(hours=3),
    )
    return starts


def test_customer_confirms_numbered_offer_and_books_with_audit_and_history(
    mock_openai_chat,
):
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    first_id = _add_message(conv_id, "si", "wamid.booking.ask")
    offer = _invoke(conv_id, first_id)
    assert any("1." in reply for reply in offer)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).captured_data["_booking_offer"]
        assert session.query(Appointment).count() == 0

    confirm_id = _add_message(conv_id, "1", "wamid.booking.confirm")
    confirmation = _invoke(conv_id, confirm_id)

    assert any("confirm" in reply.lower() for reply in confirmation)
    assert sum(reply.count("?") for reply in confirmation) == 1
    assert confirmation[-1] == REPLY_TEXT_DEFAULTS["capture_evidence"]
    assert confirmation[0] != confirmation[-1]
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment is not None and appointment.status.value == "booked"
        assert appointment.case_id == case_id and appointment.technician_id == tech_id
        assert appointment.history[0].actor == "assistant"
        assert session.query(AuditLog).filter_by(action="appointment.booked").count() == 1


@pytest.mark.parametrize(
    ("service_durations", "expected_duration"),
    [({"Caldera": 90}, 90), ({}, 60)],
)
def test_chat_booking_uses_configured_service_duration(
    mock_openai_chat, service_durations, expected_duration
):
    conv_id, customer_id, _, tech_id, _ = _seed_conversation(
        service="Caldera", service_durations=service_durations
    )
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.duration.ask"))
    _invoke(conv_id, _add_message(conv_id, "1", "wamid.booking.duration.confirm"))

    with SessionLocal() as session:
        appointment = session.scalar(
            select(Appointment).where(Appointment.customer_id == customer_id)
        )
        assert appointment.duration_minutes == expected_duration


def test_booking_confirmation_names_the_selected_technician(mock_openai_chat):
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        session.get(User, tech_id).name = "Camila Rojas"
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.named.ask"))
    confirmation = _invoke(
        conv_id, _add_message(conv_id, "1", "wamid.booking.named.confirm")
    )

    with SessionLocal() as session:
        appointment = session.scalar(
            select(Appointment).where(Appointment.customer_id == customer_id)
        )
        fecha = _when(appointment.local_start)
    assert confirmation == [
        f"Tu visita técnica quedó confirmada para el {fecha} con Camila Rojas.",
        REPLY_TEXT_DEFAULTS["capture_evidence"],
    ]


@pytest.mark.parametrize("technician_name", [None, "   "], ids=["unset", "blank"])
def test_booking_confirmation_uses_team_fallback_when_technician_has_no_name(
    mock_openai_chat, technician_name
):
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        session.get(User, tech_id).name = technician_name
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.unnamed.ask"))
    confirmation = _invoke(
        conv_id, _add_message(conv_id, "1", "wamid.booking.unnamed.confirm")
    )

    with SessionLocal() as session:
        appointment = session.scalar(
            select(Appointment).where(Appointment.customer_id == customer_id)
        )
        fecha = _when(appointment.local_start)
    assert confirmation == [
        f"Tu visita técnica quedó confirmada para el {fecha} con nuestro equipo técnico.",
        REPLY_TEXT_DEFAULTS["capture_evidence"],
    ]


def test_configured_booking_texts_render_their_slots(mock_openai_chat):
    with SessionLocal() as session:
        set_setting(
            session,
            REPLY_TEXTS_KEY,
            {
                **REPLY_TEXT_DEFAULTS,
                "booking_confirmed": "Quedaste agendado para el {{fecha}}.",
            },
            actor="test",
        )
        session.commit()
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    offer = _invoke(conv_id, _add_message(conv_id, "si", "wamid.custom.ask"))
    assert any("1." in reply for reply in offer)

    confirmation = _invoke(conv_id, _add_message(conv_id, "1", "wamid.custom.confirm"))

    assert len(confirmation) == 2
    assert confirmation[0].startswith("Quedaste agendado para el ")
    assert confirmation[1] == REPLY_TEXT_DEFAULTS["capture_evidence"]
    assert "{{" not in confirmation[0]


@pytest.mark.parametrize("media_type", [MessageType.IMAGE, MessageType.AUDIO])
def test_booking_does_not_ask_for_evidence_already_received(mock_openai_chat, media_type):
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()
    _add_media(conv_id, media_type, f"wamid.booking.media.{media_type.value}")

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.media.ask"))
    confirmation = _invoke(
        conv_id, _add_message(conv_id, "1", "wamid.booking.media.confirm")
    )

    assert len(confirmation) == 1
    assert "confirm" in confirmation[0].lower()
    assert REPLY_TEXT_DEFAULTS["capture_evidence"] not in confirmation


def test_no_confirmation_does_not_book(mock_openai_chat):
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()
    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.noask"))
    clarification = _invoke(conv_id, _add_message(conv_id, "gracias", "wamid.booking.noack"))
    assert any("horario" in reply.lower() for reply in clarification)
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_missing_case_hands_off_without_booking(mock_openai_chat):
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        session.query(Case).filter_by(conversation_id=conv_id).delete()
        other = Customer(phone_e164="+56922222222")
        session.add(other)
        session.flush()
        session.add(Case(conversation_id=conv_id, customer_id=other.id, service="test"))
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()
    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.nocase"))
    assert any("asesor" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_slot_taken_before_confirmation_reoffers_without_crashing(mock_openai_chat):
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        starts = _available_slot(session, tech_id, datetime.now(timezone.utc))
        other = Customer(phone_e164="+56911111111")
        session.add(other)
        session.flush()
        other_case = Case(conversation_id=None, customer_id=other.id, service="test")
        session.add(other_case)
        session.flush()
        session.commit()
        other_customer_id, other_case_id = other.id, other_case.id
    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.raceask"))
    with SessionLocal() as session:
        scheduling.book(
            session, service="test", customer_id=other_customer_id, case_id=other_case_id,
            technician_id=tech_id, local_date=starts.date(), local_time=starts.time(),
            timezone_name="UTC", duration_minutes=60, actor="test",
        )
        session.commit()
    response = _invoke(conv_id, _add_message(conv_id, "1", "wamid.booking.raceconfirm"))
    assert any("1." in reply for reply in response)
    with SessionLocal() as session:
        assert session.query(Appointment).filter_by(customer_id=customer_id).count() == 0


def test_no_technician_availability_hands_off(mock_openai_chat):
    conv_id, _, _, _, _ = _seed_conversation()
    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.noavailability"))
    assert any("asesor" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_weekly_schedule_alone_produces_chat_slot_offer(mock_openai_chat):
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        session.add_all(TechnicianWeeklySchedule(
            technician_id=tech_id, weekday=weekday,
            opens_at=time(0), closes_at=time(23, 59),
        ) for weekday in range(1, 8))
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.weekly"))

    assert any("1." in reply for reply in replies)
    with SessionLocal() as session:
        assert session.query(TechnicianAvailability).filter_by(technician_id=tech_id).count() > 0


def _aligned_start(now, days=2):
    """A start pinned to a business hour of the target day.

    The hour is fixed on purpose: inheriting the hour the suite runs at made the
    slot block cross midnight late in the UTC day, and the day assertions in this
    file then compared one day against two. `test_aligned_start_keeps_the_slot_block_inside_one_calendar_day`
    pins it.
    """
    return (now + timedelta(days=days)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )


def test_aligned_start_keeps_the_slot_block_inside_one_calendar_day():
    """Guard: the fixture anchor must not depend on the hour the suite runs.

    Measured 2026-10-29 23:12Z: `now + 2 days` inherited the current hour, so the
    three-slot block ran 23:00-01:00 and crossed midnight. The day assertion in
    `test_asking_for_more_slots_says_the_day_is_exhausted_and_offers_other_days`
    then compared one day against two and failed, which made CI red for `main`
    itself between roughly 22:00Z and 00:00Z.
    """
    for hour in range(24):
        now = datetime(2026, 10, 29, hour, 37, tzinfo=timezone.utc)
        starts = _aligned_start(now)
        block = [starts + timedelta(minutes=30 * offset) for offset in range(7)]
        assert {slot.date() for slot in block} == {starts.date()}, f"hora {hour}"


def test_asking_for_more_slots_offers_the_next_page_on_the_same_day(mock_openai_chat):
    """S1 (chatbot-experiencia): "más horarios" pages through the frozen offer.

    Asking for another time is a request the bot can serve, not a failed
    understanding: before this the second message got a clarification and the
    third one handed the customer to a person with the agenda wide open.
    """
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))  # five grid slots
        session.commit()

    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.more.ask"))
    assert any("3." in reply for reply in first)

    second = _invoke(conv_id, _add_message(conv_id, "más horarios", "wamid.more.next"))

    assert len(second) == 1
    assert "1." in second[0] and "2." in second[0]
    assert "3." not in second[0]  # the page carries the two slots left that day
    assert "asesor" not in second[0].lower()
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_asking_for_more_slots_says_the_day_is_exhausted_and_offers_other_days(
    mock_openai_chat,
):
    """S1: when that day has nothing left, say it instead of repeating three slots."""
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        starts = _aligned_start(datetime.now(timezone.utc))
        scheduling.add_availability(
            session, technician_id=tech_id, starts_at=starts,
            ends_at=starts + timedelta(hours=2),  # exactly three grid slots
        )
        tomorrow = starts + timedelta(days=1)
        scheduling.add_availability(
            session, technician_id=tech_id, starts_at=tomorrow,
            ends_at=tomorrow + timedelta(hours=2),
        )
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.exhausted.ask"))
    second = _invoke(
        conv_id, _add_message(conv_id, "no puedo en esos horarios", "wamid.exhausted.next")
    )

    assert len(second) == 1
    assert second[0].startswith("Para ese día no me quedan más horarios.")
    assert "1." in second[0]
    assert "asesor" not in second[0].lower()


def test_asking_for_more_slots_without_any_left_hands_off(mock_openai_chat):
    """S1: only when there is nothing left to offer does the bot escalate."""
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        starts = _aligned_start(datetime.now(timezone.utc))
        scheduling.add_availability(
            session, technician_id=tech_id, starts_at=starts,
            ends_at=starts + timedelta(hours=2),  # the whole offer fits in one page
        )
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.nomoreslot.ask"))
    second = _invoke(
        conv_id, _add_message(conv_id, "hay otros horarios?", "wamid.nomoreslot.next")
    )

    assert any("asesor" in reply.lower() for reply in second)
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


# ---------------------------------------------------------------------------
# S1/S2/S4 (agenda-preferencia): the offer hears the day the customer asked for.
# Measured 2026-10-27: three harness customers asked for Thursday, Saturday and
# Friday and all three were offered the first day of the window.
# ---------------------------------------------------------------------------

_SPANISH_WEEKDAYS = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")


def _weekday_name(day):
    return _SPANISH_WEEKDAYS[day.isoweekday() - 1]


def _day_block(session, technician_id, day, hour=9, hours=3):
    starts = datetime.combine(day, time(hour, 0), tzinfo=timezone.utc)
    scheduling.add_availability(
        session, technician_id=technician_id, starts_at=starts,
        ends_at=starts + timedelta(hours=hours),
    )


def _local_today():
    return datetime.now(timezone.utc).date()


def test_offer_honors_the_day_the_customer_asked_for(mock_openai_chat):
    """S1: the captured "availability" decides the offered day, not the clock."""
    wanted = _local_today() + timedelta(days=4)
    conv_id, _, _, tech_id, _ = _seed_conversation(
        captured={
            "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
            "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
            "availability": f"el {_weekday_name(wanted)}", "_pending": "consent",
        }
    )
    with SessionLocal() as session:
        _day_block(session, tech_id, _local_today() + timedelta(days=2))
        _day_block(session, tech_id, wanted)
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.window.ask"))

    assert len(replies) == 1
    assert _day(wanted) in replies[0]
    assert (_local_today() + timedelta(days=2)).strftime("%d/%m/%Y") not in replies[0]


def test_sunday_request_widens_to_weekday_and_names_requested_moment(mock_openai_chat):
    today = _local_today()
    # The product resolves "el domingo" to the next Sunday **on or after** today
    # (`slot_window._next_weekday`, pinned by test_today_matches_its_own_weekday).
    # The old `or 7` meant "strictly next", so every UTC Sunday this fixture
    # seeded a Monday at requested+8 — beyond FALLBACK_DAYS — and the test read
    # the empty-agenda handoff instead of the widened offer.
    sunday = today + timedelta(days=(7 - today.isoweekday()) % 7)
    monday = sunday + timedelta(days=1)
    conv_id, _, _, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": "el domingo", "_pending": "consent",
    })
    with SessionLocal() as session:
        set_setting(
            session, "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}],
            actor="test",
        )
        _day_block(session, tech_id, sunday)
        _day_block(session, tech_id, monday)
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.window.sunday"))

    assert len(replies) == 1
    # Assert the two halves separately: a bare `startswith` let the "requested day
    # is not among the options" check pass by capitalisation alone (`_day` renders
    # capitalised, the notice says "el domingo").
    notice, _, options = replies[0].partition("\n")
    assert notice.startswith(f"Para el domingo {sunday:%d/%m} no me quedan horarios.")
    assert _day(sunday) not in options
    assert _day(monday) in options


def test_offer_says_the_day_is_full_and_offers_the_nearest_later_day(mock_openai_chat):
    """S2: "Ofrecer el día hábil más cercano y avisar" — later, never earlier."""
    wanted = _local_today() + timedelta(days=5)
    later = _local_today() + timedelta(days=6)
    earlier = _local_today() + timedelta(days=2)
    conv_id, _, _, tech_id, _ = _seed_conversation(
        captured={
            "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
            "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
            "availability": f"el {_weekday_name(wanted)}", "_pending": "consent",
        }
    )
    with SessionLocal() as session:
        _day_block(session, tech_id, earlier)
        _day_block(session, tech_id, later)
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.window.full"))

    assert len(replies) == 1
    assert "no me quedan horarios" in replies[0]
    assert _day(later) in replies[0]
    assert _day(earlier) not in replies[0]


def test_question_about_another_day_mid_selection_offers_that_day(mock_openai_chat):
    """S4: asking for a day is a request to serve, not a failed answer."""
    wanted = _local_today() + timedelta(days=4)
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _day_block(session, tech_id, _local_today() + timedelta(days=2))
        _day_block(session, tech_id, wanted)
        session.commit()

    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.window.first"))
    assert any("1." in reply for reply in first)

    second = _invoke(
        conv_id,
        _add_message(
            conv_id, f"y para el {_weekday_name(wanted)} tienes algo?", "wamid.window.question"
        ),
    )

    assert len(second) == 1
    assert "No pude identificar" not in second[0]
    assert _day(wanted) in second[0]
    assert "asesor" not in second[0].lower()


def test_a_franja_that_leaves_nothing_widens_instead_of_dead_ending(mock_openai_chat):
    """S2: "cualquier dia despues de las 6"-style text must never dead-end.

    The corpus turn asks for an evening the business does not sell; the offer
    widens instead of looping into a clarification or a handoff.
    """
    conv_id, _, _, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": "cualquier dia en la tarde", "_pending": "consent",
    })
    with SessionLocal() as session:
        _day_block(session, tech_id, _local_today() + timedelta(days=2), hour=9, hours=2)
        session.commit()

    replies = _invoke(conv_id, _add_message(conv_id, "si", "wamid.window.franja"))

    assert len(replies) == 1
    assert "asesor" not in replies[0].lower()
    assert "No pude identificar" not in replies[0]
    # The notice is what proves the widening fired: a plain unfiltered offer would
    # also print a numbered slot, so "1." alone would be a false pass.
    assert "Para la tarde no me quedan horarios" in replies[0]
    assert "1." in replies[0]


def test_hour_request_includes_exact_floor_and_excludes_earlier_slots(mock_openai_chat):
    wanted = _local_today() + timedelta(days=5)
    conv_id, _, _, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": f"el {_weekday_name(wanted)}", "_pending": "consent",
    })
    with SessionLocal() as session:
        _day_block(session, tech_id, wanted, hour=16, hours=2)
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.hour.ask"))
    replies = _invoke(
        conv_id, _add_message(conv_id, "después de las 17 hrs", "wamid.hour.request")
    )

    assert len(replies) == 1
    assert "17:00" in replies[0]
    assert "16:00" not in replies[0]
    assert "16:30" not in replies[0]
    assert "asesor" not in replies[0].lower()
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "bot"


def test_hour_floor_with_no_slot_that_day_explains_next_day_offer(mock_openai_chat):
    wanted = _local_today() + timedelta(days=5)
    next_day = wanted + timedelta(days=1)
    conv_id, _, _, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": f"el {_weekday_name(wanted)}", "_pending": "consent",
    })
    with SessionLocal() as session:
        _day_block(session, tech_id, wanted, hour=16, hours=1)
        _day_block(session, tech_id, next_day, hour=9, hours=2)
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.hour.fallback.ask"))
    replies = _invoke(
        conv_id,
        _add_message(conv_id, f"para el {_weekday_name(wanted)} después de las 17", "wamid.hour.fallback"),
    )

    assert len(replies) == 1
    # The notice must name the hour asked, so the check scopes to the OFFERED
    # slots: a 17:00 offer would read "a las 17:00" inside the numbered list.
    offered = replies[0].split("Te propongo")[1]
    assert "17:00" not in offered
    assert "no me quedan horarios" in replies[0].lower()
    assert "a partir de las 17:00" in replies[0].lower()
    assert _day(wanted) not in replies[0]
    assert _day(next_day) in replies[0]
    assert "asesor" not in replies[0].lower()


def test_no_me_sirve_with_an_open_offer_pages_instead_of_handing_off(mock_openai_chat):
    """S3: the measured dead end, with the words the customer actually typed.

    `booking.py` treats "no me sirve" as "give me other slots" and
    `handoff_gate.py` as a complaint. The gate runs first and won, so the offer's
    30-slot universe was abandoned and the customer was handed to a person while
    the requested day still had room.
    """
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.nome.ask"))
    assert any("3." in reply for reply in first)

    second = _invoke(
        conv_id,
        _add_message(
            conv_id, "No me sirve ninguno de los horarios que me ofreces", "wamid.nome.next"
        ),
    )

    assert len(second) == 1
    assert "asesor" not in second[0].lower()
    assert "1." in second[0]
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "bot"


def test_a_real_complaint_during_an_offer_still_reaches_a_person(mock_openai_chat):
    """S3 boundary: the de-collision must not make the bot deaf to complaints."""
    conv_id, _, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()
    _invoke(conv_id, _add_message(conv_id, "si", "wamid.complaint.ask"))

    replies = _invoke(
        conv_id,
        _add_message(
            conv_id, "no me sirve nada, quiero hacer un reclamo por el tecnico", "wamid.complaint.next"
        ),
    )

    assert any("asesor" in reply.lower() for reply in replies)
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"


def _seed_open_offer_on_a_single_day(*, days=5):
    """A conversation whose offer can only ever be the same three slots."""
    wanted = _local_today() + timedelta(days=days)
    conv_id, _, _, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Providencia", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": f"el {_weekday_name(wanted)}", "_pending": "consent",
    })
    with SessionLocal() as session:
        _day_block(session, tech_id, wanted)
        session.commit()
    return conv_id, wanted


def test_asking_again_for_the_same_day_does_not_re_render_the_same_page(mock_openai_chat):
    """S10: production #23 turn 306 rebuilt the offer and reset its attempt counter,
    so the customer read the identical three slots for the fourth time in a row.

    "después de las 6" is deliberately unparsed (it would empty a 09:00-18:00
    agenda), so the day resolves, the page does not change, and the only honest
    answer is not to print the same list again.
    """
    conv_id, wanted = _seed_open_offer_on_a_single_day()

    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.loop.first"))
    assert any("1." in reply for reply in first)

    second = _invoke(conv_id, _add_message(
        conv_id,
        f"para el {_weekday_name(wanted)} despues de las 6",
        "wamid.loop.same-page",
    ))

    assert len(second) == 1
    assert "1." not in second[0], second[0]
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_booking_offer"]
    assert offer["attempts"] == 1


def test_a_second_unservable_preference_hands_off_instead_of_looping(mock_openai_chat):
    """S10: the loop must end in a person, not in a fifth identical list."""
    conv_id, wanted = _seed_open_offer_on_a_single_day(days=6)
    unservable = f"para el {_weekday_name(wanted)} despues de las 6"

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.loop2.first"))
    _invoke(conv_id, _add_message(conv_id, unservable, "wamid.loop2.second"))
    third = _invoke(conv_id, _add_message(conv_id, unservable, "wamid.loop2.third"))

    assert len(third) == 1
    assert "asesor" in third[0].lower(), third[0]
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).state.value == "human"


def _booked_visit(case_id, customer_id, technician_id, day) -> int:
    """A confirmed visit on the case, the state the owner hit in conversación #54."""
    from datetime import datetime as _dt, time as _time, timezone as _tz

    with SessionLocal() as session:
        start = _dt.combine(day, _time(14, 0), tzinfo=_tz.utc)
        appointment = Appointment(
            service="Visita técnica", customer_id=customer_id, case_id=case_id,
            technician_id=technician_id, local_start=start.replace(tzinfo=None),
            timezone="UTC", starts_at=start, ends_at=start + timedelta(hours=1),
            duration_minutes=60,
        )
        session.add(appointment)
        session.commit()
        return appointment.id


def _force_intent(monkeypatch, intent: str) -> None:
    from app.chat.nodes import classify_intent

    monkeypatch.setattr(
        classify_intent, "_llm_classify",
        lambda _text, **_kwargs: {
            "intent": intent, "service": None, "priority": None, "status": None,
            "injection": False, "fields": {}, "template_id": None,
        },
    )


def test_a_confirmed_visit_is_not_offered_again(mock_openai_chat, monkeypatch):
    """Conversación #54: after the booking, the evidence decline re-offered slots.

    `booking()` opened a fresh offer whenever no `_booking_offer` was stored, and a
    confirmation clears it -- so any turn the classifier sent here offered slots
    again, as if nothing had been booked. The customer asked "¿ya agendaste mi
    visita por que me ofreces nuevamente horarios?" and the thread escalated.
    """
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation(captured={
        "name": "Florencio", "comuna": "Las Condes", "address": "Calle 1",
        "email": "florencio@example.cl", "consent": "si",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": "hoy o mañana", "_evidence_asked": True,
    })
    _booked_visit(case_id, customer_id, tech_id, _local_today() + timedelta(days=1))
    _force_intent(monkeypatch, "solicitar_visita")

    replies = _invoke(
        conv_id,
        _add_message(
            conv_id, "no tengo mas informacion. solo que no esta funcionando",
            "wamid.no-reoffer",
        ),
    )

    assert len(replies) == 1
    assert "Tengo estos horarios disponibles" not in replies[0]
    assert "¿Te puedo ayudar en algo más?" in replies[0]
    with SessionLocal() as session:
        captured = session.get(Conversation, conv_id).captured_data or {}
    assert "_booking_offer" not in captured


def test_an_explicit_request_for_another_visit_still_offers(mock_openai_chat, monkeypatch):
    """The guard is narrow: asking for another visit on purpose still books."""
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation(captured={
        "name": "Ana", "comuna": "Las Condes", "address": "Calle 1",
        "email": "ana@example.cl",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": "flexible", "consent": "si",
    })
    wanted = _local_today() + timedelta(days=2)
    _booked_visit(case_id, customer_id, tech_id, _local_today() + timedelta(days=1))
    with SessionLocal() as session:
        _day_block(session, tech_id, wanted, hour=10, hours=2)
        session.commit()
    _force_intent(monkeypatch, "solicitar_visita")

    replies = _invoke(
        conv_id, _add_message(conv_id, "quiero agendar otra visita", "wamid.another-visit")
    )

    assert any("Tengo estos horarios disponibles" in reply for reply in replies)


@pytest.mark.parametrize("conflict_after_offer", [False, True])
def test_customer_conflict_in_another_closed_thread_never_repeats_invalid_offer(
    mock_openai_chat, monkeypatch, conflict_after_offer,
):
    """A customer conflict is excluded both before offering and after a stale offer."""
    import importlib
    from zoneinfo import ZoneInfo
    from app.models import ConversationState as ThreadState

    booking_node = importlib.import_module("app.chat.nodes.booking")

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            now = cls(2026, 11, 26, 13, 34, tzinfo=timezone.utc)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(booking_node, "datetime", FixedClock)
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation()
    zone = ZoneInfo("America/Santiago")
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        conv.captured_data = {**conv.captured_data, "availability": "sábado 28 a las 10:00"}
        previous = Conversation(
            customer_id=customer_id, wa_phone=conv.wa_phone, state=ThreadState.CLOSED,
        )
        other_tech = User(username="previous-visit-tech", password_hash="test", role=UserRole.TECNICO)
        session.add_all([previous, other_tech])
        session.flush()
        previous_case = Case(customer_id=customer_id, conversation_id=previous.id, service="Visita técnica")
        session.add(previous_case)
        session.flush()
        for technician_id in (tech_id, other_tech.id):
            scheduling.add_availability(
                session, technician_id=technician_id,
                starts_at=datetime(2026, 11, 28, 9, tzinfo=zone),
                ends_at=datetime(2026, 11, 28, 18, tzinfo=zone),
            )
        set_setting(session, "hours.timezone", "America/Santiago")
        set_setting(session, "hours.schedule", [{"days": list(range(1, 8)), "open": "00:00", "close": "23:59"}])
        set_setting(session, "booking.service_durations", {"Visita técnica": 60})
        previous_case_id, other_tech_id = previous_case.id, other_tech.id
        session.commit()

    def book_previous_visit():
        with SessionLocal() as session:
            appointment = scheduling.book(
                session, service="Visita técnica", customer_id=customer_id,
                case_id=previous_case_id, technician_id=other_tech_id,
                local_date=date(2026, 11, 28), local_time=time(9, 30),
                timezone_name="America/Santiago", duration_minutes=60, actor="test",
            )
            session.commit()
            return appointment.id

    previous_id = None if conflict_after_offer else book_previous_visit()
    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.customer-conflict.offer"))
    if conflict_after_offer:
        assert any("10:00" in reply for reply in first)
        previous_id = book_previous_visit()
        replacement = _invoke(conv_id, _add_message(conv_id, "1", "wamid.customer-conflict.stale"))
        assert replacement != first
    with SessionLocal() as session:
        offer = session.get(Conversation, conv_id).captured_data["_booking_offer"]
        assert offer["slots"][0]["time"] == "10:30:00"
        assert all(slot["time"] != "10:00:00" for slot in offer["slots"])
        assert session.query(Appointment).filter_by(case_id=case_id).count() == 0

    confirmed = _invoke(conv_id, _add_message(conv_id, "1", "wamid.customer-conflict.confirm"))
    assert any("confirm" in reply.lower() for reply in confirmed)
    with SessionLocal() as session:
        current = session.scalar(select(Appointment).where(Appointment.case_id == case_id))
        assert current.local_start == datetime(2026, 11, 28, 10, 30)
        assert current.status.value == "booked"
        previous = session.get(Appointment, previous_id)
        assert previous.local_start == datetime(2026, 11, 28, 9, 30)
        assert previous.duration_minutes == 60 and previous.status.value == "booked"
        assert previous.case_id == previous_case_id and previous.technician_id == other_tech_id
        assert len(previous.history) == 1
        assert "_booking_offer" not in session.get(Conversation, conv_id).captured_data


# --- S1/S2 (chat-seleccion-horario): the number is a shortcut, not the
# obligation. A spoken hour or a position resolves against the page on screen.


@pytest.mark.parametrize(
    "answer", ["la 2", "la segunda", "9:30", "9 y media", "a las 9:30", "sí, a las 9:30"]
)
def test_an_offered_slot_answers_to_a_position_or_a_spoken_hour(mock_openai_chat, answer):
    """S1/S2: every natural shape of the same choice books that slot.

    Measured before the fix: only "2"/"opcion 2"/"horario 2" and the exact label
    selected, so "la segunda" and "a las 9:30" rebuilt the window instead — and a
    rebuild that landed on the same page was reported to the customer as a
    misunderstanding (`_unchanged_offer`), spending the single clarification.
    """
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    first = _invoke(conv_id, _add_message(conv_id, "si", "wamid.atajo.ask"))
    assert any("2." in reply for reply in first)
    with SessionLocal() as session:
        wanted = session.get(Conversation, conv_id).captured_data["_booking_offer"]["slots"][1]

    picked = _invoke(conv_id, _add_message(conv_id, answer, "wamid.atajo.pick"))

    assert any("confirm" in reply.lower() for reply in picked), picked
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment is not None and appointment.status.value == "booked"
        assert appointment.local_start.date().isoformat() == wanted["date"]
        assert appointment.local_start.strftime("%H:%M") == wanted["time"][:5]


def test_a_spoken_hour_no_slot_holds_is_not_a_selection(mock_openai_chat):
    """S5: an hour the page does not offer still leaves the decision open.

    The point of the new parser is to select, not to guess: "11:45" must not book
    the nearest slot.
    """
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.atajo.miss.ask"))
    missed = _invoke(conv_id, _add_message(conv_id, "11:45", "wamid.atajo.miss.pick"))

    assert not any("confirm" in reply.lower() for reply in missed), missed
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def _complete_capture():
    """A conversation whose capture has nothing left to ask (block C, L3)."""
    return {
        "name": "Ana", "comuna": "Ñuñoa", "address": "Calle 1",
        "equipment": "Calefont", "failure": "No enciende", "evidence": "unknown",
        "availability": "flexible", "consent": "si", "email": "ana@example.com",
    }


def _named_future_day() -> date:
    """A day these tests name explicitly: never today, always ahead.

    The first version asked for "el sábado" and seeded availability at
    `now + 2 days`, which is only Saturday when the suite runs on a Thursday. On
    2026-12-04 the merged tree failed in CI for exactly that reason: the preview
    answered "no me quedan horarios" because the seeded slot was on Sunday. The day
    is now computed, seeded and named with the same date.
    """
    return _local_today() + timedelta(days=3)


def _day_question(day: date) -> str:
    return f"¿Tienen hora el {_WEEKDAYS_ES[day.isoweekday() - 1]} {day:%d/%m}?"


def _day_morning(day: date) -> str:
    return f"el {_WEEKDAYS_ES[day.isoweekday() - 1]} en la mañana"


def _preview_text(day: date) -> str:
    """The day preview `availability_preview_day` renders for this day."""
    return (
        f"Para el {_WEEKDAYS_ES[day.isoweekday() - 1]} {day.day} tengo "
        "a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?"
    )


def _pick_text(day: date) -> str:
    """The pick prompt, whose `momento` is the first slot's own label."""
    return (
        f"Esos son los horarios que tengo para el {_WEEKDAYS_ES[day.isoweekday() - 1]} "
        f"{day:%d/%m}. ¿Cuál te acomoda?"
    )


def test_the_hours_a_preview_listed_are_not_listed_again(mock_openai_chat):
    """S3: one list per decision, not the same three hours twice in a row.

    Measured (production message 871): the preview answers "Para el sábado 5 tengo
    a las 09:00, 09:30 y 10:00. ¿Cuál te acomoda?", the customer refines with "el
    sábado en la mañana", and the next reply listed the very same three hours
    again, now numbered.
    """
    day = _named_future_day()
    conv_id, _, _, tech_id, _ = _seed_conversation(captured=_complete_capture())
    with SessionLocal() as session:
        _day_block(session, tech_id, day, hour=9, hours=3)
        session.commit()

    preview = _invoke(conv_id, _add_message(conv_id, _day_question(day), "wamid.preview.ask"))
    assert preview == [_preview_text(day)]

    refined = _invoke(
        conv_id, _add_message(conv_id, _day_morning(day), "wamid.preview.refine")
    )

    assert len(refined) == 1
    # No numbered option line; a date label such as "01/01." must not false-positive.
    assert not any(line.lstrip().startswith("1.") for line in refined[0].splitlines())
    assert "09:00" not in refined[0]
    assert "¿Cuál te acomoda?" in refined[0]
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id).captured_data["_booking_offer"]["slots"]
        assert session.query(Appointment).count() == 0


def test_the_previewed_hours_can_be_picked_right_after_the_refresh(mock_openai_chat):
    """S2+S3 end to end: preview, refinement, then the hour books the visit."""
    day = _named_future_day()
    conv_id, customer_id, _, tech_id, _ = _seed_conversation(captured=_complete_capture())
    with SessionLocal() as session:
        _day_block(session, tech_id, day, hour=9, hours=3)
        session.commit()

    _invoke(conv_id, _add_message(conv_id, _day_question(day), "wamid.preview.e2e.ask"))
    _invoke(conv_id, _add_message(conv_id, _day_morning(day), "wamid.preview.e2e.refine"))
    picked = _invoke(conv_id, _add_message(conv_id, "9:30", "wamid.preview.e2e.pick"))

    assert any("confirm" in reply.lower() for reply in picked), picked
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment is not None and appointment.status.value == "booked"
        assert appointment.local_start.strftime("%H:%M") == "09:30"


def test_a_spoken_hour_on_a_named_day_picks_that_days_slot(mock_openai_chat):
    """S1: "el <día> a las 9 y media" chooses that day's slot, not the other one.

    Two days offering the same hour make the clock alone ambiguous, and the owner
    named this shape explicitly: the day in the sentence is what separates them.
    Both days are computed, so the case holds whatever date the suite runs on.
    """
    chosen = _named_future_day()
    other = chosen + timedelta(days=2)
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        for day in (chosen, other):
            starts = datetime.combine(day, time(9, 30), tzinfo=timezone.utc)
            scheduling.add_availability(
                session, technician_id=tech_id, starts_at=starts,
                ends_at=starts + timedelta(hours=1),
            )
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.named.ask"))
    named = f"el {_WEEKDAYS_ES[chosen.isoweekday() - 1]} a las 9 y media"
    picked = _invoke(conv_id, _add_message(conv_id, named, "wamid.named.pick"))

    assert any("confirm" in reply.lower() for reply in picked), picked
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment is not None
        assert appointment.local_start.date() == chosen
        assert appointment.local_start.strftime("%H:%M") == "09:30"


# --- Promoted from the independent verification of block C (2026-12-03). The
# verifier reproduced two blockers with its own probes: any sentence carrying a
# clock booked, and a clock quoted for another day booked the day on screen.

_WEEKDAYS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


@pytest.mark.parametrize(
    "answer",
    [
        "no puedo, tengo turno a las 9 y 30",
        "¿cuánto sale a las 9:30?",
        "Calle 9 y 30",
        "el calefont hace un ruido raro a las 9:30",
        "no me sirve, vivo en calle 9 y 30",
    ],
)
def test_a_message_naming_an_offered_hour_without_choosing_it_does_not_book(
    mock_openai_chat, answer
):
    """S1/S5: mentioning a time is not choosing it.

    Each of these booked the 09:30 slot on the candidate build, including a price
    question and a street address.
    """
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.notchoice.ask"))
    replies = _invoke(conv_id, _add_message(conv_id, answer, "wamid.notchoice.pick"))

    assert not any("confirmada" in reply.lower() for reply in replies), replies
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_a_clock_quoted_for_another_day_does_not_book_the_offered_day(mock_openai_chat):
    """S2: "el lunes a las 9:30" is a Monday, not the Saturday on screen."""
    conv_id, customer_id, _, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()

    _invoke(conv_id, _add_message(conv_id, "si", "wamid.otherday.ask"))
    with SessionLocal() as session:
        shown = date.fromisoformat(
            session.get(Conversation, conv_id).captured_data["_booking_offer"]["slots"][0]["date"]
        )
    other = _WEEKDAYS_ES[((shown.isoweekday() - 1) + 2) % 7]

    replies = _invoke(
        conv_id, _add_message(conv_id, f"el {other} a las 9:30", "wamid.otherday.pick")
    )

    assert not any("confirmada" in reply.lower() for reply in replies), replies
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def _mid_capture():
    """A conversation capture is still running: the address is pending."""
    return {
        "name": "Ana", "comuna": "Ñuñoa", "equipment": "Calefont",
        "failure": "No enciende", "evidence": "unknown", "_pending": "address",
    }


def test_a_preview_mid_capture_cannot_book_before_the_address(mock_openai_chat):
    """S3 (chat-seleccion-horario): the note the preview leaves is not an offer.

    It must never let a customer book while capture still owes fields — that is why
    the preview records a note instead of `_booking_offer`.
    """
    day = _named_future_day()
    conv_id, _, _, tech_id, _ = _seed_conversation(captured=_mid_capture())
    with SessionLocal() as session:
        _day_block(session, tech_id, day, hour=9, hours=3)
        session.commit()

    _invoke(conv_id, _add_message(conv_id, _day_question(day), "wamid.mid.ask"))
    replies = _invoke(conv_id, _add_message(conv_id, "9:30", "wamid.mid.pick"))

    assert not any("confirmada" in reply.lower() for reply in replies), replies
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0
        assert not (session.get(Conversation, conv_id).captured_data or {}).get("_booking_offer")


@pytest.mark.parametrize("corruption", ["stale", "malformed", "absent", "garbage"])
def test_a_stale_or_malformed_preview_note_changes_nothing(mock_openai_chat, corruption):
    """S3: an unusable note is ignored, never a reason to reprint or to book."""
    day = _named_future_day()
    conv_id, _, _, tech_id, _ = _seed_conversation(captured=_complete_capture())
    with SessionLocal() as session:
        _day_block(session, tech_id, day, hour=9, hours=3)
        session.commit()

    preview = _invoke(conv_id, _add_message(conv_id, _day_question(day), "wamid.note.ask"))
    assert preview == [_preview_text(day)]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        captured = dict(conversation.captured_data or {})
        if corruption == "garbage":
            captured["_booking_preview"] = "garbage"
        else:
            # A new dict, never an in-place edit: SQLAlchemy does not see a nested
            # mutation as a change, and the corruption would silently not persist.
            note = dict(captured["_booking_preview"])
            if corruption == "stale":
                note["created_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
            elif corruption == "malformed":
                note["created_at"] = "not-a-date"
            else:
                note.pop("created_at", None)
            captured["_booking_preview"] = note
        conversation.captured_data = captured
        session.commit()

    refined = _invoke(conv_id, _add_message(conv_id, _day_morning(day), "wamid.note.refine"))

    assert any("1." in reply for reply in refined), refined
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_the_preview_note_is_consumed_once(mock_openai_chat):
    """S3: the pick prompt happens once per preview, then the clarification is back."""
    day = _named_future_day()
    conv_id, _, _, tech_id, _ = _seed_conversation(captured=_complete_capture())
    with SessionLocal() as session:
        _day_block(session, tech_id, day, hour=9, hours=3)
        session.commit()

    _invoke(conv_id, _add_message(conv_id, _day_question(day), "wamid.once.ask"))
    first = _invoke(conv_id, _add_message(conv_id, _day_morning(day), "wamid.once.1"))
    second = _invoke(conv_id, _add_message(conv_id, _day_morning(day), "wamid.once.2"))

    assert first == [_pick_text(day)]
    assert second == [REPLY_TEXT_DEFAULTS["booking_unclear"]]
    with SessionLocal() as session:
        assert session.query(Appointment).count() == 0


def test_assignment_offers_never_include_ineligible_or_unconfigured_technicians(migrated_db):
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = (now + timedelta(days=2)).replace(hour=9, minute=0)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        inactive = User(
            username="offer-inactive", password_hash="test",
            role=UserRole.TECNICO, active=False,
        )
        unconfigured = User(
            username="offer-unconfigured", password_hash="test",
            role=UserRole.TECNICO, active=True,
        )
        operator = User(
            username="offer-operator", password_hash="test",
            role=UserRole.OPERADOR, active=True,
        )
        configured = User(
            username="offer-configured", password_hash="test",
            role=UserRole.TECNICO, active=True,
        )
        session.add_all([inactive, unconfigured, operator, configured])
        session.flush()
        for technician in (inactive, operator, configured):
            scheduling.add_availability(
                session,
                technician_id=technician.id,
                starts_at=start,
                ends_at=start + timedelta(hours=3),
            )
        session.commit()
        configured_id = configured.id

        slots = scheduling.open_slots_for_assignment(
            session, now=now, days=3, duration_minutes=60, limit=20,
        )

    assert slots
    assert {technician_id for technician_id, _, _ in slots} == {configured_id}


def test_chat_booking_never_passes_the_manual_exception_flag(mock_openai_chat, monkeypatch):
    conv_id, customer_id, case_id, tech_id, _ = _seed_conversation()
    with SessionLocal() as session:
        _available_slot(session, tech_id, datetime.now(timezone.utc))
        session.commit()
    observed = {}
    real_book = scheduling.book

    def spy(*args, **kwargs):
        observed.update(kwargs)
        return real_book(*args, **kwargs)

    monkeypatch.setattr(scheduling, "book", spy)
    _invoke(conv_id, _add_message(conv_id, "si", "wamid.booking.exception.ask"))
    _invoke(conv_id, _add_message(conv_id, "1", "wamid.booking.exception.confirm"))

    assert observed.get("allow_unconfigured_technician", False) is False
    assert observed.get("reason") is None
    with SessionLocal() as session:
        appointment = session.scalar(select(Appointment).where(Appointment.customer_id == customer_id))
        assert appointment is not None
        assert appointment.technician_id == tech_id
        assert appointment.case_id == case_id
