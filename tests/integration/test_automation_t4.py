"""T4 RED/GREEN coverage — pending operations, preview, concurrency and regression.

Covers S8, S9, S11 and shares regression flow assertions for legacy rules,
`case.created` admin notifications, daily/weekly summaries and technician
visit alerts.
"""

from datetime import datetime, timedelta, timezone
import threading
import time as time_module
from uuid import uuid4

from sqlalchemy import func, select, text

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Customer,
    DomainEvent,
    NotificationOperation,
    TechnicianVisitState,
    User,
    UserRole,
)
from app.ops import worker
from app.services import automation_installations, automation_preview, notifications, notify, visit_actions
from app.services.automation import create_rule, evaluate_event, set_rule_enabled
from app.services.automation_installations import install, set_enabled, uninstall
from app.services.events import publish_event
from app.services.recipes import get_recipe
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers

PREVIEW_KEYS = {
    "event_type", "entity_type", "entity_id", "dedupe_key", "recipient",
    "customer_id", "appointment_id", "due_at", "outcome", "reason",
}


def _customer(session, phone=None, email=None):
    suffix = uuid4().int % 10**8
    customer = Customer(
        phone_e164=phone if phone is not None else f"+569{suffix:08d}",
        email=email if email is not None else f"t4-{suffix}@example.com",
    )
    session.add(customer)
    session.flush()
    return customer


def _technician(session):
    technician = User(username=f"t4-tech-{uuid4().hex[:10]}", password_hash="x", role=UserRole.TECNICO)
    session.add(technician)
    session.flush()
    return technician


def _case(session, customer):
    case = Case(customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return case


def _appointment(
    session,
    customer,
    *,
    starts_at,
    ends_at=None,
    status=AppointmentStatus.COMPLETED,
    created_at=None,
):
    technician = _technician(session)
    case = _case(session, customer)
    ends_at = ends_at or starts_at + timedelta(hours=1)
    appointment = Appointment(
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_start=starts_at.replace(tzinfo=None),
        timezone="UTC",
        starts_at=starts_at,
        ends_at=ends_at,
        duration_minutes=60,
        status=status,
    )
    if created_at is not None:
        appointment.created_at = created_at
    session.add(appointment)
    session.flush()
    return appointment


def _counts(session) -> dict[str, int]:
    models = {
        "installations": AutomationInstallation,
        "rules": AutomationRule,
        "events": DomainEvent,
        "executions": AutomationExecution,
        "operations": NotificationOperation,
        "audit": AuditLog,
    }
    return {
        name: int(session.scalar(select(func.count()).select_from(model)) or 0)
        for name, model in models.items()
    }


def _freeze(monkeypatch, moment: datetime) -> datetime:
    """Pin every `datetime.now()` the activation/worker/evaluation path reads."""

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment if tz is None else moment.astimezone(tz)

    import app.ops.worker as worker_module
    import app.services.automation as automation_module
    import app.services.automation_installations as installations_module
    import app.services.events as events_module

    for module in (installations_module, automation_module, worker_module, events_module):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    return moment


def _pending_operations(session, rule: AutomationRule, statuses=("pending", "retryable", "sending")):
    event = publish_event(
        session, event_type="appointment.booked", entity_type="appointment",
        entity_id=f"ops-{rule.id}", payload={"origin": "panel"},
        dedupe_key=f"t4:ops:{rule.id}",
    )
    operations = []
    for status in statuses:
        operation = NotificationOperation(
            recipient="+56900000100", channel="whatsapp", content=f"Queued {status}",
            source_entity="appointment", source_id=str(rule.id),
            idempotency_key=f"t4:op:{rule.id}:{status}", status=status,
            attempts={"pending": 0, "retryable": 4, "sending": 1}[status],
        )
        session.add(operation)
        session.flush()
        session.add(AutomationExecution(
            rule_id=rule.id, event_id=event.id,
            execution_key=f"t4:exec:{rule.id}:{status}",
            outcome="enqueued", operation_id=operation.id,
        ))
        operations.append(operation)
    session.flush()
    return operations


# ---------------------------------------------------------------------------
# S9 — read-only preview of pending sends
# ---------------------------------------------------------------------------


def test_preview_lists_due_occurrence_without_writing_and_matches_activation_cycle(
    migrated_db, monkeypatch
):
    moment = datetime(2026, 10, 10, 11, 0, tzinfo=timezone.utc)
    _freeze(monkeypatch, moment)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(
            session, customer,
            starts_at=moment - timedelta(days=3, hours=1),
            ends_at=moment - timedelta(days=3),
        )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="admin",
        )
        session.flush()
        before = _counts(session)
        assert not session.new and not session.dirty

        result = automation_preview.preview_pending(session, installation, now=moment)

        session.flush()
        assert not session.new and not session.dirty
        assert _counts(session) == before

        assert result == {
            "installation_id": installation.id,
            "recipe_id": "appointment_review_request",
            "trigger_kind": "offset",
            "enabled": False,
            "send_modality": "single",
            "primary_channel": None,
            "destinations": [{
                "channel": "whatsapp",
                "role": "channel",
                "recipients": [],
                "dynamic": True,
                "empty_reason": None,
            }],
            "generated_at": moment.isoformat(),
            "eligibility_floor": moment.isoformat(),
            "items": [{
                "event_type": "appointment.review_due",
                "entity_type": "appointment",
                "entity_id": str(appointment.id),
                "dedupe_key": f"appointment:{appointment.id}:review",
                "recipient": customer.phone_e164,
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "due_at": moment.isoformat(),
                "outcome": "enqueue",
                "reason": None,
            }],
            "summary": {"total": 1, "enqueue": 1, "skip": 0},
        }

        # Activating at the previewed instant stamps exactly that floor, so the
        # worker cycle enqueues the same set the preview promised.
        set_enabled(session, installation, True, actor="admin")
        assert installation.activated_at == moment
        session.commit()

    assert worker.run_cycle(owner="t4-preview") == 1
    with SessionLocal() as session:
        events = session.scalars(select(DomainEvent)).all()
        assert {event.dedupe_key for event in events} == {"appointment:%d:review" % appointment.id}
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 1
        assert operations[0].recipient == customer.phone_e164
        assert operations[0].event_id == events[0].id


def test_preview_matches_next_cycle_for_an_enabled_installation(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(
            session, customer,
            starts_at=now - timedelta(days=5, hours=1),
            ends_at=now - timedelta(days=5),
        )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=10)
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation, now=now)

        session.flush()
        assert _counts(session) == before
        assert result["enabled"] is True
        assert result["summary"] == {"total": 1, "enqueue": 1, "skip": 0}
        item = result["items"][0]
        assert set(item) == PREVIEW_KEYS
        assert (item["dedupe_key"], item["outcome"], item["reason"]) == (
            f"appointment:{appointment.id}:review", "enqueue", None,
        )
        assert datetime.fromisoformat(item["due_at"]) == appointment.ends_at + timedelta(days=3)
        session.commit()

    assert worker.run_cycle(owner="t4-enabled-preview") == 1
    with SessionLocal() as session:
        events = session.scalars(select(DomainEvent)).all()
        assert {event.dedupe_key for event in events} == {item["dedupe_key"]}
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 1
        assert operations[0].recipient == customer.phone_e164


def test_preview_of_an_event_driven_installation_lists_nothing(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation)

        session.flush()
        assert _counts(session) == before
        assert result["trigger_kind"] == "event"
        assert result["items"] == []
        assert result["summary"] == {"total": 0, "enqueue": 0, "skip": 0}


def test_preview_reports_missing_recipient_and_matches_reality(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session, phone="")
        appointment = _appointment(
            session, customer,
            starts_at=now - timedelta(days=5, hours=1),
            ends_at=now - timedelta(days=5),
        )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=10)
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation, now=now)

        session.flush()
        assert _counts(session) == before
        assert result["summary"] == {"total": 1, "enqueue": 0, "skip": 1}
        item = result["items"][0]
        assert (item["outcome"], item["reason"], item["recipient"]) == (
            "skip", "missing_recipient", None,
        )
        assert (item["customer_id"], item["appointment_id"]) == (customer.id, appointment.id)
        session.commit()

    assert worker.run_cycle(owner="t4-missing-recipient") == 0
    with SessionLocal() as session:
        assert _counts(session)["events"] == 0
        assert _counts(session)["operations"] == 0


def test_preview_reports_already_emitted_without_writing(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(
            session, customer,
            starts_at=now - timedelta(days=5, hours=1),
            ends_at=now - timedelta(days=5),
        )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=10)
        publish_event(
            session, event_type="appointment.review_due", entity_type="appointment",
            entity_id=str(appointment.id),
            payload={"customer_id": customer.id, "appointment_id": appointment.id, "recipient": customer.phone_e164},
            dedupe_key=f"appointment:{appointment.id}:review",
        )
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation, now=now)

        session.flush()
        assert _counts(session) == before
        item = result["items"][0]
        assert (item["outcome"], item["reason"]) == ("skip", "already_emitted")
        assert result["summary"] == {"total": 1, "enqueue": 0, "skip": 1}
        session.commit()


def test_preview_reports_customer_cooldown(migrated_db):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(
            session, customer,
            starts_at=now - timedelta(days=5, hours=1),
            ends_at=now - timedelta(days=5),
        )
        installation = install(
            session, "appointment_review_request",
            {"channel": "whatsapp", "days_after": 3}, actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = now - timedelta(days=10)
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        previous_event = publish_event(
            session, event_type="appointment.review_due", entity_type="appointment",
            entity_id=f"previous-{customer.id}",
            payload={"customer_id": customer.id, "recipient": customer.phone_e164},
            dedupe_key=f"t4:previous-review:{customer.id}",
        )
        previous_event.status = "completed"
        session.add(AutomationExecution(
            rule_id=rule.id, event_id=previous_event.id,
            execution_key=f"t4:previous-exec:{customer.id}", outcome="enqueued",
            created_at=now - timedelta(days=10),
        ))
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation, now=now)

        session.flush()
        assert _counts(session) == before
        item = result["items"][0]
        assert item["dedupe_key"] == f"appointment:{appointment.id}:review"
        assert (item["outcome"], item["reason"]) == ("skip", "cooldown")
        assert result["summary"] == {"total": 1, "enqueue": 0, "skip": 1}
        session.commit()

    # Reality agrees: the event is published, evaluation skips on cooldown and
    # no operation is enqueued.
    assert worker.run_cycle(owner="t4-cooldown") >= 1
    with SessionLocal() as session:
        assert _counts(session)["operations"] == 0
        skipped = session.scalars(
            select(AutomationExecution).where(AutomationExecution.reason == "cooldown")
        ).all()
        assert len(skipped) == 1


def test_preview_resolves_admin_recipients_for_schedule_recipes(migrated_db):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "notify.owner_email", "owner@global.example")
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        daily = install(
            session, "admin_daily_summary",
            {"channel": "email", "time": "11:00", "recipient_emails": ["owner@lumat.example"]},
            actor="admin",
        )
        set_enabled(session, daily, True, actor="admin")
        daily.activated_at = moment - timedelta(days=2)
        weekly = install(
            session, "admin_weekly_summary",
            {"channel": "whatsapp", "weekday": 6, "time": "11:00",
             "recipient_whatsapps": ["+56911112222"]},
            actor="admin",
        )
        set_enabled(session, weekly, True, actor="admin")
        weekly.activated_at = moment - timedelta(days=2)
        session.flush()
        before = _counts(session)

        daily_items = automation_preview.preview_pending(session, daily, now=moment)["items"]
        weekly_items = automation_preview.preview_pending(session, weekly, now=moment)["items"]

        session.flush()
        assert _counts(session) == before
        assert len(daily_items) == 1 and len(weekly_items) == 1
        assert daily_items[0]["event_type"] == "admin.daily_summary_due"
        assert daily_items[0]["dedupe_key"] == "schedule:admin_daily_summary:2026-10-10:owner@lumat.example"
        assert daily_items[0]["recipient"] == "owner@lumat.example"
        assert daily_items[0]["due_at"] == datetime(2026, 10, 10, 11, 0, tzinfo=timezone.utc).isoformat()
        assert (daily_items[0]["outcome"], daily_items[0]["reason"]) == ("enqueue", None)
        assert daily_items[0]["customer_id"] is None and daily_items[0]["appointment_id"] is None
        assert weekly_items[0]["dedupe_key"] == "schedule:admin_weekly_summary:W2026-41:+56911112222"
        assert weekly_items[0]["recipient"] == "+56911112222"
        assert (weekly_items[0]["outcome"], weekly_items[0]["reason"]) == ("enqueue", None)
        session.commit()


# ---------------------------------------------------------------------------
# S8 — pending operations treatment and activation idempotency
# ---------------------------------------------------------------------------


def test_reactivating_does_not_resurrect_cancelled_operations(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        operations = _pending_operations(session, rule)
        operation_ids = [operation.id for operation in operations]

        counts = automation_installations.cancellation_counts(session, installation)
        assert counts == {"cancelled": 2, "in_flight": 1}
        set_enabled(session, installation, False, actor="admin")
        session.flush()
        assert [operation.status for operation in operations] == ["cancelled", "cancelled", "sending"]

        first_activation = installation.activated_at
        time_module.sleep(0.01)
        set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is True
        assert installation.activated_at > first_activation
        session.flush()

        assert [operation.status for operation in operations] == ["cancelled", "cancelled", "sending"]
        assert [operation.attempts for operation in operations] == [0, 4, 1]
        assert _counts(session)["operations"] == 3
        disable_audit = session.scalars(
            select(AuditLog).where(AuditLog.action == "automation.installation.disable")
        ).one()
        assert disable_audit.after["cancelled"] == 2
        assert disable_audit.after["in_flight"] == 1
        session.commit()

    attempted = []
    with SessionLocal() as session:
        for operation_id in operation_ids:
            notifications.process_operation(
                session, operation_id, deliver=lambda *_: attempted.append(True)
            )
        session.commit()
    assert attempted == []
    with SessionLocal() as session:
        assert [
            (session.get(NotificationOperation, operation_id).status, session.get(NotificationOperation, operation_id).attempts)
            for operation_id in operation_ids
        ] == [("cancelled", 0), ("cancelled", 4), ("sending", 1)]


def test_reactivated_operation_cancelled_before_retry_is_never_resent(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        operations = _pending_operations(session, rule)
        operation_ids = [operation.id for operation in operations]
        set_enabled(session, installation, False, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        session.commit()

    attempted = []
    with SessionLocal() as session:
        for operation_id in operation_ids:
            assert notifications.process_operation(
                session, operation_id, deliver=lambda *_: attempted.append(True)
            ) is False
        session.commit()
    assert attempted == []


def test_uninstall_cancels_pending_and_reinstall_never_resurrects_or_duplicates(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        operations = _pending_operations(session, rule)
        original_ids = [operation.id for operation in operations]
        installation_id, rule_id = installation.id, rule.id

        counts = uninstall(session, installation, actor="admin")
        session.flush()

        assert counts == {"cancelled": 2, "in_flight": 1}
        assert [operation.status for operation in operations] == ["cancelled", "cancelled", "sending"]
        assert session.get(AutomationInstallation, installation_id).removed_at is not None

        # A visit booked after removal is skipped: no operation is created.
        removed_event = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="after-removal", payload={"recipient": "+56900000101", "origin": "panel"},
            dedupe_key="t4:after-removal", occurred_at=now + timedelta(seconds=1),
        )
        assert evaluate_event(session, removed_event) == []
        assert _counts(session)["operations"] == 3
        removed_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == removed_event.id)
        )
        assert (removed_execution.outcome, removed_execution.reason) == ("skipped", "removed")

        reinstalled = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        assert reinstalled.id != installation_id
        assert reinstalled.enabled is False and reinstalled.activated_at is None
        new_rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == reinstalled.id))
        assert new_rule.id != rule_id
        set_enabled(session, reinstalled, True, actor="admin")
        session.flush()

        # Reinstall keeps the historical cancelled operations untouched.
        refreshed = [session.get(NotificationOperation, operation_id) for operation_id in original_ids]
        assert [operation.status for operation in refreshed] == ["cancelled", "cancelled", "sending"]
        assert [operation.attempts for operation in refreshed] == [0, 4, 1]

        fresh_event = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="after-reinstall", payload={"recipient": "+56900000102", "origin": "panel"},
            dedupe_key="t4:after-reinstall", occurred_at=now + timedelta(seconds=2),
        )
        assert evaluate_event(session, fresh_event) == [new_rule.id]
        assert evaluate_event(session, fresh_event) == [new_rule.id]
        session.flush()
        assert _counts(session)["operations"] == 4
        fresh_operation = session.scalar(
            select(NotificationOperation).where(NotificationOperation.event_id == fresh_event.id)
        )
        assert fresh_operation.recipient == "+56900000102"
        session.commit()


def test_repeated_enable_keeps_the_first_activation_stamp(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        first = installation.activated_at
        assert first is not None
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        operations = _pending_operations(session, rule)

        time_module.sleep(0.01)
        set_enabled(session, installation, True, actor="admin")
        session.flush()

        assert installation.enabled is True
        assert installation.activated_at == first
        # A repeated enable is idempotent: it must not cancel queued work either.
        assert [operation.status for operation in operations] == ["pending", "retryable", "sending"]
        enable_audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "automation.installation.enable").order_by(AuditLog.id)
        ).all()
        assert [row.after["activated_at"] for row in enable_audits] == [
            first.isoformat(), first.isoformat(),
        ]

        set_enabled(session, installation, False, actor="admin")
        assert installation.activated_at == first
        time_module.sleep(0.01)
        set_enabled(session, installation, True, actor="admin")
        assert installation.activated_at > first
        session.commit()


def test_concurrent_double_enable_keeps_one_activation_stamp(migrated_db):
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        session.commit()
        installation_id = installation.id

    results: dict[str, datetime | None] = {}
    errors: list[BaseException] = []
    second_loaded = threading.Event()
    first_has_lock = threading.Event()
    second_attempting = threading.Event()

    def first_enable():
        try:
            with SessionLocal() as session:
                installation = session.get(AutomationInstallation, installation_id)
                assert second_loaded.wait(timeout=5)
                automation_installations.set_enabled(session, installation, True, actor="first")
                session.flush()
                results["first"] = installation.activated_at
                first_has_lock.set()
                assert second_attempting.wait(timeout=5)
                time_module.sleep(0.15)
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
            first_has_lock.set()

    def second_enable():
        try:
            with SessionLocal() as session:
                # Stale identity-map copy: enabled False, activated_at None.
                installation = session.get(AutomationInstallation, installation_id)
                second_loaded.set()
                assert first_has_lock.wait(timeout=5)
                second_attempting.set()
                automation_installations.set_enabled(session, installation, True, actor="second")
                session.flush()
                results["second"] = installation.activated_at
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=first_enable), threading.Thread(target=second_enable)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert errors == []
    assert results["first"] is not None
    assert results["first"] == results["second"]
    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation_id)
        assert installation.enabled is True
        assert installation.activated_at == results["first"]
        enable_audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "automation.installation.enable")
        ).all()
        assert [row.after["activated_at"] for row in enable_audits] == [results["first"].isoformat()] * 2


# ---------------------------------------------------------------------------
# S11 — concurrency and idempotency
# ---------------------------------------------------------------------------


def test_concurrent_workers_claim_the_same_pending_event_once(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="claim-1", payload={"recipient": "+56900000009", "origin": "panel"},
            dedupe_key="t4:claim:1",
        )
        session.commit()
        event_id = event.id

    claimed: dict[str, list[int]] = {}
    errors: list[BaseException] = []
    first_claimed = threading.Event()
    second_done = threading.Event()

    def first_worker():
        try:
            with SessionLocal() as session:
                claimed["first"] = worker._claim(session, 10, "worker-a", now)
                session.flush()
                first_claimed.set()
                assert second_done.wait(timeout=5)
                time_module.sleep(0.1)
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
            first_claimed.set()

    def second_worker():
        try:
            assert first_claimed.wait(timeout=5)
            with SessionLocal() as session:
                claimed["second"] = worker._claim(session, 10, "worker-b", now)
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
        finally:
            second_done.set()

    threads = [threading.Thread(target=first_worker), threading.Thread(target=second_worker)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert errors == []
    assert claimed == {"first": [event_id], "second": []}
    with SessionLocal() as session:
        event = session.get(DomainEvent, event_id)
        assert (event.status, event.attempts, event.lease_owner) == ("processing", 1, "worker-a")
        worker.handle_event(session, event)
        session.commit()

    with SessionLocal() as session:
        executions = session.scalars(select(AutomationExecution)).all()
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(executions) == 1 and executions[0].outcome == "enqueued"
        assert len(operations) == 1 and operations[0].recipient == "+56900000009"

        # Retry of the same event: the worker reclaims it and re-evaluates it,
        # which reuses the single execution and operation.
        event = session.get(DomainEvent, event_id)
        event.status = "pending"
        event.lease_owner = None
        event.leased_until = None
        session.commit()

    assert worker.run_cycle(owner="retry-worker") == 1
    with SessionLocal() as session:
        assert _counts(session)["executions"] == 1
        assert _counts(session)["operations"] == 1
        event = session.get(DomainEvent, event_id)
        assert (event.status, event.attempts) == ("completed", 2)


def test_two_concurrent_sweeps_deliver_once(migrated_db, monkeypatch):
    calls: list[str] = []

    def slow_send(recipient, content):
        time_module.sleep(0.2)
        calls.append(recipient)
        return "wamid.sweep"

    monkeypatch.setattr(notifications, "send_whatsapp", slow_send)
    with SessionLocal() as session:
        session.add(NotificationOperation(
            recipient="+56900000020", channel="whatsapp", content="Sweep once",
            source_entity="case", source_id="1", idempotency_key="t4:sweep:once",
            status="pending", next_attempt_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        ))
        session.commit()

    results: list[int] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def sweep():
        try:
            barrier.wait(timeout=5)
            results.append(notifications.sweep_due_operations(limit=10))
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    threads = [threading.Thread(target=sweep) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert errors == []
    assert sorted(results) == [0, 1]
    assert calls == ["+56900000020"]
    with SessionLocal() as session:
        operation = session.scalar(select(NotificationOperation))
        assert (operation.status, operation.attempts) == ("sent", 1)


def test_sweep_respects_the_advisory_lock(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56900000021", channel="whatsapp", content="Locked sweep",
            source_entity="case", source_id="1", idempotency_key="t4:sweep:locked",
            status="pending", next_attempt_at=now - timedelta(minutes=1),
        )
        session.add(operation)
        session.commit()
        operation_id = operation.id

    with SessionLocal() as lock_session:
        assert lock_session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": notifications.SWEEP_LOCK_KEY}
        ) is True
        assert notifications.sweep_due_operations(limit=10) == 0
        lock_session.rollback()

    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert (operation.status, operation.attempts) == ("pending", 0)


# ---------------------------------------------------------------------------
# Shared-flow regression coverage
# ---------------------------------------------------------------------------


def test_legacy_rule_without_installation_creates_inactive_enables_and_is_idempotent(migrated_db):
    with SessionLocal() as session:
        rule = create_rule(
            session,
            {
                "name": "Legacy cancel", "event_type": "appointment.cancelled",
                "conditions": {}, "channel": "whatsapp", "cooldown_seconds": 0,
            },
            actor="admin",
        )
        assert rule.enabled is False and rule.installation_id is None
        disabled_event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="legacy-0",
            payload={"recipient": "+56900000010", "content": "Deshabilitada"},
            dedupe_key="t4:legacy:event:0",
        )
        assert evaluate_event(session, disabled_event) == []
        assert _counts(session)["operations"] == 0

        set_rule_enabled(session, rule, True, actor="admin")
        assert rule.enabled is True
        event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="legacy-1",
            payload={"recipient": "+56900000011", "content": "Cancelada"},
            dedupe_key="t4:legacy:event:1",
        )
        assert evaluate_event(session, event) == [rule.id]
        # Retry of the same event stays a single operation.
        assert evaluate_event(session, event) == [rule.id]
        session.flush()

        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 1
        operation = operations[0]
        assert (operation.recipient, operation.channel, operation.content) == (
            "+56900000011", "whatsapp", "Cancelada",
        )
        assert operation.event_id == event.id
        assert operation.source_entity == "appointment" and operation.source_id == "legacy-1"
        executions = session.scalars(select(AutomationExecution).order_by(AutomationExecution.id)).all()
        assert [(row.outcome, row.reason) for row in executions] == [
            ("skipped", "disabled"), ("enqueued", "matched"),
        ]

        set_rule_enabled(session, rule, False, actor="admin")
        second = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="legacy-2", payload={"recipient": "+56900000012", "content": "Otra"},
            dedupe_key="t4:legacy:event:2",
        )
        assert evaluate_event(session, second) == []
        session.flush()
        assert _counts(session)["operations"] == 1
        session.commit()


def test_case_created_admin_notification_uses_configured_recipients(migrated_db):
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "global@lumat.example")
        installation = install(
            session, "case_new_request",
            {"channel": "email", "recipient_emails": ["ops@lumat.example"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session, event_type="case.created", entity_type="case", entity_id="case-1",
            payload={"customer_id": 7}, dedupe_key="t4:case:created:admin",
        )
        assert evaluate_event(session, event) != []
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 1
        operation = operations[0]
        assert operation.recipient == "ops@lumat.example"
        assert operation.channel == "email"
        assert operation.content == get_recipe("case_new_request").content
        assert (operation.source_entity, operation.source_id) == ("case", "case-1")
        session.commit()


def test_daily_and_weekly_summaries_enqueue_once_per_period(migrated_db, monkeypatch):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    _freeze(monkeypatch, moment)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "notify.owner_email", "owner@lumat.example")
        daily = install(
            session, "admin_daily_summary",
            {"channel": "email", "time": "11:00", "recipient_emails": ["owner@lumat.example"]},
            actor="admin",
        )
        set_enabled(session, daily, True, actor="admin")
        daily.activated_at = moment - timedelta(days=2)
        weekly = install(
            session, "admin_weekly_summary",
            {"channel": "email", "weekday": 6, "time": "11:00",
             "recipient_emails": ["owner@lumat.example"]},
            actor="admin",
        )
        set_enabled(session, weekly, True, actor="admin")
        weekly.activated_at = moment - timedelta(days=2)
        session.flush()

        assert evaluate_time_triggers(session, moment) == 2
        assert evaluate_time_triggers(session, moment) == 2
        events = session.scalars(select(DomainEvent).order_by(DomainEvent.id)).all()
        assert [event.dedupe_key for event in events] == [
            "schedule:admin_daily_summary:2026-10-10:owner@lumat.example",
            "schedule:admin_weekly_summary:W2026-41:owner@lumat.example",
        ]
        assert all(event.payload["content"] for event in events)
        session.commit()

    assert worker.run_cycle(owner="t4-summaries") == 2
    with SessionLocal() as session:
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 2
        assert {operation.recipient for operation in operations} == {"owner@lumat.example"}
        assert all(operation.content.startswith("Resumen") for operation in operations)
        assert worker.run_cycle(owner="t4-summaries-again") == 0
        assert _counts(session)["operations"] == 2


def test_technician_visit_alert_uses_name_fallback_for_nameless_customer(migrated_db, monkeypatch):
    """A webhook customer with no captured name sends the placeholder, not null."""
    calls = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda phone, params, *, template_name="":
            calls.append((phone, params, template_name)) or "wamid.visit-noname",
    )
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        assert customer.name is None
        appointment = _appointment(
            session, customer,
            starts_at=now + timedelta(minutes=30),
            ends_at=now + timedelta(minutes=90),
            status=AppointmentStatus.BOOKED,
            created_at=now - timedelta(days=1),
        )
        visit_actions.notify_customer(
            session, appointment, state=TechnicianVisitState.EN_ROUTE, actor="tech", now=now,
        )
        session.commit()
    assert len(calls) == 1
    assert calls[0][1][0] == "sin nombre"
    assert all(isinstance(param, str) and param.strip() for param in calls[0][1])


def test_technician_visit_alert_en_route_creates_single_operation(migrated_db, mock_meta_send):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session)
        appointment = _appointment(
            session, customer,
            starts_at=now + timedelta(minutes=30),
            ends_at=now + timedelta(minutes=90),
            status=AppointmentStatus.BOOKED,
            created_at=now - timedelta(days=1),
        )
        visit_actions.notify_customer(
            session, appointment, state=TechnicianVisitState.EN_ROUTE, actor="tech", now=now,
        )
        session.commit()
        appointment_id = appointment.id

    with SessionLocal() as session:
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 1
        operation = operations[0]
        bucket = int(now.timestamp() // visit_actions.RESEND_COOLDOWN.total_seconds())
        assert operation.idempotency_key == f"appointment:{appointment_id}:visit_state:en_route:{bucket}"
        assert operation.status == "sent" and operation.channel == "whatsapp"
        assert operation.recipient == customer.phone_e164
        assert session.scalars(
            select(AuditLog.action).where(AuditLog.action == "appointment.en_route")
        ).all() == ["appointment.en_route"]
