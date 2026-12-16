from datetime import datetime, time, timedelta, timezone

import pytest
from zoneinfo import ZoneInfo
from uuid import uuid4

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment, AppointmentStatus, AutomationInstallation, Case, Customer,
    DomainEvent, NotificationOperation, User, UserRole,
)
from app.services.automation_installations import install, set_enabled
from app.services.recipes import get_recipe
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers


def _install(session, recipe_id="appointment_review_request", **parameters):
    installation = install(
        session, recipe_id, {"channel": "whatsapp", **parameters}, actor="test"
    )
    set_enabled(session, installation, True, actor="test")
    # Legacy tests exercise the created_at fallback used before activated_at existed.
    installation.activated_at = None
    return installation


def _appointment(session, customer, ends_at, status=AppointmentStatus.COMPLETED):
    technician = User(username=f"tech-{uuid4()}", password_hash="test", role=UserRole.TECNICO)
    case = Case(service="service", customer_id=customer.id)
    session.add_all([technician, case])
    session.flush()
    session.add(Appointment(
        service="service", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
        local_start=ends_at.replace(tzinfo=None) - timedelta(hours=1), timezone="UTC",
        starts_at=ends_at - timedelta(hours=1), ends_at=ends_at, duration_minutes=60, status=status,
    ))
    session.flush()
    return session.scalar(select(Appointment).order_by(Appointment.id.desc()))


def _customer(session, phone=None):
    customer = Customer(phone_e164=phone or "+15550000001", email="customer@example.com")
    session.add(customer)
    session.flush()
    return customer


def test_due_review_publishes_and_is_idempotent(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(session, customer, now - timedelta(days=5))
        installation = _install(session, days_after=3)
        installation.created_at = now - timedelta(days=3)
        session.flush()

        assert evaluate_time_triggers(session, now) == 1
        assert evaluate_time_triggers(session, now) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        event = events[0]
        assert (event.event_type, event.entity_type, event.dedupe_key) == (
            "appointment.review_due", "appointment", f"appointment:{appointment.id}:review"
        )
        assert event.payload["recipient"] == customer.phone_e164
        assert event.payload["customer_id"] == customer.id
        assert event.payload["appointment_id"] == appointment.id


def test_review_not_due_or_before_installation_due_time_floor(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        _appointment(session, customer, now - timedelta(days=1))
        installation = _install(session, days_after=3)
        installation.created_at = now - timedelta(days=10)
        session.flush()
        assert evaluate_time_triggers(session, now) == 0

        # Anchor predates installation, but due time is after installation.
        appointment = _appointment(session, customer, now - timedelta(days=3))
        installation.created_at = now - timedelta(days=1)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        assert session.scalar(select(DomainEvent.dedupe_key)) == f"appointment:{appointment.id}:review"

        _appointment(session, customer, now - timedelta(days=5))
        assert evaluate_time_triggers(session, now) == 1
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 1


def test_review_skips_missing_contact_and_incomplete_appointments(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session, "+15550000002")
        customer.phone_e164 = ""
        _appointment(session, customer, now - timedelta(days=5))
        _appointment(session, customer, now - timedelta(days=5), AppointmentStatus.BOOKED)
        installation = _install(session, days_after=3)
        installation.created_at = now - timedelta(days=10)
        session.flush()
        assert evaluate_time_triggers(session, now) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0


def test_maintenance_uses_latest_service_and_date_key(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        last_service = now - timedelta(days=300)
        _appointment(session, customer, last_service)
        installation = _install(session, "customer_maintenance", months=6)
        installation.created_at = now - timedelta(days=300)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        first_key = f"customer:{customer.id}:maintenance:{last_service.date().isoformat()}"
        assert session.scalar(select(DomainEvent.dedupe_key)) == first_key

        recent_customer = _customer(session, "+15550000003")
        _appointment(session, recent_customer, now - timedelta(days=10))
        assert evaluate_time_triggers(session, now) == 1
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 1

        newer = now - timedelta(days=240)
        _appointment(session, customer, newer)
        assert evaluate_time_triggers(session, now) == 1
        assert set(session.scalars(select(DomainEvent.dedupe_key))) == {
            first_key, f"customer:{customer.id}:maintenance:{newer.date().isoformat()}"
        }


def test_worker_processes_due_review_into_notification_operation(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        _appointment(session, customer, now - timedelta(days=5))
        installation = _install(session, days_after=3)
        installation.created_at = now - timedelta(days=10)
        session.commit()

    from app.ops.worker import run_cycle

    assert run_cycle() == 1
    with SessionLocal() as session:
        operation = session.scalar(select(NotificationOperation))
        assert operation.recipient == customer.phone_e164
        assert operation.content == get_recipe("appointment_review_request").content


def _schedule(session, recipe_id, **parameters):
    channel = parameters.pop("channel", "whatsapp")
    if channel == "whatsapp" and "recipient_whatsapps" not in parameters:
        parameters["recipient_whatsapps"] = ["+56900000999"]
    elif channel == "email" and "recipient_emails" not in parameters:
        parameters["recipient_emails"] = ["ops@example.com"]
    return _install(session, recipe_id, channel=channel, **parameters)


def test_daily_summary_trigger_publishes_digest_and_deduplicates(migrated_db):
    now = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        installation = _schedule(session, "admin_daily_summary", time="11:00")
        installation.created_at = datetime(2026, 10, 9, tzinfo=timezone.utc)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        assert evaluate_time_triggers(session, now) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_daily_summary:2026-10-10:+56900000999"
        assert events[0].payload["content"]


def test_daily_summary_not_due_yet(migrated_db):
    now = datetime(2026, 10, 10, 9, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        installation = _schedule(session, "admin_daily_summary", time="11:00")
        installation.created_at = datetime(2026, 10, 9, tzinfo=timezone.utc)
        session.flush()
        assert evaluate_time_triggers(session, now) == 0


def test_weekly_summary_uses_iso_week_dedupe_key(migrated_db):
    now = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    iso = now.isocalendar()
    with SessionLocal() as session:
        installation = _schedule(session, "admin_weekly_summary", weekday=6, time="11:00")
        installation.created_at = datetime(2026, 10, 9, tzinfo=timezone.utc)
        session.flush()
        assert evaluate_time_triggers(session, now) == 1
        event = session.scalar(select(DomainEvent))
        assert event.dedupe_key == f"schedule:admin_weekly_summary:W{iso.year}-{iso.week:02d}:+56900000999"


def test_daily_summary_resolves_fall_back_fold_to_earlier_occurrence(migrated_db):
    # Santiago repeats 2026-04-04 23:00-23:59 when DST ends.
    # Local 23:30 occurs first at 2026-04-05 02:30 UTC (UTC-3) and again at 03:30 UTC (UTC-4).
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = _schedule(session, "admin_daily_summary", time="23:30")
        installation.created_at = datetime(2026, 4, 4, 0, 0, tzinfo=timezone.utc)
        session.flush()

        # 02:29 UTC = 2026-04-04 23:29 local (fold=0): before the earlier due instant.
        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 2, 29, tzinfo=timezone.utc)) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0

        # 03:15 UTC = 2026-04-04 23:15 local (fold=1): wall clock is before 23:30,
        # but the earlier due instant (02:30 UTC) has already passed, so it fires.
        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 3, 15, tzinfo=timezone.utc)) == 1
        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 3, 45, tzinfo=timezone.utc)) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_daily_summary:2026-04-04:+56900000999"


def test_daily_summary_resolves_spring_forward_gap_to_first_valid_instant(migrated_db):
    # Santiago jumps 2026-09-06 00:00 -> 01:00, so local 00:30 does not exist.
    # The first valid local instant after the gap is 01:00 = 2026-09-06 04:00 UTC.
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = _schedule(session, "admin_daily_summary", time="00:30")
        installation.created_at = datetime(2026, 9, 6, 0, 0, tzinfo=timezone.utc)
        session.flush()

        # 03:59:59 UTC is 2026-09-05 23:59:59 local; the previous day's due instant
        # predates installation.created_at, so nothing fires before the gap resolves.
        assert evaluate_time_triggers(
            session, datetime(2026, 9, 6, 3, 59, 59, tzinfo=timezone.utc)
        ) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0

        assert evaluate_time_triggers(session, datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)) == 1
        assert evaluate_time_triggers(session, datetime(2026, 9, 6, 4, 5, tzinfo=timezone.utc)) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_daily_summary:2026-09-06:+56900000999"


def test_gap_due_instant_uses_resolved_utc_for_installation_floor(migrated_db):
    # Due for local 2026-09-06 00:30 resolves to 04:00 UTC (first valid instant
    # after the gap), not the 04:30 UTC implied by a naive fold=0 attach.
    # An installation created at 04:15 UTC must therefore skip that day's summary.
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = _schedule(session, "admin_daily_summary", time="00:30")
        installation.created_at = datetime(2026, 9, 6, 4, 15, tzinfo=timezone.utc)
        session.flush()

        assert evaluate_time_triggers(session, datetime(2026, 9, 6, 4, 15, tzinfo=timezone.utc)) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0


def test_weekly_summary_resolves_fall_back_fold_to_earlier_occurrence(migrated_db):
    # 2026-04-04 is Saturday (ISO weekday 6); local 23:30 occurs twice.
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = _schedule(session, "admin_weekly_summary", weekday=6, time="23:30")
        installation.created_at = datetime(2026, 4, 4, 0, 0, tzinfo=timezone.utc)
        session.flush()

        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 2, 29, tzinfo=timezone.utc)) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0

        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 3, 15, tzinfo=timezone.utc)) == 1
        assert evaluate_time_triggers(session, datetime(2026, 4, 5, 3, 45, tzinfo=timezone.utc)) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_weekly_summary:W2026-14:+56900000999"


def test_weekly_summary_resolves_spring_forward_gap_to_first_valid_instant(migrated_db):
    # 2026-09-06 is Sunday (ISO weekday 7); local 00:30 does not exist.
    # Before the gap, local date 2026-09-05 maps to the upcoming Sunday due instant.
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = _schedule(session, "admin_weekly_summary", weekday=7, time="00:30")
        installation.created_at = datetime(2026, 9, 5, 0, 0, tzinfo=timezone.utc)
        session.flush()

        assert evaluate_time_triggers(
            session, datetime(2026, 9, 6, 3, 59, 59, tzinfo=timezone.utc)
        ) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0

        assert evaluate_time_triggers(session, datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)) == 1
        assert evaluate_time_triggers(session, datetime(2026, 9, 6, 4, 5, tzinfo=timezone.utc)) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_weekly_summary:W2026-36:+56900000999"


def _due_time(now: datetime) -> str:
    """The HH:MM to store so the trigger is already due at `now`.

    The due instant is rebuilt from TODAY's date plus the stored time
    (`app/services/time_triggers.py:132`), so a time taken from one minute before
    midnight would only become due almost 24 hours later. Measured: this test
    failed in CI whenever it ran inside 00:00:00-00:00:59 UTC (2026-10-23T00:00:40Z).
    """
    scheduled = now - timedelta(minutes=1)
    if scheduled.date() != now.date():
        scheduled = now
    return scheduled.strftime("%H:%M")


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 10, 11, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 11, 0, 0, 40, tzinfo=timezone.utc),
        datetime(2026, 10, 11, 0, 0, 59, tzinfo=timezone.utc),
        datetime(2026, 10, 11, 12, 34, 56, tzinfo=timezone.utc),
        datetime(2026, 10, 11, 23, 59, 30, tzinfo=timezone.utc),
    ],
)
def test_the_scheduled_time_is_always_already_due_today(now):
    """The midnight boundary is the bug this helper exists to avoid."""
    hour, minute = map(int, _due_time(now).split(":"))
    due = datetime.combine(now.date(), time(hour, minute), tzinfo=timezone.utc)
    assert due <= now


def test_worker_processes_daily_summary_for_admin(migrated_db):
    from app.ops.daily_summary import build_digest
    from app.ops.worker import run_cycle

    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+15550000000")
        set_setting(session, "hours.timezone", "UTC")
        now = datetime.now(timezone.utc)
        installation = _schedule(
            session, "admin_daily_summary", time=_due_time(now),
            recipient_whatsapps=["+56955559900"],
        )
        installation.created_at = now - timedelta(days=1)
        session.commit()
        expected = build_digest(session, period="daily", now=now)

    assert run_cycle() == 1
    with SessionLocal() as session:
        operation = session.scalar(select(NotificationOperation))
        assert operation.content == expected
        assert operation.recipient == "+56955559900"


def test_invalid_installation_does_not_block_other_due_triggers(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        session.add(AutomationInstallation(
            recipe_id="admin_daily_summary", parameters={"channel": "invalid", "time": "25:00"},
            enabled=True, created_by="test",
        ))
        customer = _customer(session)
        _appointment(session, customer, now - timedelta(days=5))
        installation = _install(session, days_after=3)
        installation.created_at = now - timedelta(days=10)
        session.flush()

        assert evaluate_time_triggers(session, now) == 1
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 1
