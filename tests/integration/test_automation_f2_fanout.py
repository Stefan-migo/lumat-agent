"""F2/T2 coverage — per-recipient fan-out, retries, cancellation, summaries and concurrency.

Covers S10, S11, S12, S13, S22 while preserving S9/S18 behavior.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
import threading
import time as time_module
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Conversation,
    Customer,
    DomainEvent,
    NotificationOperation,
    NotificationTemplateVersion,
)
from app.ops import worker
from app.services import automation as automation_module
from app.services import automation_preview, notifications, notify
from app.services.automation import evaluate_event
from app.services.automation_installations import (
    cancellation_counts,
    install,
    set_enabled,
    uninstall,
    update_parameters,
)
from app.services.events import publish_event
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers


def _rule(session, installation_id):
    return session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation_id)
    )


def _operations(session):
    return session.scalars(
        select(NotificationOperation).order_by(NotificationOperation.id)
    ).all()


def _counts(session) -> dict[str, int]:
    models = {
        "events": DomainEvent,
        "executions": AutomationExecution,
        "operations": NotificationOperation,
        "audit": AuditLog,
    }
    return {
        name: int(session.scalar(select(func.count()).select_from(model)) or 0)
        for name, model in models.items()
    }


def _freeze(monkeypatch, moment: datetime):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment if tz is None else moment.astimezone(tz)

    import app.services.automation_installations as installations_module
    import app.services.events as events_module

    for module in (installations_module, automation_module, worker, events_module):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)
    return moment


# ---------------------------------------------------------------------------
# 1 — partial execution resumes only the missing recipients
# ---------------------------------------------------------------------------


def test_partial_recipient_fanout_resumes_only_missing_recipient(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        rule = _rule(session, installation.id)
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="partial-1",
            payload={},
            dedupe_key="f2:partial:1",
        )
        session.flush()

        key_a = f"automation:{rule.id}:event:{event.id}:whatsapp:+56911111111"
        operation_a = notifications.create_operation(
            session,
            recipient="+56911111111",
            channel="whatsapp",
            content="Nueva solicitud de un cliente en Lumat.",
            source_entity="case",
            source_id="partial-1",
            idempotency_key=key_a,
            event_id=event.id,
        )
        session.add(AutomationExecution(
            rule_id=rule.id,
            event_id=event.id,
            execution_key=key_a,
            outcome="enqueued",
            reason="matched",
            operation_id=operation_a.id,
        ))
        session.flush()

        # Re-evaluating the partially fanned-out event creates exactly B's work.
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert [operation.recipient for operation in operations] == [
            "+56911111111", "+56922222222",
        ]
        assert [operation.idempotency_key for operation in operations] == [
            key_a,
            f"automation:{rule.id}:event:{event.id}:whatsapp:+56922222222",
        ]
        executions = session.scalars(
            select(AutomationExecution).order_by(AutomationExecution.id)
        ).all()
        assert [execution.execution_key for execution in executions] == [
            key_a,
            f"automation:{rule.id}:event:{event.id}:whatsapp:+56922222222",
        ]
        assert all(execution.operation_id is not None for execution in executions)

        # A fully evaluated event creates nothing new.
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        assert len(_operations(session)) == 2
        assert session.scalar(select(func.count()).select_from(AutomationExecution)) == 2
        session.commit()


# ---------------------------------------------------------------------------
# 2 — per-recipient independence (S11/S12/S13)
# ---------------------------------------------------------------------------


def _two_recipient_event(session, *, recipients=("+56911111111", "+56922222222")):
    suffix = uuid4().hex[:10]
    customer = Customer(phone_e164=f"+56947{suffix[:6]}", name="Ana")
    session.add(customer)
    session.flush()
    conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
    session.add(conversation)
    session.flush()
    case = Case(
        conversation_id=conversation.id, customer_id=customer.id, service="calefont",
    )
    session.add(case)
    session.flush()
    session.add(NotificationTemplateVersion(
        event="case.new_request", channel="whatsapp", locale="es", version=1, content="x",
        required_variables=[], approved=True, smtp_allowed=True, created_by="test",
    ))
    installation = install(
        session,
        "case_new_request",
        {"channel": "whatsapp", "recipient_whatsapps": list(recipients)},
        actor="admin",
    )
    set_enabled(session, installation, True, actor="admin")
    event = publish_event(
        session,
        event_type="case.created",
        entity_type="case",
        entity_id=str(case.id),
        payload={"customer_id": customer.id, "conversation_id": conversation.id},
        dedupe_key=f"f2:independent:{suffix}",
    )
    assert evaluate_event(session, event) != []
    session.commit()
    return installation.id, event.id


def test_sweep_isolates_provider_failure_per_recipient_and_never_resends(migrated_db, monkeypatch):
    with SessionLocal() as session:
        _two_recipient_event(session)

    now = datetime.now(timezone.utc)
    fail_a = {"enabled": True}
    calls: list[str] = []

    def flaky_send(phone, params, *, template_name=None):
        calls.append(phone)
        if phone == "+56911111111" and fail_a["enabled"]:
            raise RuntimeError("provider down for A")
        return f"wamid:{phone}"

    monkeypatch.setattr(notify, "send_template", flaky_send)

    # First sweep: A fails (retryable), B is delivered independently.
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(seconds=5)) == 1
    with SessionLocal() as session:
        operations = {op.recipient: op for op in _operations(session)}
        assert operations["+56911111111"].status == "retryable"
        assert operations["+56911111111"].attempts == 1
        assert operations["+56922222222"].status == "sent"
        assert operations["+56922222222"].attempts == 1
        assert operations["+56922222222"].error is None

    # Second sweep at the same instant retries nothing and never re-sends B.
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(seconds=5)) == 0
    assert calls == ["+56911111111", "+56922222222"]

    # A's retry succeeds later; B is still never contacted again.
    fail_a["enabled"] = False
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(minutes=10)) == 1
    assert calls == ["+56911111111", "+56922222222", "+56911111111"]
    with SessionLocal() as session:
        operations = {op.recipient: op for op in _operations(session)}
        assert operations["+56911111111"].status == "sent"
        assert operations["+56911111111"].attempts == 2
        assert operations["+56922222222"].status == "sent"
        assert operations["+56922222222"].attempts == 1


def test_permanent_failure_of_one_recipient_does_not_cancel_or_alter_sibling(migrated_db, monkeypatch):
    with SessionLocal() as session:
        _two_recipient_event(session)
        operation_a = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "+56911111111"
            )
        )
        operation_a.max_attempts = 1
        session.commit()
        operation_a_id = operation_a.id

    now = datetime.now(timezone.utc)

    def flaky_send(phone, params, *, template_name=None):
        if phone == "+56911111111":
            raise RuntimeError("provider permanently down for A")
        return "wamid:B"

    monkeypatch.setattr(notify, "send_template", flaky_send)
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(seconds=5)) == 1

    with SessionLocal() as session:
        a = session.get(NotificationOperation, operation_a_id)
        b = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "+56922222222"
            )
        )
        assert a.status == "permanently_failed"
        assert a.attempts == 1
        assert "permanently down" in (a.error or "")
        assert b.status == "sent"
        assert b.attempts == 1
        assert b.error is None
        assert b.delivered_at is not None
        # The permanent-failure notice is a separate panel operation and never
        # rewrites the sibling's delivery state.
        panel_notice = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key == f"notification-failure:{a.id}"
            )
        )
        assert panel_notice is not None
        assert panel_notice.id != b.id


# ---------------------------------------------------------------------------
# 3 — association through the fan-out: templates, cancellation, counts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("recipe_id", "event_type", "template_event"),
    [
        ("appointment_followup", "appointment.completed", "appointment.followup.completed"),
        ("appointment_followup_no_show", "appointment.no_show", "appointment.followup.no_show"),
    ],
)
def test_team_template_recipe_resolves_template_for_every_recipient(
    migrated_db, monkeypatch, recipe_id, event_type, template_event
):
    rendered: list[str] = []
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        template_event,
        lambda session, operation: rendered.append(operation.recipient) or f"rendered:{operation.recipient}",
    )
    with SessionLocal() as session:
        installation = install(
            session,
            recipe_id,
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type=event_type,
            entity_type="appointment",
            entity_id="template-fanout-1",
            payload={"customer_id": 1, "appointment_id": 1},
            dedupe_key=f"f2:tpl:{recipe_id}",
        )
        assert evaluate_event(session, event) != []
        session.flush()
        operations = _operations(session)
        assert [operation.recipient for operation in operations] == [
            "+56911111111", "+56922222222",
        ]
        assert {
            notifications._operation_template_event(session, operation)
            for operation in operations
        } == {template_event}

        process_at = max(operation.next_attempt_at for operation in operations) + timedelta(seconds=1)
        for operation in operations:
            assert notifications.process_operation(session, operation.id, now=process_at) is True
        assert rendered == ["+56911111111", "+56922222222"]
        session.commit()


def test_disable_and_uninstall_cancel_every_recipient_operation_and_count_them(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="cancel-all-1",
            payload={},
            dedupe_key="f2:cancel:all:1",
        )
        assert evaluate_event(session, event) != []
        session.flush()
        operations = _operations(session)
        assert len(operations) == 2
        operations[1].status = "retryable"
        session.flush()
        operation_ids = [operation.id for operation in operations]

        assert cancellation_counts(session, installation) == {"cancelled": 2, "in_flight": 0}
        set_enabled(session, installation, False, actor="admin")
        session.commit()
        for operation_id in operation_ids:
            operation = session.get(NotificationOperation, operation_id)
            assert operation.status == "cancelled"
            assert operation.error == "Automation deactivated before sending"
        disable_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "automation.installation.disable")
        )
        assert disable_audit.after["cancelled"] == 2

        uninstall_installation = install(
            session,
            "appointment_no_show",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56933333333", "+56944444444"],
            },
            actor="admin",
        )
        set_enabled(session, uninstall_installation, True, actor="admin")
        no_show_event = publish_event(
            session,
            event_type="appointment.no_show",
            entity_type="appointment",
            entity_id="cancel-all-2",
            payload={},
            dedupe_key="f2:cancel:all:2",
        )
        assert evaluate_event(session, no_show_event) != []
        session.flush()
        no_show_ops = [
            operation for operation in _operations(session)
            if operation.recipient in {"+56933333333", "+56944444444"}
        ]
        assert len(no_show_ops) == 2
        no_show_ops[1].status = "retryable"
        session.flush()
        assert cancellation_counts(session, uninstall_installation) == {
            "cancelled": 2,
            "in_flight": 0,
        }
        counts = uninstall(session, uninstall_installation, actor="admin")
        assert counts == {"cancelled": 2, "in_flight": 0}
        session.commit()
        for operation in no_show_ops:
            refreshed = session.get(NotificationOperation, operation.id)
            assert refreshed.status == "cancelled"
            assert refreshed.error == "Automation deactivated before sending"


def test_stale_reminder_cancellation_covers_every_operation_of_the_appointment_event(migrated_db):
    with SessionLocal() as session:
        event = publish_event(
            session,
            event_type="appointment.reminder_due",
            entity_type="appointment",
            entity_id="77",
            payload={"customer_id": 1, "appointment_id": 77},
            dedupe_key="f2:reminder:cancel:77",
        )
        operations = [
            NotificationOperation(
                recipient="+56911111111",
                channel="whatsapp",
                content="Reminder",
                source_entity="appointment",
                source_id="77",
                idempotency_key=f"f2:reminder:cancel:77:{status}",
                event_id=event.id,
                status=status,
            )
            for status in ("pending", "retryable")
        ]
        sending = NotificationOperation(
            recipient="+56922222222",
            channel="whatsapp",
            content="Reminder in flight",
            source_entity="appointment",
            source_id="77",
            idempotency_key="f2:reminder:cancel:77:sending",
            event_id=event.id,
            status="sending",
        )
        session.add_all([*operations, sending])
        session.flush()

        assert notifications.cancel_stale_reminder_operations(
            session, 77, reason="appointment cancelled"
        ) == 2
        session.flush()
        assert [operation.status for operation in operations] == ["cancelled", "cancelled"]
        assert all(operation.error == "appointment cancelled" for operation in operations)
        assert sending.status == "sending"


# ---------------------------------------------------------------------------
# 4 — summaries per period AND recipient (S22)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("recipe_id", "schedule_parameters", "event_type", "period_key"),
    [
        ("admin_daily_summary", {"time": "11:00"}, "admin.daily_summary_due", "2026-10-10"),
        (
            "admin_weekly_summary",
            {"weekday": 6, "time": "11:00"},
            "admin.weekly_summary_due",
            "W2026-41",
        ),
    ],
)
def test_summary_tick_enqueues_one_operation_per_recipient_per_period(
    migrated_db, recipe_id, schedule_parameters, event_type, period_key
):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    recipients = ["ops@team.example", "second@team.example"]
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = install(
            session,
            recipe_id,
            {
                "channel": "email",
                **schedule_parameters,
                "recipient_emails": recipients,
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = moment - timedelta(days=2)
        session.flush()
        rule_id = _rule(session, installation.id).id

        assert evaluate_time_triggers(session, moment) == 2
        events = session.scalars(
            select(DomainEvent)
            .where(DomainEvent.event_type == event_type)
            .order_by(DomainEvent.id)
        ).all()
        assert len(events) == 2
        assert {event.dedupe_key for event in events} == {
            f"schedule:{recipe_id}:{period_key}:{recipient}" for recipient in recipients
        }
        for event in events:
            assert evaluate_event(session, event) == [rule_id]
        session.flush()
        operations = _operations(session)
        assert len(operations) == 2
        assert {operation.recipient for operation in operations} == set(recipients)
        assert all(operation.status == "pending" for operation in operations)

        # A second tick in the same period creates no new events or operations.
        assert evaluate_time_triggers(session, moment) == 2
        repeated_events = session.scalars(
            select(DomainEvent)
            .where(DomainEvent.event_type == event_type)
            .order_by(DomainEvent.id)
        ).all()
        assert len(repeated_events) == 2
        for event in repeated_events:
            assert evaluate_event(session, event) == [rule_id]
        session.flush()
        assert _counts(session) == {"events": 2, "executions": 2, "operations": 2, "audit": len(session.scalars(select(AuditLog)).all())}
        session.commit()


def test_summary_recipient_changes_never_duplicate_or_backfill_a_period(migrated_db):
    day1 = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    day2 = day1 + timedelta(days=1)

    def _period_rows(session, date_text):
        prefix = f"schedule:admin_daily_summary:{date_text}"
        return session.execute(
            select(NotificationOperation.recipient, DomainEvent.dedupe_key)
            .join(DomainEvent, NotificationOperation.event_id == DomainEvent.id)
            .where(DomainEvent.dedupe_key.startswith(prefix))
        ).all()

    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = install(
            session,
            "admin_daily_summary",
            {
                "channel": "email",
                "time": "11:00",
                "recipient_emails": ["a@team.example", "b@team.example"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = day1 - timedelta(days=2)
        session.flush()

        def tick(moment):
            evaluate_time_triggers(session, moment)
            events = session.scalars(
                select(DomainEvent)
                .where(DomainEvent.event_type == "admin.daily_summary_due")
                .order_by(DomainEvent.id)
            ).all()
            for event in events:
                evaluate_event(session, event)
            session.flush()

        tick(day1)
        assert dict(Counter(recipient for recipient, _ in _period_rows(session, "2026-10-10"))) == {
            "a@team.example": 1,
            "b@team.example": 1,
        }

        update_parameters(
            session,
            installation,
            {
                "channel": "email",
                "time": "11:00",
                "recipient_emails": ["b@team.example", "c@team.example"],
            },
            actor="admin",
        )
        session.flush()
        # Re-ticking the current period after removing A and adding C delivers the
        # period to C on this next tick and never duplicates a recipient that
        # already received it.
        tick(day1)
        day1_rows = _period_rows(session, "2026-10-10")
        day1_counts = Counter(recipient for recipient, _ in day1_rows)
        assert day1_counts == {
            "a@team.example": 1,
            "b@team.example": 1,
            "c@team.example": 1,
        }
        assert all(count == 1 for count in day1_counts.values())

        # D is added after the day1 period is over. Day2 must deliver to the
        # current recipients only; day1 is never backfilled for D.
        update_parameters(
            session,
            installation,
            {
                "channel": "email",
                "time": "11:00",
                "recipient_emails": ["c@team.example", "d@team.example"],
            },
            actor="admin",
        )
        session.flush()
        tick(day2)
        assert _period_rows(session, "2026-10-10") == day1_rows
        assert dict(Counter(recipient for recipient, _ in _period_rows(session, "2026-10-11"))) == {
            "c@team.example": 1,
            "d@team.example": 1,
        }
        session.commit()


# ---------------------------------------------------------------------------
# 5 — preview parity (read-only, per recipient, same dedupe keys)
# ---------------------------------------------------------------------------


def test_preview_lists_per_recipient_items_matching_real_cycle_and_stays_read_only(
    migrated_db, monkeypatch
):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    _freeze(monkeypatch, moment)
    recipients = ["ops@team.example", "second@team.example"]
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = install(
            session,
            "admin_daily_summary",
            {
                "channel": "email",
                "time": "11:00",
                "recipient_emails": recipients,
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = moment - timedelta(days=2)
        session.flush()
        before = _counts(session)

        result = automation_preview.preview_pending(session, installation, now=moment)

        session.flush()
        assert _counts(session) == before
        assert not session.new and not session.dirty
        items = result["items"]
        assert result["summary"] == {"total": 2, "enqueue": 2, "skip": 0}
        assert [
            (item["recipient"], item["dedupe_key"], item["outcome"], item["reason"])
            for item in items
        ] == [
            (
                recipient,
                f"schedule:admin_daily_summary:2026-10-10:{recipient}",
                "enqueue",
                None,
            )
            for recipient in recipients
        ]
        session.commit()

    assert worker.run_cycle(owner="f2-preview") == 2
    with SessionLocal() as session:
        events = session.scalars(
            select(DomainEvent).where(DomainEvent.event_type == "admin.daily_summary_due")
        ).all()
        assert {event.dedupe_key for event in events} == {
            item["dedupe_key"] for item in items
        }
        operations = _operations(session)
        assert sorted(operation.recipient for operation in operations) == sorted(recipients)
        assert all(operation.status == "pending" for operation in operations)


# ---------------------------------------------------------------------------
# 6 — concurrency and idempotency
# ---------------------------------------------------------------------------


def test_concurrent_worker_claims_on_two_recipient_event_enqueue_exactly_two_operations(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="claim-fanout-1",
            payload={},
            dedupe_key="f2:claim:fanout:1",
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
                claimed["first"] = worker._claim(session, 10, "f2-worker-a", now)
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
                claimed["second"] = worker._claim(session, 10, "f2-worker-b", now)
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
        worker.handle_event(session, event)
        session.commit()

    with SessionLocal() as session:
        operations = _operations(session)
        assert sorted(operation.recipient for operation in operations) == [
            "+56911111111", "+56922222222",
        ]
        executions = session.scalars(
            select(AutomationExecution).order_by(AutomationExecution.id)
        ).all()
        assert len(executions) == 2
        assert len({execution.execution_key for execution in executions}) == 2
        assert len({operation.idempotency_key for operation in operations}) == 2

        # Retry of the same event adds nothing.
        event = session.get(DomainEvent, event_id)
        event.status = "pending"
        event.lease_owner = None
        event.leased_until = None
        session.commit()

    assert worker.run_cycle(owner="f2-retry") == 1
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationOperation)) == 2
        assert session.scalar(select(func.count()).select_from(AutomationExecution)) == 2
        event = session.get(DomainEvent, event_id)
        assert (event.status, event.attempts) == ("completed", 2)


def test_concurrent_disable_during_fanout_serializes_and_leaves_no_active_operations(
    migrated_db, monkeypatch
):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="disable-race-1",
            payload={},
            dedupe_key="f2:disable:race:1",
        )
        session.commit()
        installation_id, event_id = installation.id, event.id

    real_create = automation_module.create_operation
    first_created = threading.Event()
    release_evaluation = threading.Event()
    created_recipients: list[str] = []

    def paused_create(session, **values):
        operation = real_create(session, **values)
        created_recipients.append(operation.recipient)
        if len(created_recipients) == 1:
            first_created.set()
            assert release_evaluation.wait(timeout=10)
        return operation

    monkeypatch.setattr(automation_module, "create_operation", paused_create)

    errors: list[BaseException] = []
    evaluate_result: dict[str, list[int]] = {}
    disable_attempted = threading.Event()
    disable_done = threading.Event()

    def evaluate():
        try:
            with SessionLocal() as session:
                event = session.get(DomainEvent, event_id)
                evaluate_result["ids"] = evaluate_event(session, event)
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)

    def disable():
        try:
            disable_attempted.set()
            with SessionLocal() as session:
                installation = session.get(AutomationInstallation, installation_id)
                set_enabled(session, installation, False, actor="admin")
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced in assertion
            errors.append(exc)
        finally:
            disable_done.set()

    evaluate_thread = threading.Thread(target=evaluate)
    disable_thread = threading.Thread(target=disable)
    evaluate_thread.start()
    assert first_created.wait(timeout=10)
    disable_thread.start()
    assert disable_attempted.wait(timeout=5)
    # The disable waits on the installation row lock held by the evaluation.
    assert not disable_done.wait(timeout=0.5)
    release_evaluation.set()
    evaluate_thread.join(timeout=15)
    disable_thread.join(timeout=15)
    assert not evaluate_thread.is_alive() and not disable_thread.is_alive()
    assert errors == []
    assert evaluate_result["ids"] == [rule_id]
    assert set(created_recipients) == {"+56911111111", "+56922222222"}

    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation_id)
        assert installation.enabled is False
        operations = _operations(session)
        assert len(operations) == 2
        assert {operation.recipient for operation in operations} == {
            "+56911111111", "+56922222222",
        }
        assert all(operation.status == "cancelled" for operation in operations)
        active = session.scalar(
            select(func.count()).select_from(NotificationOperation).where(
                NotificationOperation.status.in_(("pending", "retryable", "sending"))
            )
        )
        assert active == 0
