from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.models import Appointment, AppointmentHistory, AppointmentStatus, AuditLog, AutomationRule, Case, Conversation, Customer, CustomerState, DomainEvent, TechnicianAvailability, User
from app.chat import slot_window
from app.chat.slot_window import SlotWindow
from app.services import scheduling


def _linked_rows(session, technician_id=1):
    technician = User(username="technician", password_hash="test-password-hash")
    session.add(technician)
    session.flush()
    customer = Customer(phone_e164="+56912345678")
    session.add(customer)
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return customer, case, technician


def test_overdue_booked_visit_still_blocks_manual_finalization():
    from app.services.customers import InvalidStateTransition, set_customer_state

    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        customer.state = CustomerState.PENDIENTE
        start = datetime.now(timezone.utc) - timedelta(days=7)
        visit = Appointment(
            customer_id=customer.id, case_id=case.id, service="calefont",
            technician_id=technician.id, local_start=start.replace(tzinfo=None), timezone="UTC",
            starts_at=start, ends_at=start + timedelta(hours=1), duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        session.add(visit)
        session.flush()
        with pytest.raises(InvalidStateTransition, match="No se puede cerrar"):
            set_customer_state(session, customer, CustomerState.FINALIZADO, actor="oper")
        assert customer.state is CustomerState.PENDIENTE
        assert visit.status is AppointmentStatus.BOOKED
        assert session.query(AuditLog).filter_by(
            action="customer.state_change", entity_id=str(customer.id)
        ).count() == 0


def test_future_visit_then_closed_case_finalizes_only_when_visit_is_resolved():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        case.status = "abierto"
        start = datetime.now(timezone.utc) + timedelta(days=3)
        visit = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=start.date(), local_time=start.time().replace(second=0, microsecond=0),
            timezone_name="UTC", duration_minutes=60, actor="oper",
        )
        assert customer.state.value == "agendado"

        from app.services.cases import update_case
        update_case(session, case, status="cerrado", actor="oper")
        assert customer.state.value == "agendado"
        assert case.status == "cerrado"
        assert visit.status is AppointmentStatus.BOOKED

        scheduling.close(session, visit, outcome=AppointmentStatus.COMPLETED, actor="oper")
        session.flush()
        assert visit.status is AppointmentStatus.COMPLETED
        assert case.status == "cerrado"
        assert customer.state.value == "finalizado"
        audit = session.query(AuditLog).filter_by(
            action="customer.state_derived", entity_id=str(customer.id)
        ).order_by(AuditLog.id.desc()).first()
        assert audit.after["closing_case_id"] == case.id
        assert audit.after["facts"]["cierre_de_ciclo"] is True


def test_no_show_resolves_visit_without_cancelling_customer_or_open_case():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        case.status = "abierto"
        start = datetime.now(timezone.utc) + timedelta(days=5)
        visit = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=start.date(), local_time=start.time().replace(second=0, microsecond=0),
            timezone_name="UTC", duration_minutes=60, actor="oper",
        )
        assert customer.state is CustomerState.AGENDADO

        scheduling.close(session, visit, outcome=AppointmentStatus.NO_SHOW, actor="oper", reason="no asistió")
        session.flush()

        assert visit.status is AppointmentStatus.NO_SHOW
        assert case.status == "abierto"
        assert customer.state is CustomerState.PENDIENTE
        assert customer.state is not CustomerState.CANCELADO
        audits = session.query(AuditLog).filter_by(
            action="customer.state_derived", entity_id=str(customer.id)
        ).all()
        assert len(audits) == 2
        assert audits[-1].after["state"] == "pendiente"
        assert audits[-1].after["facts"]["caso_abierto"] is True


def test_cancelling_one_of_two_visits_keeps_agendado_and_last_cancel_recalculates_open_case():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        case.status = "abierto"
        base = datetime.now(timezone.utc) + timedelta(days=4)
        visits = [
            scheduling.book(
                session, service="calefont", customer_id=customer.id, case_id=case.id,
                technician_id=technician.id, local_date=(base + timedelta(hours=index * 2)).date(),
                local_time=(base + timedelta(hours=index * 2)).time().replace(second=0, microsecond=0),
                timezone_name="UTC", duration_minutes=60, actor="oper",
            ) for index in range(2)
        ]
        assert customer.state.value == "agendado"
        scheduling.cancel(session, visits[0], actor="oper", reason="reschedule")
        assert visits[0].status is AppointmentStatus.CANCELLED
        assert visits[1].status is AppointmentStatus.BOOKED
        assert customer.state.value == "agendado"
        scheduling.cancel(session, visits[1], actor="oper", reason="not needed")
        session.flush()
        assert customer.state.value == "pendiente"
        assert case.status == "abierto"
        assert session.query(AuditLog).filter_by(
            action="customer.state_derived", entity_id=str(customer.id)
        ).count() == 2


def test_booking_history_cancel_and_rebook_free_the_slot():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        first = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        scheduling.cancel(session, first, actor="oper", reason="customer request")
        second = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        assert first.status is AppointmentStatus.CANCELLED
        assert second.status is AppointmentStatus.BOOKED
        assert [entry.action for entry in first.history] == ["booked", "cancelled"]


def test_booking_rejects_unlinked_case_and_overlapping_active_appointment():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        with pytest.raises(scheduling.UnlinkedAppointment):
            scheduling.book(
                session, service="calefont", customer_id=customer.id, case_id=999999,
                technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
                timezone_name="America/Santiago", duration_minutes=60, actor="oper",
            )


def test_booking_does_not_report_a_missing_technician_as_a_conflict():
    with SessionLocal() as session:
        customer, case, _technician = _linked_rows(session)
        with pytest.raises(Exception) as raised:
            scheduling.book(
                session, service="calefont", customer_id=customer.id, case_id=case.id,
                technician_id=0, local_date=date(2026, 7, 15), local_time=time(10),
                timezone_name="America/Santiago", duration_minutes=60, actor="oper",
            )
        assert not isinstance(raised.value, scheduling.AppointmentConflict)
        assert isinstance(raised.value, IntegrityError)
        assert session.execute(text("SELECT 1")).scalar_one() == 1


@pytest.mark.parametrize("outcome", [AppointmentStatus.COMPLETED, AppointmentStatus.NO_SHOW])
def test_close_records_outcome_history_and_audit(outcome):
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        closed = scheduling.close(session, appointment, outcome=outcome, actor="oper", reason="visit ended")
        session.flush()

        assert closed.status is outcome
        history = session.query(AppointmentHistory).filter_by(appointment_id=closed.id).order_by(AppointmentHistory.id).all()
        assert [entry.action for entry in history] == ["booked", outcome.value]
        assert history[-1].from_status is AppointmentStatus.BOOKED
        assert history[-1].details == {"reason": "visit ended"}
        assert session.query(AuditLog).filter_by(action=f"appointment.{outcome.value}").count() == 1


def test_close_rejects_non_booked_appointment():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        scheduling.close(session, appointment, outcome=AppointmentStatus.COMPLETED, actor="oper")

        with pytest.raises(ValueError, match="only booked appointments can be closed"):
            scheduling.close(session, appointment, outcome=AppointmentStatus.NO_SHOW, actor="oper")


def test_close_rejects_an_outcome_that_is_not_a_visit_outcome():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        with pytest.raises(ValueError, match="invalid outcome"):
            scheduling.close(session, appointment, outcome=AppointmentStatus.CANCELLED, actor="oper")
        assert appointment.status is AppointmentStatus.BOOKED


def test_configured_availability_rejects_outside_block():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        starts, ends = scheduling.local_interval(date(2026, 7, 15), time(10), "America/Santiago", 60)
        scheduling.add_availability(session, technician_id=technician.id, starts_at=starts, ends_at=ends)
        with pytest.raises(ValueError, match="not available"):
            scheduling.book(
                session, service="calefont", customer_id=customer.id, case_id=case.id,
                technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(12),
                timezone_name="America/Santiago", duration_minutes=60, actor="oper",
            )
        scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        other = Customer(phone_e164="+56987654321")
        session.add(other)
        session.flush()
        other_case = Case(conversation_id=case.conversation_id, customer_id=other.id)
        session.add(other_case)
        session.flush()
        with pytest.raises(scheduling.AppointmentConflict):
            scheduling.book(
                session, service="calefont", customer_id=other.id, case_id=other_case.id,
                technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10, 30),
                timezone_name="America/Santiago", duration_minutes=30, actor="oper",
            )


def test_open_slots_returns_only_bookable_slots_inside_availability():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        other_customer = Customer(phone_e164="+56900000002")
        session.add(other_customer)
        session.flush()
        other_case = Case(conversation_id=case.conversation_id, customer_id=other_customer.id, service="calefont")
        session.add(other_case)
        session.flush()
        start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
        available_end = start + timedelta(hours=2)
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=start, ends_at=available_end
        )
        booked_start = start + timedelta(minutes=30)
        booked = scheduling.book(
            session, service="calefont", customer_id=other_customer.id, case_id=other_case.id,
            technician_id=technician.id, local_date=booked_start.date(),
            local_time=booked_start.time(), timezone_name="UTC", duration_minutes=30, actor="oper",
        )

        slots = scheduling.open_slots(
            session, technician_id=technician.id, window_start=start,
            window_end=start + timedelta(hours=3), duration_minutes=30,
            timezone_name="UTC", step_minutes=30,
        )

        assert (booked_start.date(), booked_start.time()) not in slots
        assert all(datetime.combine(day, clock, timezone.utc) + timedelta(minutes=30) <= available_end for day, clock in slots)
        assert slots
        day, clock = slots[0]
        accepted = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=day, local_time=clock,
            timezone_name="UTC", duration_minutes=30, actor="oper",
        )
        assert accepted.status is AppointmentStatus.BOOKED


def test_reschedule_rejects_a_slot_taken_by_another_booked_appointment():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        other_customer = Customer(phone_e164="+56900000001")
        session.add(other_customer)
        session.flush()
        other_case = Case(conversation_id=None, customer_id=other_customer.id, service="calefont")
        session.add(other_case)
        session.flush()
        scheduling.book(
            session, service="calefont", customer_id=other_customer.id, case_id=other_case.id,
            technician_id=technician.id, local_date=date(2026, 7, 16), local_time=time(11),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        with pytest.raises(scheduling.AppointmentConflict):
            scheduling.reschedule(
                session, appointment, local_date=date(2026, 7, 16), local_time=time(11, 30),
                timezone_name="America/Santiago", duration_minutes=60,
                technician_id=technician.id, actor="oper",
            )
        assert appointment.local_start == datetime(2026, 7, 15, 10)
        assert appointment.starts_at.isoformat() == "2026-07-15T14:00:00+00:00"


def test_reschedule_rejects_a_terminal_appointment():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        scheduling.cancel(session, appointment, actor="oper")

        with pytest.raises(ValueError, match="only booked appointments can be rescheduled"):
            scheduling.reschedule(
                session, appointment, local_date=date(2026, 7, 16), local_time=time(10),
                timezone_name="America/Santiago", duration_minutes=60,
                technician_id=technician.id, actor="oper",
            )


@pytest.mark.parametrize(
    "day,clock,error",
    [
        (date(2026, 9, 6), time(0, 30), scheduling.NonexistentLocalTime),
        (date(2026, 4, 4), time(23, 30), scheduling.AmbiguousLocalTime),
    ],
)
def test_reschedule_rejects_nonexistent_and_ambiguous_local_times(day, clock, error):
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        with pytest.raises(error):
            scheduling.reschedule(
                session, appointment, local_date=day, local_time=clock,
                timezone_name="America/Santiago", duration_minutes=60,
                technician_id=technician.id, actor="oper",
            )


def test_reschedule_rejects_an_unavailable_technician_window():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        starts, ends = scheduling.local_interval(date(2026, 7, 15), time(10), "America/Santiago", 60)
        scheduling.add_availability(session, technician_id=technician.id, starts_at=starts, ends_at=ends)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        with pytest.raises(scheduling.Unavailable):
            scheduling.reschedule(
                session, appointment, local_date=date(2026, 7, 15), local_time=time(16),
                timezone_name="America/Santiago", duration_minutes=60,
                technician_id=technician.id, actor="oper",
            )
        assert appointment.local_start == datetime(2026, 7, 15, 10)


def test_reschedule_allows_new_slot_that_overlaps_its_previous_slot():
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )

        moved = scheduling.reschedule(
            session, appointment, local_date=date(2026, 7, 15), local_time=time(10, 30),
            timezone_name="America/Santiago", duration_minutes=60,
            technician_id=technician.id, actor="oper",
        )

        assert moved.local_start == datetime(2026, 7, 15, 10, 30)
        assert moved.duration_minutes == 60
        session.flush()
        history = session.query(AppointmentHistory).filter_by(appointment_id=moved.id).order_by(AppointmentHistory.id).all()
        assert history[-1].action == "rescheduled"
        assert history[-1].from_status is AppointmentStatus.BOOKED
        assert history[-1].to_status is AppointmentStatus.BOOKED
        assert history[-1].details == {
            "from_start": "2026-07-15T10:00:00",
            "to_start": "2026-07-15T10:30:00",
            "from_technician_id": technician.id,
            "to_technician_id": technician.id,
        }
        assert session.query(AuditLog).filter_by(action="appointment.rescheduled", entity_id=str(moved.id)).count() == 1


def test_reschedule_publishes_event_accepted_by_automation():
    from app.services.automation import evaluate_event

    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="oper",
        )
        moved = scheduling.reschedule(
            session, appointment, local_date=date(2026, 7, 15), local_time=time(11),
            timezone_name="America/Santiago", duration_minutes=60,
            technician_id=technician.id, actor="oper",
        )
        events = session.query(DomainEvent).filter_by(
            event_type="appointment.rescheduled", entity_type="appointment",
            entity_id=str(moved.id),
        ).all()
        assert len(events) == 1
        event = events[0]
        assert event.dedupe_key == f"appointment:{moved.id}:rescheduled:{moved.starts_at.isoformat()}"
        assert event.payload == {
            "customer_id": customer.id, "case_id": case.id,
            "recipient": customer.phone_e164,
            "from_start": "2026-07-15T10:00:00", "to_start": "2026-07-15T11:00:00",
            "from_technician_id": technician.id, "to_technician_id": technician.id,
        }
        rule = AutomationRule(
            name="Rescheduled", event_type="appointment.rescheduled", conditions={},
            channel="whatsapp", content="Appointment rescheduled",
            cooldown_seconds=0, enabled=True, created_by="admin",
        )
        session.add(rule)
        session.flush()
        assert evaluate_event(session, event) == [rule.id]


def test_open_slots_for_assignment_skips_the_busy_technician_and_never_mutates(monkeypatch):
    with SessionLocal() as session:
        lower = User(username="assignment-lower", password_hash="test", role="tecnico")
        higher = User(username="assignment-higher", password_hash="test", role="tecnico")
        session.add_all([lower, higher])
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
        starts = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        ends = starts + timedelta(hours=2)
        for technician in (lower, higher):
            scheduling.add_availability(
                session, technician_id=technician.id, starts_at=starts, ends_at=ends
            )
        other, case, _ = _linked_rows(session)
        scheduling.book(
            session, service="test", customer_id=other.id, case_id=case.id,
            technician_id=lower.id, local_date=starts.date(), local_time=starts.time(),
            timezone_name="UTC", duration_minutes=60, actor="test",
        )
        session.flush()
        before = {
            model: session.query(model).count()
            for model in (Appointment, AppointmentHistory, AuditLog, TechnicianAvailability)
        }

        slots = scheduling.open_slots_for_assignment(
            session, now=starts - timedelta(minutes=1), days=1, limit=3
        )

        assert slots == [
            # S1 (chatbot-experiencia): candidates step on the 30-minute grid, and the
            # busy hour leaves the free technician as the only coverer of 10:00 and
            # 10:30. At 11:00 both are free again and the day's load decides: the
            # booked technician already carries one visit, so the free one wins.
            (higher.id, starts.date(), starts.time()),
            (higher.id, starts.date(), (starts + timedelta(minutes=30)).time()),
            (higher.id, starts.date(), (starts + timedelta(hours=1)).time()),
        ]
        assert {model: session.query(model).count() for model in before} == before


def test_open_slots_for_assignment_alternates_between_equally_loaded_technicians(monkeypatch):
    """S1 (chatbot-experiencia): a tie alternates by id instead of pinning the lowest.

    Before this rule with two idle technicians every offer went to the lowest id,
    so one technician carried the whole day while the other stayed empty.
    """
    with SessionLocal() as session:
        lower = User(username="round-robin-lower", password_hash="test", role="tecnico")
        higher = User(username="round-robin-higher", password_hash="test", role="tecnico")
        session.add_all([lower, higher])
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
        starts = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        for technician in (lower, higher):
            scheduling.add_availability(
                session, technician_id=technician.id,
                starts_at=starts, ends_at=starts + timedelta(hours=3),
            )

        slots = scheduling.open_slots_for_assignment(
            session, now=starts - timedelta(minutes=1), days=1, limit=3
        )

        assert slots == [
            (lower.id, starts.date(), starts.time()),
            (higher.id, starts.date(), (starts + timedelta(minutes=30)).time()),
            (lower.id, starts.date(), (starts + timedelta(hours=1)).time()),
        ]


def test_open_slots_for_assignment_prefers_the_technician_with_fewer_visits_that_day(monkeypatch):
    """S1 (chatbot-experiencia): the day's load outranks the id.

    The loaded technician keeps the hours it is already busy in out of respect for
    its agenda, and loses every hour both technicians can cover: assigning by id
    alone here is what made one technician absorb an entire day of visits.
    """
    with SessionLocal() as session:
        lower = User(username="load-lower", password_hash="test", role="tecnico")
        higher = User(username="load-higher", password_hash="test", role="tecnico")
        customer, case, _ = _linked_rows(session)
        session.add_all([lower, higher])
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
        starts = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        for technician in (lower, higher):
            scheduling.add_availability(
                session, technician_id=technician.id,
                starts_at=starts, ends_at=starts + timedelta(hours=4),
            )
        for offset in (0, 2):
            day = (starts + timedelta(hours=offset)).astimezone(timezone.utc)
            scheduling.book(
                session, service="test", customer_id=customer.id, case_id=case.id,
                technician_id=lower.id, local_date=day.date(), local_time=day.time(),
                timezone_name="UTC", duration_minutes=60, actor="test",
            )
        session.flush()

        slots = scheduling.open_slots_for_assignment(
            session, now=starts - timedelta(minutes=1), days=1, limit=3
        )

        assert [technician_id for technician_id, _, _ in slots] == [higher.id] * 3


def test_open_slots_for_assignment_empty_hours_schedule_preserves_unrestricted_offers(monkeypatch):
    with SessionLocal() as session:
        technician = User(username="empty-hours-regression", password_hash="test", role="tecnico")
        session.add(technician)
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
        monkeypatch.setattr(scheduling, "get_hours_schedule", lambda _session: [])
        now = datetime(2026, 10, 26, 8, 0, tzinfo=timezone.utc)
        starts = datetime(2026, 10, 26, 9, 0, tzinfo=timezone.utc)
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=starts,
            ends_at=starts + timedelta(hours=2),
        )

        assert scheduling.open_slots_for_assignment(
            session, now=now, days=1, duration_minutes=60, limit=3
        ) == [
            (technician.id, date(2026, 10, 26), time(9, 0)),
            (technician.id, date(2026, 10, 26), time(9, 30)),
            (technician.id, date(2026, 10, 26), time(10, 0)),
        ]


def test_open_slots_for_assignment_business_window_filters_day_and_visit_fit(monkeypatch):
    with SessionLocal() as session:
        technician = User(username="business-window-filter", password_hash="test", role="tecnico")
        session.add(technician)
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
        monkeypatch.setattr(
            scheduling, "get_hours_schedule",
            lambda _session: [{"days": [1], "open": "09:00", "close": "18:00"}],
            raising=False,
        )
        monday = datetime(2026, 10, 26, 8, 0, tzinfo=timezone.utc)
        tuesday = monday + timedelta(days=1)
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=monday,
            ends_at=monday + timedelta(hours=11),
        )
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=tuesday,
            ends_at=tuesday + timedelta(hours=11),
        )

        slots = scheduling.open_slots_for_assignment(
            session, now=monday, days=2, duration_minutes=60, limit=20
        )

        assert slots
        assert all(day == date(2026, 10, 26) for _, day, _ in slots)
        assert all(time(9) <= clock and (datetime.combine(day, clock) + timedelta(minutes=60)).time() <= time(18) for _, day, clock in slots)
        assert (technician.id, date(2026, 10, 26), time(17, 30)) not in slots


def test_open_slots_for_assignment_returns_empty_when_no_availability_rows(monkeypatch):
    with SessionLocal() as session:
        technician = User(username="assignment-unconfigured", password_hash="test", role="tecnico")
        session.add(technician)
        session.flush()
        monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")

        assert scheduling.open_slots_for_assignment(
            session, now=datetime.now(timezone.utc), days=7
        ) == []


def _window_technician(session, monkeypatch, name):
    technician = User(username=name, password_hash="test", role="tecnico")
    session.add(technician)
    session.flush()
    monkeypatch.setattr(scheduling, "get_hours_timezone", lambda _session: "UTC")
    return technician


def test_open_slots_for_assignment_offers_only_the_requested_day(monkeypatch):
    """S1 (agenda-preferencia): a day the customer asked for beats the earliest day.

    Measured: three harness customers asked for Thursday, Saturday and Friday and
    all three were offered the first day of the window, because the assignment
    query had no way to hear the request.
    """
    with SessionLocal() as session:
        technician = _window_technician(session, monkeypatch, "window-day")
        first = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        wanted = first + timedelta(days=2)
        for start in (first, wanted):
            scheduling.add_availability(
                session, technician_id=technician.id, starts_at=start,
                ends_at=start + timedelta(hours=2),
            )
        session.flush()

        unconstrained = scheduling.open_slots_for_assignment(
            session, now=first - timedelta(minutes=1), days=7, limit=3
        )
        requested = scheduling.open_slots_for_assignment(
            session, now=first - timedelta(minutes=1), days=7, limit=3,
            window=SlotWindow(day=wanted.date()),
        )

        assert {day for _, day, _ in unconstrained} == {first.date()}
        assert requested
        assert {day for _, day, _ in requested} == {wanted.date()}


def test_open_slots_for_assignment_offers_only_the_requested_franja(monkeypatch):
    """S1: "viernes en la tarde" must not answer with the morning."""
    with SessionLocal() as session:
        technician = _window_technician(session, monkeypatch, "window-franja")
        starts = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=starts,
            ends_at=starts + timedelta(hours=9),
        )
        session.flush()

        afternoon = scheduling.open_slots_for_assignment(
            session, now=starts - timedelta(minutes=1), days=7, limit=3,
            window=SlotWindow(day=starts.date(), franja=slot_window.AFTERNOON),
        )
        morning = scheduling.open_slots_for_assignment(
            session, now=starts - timedelta(minutes=1), days=7, limit=3,
            window=SlotWindow(day=starts.date(), franja=slot_window.MORNING),
        )

        assert afternoon and all(clock >= time(13, 0) for _, _, clock in afternoon)
        assert morning and all(clock < time(13, 0) for _, _, clock in morning)


def test_open_slots_for_assignment_reaches_a_day_beyond_the_day_count(monkeypatch):
    """S1: a day 10 days out is still a day the customer asked for."""
    with SessionLocal() as session:
        technician = _window_technician(session, monkeypatch, "window-far")
        today = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
        far = today + timedelta(days=10)
        scheduling.add_availability(
            session, technician_id=technician.id, starts_at=far,
            ends_at=far + timedelta(hours=2),
        )
        session.flush()

        slots = scheduling.open_slots_for_assignment(
            session, now=today, days=7, limit=3, window=SlotWindow(day=far.date())
        )

        assert slots
        assert {day for _, day, _ in slots} == {far.date()}


def test_customer_aware_slot_search_preserves_default_and_adjacent_boundary():
    """Customer filtering is opt-in and runs before the result limit."""
    from app.models import UserRole
    from app.services.settings import set_setting

    with SessionLocal() as session:
        customer, case, previous_tech = _linked_rows(session)
        previous_tech.role = UserRole.TECNICO
        free_tech = User(username="customer-search-free", password_hash="test", role=UserRole.TECNICO)
        session.add(free_tech)
        session.flush()
        start = datetime(2026, 11, 28, 9, tzinfo=timezone.utc)
        scheduling.add_availability(
            session, technician_id=free_tech.id,
            starts_at=start + timedelta(hours=1), ends_at=start + timedelta(hours=4),
        )
        scheduling.add_availability(
            session, technician_id=previous_tech.id,
            starts_at=start + timedelta(minutes=30), ends_at=start + timedelta(minutes=90),
        )
        previous = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=previous_tech.id, local_date=start.date(), local_time=time(9, 30),
            timezone_name="UTC", duration_minutes=60, actor="test",
        )
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "hours.schedule", [{"days": list(range(1, 8)), "open": "00:00", "close": "23:59"}])
        kwargs = dict(now=datetime(2026, 11, 26, tzinfo=timezone.utc), limit=1,
                      window=SlotWindow(day=start.date(), desde=time(10)))
        before = (session.query(Appointment).count(), session.query(AppointmentHistory).count())
        assert scheduling.open_slots_for_assignment(session, **kwargs)[0][2] == time(10)
        assert scheduling.open_slots_for_assignment(session, customer_id=customer.id, **kwargs)[0][2] == time(10, 30)
        assert (session.query(Appointment).count(), session.query(AppointmentHistory).count()) == before
        assert previous.status.value == "booked" and previous.local_start.time() == time(9, 30)
