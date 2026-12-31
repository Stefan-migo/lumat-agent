"""T2 RED/GREEN coverage — last activation eligibility and occurrence dedupe.

Covers S3, S4, S6, S7, S14, S15, S16, S17.
"""

from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    Case,
    Conversation,
    Customer,
    DomainEvent,
    NotificationOperation,
    User,
    UserRole,
)
from app.services import notifications, scheduling
from app.services.automation import evaluate_event
from app.services.automation_installations import install, set_enabled, uninstall
from app.services.events import publish_event
from app.services.recipes import get_recipe
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers


def _customer(session):
    suffix = uuid4().int % 10**8
    customer = Customer(phone_e164=f"+569{suffix:08d}", email=f"t2-{suffix}@example.com")
    session.add(customer)
    session.flush()
    return customer


def _linked_rows(session):
    suffix = uuid4().hex[:10]
    technician = User(username=f"t2-tech-{suffix}", password_hash="x", role=UserRole.TECNICO)
    customer = Customer(phone_e164=f"+569{uuid4().int % 10**8:08d}", email=f"t2-{suffix}@example.com")
    session.add_all([technician, customer])
    session.flush()
    # F3 U5 (S4): bookings and reschedules require configured availability.
    scheduling.add_availability(
        session,
        technician_id=technician.id,
        starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
    )
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(conversation_id=conversation.id, customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return customer, case, technician


def _completed_appointment(session, customer, ends_at):
    suffix = uuid4().hex[:10]
    technician = User(username=f"t2-tech-{suffix}", password_hash="x", role=UserRole.TECNICO)
    case = Case(customer_id=customer.id, service="service")
    session.add_all([technician, case])
    session.flush()
    appointment = Appointment(
        service="service", customer_id=customer.id, case_id=case.id, technician_id=technician.id,
        local_start=ends_at.replace(tzinfo=None) - timedelta(hours=1), timezone="UTC",
        starts_at=ends_at - timedelta(hours=1), ends_at=ends_at, duration_minutes=60,
        status=AppointmentStatus.COMPLETED,
    )
    session.add(appointment)
    session.flush()
    return appointment


def _install_reminder(session, activated_at):
    installation = install(session, "appointment_reminder", {"channel": "whatsapp"}, actor="test")
    set_enabled(session, installation, True, actor="test")
    installation.activated_at = activated_at
    session.flush()
    return installation


def _booked_visit(session, *, starts_at, created_at=None):
    customer, case, technician = _linked_rows(session)
    appointment = scheduling.book(
        session, service="calefont", customer_id=customer.id, case_id=case.id,
        technician_id=technician.id, local_date=starts_at.date(),
        local_time=starts_at.timetz().replace(tzinfo=None),
        timezone_name="UTC", duration_minutes=60, actor="test",
    )
    if created_at is not None:
        appointment.created_at = created_at
    session.flush()
    return appointment, customer, technician


def _pending_reminder_operation(session, appointment):
    assert evaluate_time_triggers(session, appointment.starts_at - timedelta(hours=20)) == 1
    event = session.scalar(select(DomainEvent).where(
        DomainEvent.event_type == "appointment.reminder_due",
        DomainEvent.entity_id == str(appointment.id),
        DomainEvent.dedupe_key == f"appointment:{appointment.id}:reminder:{appointment.starts_at.isoformat()}",
    ))
    assert event is not None
    assert evaluate_event(session, event) != []
    operation = session.scalar(select(NotificationOperation).where(
        NotificationOperation.event_id == event.id,
        NotificationOperation.status == "pending",
    ))
    assert operation is not None
    return event, operation


def _unrelated_operations(session, appointment, reminder_event):
    booked_event = session.scalar(select(DomainEvent).where(
        DomainEvent.event_type == "appointment.booked",
        DomainEvent.entity_id == str(appointment.id),
    ))
    assert booked_event is not None
    unrelated = notifications.create_operation(
        session,
        recipient="+56900000099",
        channel="whatsapp",
        content="confirmation",
        source_entity="appointment",
        source_id=str(appointment.id),
        idempotency_key=f"test:unrelated:{appointment.id}",
        event_id=booked_event.id,
        status="pending",
    )
    sending = notifications.create_operation(
        session,
        recipient="+56900000098",
        channel="whatsapp",
        content="reminder already in flight",
        source_entity="appointment",
        source_id=str(appointment.id),
        idempotency_key=f"test:sending:{appointment.id}",
        event_id=reminder_event.id,
        status="sending",
    )
    return unrelated, sending


# 1 — historical evaluation burst (S3/S4/S14/S12)


def test_historical_review_burst_worker_tick_creates_no_review_operations(migrated_db):
    from app.ops.worker import run_cycle

    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        for index in range(13):
            _completed_appointment(
                session, customer, now - timedelta(days=8) - timedelta(hours=index)
            )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="test",
        )
        installation.created_at = now - timedelta(days=30)
        set_enabled(session, installation, True, actor="test")
        session.commit()

    assert run_cycle() == 0
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(DomainEvent).where(
            DomainEvent.event_type == "appointment.review_due"
        )) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0


def test_historical_review_due_before_activation_emits_nothing_and_post_activation_visit_once(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        _completed_appointment(session, customer, now - timedelta(days=5))
        _completed_appointment(session, customer, now - timedelta(days=6))
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="test",
        )
        installation.created_at = now - timedelta(days=10)
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(days=1)
        session.flush()
        eligible = _completed_appointment(
            session, customer, now - timedelta(days=3, hours=12)
        )

        assert evaluate_time_triggers(session, now) == 1
        events = session.scalars(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.review_due"
        )).all()
        assert [event.entity_id for event in events] == [str(eligible.id)]
        assert events[0].dedupe_key == f"appointment:{eligible.id}:review"
        assert evaluate_event(session, events[0]) != []
        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.source_id for operation in operations] == [str(eligible.id)]


def test_maintenance_due_before_activation_emits_nothing(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        _completed_appointment(session, customer, now - timedelta(days=300))
        installation = install(
            session, "customer_maintenance",
            {"channel": "whatsapp", "months": 6}, actor="test",
        )
        installation.created_at = now - timedelta(days=300)
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(days=1)
        session.flush()

        assert evaluate_time_triggers(session, now) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0


# 2 — retroactive weekly summary (S3/S4)


def test_weekly_summary_does_not_fire_retroactively_after_friday_activation(migrated_db):
    # Friday 2026-12-04 12:00 America/Santiago = 15:00 UTC.
    friday = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    # Following Monday 2026-12-07 07:30 America/Santiago = 10:30 UTC.
    monday = datetime(2026, 12, 7, 10, 30, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "America/Santiago")
        installation = install(
            session, "admin_weekly_summary",
            {"channel": "email", "weekday": 1, "time": "07:00", "recipient_emails": ["ops@example.com"]},
            actor="test",
        )
        installation.created_at = friday - timedelta(days=20)
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = friday
        session.flush()

        assert friday.astimezone(ZoneInfo("America/Santiago")).isoweekday() == 5
        assert evaluate_time_triggers(session, friday) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0

        assert evaluate_time_triggers(session, monday) == 1
        events = session.scalars(select(DomainEvent)).all()
        assert len(events) == 1
        iso = date(2026, 12, 7).isocalendar()
        assert events[0].dedupe_key == f"schedule:admin_weekly_summary:W{iso.year}-{iso.week:02d}:ops@example.com"

        assert evaluate_time_triggers(session, monday) == 1
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 1


def test_daily_summary_does_not_fire_retroactively_after_due_time(migrated_db):
    now = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = install(
            session, "admin_daily_summary",
            {"channel": "email", "time": "11:00", "recipient_emails": ["ops@example.com"]},
            actor="test",
        )
        installation.created_at = datetime(2026, 10, 9, tzinfo=timezone.utc)
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now
        session.flush()

        assert evaluate_time_triggers(session, now) == 0
        assert session.scalar(select(func.count()).select_from(DomainEvent)) == 0


# 3 — event during pause / before activation (S17)


def test_event_while_disabled_records_skipped_disabled_and_never_fires_after_enable(migrated_db):
    from app.ops.worker import run_cycle

    with SessionLocal() as session:
        installation = install(
            session, "appointment_cancellation", {"channel": "whatsapp"}, actor="test"
        )
        assert installation.enabled is False
        event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="paused-1",
            payload={"recipient": "+56900000011", "reason": "paused", "origin": "panel"},
            dedupe_key="test:paused:1",
        )
        session.commit()
        event_id = event.id
        installation_id = installation.id

    assert run_cycle() == 1
    with SessionLocal() as session:
        execution = session.scalar(select(AutomationExecution).where(
            AutomationExecution.event_id == event_id
        ))
        assert execution is not None
        assert (execution.outcome, execution.reason) == ("skipped", "disabled")
        assert execution.operation_id is None
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0
        audit = session.scalar(select(AuditLog).where(
            AuditLog.action == "automation.skipped",
            AuditLog.entity_id == str(execution.rule_id),
        ))
        assert audit is not None
        assert audit.after["reason"] == "disabled"
        installation = session.get(AutomationInstallation, installation_id)
        set_enabled(session, installation, True, actor="test")
        session.commit()

    assert run_cycle() == 0
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0
        assert session.scalar(select(func.count()).select_from(AutomationExecution).where(
            AutomationExecution.event_id == event_id
        )) == 1
        event = session.get(DomainEvent, event_id)
        assert evaluate_event(session, event) == []
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0


def test_event_occurred_before_last_activation_records_before_activation(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(
            session, "appointment_cancellation", {"channel": "whatsapp"}, actor="test"
        )
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(minutes=30)
        session.flush()
        old_event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="old-1", payload={"recipient": "+56900000012", "origin": "panel"},
            dedupe_key="test:before:1", occurred_at=now - timedelta(hours=1),
        )
        fresh_event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="new-1", payload={"recipient": "+56900000013", "origin": "panel"},
            dedupe_key="test:before:2", occurred_at=now - timedelta(minutes=10),
        )

        assert evaluate_event(session, old_event) == []
        execution = session.scalar(select(AutomationExecution).where(
            AutomationExecution.event_id == old_event.id
        ))
        assert execution is not None
        assert (execution.outcome, execution.reason) == ("skipped", "before_activation")
        assert execution.operation_id is None
        audit = session.scalar(select(AuditLog).where(
            AuditLog.action == "automation.skipped",
            AuditLog.entity_id == str(execution.rule_id),
        ))
        assert audit is not None
        assert audit.after["reason"] == "before_activation"
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0

        assert evaluate_event(session, fresh_event) != []
        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.source_id for operation in operations] == ["new-1"]


def test_removed_installation_event_records_skipped_removed(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(
            session, "appointment_cancellation", {"channel": "whatsapp"}, actor="test"
        )
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(hours=1)
        session.flush()
        uninstall(session, installation, actor="test")
        event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="removed-1", payload={"recipient": "+56900000014", "origin": "panel"},
            dedupe_key="test:removed:1", occurred_at=now,
        )

        assert evaluate_event(session, event) == []
        execution = session.scalar(select(AutomationExecution).where(
            AutomationExecution.event_id == event.id
        ))
        assert execution is not None
        assert (execution.outcome, execution.reason) == ("skipped", "removed")
        assert execution.operation_id is None
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 0


# 4 — occurrence dedupe keys and preserved guards (S6/S7/S15/S16)


def test_two_reschedules_publish_distinct_occurrence_keys(migrated_db):
    with SessionLocal() as session:
        customer, case, technician = _linked_rows(session)
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 7, 15), local_time=time(10),
            timezone_name="UTC", duration_minutes=60, actor="test",
        )
        scheduling.reschedule(
            session, appointment, local_date=date(2026, 7, 15), local_time=time(11),
            timezone_name="UTC", duration_minutes=60, technician_id=technician.id, actor="test",
        )
        first_key = f"appointment:{appointment.id}:rescheduled:{appointment.starts_at.isoformat()}"
        scheduling.reschedule(
            session, appointment, local_date=date(2026, 7, 15), local_time=time(12),
            timezone_name="UTC", duration_minutes=60, technician_id=technician.id, actor="test",
        )
        second_key = f"appointment:{appointment.id}:rescheduled:{appointment.starts_at.isoformat()}"

        events = session.scalars(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.rescheduled",
            DomainEvent.entity_id == str(appointment.id),
        ).order_by(DomainEvent.id)).all()
        assert len(events) == 2
        assert [event.dedupe_key for event in events] == [first_key, second_key]
        assert first_key != second_key
        assert first_key.endswith("T11:00:00+00:00")
        assert second_key.endswith("T12:00:00+00:00")


def test_reminder_key_is_scoped_to_current_starts_at_across_reschedule(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(
            session, "appointment_reminder", {"channel": "whatsapp"}, actor="test"
        )
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(days=3)
        session.flush()
        first_start = (now + timedelta(hours=20)).replace(microsecond=0)
        appointment, _, technician = _booked_visit(
            session, starts_at=first_start, created_at=now - timedelta(days=2)
        )

        assert evaluate_time_triggers(session, now) == 1
        assert evaluate_time_triggers(session, now) == 1
        events = session.scalars(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        )).all()
        assert len(events) == 1
        assert events[0].dedupe_key == (
            f"appointment:{appointment.id}:reminder:{first_start.isoformat()}"
        )

        second_start = first_start + timedelta(days=2)
        scheduling.reschedule(
            session, appointment, local_date=second_start.date(),
            local_time=second_start.timetz().replace(tzinfo=None), timezone_name="UTC",
            duration_minutes=60, technician_id=technician.id, actor="test",
        )
        assert appointment.starts_at == second_start
        second_scan = second_start - timedelta(hours=20)
        assert evaluate_time_triggers(session, second_scan) == 1
        events = session.scalars(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        ).order_by(DomainEvent.id)).all()
        assert len(events) == 2
        assert {event.dedupe_key for event in events} == {
            f"appointment:{appointment.id}:reminder:{first_start.isoformat()}",
            f"appointment:{appointment.id}:reminder:{second_start.isoformat()}",
        }
        assert evaluate_time_triggers(session, second_scan) == 1
        assert session.scalar(select(func.count()).select_from(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        )) == 2


def test_reminder_due_before_last_activation_is_not_recovered(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        _install_reminder(session, now)
        # starts_at - 24h falls four hours before the last activation.
        starts_at = (now + timedelta(hours=20)).replace(microsecond=0)
        appointment, _, _ = _booked_visit(
            session, starts_at=starts_at, created_at=now - timedelta(days=2)
        )

        evaluate_time_triggers(session, now)
        assert session.scalar(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        )) is None


def test_short_notice_visit_still_gets_no_reminder(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        _install_reminder(session, now - timedelta(days=3))
        starts_at = (now + timedelta(hours=20)).replace(microsecond=0)
        appointment, _, _ = _booked_visit(session, starts_at=starts_at, created_at=now)

        evaluate_time_triggers(session, now)
        assert session.scalar(select(DomainEvent).where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_id == str(appointment.id),
        )) is None


def test_confirmation_recipe_keeps_panel_origin_condition(migrated_db):
    recipe = get_recipe("appointment_confirmation")
    assert recipe is not None
    assert recipe.compile_rule_fields({"channel": "whatsapp"})["conditions"] == {"origin": "panel"}
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="test"
        )
        set_enabled(session, installation, True, actor="test")
        installation.activated_at = now - timedelta(minutes=5)
        session.flush()
        assistant = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="assistant-1",
            payload={"customer_id": 1, "recipient": "+56900000021", "origin": "assistant"},
            dedupe_key="test:origin:assistant", occurred_at=now,
        )
        panel = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="panel-1",
            payload={"customer_id": 2, "recipient": "+56900000022", "origin": "panel"},
            dedupe_key="test:origin:panel", occurred_at=now,
        )
        assert evaluate_event(session, assistant) == []
        assert evaluate_event(session, panel) != []
        assert session.scalars(select(NotificationOperation.recipient)).all() == ["+56900000022"]


# 5 — cancel/reschedule stale reminder operations (S7/S8 boundary)


def test_cancel_cancels_pending_reminder_operations_only(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        _install_reminder(session, now - timedelta(days=1))
        starts_at = (now + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        appointment, _, _ = _booked_visit(
            session, starts_at=starts_at, created_at=now - timedelta(days=1)
        )
        reminder_event, reminder_operation = _pending_reminder_operation(session, appointment)
        unrelated, sending = _unrelated_operations(session, appointment, reminder_event)

        scheduling.cancel(session, appointment, actor="test", reason="cancelada")
        session.flush()

        assert reminder_operation.status == "cancelled"
        assert reminder_operation.error
        assert "cancel" in reminder_operation.error.lower()
        assert sending.status == "sending"
        assert unrelated.status == "pending"


def test_reschedule_cancels_pending_reminder_operations_only(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        _install_reminder(session, now - timedelta(days=1))
        starts_at = (now + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        appointment, _, technician = _booked_visit(
            session, starts_at=starts_at, created_at=now - timedelta(days=1)
        )
        reminder_event, reminder_operation = _pending_reminder_operation(session, appointment)
        unrelated, sending = _unrelated_operations(session, appointment, reminder_event)

        scheduling.reschedule(
            session, appointment, local_date=starts_at.date(), local_time=time(12, 0),
            timezone_name="UTC", duration_minutes=60, technician_id=technician.id, actor="test",
        )
        session.flush()

        assert reminder_operation.status == "cancelled"
        assert reminder_operation.error
        assert "resched" in reminder_operation.error.lower()
        assert sending.status == "sending"
        assert unrelated.status == "pending"


def test_same_time_technician_reschedule_keeps_pending_reminder(migrated_db):
    """A reschedule that keeps the start time must not drop the pending reminder.

    The reminder event is keyed by the visit's start time; a same-time change
    (for example reassigning the technician) cannot re-emit it, so cancelling
    the pending operation would lose the customer's 24 h reminder.
    """
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        _install_reminder(session, now - timedelta(days=3))
        starts_at = (now + timedelta(hours=20)).replace(microsecond=0)
        appointment, _, technician = _booked_visit(
            session, starts_at=starts_at, created_at=now - timedelta(days=2)
        )
        _, reminder_operation = _pending_reminder_operation(session, appointment)
        other = User(username=f"t2-tech2-{uuid4().hex[:8]}", password_hash="x", role=UserRole.TECNICO)
        session.add(other)
        session.flush()
        # F3 U5 (S4): the reassigned technician must also be configured.
        scheduling.add_availability(
            session,
            technician_id=other.id,
            starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
        )
        assert other.id != technician.id

        scheduling.reschedule(
            session, appointment, local_date=starts_at.date(),
            local_time=starts_at.timetz().replace(tzinfo=None),
            timezone_name="UTC", duration_minutes=60, technician_id=other.id, actor="test",
        )
        session.flush()

        assert reminder_operation.status in ("pending", "retryable")


def test_event_automation_skips_archived_customer_and_keeps_admin_notice(migrated_db):
    """F3 U9 / S3: customer automations skip archived targets; team notices stay."""
    from app.models import AutomationRule

    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        customer.archived_at = now - timedelta(days=1)
        session.flush()
        customer_rule = AutomationRule(
            name="Archived customer notice",
            event_type="case.created",
            conditions={},
            channel="whatsapp",
            content="Mensaje automático al cliente",
            cooldown_seconds=0,
            enabled=True,
            created_by="admin",
        )
        session.add(customer_rule)
        installation = install(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56900000123"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="999",
            payload={"customer_id": customer.id, "recipient": customer.phone_e164},
            dedupe_key="archived:case:event",
        )
        session.flush()

        assert evaluate_event(session, event) != []
        session.flush()

        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.recipient for operation in operations] == ["+56900000123"]
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.rule_id == customer_rule.id
            )
        )
        assert (execution.outcome, execution.reason) == (
            "skipped",
            "customer_archived",
        )
        skipped = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "automation.skipped",
                AuditLog.entity_id == str(customer_rule.id),
            )
        ).all()
        assert any(
            (entry.after or {}).get("reason") == "customer_archived"
            for entry in skipped
        )


def test_time_triggers_never_publish_for_archived_customer(migrated_db):
    """F3 U9 / S3: review, maintenance and reminder scans exclude archived customers."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        customer.archived_at = now - timedelta(days=1)
        session.flush()
        completed = _completed_appointment(session, customer, now - timedelta(days=5))
        booked = Appointment(
            service="calefont",
            customer_id=customer.id,
            case_id=completed.case_id,
            technician_id=completed.technician_id,
            local_start=(now + timedelta(hours=12)).replace(tzinfo=None),
            timezone="UTC",
            starts_at=now + timedelta(hours=12),
            ends_at=now + timedelta(hours=13),
            duration_minutes=60,
            status=AppointmentStatus.BOOKED,
        )
        booked.created_at = now - timedelta(days=2)
        session.add(booked)
        session.flush()
        review = install(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            actor="test",
        )
        review.created_at = now - timedelta(days=10)
        set_enabled(session, review, True, actor="test")
        review.activated_at = now - timedelta(days=2)
        reminder = install(
            session,
            "appointment_reminder",
            {"channel": "whatsapp"},
            actor="test",
        )
        reminder.created_at = now - timedelta(days=10)
        set_enabled(session, reminder, True, actor="test")
        reminder.activated_at = now - timedelta(days=3)
        session.flush()

        assert evaluate_time_triggers(session, now) == 0
        assert session.scalar(
            select(func.count()).select_from(DomainEvent).where(
                DomainEvent.event_type.in_(
                    ("appointment.review_due", "appointment.reminder_due")
                )
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(NotificationOperation)
        ) == 0
