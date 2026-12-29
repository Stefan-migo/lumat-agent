from datetime import date, datetime, time, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Case, Customer, PanelNotification, User, UserRole
from app.services import scheduling


def _appointment(session, admin_id, suffix):
    customer = Customer(phone_e164=f"+56907410{suffix:04d}", name="Cliente", consent_status=True)
    session.add(customer)
    session.flush()
    case = Case(customer_id=customer.id, service="calefont", status="open")
    session.add(case)
    session.flush()
    # F3 U5 (S4): the admin remains the notification audience; the visit is
    # assigned to an active configured TECNICO.
    technician = User(
        username=f"visits-event-tech-{suffix}",
        password_hash="unused",
        role=UserRole.TECNICO,
        active=True,
    )
    session.add(technician)
    session.flush()
    scheduling.add_availability(
        session,
        technician_id=technician.id,
        starts_at=datetime(2032, 1, 1, tzinfo=timezone.utc),
        ends_at=datetime(2032, 2, 1, tzinfo=timezone.utc),
    )
    return scheduling.book(
        session,
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_date=date(2032, 1, 10 + suffix),
        local_time=time(10),
        timezone_name="America/Santiago",
        duration_minutes=60,
        actor="panel",
    )


def test_visit_producers_assign_each_stable_event(make_user):
    admin_id = make_user("visits-event-admin", "visits-event-pass", role="admin")
    with SessionLocal() as session:
        booked = _appointment(session, admin_id, 1)
        cancelled = _appointment(session, admin_id, 2)
        no_show = _appointment(session, admin_id, 3)
        rescheduled = _appointment(session, admin_id, 4)
        scheduling.cancel(session, cancelled, actor="admin")
        scheduling.close(session, no_show, outcome=scheduling.AppointmentStatus.NO_SHOW, actor="admin")
        scheduling.reschedule(
            session, rescheduled, local_date=date(2032, 1, 25), local_time=time(11),
            timezone_name="America/Santiago", duration_minutes=60,
            technician_id=rescheduled.technician_id, actor="admin",
        )
        session.commit()
        event_by_title = {
            row.title: row.event
            for row in session.scalars(select(PanelNotification).where(PanelNotification.user_id == admin_id)).all()
        }
        assert event_by_title == {
            "Nueva visita agendada": "visits.booked",
            "Visita cancelada": "visits.cancelled",
            "Visita no realizada": "visits.no_show",
            "Visita reagendada": "visits.rescheduled",
        }
