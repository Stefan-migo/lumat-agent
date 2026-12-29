"""T3 RED/GREEN coverage — per-recipe frequency policies (S5, S18, S19).

Product rules exercised here:
- Review request: at most one every 90 days per customer.
- Operational communications (confirmation/cancellation/reminder) are never
  blocked by a commercial cap.
- Internal notices have no global cap and dedupe only by event.
- Follow-ups, maintenance and summaries enqueue once per occurrence/period.
- Idempotency and concurrent evaluation preserve the quota.
"""

from datetime import datetime, timedelta, timezone
import threading
import time as time_module
from uuid import uuid4

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AutomationExecution,
    AutomationRule,
    Case,
    Customer,
    DomainEvent,
    NotificationOperation,
    User,
    UserRole,
)
from app.services import recipes, scheduling
from app.services.automation import evaluate_event
from app.services.automation_installations import install, set_enabled
from app.services.events import publish_event
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers

REVIEW_COOLDOWN_SECONDS = 90 * 24 * 60 * 60


class _FixedDateTime:
    def __init__(self, current: datetime):
        self.current = current

    def now(self, tz=None):
        if tz is None:
            return self.current.replace(tzinfo=None)
        return self.current.astimezone(tz)


def _customer(session, phone=None):
    suffix = uuid4().int % 10**8
    customer = Customer(
        phone_e164=phone or f"+569{suffix:08d}",
        email=f"freq-{suffix}@example.com",
        name="Cliente Frecuencia",
    )
    session.add(customer)
    session.flush()
    return customer


def _technician(session):
    suffix = uuid4().hex[:10]
    technician = User(username=f"freq-tech-{suffix}", password_hash="x", role=UserRole.TECNICO)
    session.add(technician)
    session.flush()
    # F3 U5 (S4): booked visits require configured availability.
    scheduling.add_availability(
        session,
        technician_id=technician.id,
        starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
    )
    return technician


def _case(session, customer):
    case = Case(customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return case


def _activate(session, recipe_id, parameters, *, activated_at=None):
    installation = install(session, recipe_id, parameters, actor="test")
    set_enabled(session, installation, True, actor="test")
    if activated_at is not None:
        installation.activated_at = activated_at
    session.flush()
    return installation


def _rule_id(session, installation):
    return session.scalar(
        select(AutomationRule.id).where(AutomationRule.installation_id == installation.id)
    )


def _automation_operations(session):
    return session.scalars(
        select(NotificationOperation)
        .join(AutomationExecution, AutomationExecution.operation_id == NotificationOperation.id)
        .order_by(NotificationOperation.id)
    ).all()


def _review_event(session, customer, occurred_at, *, entity_id, key):
    return publish_event(
        session,
        event_type="appointment.review_due",
        entity_type="appointment",
        entity_id=entity_id,
        payload={
            "customer_id": customer.id,
            "appointment_id": entity_id,
            "recipient": customer.phone_e164,
        },
        dedupe_key=key,
        occurred_at=occurred_at,
    )


def _booked_appointment(session, customer, case, technician, starts_at, *, created_at=None):
    appointment = scheduling.book(
        session,
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_date=starts_at.date(),
        local_time=starts_at.timetz().replace(tzinfo=None),
        timezone_name="UTC",
        duration_minutes=60,
        actor="admin",
    )
    if created_at is not None:
        appointment.created_at = created_at
    session.flush()
    return appointment


def _completed_appointment(session, customer, *, ends_at):
    technician = _technician(session)
    case = _case(session, customer)
    appointment = Appointment(
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_start=ends_at.replace(tzinfo=None) - timedelta(hours=1),
        timezone="UTC",
        starts_at=ends_at - timedelta(hours=1),
        ends_at=ends_at,
        duration_minutes=60,
        status=AppointmentStatus.COMPLETED,
    )
    session.add(appointment)
    session.flush()
    return appointment


# 0 — explicit per-recipe policy declaration (S5/S18)


def test_recipe_policy_table_is_explicit():
    review = recipes.get_recipe("appointment_review_request")
    assert review is not None
    assert review.cooldown_seconds == REVIEW_COOLDOWN_SECONDS
    assert review.cooldown_scope == "customer"
    for recipe in recipes.RECIPES.values():
        if recipe.recipe_id == "appointment_review_request":
            continue
        assert recipe.cooldown_seconds == 0, recipe.recipe_id
        assert recipe.cooldown_scope == "source_entity", recipe.recipe_id


# 1 — review: max one every 90 days per customer (S5/S18)


def test_review_request_is_limited_to_one_per_customer_every_90_days(migrated_db, monkeypatch):
    import app.services.automation as automation

    base = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        installation = _activate(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            activated_at=base - timedelta(days=30),
        )
        rule_id = _rule_id(session, installation)

        first = _review_event(session, customer, base, entity_id="rev-1", key="review:1")
        assert evaluate_event(session, first) == [rule_id]
        first_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == first.id)
        )
        first_execution.created_at = base
        session.flush()
        assert len(_automation_operations(session)) == 1

        # 10 days later: another visit for the same customer is skipped.
        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=10)))
        second = _review_event(session, customer, base + timedelta(days=10), entity_id="rev-2", key="review:2")
        assert evaluate_event(session, second) == []
        second_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == second.id)
        )
        assert (second_execution.outcome, second_execution.reason) == ("skipped", "cooldown")
        assert len(_automation_operations(session)) == 1

        # 89 days after the first review: still inside the 90-day window.
        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=89)))
        third = _review_event(session, customer, base + timedelta(days=89), entity_id="rev-3", key="review:3")
        assert evaluate_event(session, third) == []
        third_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == third.id)
        )
        assert (third_execution.outcome, third_execution.reason) == ("skipped", "cooldown")
        assert len(_automation_operations(session)) == 1

        # At 90 days the quota is available again.
        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=90)))
        fourth = _review_event(session, customer, base + timedelta(days=90), entity_id="rev-4", key="review:4")
        assert evaluate_event(session, fourth) == [rule_id]
        assert len(_automation_operations(session)) == 2
        session.commit()


def test_review_quota_is_independent_per_customer(migrated_db, monkeypatch):
    import app.services.automation as automation

    base = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer_a = _customer(session)
        customer_b = _customer(session)
        installation = _activate(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            activated_at=base - timedelta(days=30),
        )
        rule_id = _rule_id(session, installation)

        first_a = _review_event(session, customer_a, base, entity_id="a-1", key="review:a:1")
        assert evaluate_event(session, first_a) == [rule_id]
        first_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == first_a.id)
        )
        first_execution.created_at = base
        session.flush()

        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=10)))
        second_a = _review_event(session, customer_a, base + timedelta(days=10), entity_id="a-2", key="review:a:2")
        first_b = _review_event(session, customer_b, base + timedelta(days=10), entity_id="b-1", key="review:b:1")

        assert evaluate_event(session, second_a) == []
        assert evaluate_event(session, first_b) == [rule_id]
        operations = _automation_operations(session)
        assert [operation.recipient for operation in operations] == [
            customer_a.phone_e164,
            customer_b.phone_e164,
        ]
        session.commit()


# 2 — operational communications never blocked by a commercial cap (S18/S19)


def test_operational_communications_same_customer_same_day_all_enqueue(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        technician = _technician(session)
        case = _case(session, customer)
        activated_at = now - timedelta(days=3)
        confirmation = _activate(
            session, "appointment_confirmation", {"channel": "whatsapp"}, activated_at=activated_at
        )
        cancellation = _activate(
            session, "appointment_cancellation", {"channel": "whatsapp"}, activated_at=activated_at
        )
        reminder = _activate(
            session, "appointment_reminder", {"channel": "whatsapp"}, activated_at=activated_at
        )
        confirmation_rule = _rule_id(session, confirmation)
        cancellation_rule = _rule_id(session, cancellation)
        reminder_rule = _rule_id(session, reminder)

        first_start = (now + timedelta(days=5)).replace(minute=0, second=0, microsecond=0)
        first = _booked_appointment(session, customer, case, technician, first_start)
        booked_event = session.scalar(
            select(DomainEvent).where(DomainEvent.dedupe_key == f"appointment:{first.id}:booked")
        )
        assert evaluate_event(session, booked_event) == [confirmation_rule]

        scheduling.cancel(session, first, actor="admin", reason="reprogramada por cliente")
        cancelled_event = session.scalar(
            select(DomainEvent).where(DomainEvent.dedupe_key == f"appointment:{first.id}:cancelled")
        )
        assert evaluate_event(session, cancelled_event) == [cancellation_rule]

        reminder_start = (now + timedelta(hours=20)).replace(microsecond=0)
        second = _booked_appointment(
            session, customer, case, technician, reminder_start, created_at=now - timedelta(days=2)
        )
        assert evaluate_time_triggers(session, now) == 1
        reminder_event = session.scalar(
            select(DomainEvent).where(
                DomainEvent.event_type == "appointment.reminder_due",
                DomainEvent.entity_id == str(second.id),
            )
        )
        assert evaluate_event(session, reminder_event) == [reminder_rule]

        operations = _automation_operations(session)
        assert len(operations) == 3
        assert {operation.recipient for operation in operations} == {customer.phone_e164}
        assert {operation.content for operation in operations} == {
            recipes.get_recipe("appointment_confirmation").content,
            recipes.get_recipe("appointment_cancellation").content,
            recipes.get_recipe("appointment_reminder").content,
        }
        cooldown_skips = session.scalars(
            select(AutomationExecution).where(
                AutomationExecution.outcome == "skipped",
                AutomationExecution.reason == "cooldown",
            )
        ).all()
        assert cooldown_skips == []
        session.commit()


# 3 — internal notices: no global cap, dedupe only by event (S18)


def test_internal_notices_have_no_global_limit_and_dedupe_only_by_event(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        customer = _customer(session)
        installation = _activate(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56900000999"]},
            activated_at=now - timedelta(hours=1),
        )
        rule_id = _rule_id(session, installation)

        events = [
            publish_event(
                session,
                event_type="case.created",
                entity_type="case",
                entity_id="shared-case",
                payload={"customer_id": customer.id, "recipient": customer.phone_e164},
                dedupe_key=f"notice:{index}",
                occurred_at=now,
            )
            for index in range(3)
        ]
        for event in events:
            assert evaluate_event(session, event) == [rule_id]
        assert len(_automation_operations(session)) == 3

        # Re-evaluating the exact same DomainEvent reuses its execution/operation.
        assert evaluate_event(session, events[0]) == [rule_id]
        assert len(_automation_operations(session)) == 3

        # A new event for the same customer/entity on the same day still enqueues.
        fourth = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="shared-case",
            payload={"customer_id": customer.id, "recipient": customer.phone_e164},
            dedupe_key="notice:4",
            occurred_at=now,
        )
        assert evaluate_event(session, fourth) == [rule_id]
        assert len(_automation_operations(session)) == 4
        session.commit()


# 4 — follow-ups / maintenance / summaries: one per occurrence or period (S18)


def test_completed_appointment_enqueues_one_followup_across_ticks(migrated_db):
    from app.ops.worker import run_cycle

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        technician = _technician(session)
        case = _case(session, customer)
        installation = _activate(
            session,
            "appointment_followup",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56900000999"]},
            activated_at=now - timedelta(hours=1),
        )
        rule_id = _rule_id(session, installation)
        appointment = _booked_appointment(
            session, customer, case, technician, now + timedelta(days=2)
        )
        scheduling.close(session, appointment, outcome=AppointmentStatus.COMPLETED, actor="admin")
        session.commit()

    assert run_cycle() >= 1
    assert run_cycle() == 0
    with SessionLocal() as session:
        executions = session.scalars(
            select(AutomationExecution).where(AutomationExecution.rule_id == rule_id)
        ).all()
        assert [(execution.outcome, execution.reason) for execution in executions] == [
            ("enqueued", "matched")
        ]
        assert len(_automation_operations(session)) == 1


def test_maintenance_cycle_enqueues_one_operation_across_ticks(migrated_db):
    from app.ops.worker import run_cycle

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        _completed_appointment(session, customer, ends_at=now - timedelta(days=300))
        installation = _activate(
            session,
            "customer_maintenance",
            {"channel": "whatsapp", "months": 6},
            activated_at=now - timedelta(days=400),
        )
        rule_id = _rule_id(session, installation)
        session.commit()

    assert run_cycle() >= 1
    assert run_cycle() == 0
    with SessionLocal() as session:
        events = session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "customer.maintenance_due")
        ).all()
        assert len(events) == 1
        executions = session.scalars(
            select(AutomationExecution).where(AutomationExecution.rule_id == rule_id)
        ).all()
        assert [(execution.outcome, execution.reason) for execution in executions] == [
            ("enqueued", "matched")
        ]
        assert len(_automation_operations(session)) == 1


def test_daily_summary_enqueues_once_per_local_date(migrated_db):
    now = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "notify.owner_email", "owner@example.com")
        installation = _activate(
            session,
            "admin_daily_summary",
            {"channel": "email", "time": "11:00", "recipient_emails": ["owner@example.com"]},
            activated_at=datetime(2026, 10, 9, tzinfo=timezone.utc),
        )
        rule_id = _rule_id(session, installation)

        assert evaluate_time_triggers(session, now) == 1
        assert evaluate_time_triggers(session, now) == 1
        events = session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "admin.daily_summary_due")
        ).all()
        assert len(events) == 1
        assert events[0].dedupe_key == "schedule:admin_daily_summary:2026-10-10:owner@example.com"

        assert evaluate_event(session, events[0]) == [rule_id]
        assert evaluate_event(session, events[0]) == [rule_id]
        assert len(_automation_operations(session)) == 1
        session.commit()


# 5 — concurrency/idempotency preserves the guarantee (S11/S19)


def test_repeated_evaluation_of_the_same_review_event_stays_single_operation(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        installation = _activate(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            activated_at=now - timedelta(days=1),
        )
        rule_id = _rule_id(session, installation)
        event = _review_event(session, customer, now, entity_id="same-1", key="same:1")

        assert evaluate_event(session, event) == [rule_id]
        assert evaluate_event(session, event) == [rule_id]
        assert len(_automation_operations(session)) == 1
        assert session.scalar(
            select(func.count()).select_from(AutomationExecution)
        ) == 1
        session.commit()


def test_skipped_execution_does_not_consume_review_quota(migrated_db, monkeypatch):
    import app.services.automation as automation

    base = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        installation = _activate(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            activated_at=base - timedelta(days=1),
        )
        rule_id = _rule_id(session, installation)

        first = _review_event(session, customer, base, entity_id="quota-1", key="quota:1")
        assert evaluate_event(session, first) == [rule_id]
        first_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == first.id)
        )
        first_execution.created_at = base
        session.flush()

        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=10)))
        second = _review_event(session, customer, base + timedelta(days=10), entity_id="quota-2", key="quota:2")
        assert evaluate_event(session, second) == []
        second_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == second.id)
        )
        second_execution.created_at = base + timedelta(days=10)
        session.flush()

        # 91 days after the enqueued review, but only 81 days after the skipped
        # one: the skipped execution must not have consumed the quota.
        monkeypatch.setattr(automation, "datetime", _FixedDateTime(base + timedelta(days=91)))
        third = _review_event(session, customer, base + timedelta(days=91), entity_id="quota-3", key="quota:3")
        assert evaluate_event(session, third) == [rule_id]
        assert len(_automation_operations(session)) == 2
        session.commit()


def test_concurrent_evaluation_of_review_installation_serializes_and_enqueues_once(migrated_db):
    import app.services.automation as automation

    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        installation = _activate(
            session,
            "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3},
            activated_at=now - timedelta(days=1),
        )
        rule_id = _rule_id(session, installation)
        first = _review_event(session, customer, now, entity_id="conc-1", key="conc:1")
        second = _review_event(session, customer, now, entity_id="conc-2", key="conc:2")
        session.commit()
        first_id, second_id = first.id, second.id

    results = {}
    errors = []
    first_evaluated = threading.Event()
    second_started = threading.Event()

    def evaluate_first():
        try:
            with SessionLocal() as session:
                event = session.get(DomainEvent, first_id)
                results["first"] = automation.evaluate_event(session, event)
                session.flush()
                first_evaluated.set()
                second_started.wait(timeout=5)
                # Hold the installation FOR UPDATE lock while the second worker
                # is already trying to evaluate the same installation.
                time_module.sleep(0.2)
                session.commit()
        except Exception as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
            first_evaluated.set()

    def evaluate_second():
        try:
            assert first_evaluated.wait(timeout=5)
            second_started.set()
            with SessionLocal() as session:
                event = session.get(DomainEvent, second_id)
                results["second"] = automation.evaluate_event(session, event)
                session.commit()
        except Exception as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=evaluate_first),
        threading.Thread(target=evaluate_second),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert errors == []
    assert results["first"] == [rule_id]
    assert results["second"] == []
    with SessionLocal() as session:
        operations = _automation_operations(session)
        assert len(operations) == 1
        executions = session.scalars(
            select(AutomationExecution)
            .where(AutomationExecution.rule_id == rule_id)
            .order_by(AutomationExecution.id)
        ).all()
        assert sorted(execution.outcome for execution in executions) == ["enqueued", "skipped"]
        assert [
            execution.reason for execution in executions if execution.outcome == "skipped"
        ] == ["cooldown"]
