"""R4-001: emergency fan-out must not block or fail the safety response path.

The emergency notification only enqueues durable notification operations in the
caller's session; delivery is decoupled and processed by the shared operation
machinery. These tests run on the caller's own session (uncommitted rows) to
prove the fix does not depend on a second connection seeing uncommitted data.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest
from sqlalchemy import select, text

from _testdb import admin_database_url

from app.chat.state import get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    AuditLog,
    Case,
    Conversation,
    Customer,
    NotificationAttempt,
    NotificationOperation,
    User,
    UserRole,
)
from app.services import notification_recipients as nr, notifications, notify
from app.services.customers import get_or_create_customer

ADMIN_DB_URL = admin_database_url()
CUSTOMER_PHONE = "+56912345678"
_REAL_DISPATCH = notifications.dispatch_emergency_operations


@pytest.fixture(autouse=True)
def clean_emergency_resilience_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, notification_attempts, notification_operations, "
            "panel_notifications, push_subscriptions, notification_template_versions, "
            "automation_executions, automation_rules, automation_installations, domain_events, "
            "audit_log, settings, panel_secrets, conversation_events, cases, messages, "
            "conversations, customer_notes, customers, users RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture(autouse=True)
def dispatched(monkeypatch) -> list[list[int]]:
    """Capture the after-commit dispatch instead of spawning background threads."""
    calls: list[list[int]] = []
    monkeypatch.setattr(
        notifications,
        "dispatch_emergency_operations",
        lambda operation_ids=None, **kwargs: calls.append(list(operation_ids or [])),
        raising=False,
    )
    return calls


def _add(category: str, name: str, channel: str, value: str) -> int:
    with SessionLocal() as session:
        row = nr.create_recipient(
            session, category=category, name=name, channel=channel, value=value, actor="admin"
        )
        session.commit()
        return row.id


def _seed_case() -> tuple[int, int]:
    with SessionLocal() as session:
        customer = get_or_create_customer(session, CUSTOMER_PHONE)
        conversation = get_or_create_conversation(session, customer, CUSTOMER_PHONE)
        case = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status="escalado",
            emergency=True,
        )
        session.add(case)
        session.commit()
        return case.id, conversation.id


def _load(session, case_id: int):
    case = session.get(Case, case_id)
    customer = session.get(Customer, case.customer_id)
    conversation = session.get(Conversation, case.conversation_id)
    return case, customer, conversation


def _operations(session) -> list[NotificationOperation]:
    return list(session.scalars(select(NotificationOperation).order_by(NotificationOperation.id)))


def _audits(session, action: str) -> list[AuditLog]:
    return list(
        session.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
    )


def _expected_email_body(conversation_id: int, context: str) -> str:
    return (
        "EMERGENCIA detectada por el asistente Lumat.\n\n"
        f"Cliente: {CUSTOMER_PHONE}\n"
        "Ubicación: sin ubicación\n"
        f"Contexto: {context}\n"
        f"Conversación: #{conversation_id}"
    )


def test_emergency_response_enqueues_pending_operations_without_calling_providers(
    monkeypatch, dispatched
):
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    _add("emergencies", "Guardia Email", "email", "ops@example.com")
    templates: list = []
    emails: list = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: templates.append((args, kwargs)) or "wamid",
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda *args, **kwargs: emails.append((args, kwargs)),
    )
    case_id, conversation_id = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="fuga de gas"
        )

        # No external provider ran on the response path.
        assert templates == []
        assert emails == []
        assert result["channel"] == "queued"
        assert result["wamid"] is None

        # Pending durable operations exist in the caller's own uncommitted session.
        operations = _operations(session)
        assert len(operations) == 2
        by_channel = {op.channel: op for op in operations}
        assert set(by_channel) == {"whatsapp", "email"}
        for operation in operations:
            assert operation.status == "pending"
            assert operation.attempts == 0
            assert operation.last_attempt_at is None
            assert operation.delivered_at is None
            assert operation.source_entity == "case"
            assert operation.source_id == str(case_id)
        assert (
            by_channel["whatsapp"].idempotency_key
            == f"case:{case_id}:emergency:whatsapp:+56900000111"
        )
        assert (
            by_channel["email"].idempotency_key
            == f"case:{case_id}:emergency:email:ops@example.com"
        )
        assert by_channel["whatsapp"].content == json.dumps(
            ["sin nombre", CUSTOMER_PHONE, "sin ubicación", "fuga de gas"],
            ensure_ascii=False,
        )
        assert by_channel["email"].content == _expected_email_body(
            conversation_id, "fuga de gas"
        )
        assert case.notified_at is None
        assert _audits(session, "notification.sent") == []
        assert _audits(session, "notification.failed") == []
        # Not committed yet, so no dispatch happened either.
        assert dispatched == []

        # Processing on the caller's own session delivers each operation once,
        # reusing the shared machinery and preserving subject/content/audit.
        assert notifications.process_emergency_operations(session) == 2
        assert len(templates) == 1
        assert templates[0][0][0] == "+56900000111"
        assert templates[0][0][1] == [
            "sin nombre",
            CUSTOMER_PHONE,
            "sin ubicación",
            "fuga de gas",
        ]
        assert templates[0][1] == {"template_name": "emergency_alert"}
        assert len(emails) == 1
        assert emails[0][0][1] == "ops@example.com"
        assert emails[0][0][2] == f"EMERGENCIA Lumat - caso #{conversation_id}"
        assert emails[0][0][3] == _expected_email_body(conversation_id, "fuga de gas")
        assert session.get(Case, case_id).notified_at is not None
        for operation in _operations(session):
            assert operation.status == "sent"
            assert operation.attempts == 1
        sent = _audits(session, "notification.sent")
        assert {(entry.after["channel"], entry.after["recipient"]) for entry in sent} == {
            ("whatsapp", "+56900000111"),
            ("email", "ops@example.com"),
        }
        whatsapp_audit = next(e for e in sent if e.after["channel"] == "whatsapp")
        assert whatsapp_audit.after["template"] == "emergency_alert"
        assert whatsapp_audit.after["wamid"] == "wamid"
        assert whatsapp_audit.after["cost_meta"] == pytest.approx(0.01)
        email_audit = next(e for e in sent if e.after["channel"] == "email")
        assert email_audit.after["subject"] == f"EMERGENCIA Lumat - caso #{conversation_id}"


def test_legacy_pipe_encoded_whatsapp_operation_is_still_rendered(monkeypatch):
    """A pending row written before the JSON encoding still delivers its params."""
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    templates: list = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda phone, params, **kwargs: templates.append((phone, params, kwargs))
        or "wamid-legacy",
    )
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="fuga de gas"
        )
        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.channel == "whatsapp"
            )
        )
        # Legacy `|`-joined content including a pipe inside the context.
        operation.content = (
            f"sin nombre|{CUSTOMER_PHONE}|sin ubicación|fuga de gas | en la cocina"
        )
        session.flush()

        assert notifications.process_emergency_operations(session) == 1

    assert templates == [
        (
            "+56900000111",
            ["sin nombre", CUSTOMER_PHONE, "sin ubicación", "fuga de gas | en la cocina"],
            {"template_name": "emergency_alert"},
        )
    ]


def test_multiple_email_recipients_with_slow_provider_return_without_waiting(monkeypatch):
    _add("emergencies", "Email 1", "email", "one@example.com")
    _add("emergencies", "Email 2", "email", "two@example.com")
    _add("emergencies", "Email 3", "email", "three@example.com")
    provider_calls: list = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: provider_calls.append(to),
    )
    monkeypatch.setattr(
        notify, "send_template", lambda *args, **kwargs: provider_calls.append("whatsapp")
    )
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="incendio"
        )

        assert result["channel"] == "queued"
        assert provider_calls == []
        operations = _operations(session)
        assert [(op.channel, op.recipient, op.status, op.attempts) for op in operations] == [
            ("email", "one@example.com", "pending", 0),
            ("email", "two@example.com", "pending", 0),
            ("email", "three@example.com", "pending", 0),
        ]


def test_down_provider_never_affects_response_and_leaves_operations_retryable(monkeypatch):
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    _add("emergencies", "Guardia Email", "email", "ops@example.com")
    attempts: list = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: attempts.append(("whatsapp", args[0]))
        or (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: attempts.append(("email", to))
        or (_ for _ in ()).throw(OSError("SMTP down")),
    )
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="humo"
        )
        assert result["channel"] == "queued"
        assert attempts == []

        assert notifications.process_emergency_operations(session) == 0
        assert sorted(attempts) == [
            ("email", "ops@example.com"),
            ("whatsapp", "+56900000111"),
        ]
        operations = _operations(session)
        assert len(operations) == 2
        for operation in operations:
            assert operation.status == "retryable"
            assert operation.attempts == 1
            assert operation.delivered_at is None
            assert operation.error
        assert session.get(Case, case_id).notified_at is None
        failed = _audits(session, "notification.failed")
        assert {(e.after["channel"], e.after["recipient"]) for e in failed} == {
            ("whatsapp", "+56900000111"),
            ("email", "ops@example.com"),
        }
        assert _audits(session, "notification.sent") == []


def test_partial_success_across_channels_and_recipients_is_isolated(monkeypatch):
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    _add("emergencies", "Email 1", "email", "one@example.com")
    _add("emergencies", "Email 2", "email", "two@example.com")
    templates: list = []
    email_attempts: list = []
    email_failing = {"one@example.com"}

    monkeypatch.setattr(
        notify,
        "send_template",
        lambda phone, params, **kwargs: templates.append(phone) or "wamid-partial",
    )

    def fake_send_email(session, to, subject, body, **kwargs):
        email_attempts.append(to)
        if to in email_failing:
            raise OSError("SMTP refused this recipient")

    monkeypatch.setattr(notify, "send_email", fake_send_email)
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        assert notifications.process_emergency_operations(session) == 2

        operations = {(op.channel, op.recipient): op for op in _operations(session)}
        assert operations[("whatsapp", "+56900000111")].status == "sent"
        assert operations[("email", "two@example.com")].status == "sent"
        failed_op = operations[("email", "one@example.com")]
        assert failed_op.status == "retryable"
        assert failed_op.attempts == 1
        assert templates == ["+56900000111"]
        assert email_attempts == ["one@example.com", "two@example.com"]
        assert session.get(Case, case_id).notified_at is not None
        assert len(_audits(session, "notification.sent")) == 2
        failed = _audits(session, "notification.failed")
        assert len(failed) == 1
        assert failed[0].after["recipient"] == "one@example.com"

        # Retrying only the failed recipient never duplicates the successful ones.
        email_failing.clear()
        assert (
            notifications.process_emergency_operations(
                session, now=failed_op.next_attempt_at
            )
            == 1
        )
        operations = {(op.channel, op.recipient): op for op in _operations(session)}
        assert operations[("email", "one@example.com")].status == "sent"
        assert operations[("email", "one@example.com")].attempts == 2
        assert operations[("whatsapp", "+56900000111")].attempts == 1
        assert operations[("email", "two@example.com")].attempts == 1
        assert templates == ["+56900000111"]
        assert email_attempts == ["one@example.com", "two@example.com", "one@example.com"]
        assert len(_audits(session, "notification.sent")) == 3


def test_processing_twice_never_duplicates_delivery(monkeypatch):
    _add("emergencies", "Email 1", "email", "one@example.com")
    _add("emergencies", "Email 2", "email", "two@example.com")
    emails: list = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: emails.append(to),
    )
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        # Enqueuing again is idempotent: same key, no new rows.
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        assert len(_operations(session)) == 2

        assert notifications.process_emergency_operations(session) == 2
        assert notifications.process_emergency_operations(session) == 0
        assert emails == ["one@example.com", "two@example.com"]
        for operation in _operations(session):
            assert operation.status == "sent"
            assert operation.attempts == 1
            assert len(operation.attempts_log) == 1
        assert len(_audits(session, "notification.sent")) == 2
        assert len(session.scalars(select(NotificationAttempt)).all()) == 2


def test_creation_error_is_isolated_per_recipient(monkeypatch):
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    _add("emergencies", "Email 1", "email", "one@example.com")
    _add("emergencies", "Email 2", "email", "two@example.com")
    original = notifications.create_operation

    def flaky_create(session, **values):
        if values["recipient"] == "one@example.com":
            raise RuntimeError("creation failed")
        return original(session, **values)

    monkeypatch.setattr(notify, "create_operation", flaky_create)
    monkeypatch.setattr(
        notify, "send_template", lambda *args, **kwargs: pytest.fail("must not send")
    )
    monkeypatch.setattr(
        notify, "send_email", lambda *args, **kwargs: pytest.fail("must not send")
    )
    case_id, _ = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        assert result["channel"] == "queued"
        operations = _operations(session)
        assert sorted((op.channel, op.recipient) for op in operations) == [
            ("email", "two@example.com"),
            ("whatsapp", "+56900000111"),
        ]
        failed = _audits(session, "notification.failed")
        assert len(failed) == 1
        assert failed[0].after["recipient"] == "one@example.com"
        assert "creation failed" in failed[0].after["error"]


def test_after_commit_schedules_emergency_processing_promptly(dispatched, monkeypatch):
    _add("emergencies", "Email 1", "email", "one@example.com")
    case_id, _ = _seed_case()
    monkeypatch.setattr(
        notify, "send_template", lambda *args, **kwargs: pytest.fail("must not send")
    )
    monkeypatch.setattr(
        notify, "send_email", lambda *args, **kwargs: pytest.fail("must not send")
    )

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        operation_ids = [op.id for op in _operations(session)]
        assert dispatched == []
        session.commit()

    assert result["channel"] == "queued"
    assert dispatched == [operation_ids]


def test_sweep_is_emergency_priority_and_restart_safe_backstop(monkeypatch):
    _add("emergencies", "Guardia WA", "whatsapp", "+56900000111")
    _add("emergencies", "Guardia Email", "email", "ops@example.com")
    templates: list = []
    emails: list = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda phone, params, **kwargs: templates.append((phone, params, kwargs))
        or "wamid-sweep",
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: emails.append((to, subject, body)),
    )
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        generic = notifications.create_operation(
            session,
            recipient="generic@example.com",
            channel="email",
            content="Generic body",
            source_entity="appointment",
            source_id="1",
            idempotency_key="generic:1",
            next_attempt_at=now - timedelta(minutes=1),
        )
        session.commit()
        generic_id = generic.id

    case_id, conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="fuga"
        )
        session.commit()
    # Simulated crash before the dispatch thread ran: the committed pending
    # emergency operations are still delivered by the sweep, before the older
    # generic operation (emergency priority).
    templates.clear()
    emails.clear()

    assert notifications.sweep_due_operations(limit=2, now=now + timedelta(seconds=1)) == 2
    assert templates == [
        (
            "+56900000111",
            ["sin nombre", CUSTOMER_PHONE, "sin ubicación", "fuga"],
            {"template_name": "emergency_alert"},
        )
    ]
    assert emails == [
        (
            "ops@example.com",
            f"EMERGENCIA Lumat - caso #{conversation_id}",
            _expected_email_body(conversation_id, "fuga"),
        )
    ]
    with SessionLocal() as session:
        assert session.get(NotificationOperation, generic_id).status == "pending"
        emergency_ops = list(
            session.scalars(
                select(NotificationOperation).where(
                    NotificationOperation.id != generic_id
                )
            )
        )
        assert sorted((op.channel, op.status) for op in emergency_ops) == [
            ("email", "sent"),
            ("whatsapp", "sent"),
        ]
        assert session.get(Case, case_id).notified_at is not None
        sent = _audits(session, "notification.sent")
        assert {(e.after["channel"], e.after["recipient"]) for e in sent} == {
            ("whatsapp", "+56900000111"),
            ("email", "ops@example.com"),
        }

    # Second sweep never resends the successful emergency operations.
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(seconds=1)) == 1
    assert len(templates) == 1
    assert len(emails) == 2  # second email is the generic operation
    assert emails[1] == ("generic@example.com", "Notificación Lumat", "Generic body")
    assert notifications.sweep_due_operations(limit=10, now=now + timedelta(seconds=1)) == 0
    assert len(templates) == 1
    assert len(emails) == 2


def test_long_email_emergency_recipient_is_queued_with_a_bounded_key():
    """A maximal-length valid customer/admin email still fits the 255 column."""
    long_email = f"{'a' * 64}@{'b' * 60}.{'c' * 60}.{'d' * 60}.cl"
    assert len(long_email) == 250
    _add("emergencies", "Email largo", "email", long_email)
    case_id, _conversation_id = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        result = notify.send_emergency_notification(
            session, case, customer, conversation, context="humo"
        )
        session.flush()
        operations = _operations(session)

    assert result["channel"] == "queued"
    assert [op.recipient for op in operations] == [long_email]
    assert all(len(op.idempotency_key) <= 255 for op in operations)


def test_dispatch_is_scheduled_on_root_commit_after_a_caller_savepoint(dispatched):
    """A savepoint commit must not consume the pending emergency dispatch."""
    _add("emergencies", "Guardia Email", "email", "edge@example.com")
    case_id, _conversation_id = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        with session.begin_nested():
            session.execute(select(Customer.id).limit(1))
        # The savepoint commit never schedules delivery against uncommitted rows.
        assert dispatched == []
        session.commit()

    assert len(dispatched) == 1
    assert len(dispatched[0]) == 1


def test_sweep_recovers_an_emergency_operation_left_sending_by_a_crash(monkeypatch):
    """An attempt interrupted after the claim commit must not lose the alert."""
    _add("emergencies", "Guardia Email", "email", "edge@example.com")
    case_id, _conversation_id = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        operation_id = session.scalar(select(NotificationOperation.id))

    def crash(*args, **kwargs):
        raise KeyboardInterrupt("simulated process kill during the provider call")

    monkeypatch.setattr(notify, "send_email", crash)
    with SessionLocal() as session:
        try:
            notifications.process_operation(session, operation_id, yield_transaction=True)
        except KeyboardInterrupt:
            session.rollback()
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert (operation.status, operation.attempts) == ("sending", 1)

    sent: list = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or None,
    )
    delivered = notifications.sweep_due_operations(
        limit=10, now=datetime.now(timezone.utc) + timedelta(minutes=20)
    )
    assert delivered == 1
    assert sent == ["edge@example.com"]


def test_nested_savepoint_rollback_keeps_the_pending_dispatch(dispatched):
    """Rolling back a caller savepoint must not drop the queued dispatch ids."""
    _add("emergencies", "Guardia Email", "email", "edge@example.com")
    case_id, _conversation_id = _seed_case()

    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        with pytest.raises(RuntimeError):
            with session.begin_nested():
                session.execute(select(Customer.id).limit(1))
                raise RuntimeError("caller savepoint failed")
        assert dispatched == []
        session.commit()

    assert len(dispatched) == 1


def test_fresh_sending_operation_is_not_recovered(dispatched):
    """A live attempt inside the stale window must never be duplicated."""
    _add("emergencies", "Guardia Email", "email", "edge@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        operation = session.scalar(select(NotificationOperation))
        operation.status = "sending"
        operation.attempts = 1
        operation.last_attempt_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        session.commit()
        operation_id = operation.id

    assert notifications.sweep_due_operations(limit=10) == 0
    with SessionLocal() as session:
        assert session.get(NotificationOperation, operation_id).status == "sending"
        assert _audits(session, "notification.stale_sending_recovered") == []


def test_recovered_stale_sending_delivers_once_and_audits(monkeypatch, dispatched):
    """An interrupted attempt is released, delivered once and audited."""
    _add("emergencies", "Guardia Email", "email", "edge@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        operation = session.scalar(select(NotificationOperation))
        operation.status = "sending"
        operation.attempts = 3
        operation.last_attempt_at = datetime.now(timezone.utc) - timedelta(minutes=16)
        session.commit()
        operation_id = operation.id

    sent: list = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or None,
    )
    now = datetime.now(timezone.utc)
    assert notifications.sweep_due_operations(limit=10, now=now) == 1
    assert sent == ["edge@example.com"]
    assert notifications.sweep_due_operations(limit=10, now=now) == 0
    with SessionLocal() as session:
        assert session.get(NotificationOperation, operation_id).status == "sent"
        audits = _audits(session, "notification.stale_sending_recovered")
        assert len(audits) == 1
        assert audits[0].after == {
            "channel": "email",
            "recipient": "edge@example.com",
            "attempts": 3,
        }


def _spy_dispatch_threads(monkeypatch) -> list:
    """Capture dispatcher threads while still running them for real."""
    real_threading = threading
    spawned: list = []

    class _Thread:
        def __init__(self, *, target, args=(), name=None, daemon=None):
            self._thread = real_threading.Thread(
                target=target, args=args, name=name, daemon=daemon
            )
            spawned.append(self)

        def start(self):
            self._thread.start()

        def join(self, timeout=None):
            return self._thread.join(timeout)

        def is_alive(self):
            return self._thread.is_alive()

    monkeypatch.setattr(
        notifications, "threading", SimpleNamespace(Thread=_Thread)
    )
    return spawned


def _enqueue_emergency_operation(monkeypatch, context: str = "gas") -> int:
    _add("emergencies", "Guardia Email", "email", "resilience@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context=context
        )
        session.commit()
        return session.scalar(select(NotificationOperation.id))


def test_dispatch_burst_spawns_one_dispatcher_and_coalesces_operation_ids(
    monkeypatch, dispatched
):
    """R4-001/R4-002: a burst never spawns N dispatcher threads and dedupes ids."""
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)
    release = threading.Event()
    first_entered = threading.Event()
    scan_entered = threading.Event()
    release_scan = threading.Event()
    calls: list[int] = []
    calls_lock = threading.Lock()

    def fake_deliver(operation_id, started):
        with calls_lock:
            calls.append(operation_id)
        if operation_id == 1:
            first_entered.set()
            assert release.wait(timeout=10)
        return True

    def fake_discover(now, limit):
        scan_entered.set()
        assert release_scan.wait(timeout=10)
        return []

    monkeypatch.setattr(
        notifications, "_deliver_emergency_operation", fake_deliver
    )
    monkeypatch.setattr(
        notifications, "_discover_due_emergency_ids", fake_discover
    )
    notifications.dispatch_emergency_operations([1])
    assert scan_entered.wait(timeout=10)
    assert first_entered.wait(timeout=10)
    assert len(spawned) == 1

    burst_calls = [[2], [3], [2], [4], [5]]
    burst_threads = [
        threading.Thread(
            target=notifications.dispatch_emergency_operations, args=(ids,)
        )
        for ids in burst_calls
    ]
    for thread in burst_threads:
        thread.start()
    for thread in burst_threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    release_scan.set()
    release.set()
    for handle in list(spawned):
        handle.join(timeout=10)
        assert not handle.is_alive()

    assert len(spawned) == 1
    with calls_lock:
        assert sorted(calls) == [1, 2, 3, 4, 5]


def test_dispatch_skips_the_scan_while_the_sweep_lock_is_held(monkeypatch, dispatched):
    """R4-002 + final review: only the scan needs the lock; explicit ids deliver."""
    sent: list[str] = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or None,
    )
    _add("emergencies", "Guardia Email", "email", "resilience@example.com")
    _add("emergencies", "Otro Email", "email", "otro@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        explicit_id, other_id = [
            operation.id
            for operation in session.scalars(
                select(NotificationOperation)
                .where(NotificationOperation.source_entity == "case")
                .order_by(NotificationOperation.id)
            )
        ]
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)

    with SessionLocal() as lock_session:
        assert lock_session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"),
            {"key": notifications.SWEEP_LOCK_KEY},
        ) is True
        notifications.dispatch_emergency_operations([explicit_id])
        assert len(spawned) == 1
        deadline = datetime.now(timezone.utc) + timedelta(seconds=5)
        import time as _time
        while _time.time() < deadline.timestamp():
            with SessionLocal() as session:
                if session.get(NotificationOperation, explicit_id).status == "sent":
                    break
            _time.sleep(0.02)

        # The explicit id is delivered even while the sweep holds the lock; the
        # undiscovered one stays pending until the lock is released.
        assert sent == ["resilience@example.com"]
        with SessionLocal() as session:
            assert session.get(NotificationOperation, explicit_id).status == "sent"
            other = session.get(NotificationOperation, other_id)
            assert (other.status, other.attempts) == ("pending", 0)

    spawned[0].join(timeout=10)
    assert not spawned[0].is_alive()
    assert sent == ["resilience@example.com", "otro@example.com"]
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(sent) == 2


def test_dispatch_respects_future_retry_backoff_without_touching_attempts(
    monkeypatch, dispatched
):
    """R4-003: a retryable operation due later is not delivered early."""
    sent: list[str] = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or None,
    )
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    operation_id = _enqueue_emergency_operation(monkeypatch)
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        operation.status = "retryable"
        operation.attempts = 2
        operation.next_attempt_at = future
        operation.error = "temporary provider failure"
        session.commit()

    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)
    notifications.dispatch_emergency_operations([operation_id])
    assert len(spawned) == 1
    spawned[0].join(timeout=10)
    assert not spawned[0].is_alive()

    assert sent == []
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert (operation.status, operation.attempts) == ("retryable", 2)
        assert operation.next_attempt_at == future
        assert operation.delivered_at is None


def test_concurrent_dispatch_and_sweep_deliver_emergency_exactly_once(
    monkeypatch, dispatched
):
    """R4-002: dispatch during an in-flight sweep still delivers once."""
    started = threading.Event()
    release = threading.Event()
    sent: list[str] = []

    def blocking_send(session, to, subject, body, **kwargs):
        sent.append(to)
        started.set()
        assert release.wait(timeout=10)
        return None

    monkeypatch.setattr(notify, "send_email", blocking_send)
    operation_id = _enqueue_emergency_operation(monkeypatch)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)

    sweep_results: list[int] = []
    errors: list[BaseException] = []

    def run_sweep():
        try:
            sweep_results.append(notifications.sweep_due_operations(limit=10))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
            started.set()

    sweep_thread = threading.Thread(target=run_sweep)
    sweep_thread.start()
    assert started.wait(timeout=10)

    notifications.dispatch_emergency_operations([operation_id])
    for handle in list(spawned):
        handle.join(timeout=10)
        assert not handle.is_alive()

    release.set()
    sweep_thread.join(timeout=10)
    assert not sweep_thread.is_alive()
    assert errors == []
    assert sweep_results == [1]
    assert sent == ["resilience@example.com"]
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert (operation.status, operation.attempts) == ("sent", 1)
    assert notifications.sweep_due_operations(limit=10) == 0
    assert sent == ["resilience@example.com"]


def test_sweep_releases_the_lock_before_provider_io_and_another_sweep_recovers_pending(
    monkeypatch, dispatched
):
    """R4-001: a slow provider inside one sweep never blocks another sweep.

    The advisory lock covers only short recovery/scan work; while the first
    sweep waits inside a provider call, a second sweep acquires the lock,
    recovers a stale `sending` operation and delivers the remaining due work
    exactly once.
    """
    _add("emergencies", "E1", "email", "one@example.com")
    _add("emergencies", "E2", "email", "two@example.com")
    case_id, _conversation_id = _seed_case()
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        operation_ids = [
            operation.id
            for operation in session.scalars(
                select(NotificationOperation)
                .where(NotificationOperation.source_entity == "case")
                .order_by(NotificationOperation.id)
            )
        ]

    first_entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking_send(session, to, subject, body, **kwargs):
        calls.append(to)
        if to == "one@example.com":
            first_entered.set()
            assert release.wait(10)
        return None

    monkeypatch.setattr(notify, "send_email", blocking_send)
    first_result: list[int] = []
    first_thread = threading.Thread(
        target=lambda: first_result.append(
            notifications.sweep_due_operations(limit=10)
        )
    )
    first_thread.start()
    assert first_entered.wait(10)

    # Seed a stale `sending` operation after the first sweep has already
    # scanned/released the lock and is blocked in provider I/O.
    with SessionLocal() as session:
        stale = notifications.create_operation(
            session,
            recipient="stale@example.com",
            channel="email",
            content="stale emergency body",
            source_entity="case",
            source_id=str(case_id),
            idempotency_key=f"case:{case_id}:emergency:email:stale@example.com",
            status="sending",
            attempts=1,
            last_attempt_at=now - timedelta(minutes=20),
            next_attempt_at=now - timedelta(minutes=1),
        )
        session.commit()
        stale_id = stale.id

    # The second sweep acquires the advisory lock, recovers the stale row and
    # delivers both the stale row and the pending operation the first sweep has
    # not claimed yet.
    assert notifications.sweep_due_operations(limit=10) == 2
    assert "two@example.com" in calls
    assert "stale@example.com" in calls
    with SessionLocal() as session:
        assert session.get(NotificationOperation, operation_ids[1]).status == "sent"
        assert session.get(NotificationOperation, stale_id).status == "sent"

    release.set()
    first_thread.join(10)
    assert not first_thread.is_alive()
    assert first_result == [1]
    assert sorted(calls) == [
        "one@example.com",
        "stale@example.com",
        "two@example.com",
    ]
    with SessionLocal() as session:
        for operation_id in operation_ids:
            operation = session.get(NotificationOperation, operation_id)
            assert (operation.status, operation.attempts) == ("sent", 1)
        stale = session.get(NotificationOperation, stale_id)
        # The stale attempt was interrupted after claim; recovery delivers it
        # as the next attempt without duplicating the original.
        assert (stale.status, stale.attempts) == ("sent", 2)
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(calls) == 3


def test_sweep_does_not_hold_advisory_lock_or_transaction_during_provider_io(
    monkeypatch, dispatched
):
    """R4-001: no advisory lock or DB transaction spans the provider call."""
    _add("emergencies", "E1", "email", "locks@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="humo"
        )
        session.commit()
        operation_id = session.scalar(select(NotificationOperation.id))

    checks: list[bool] = []

    def inspect_provider_io(session, to, subject, body, **kwargs):
        with SessionLocal() as probe:
            # The sweep advisory lock is free while the provider call runs.
            checks.append(
                bool(
                    probe.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:key)"),
                        {"key": notifications.SWEEP_LOCK_KEY},
                    )
                )
            )
            # The claim was committed before provider I/O, so another
            # connection sees `sending` and can lock the row without waiting.
            operation = probe.get(NotificationOperation, operation_id)
            checks.append(operation is not None and operation.status == "sending")
            probe.execute(
                text(
                    "SELECT id FROM notification_operations "
                    "WHERE id = :id FOR UPDATE NOWAIT"
                ),
                {"id": operation_id},
            )
            checks.append(True)
            probe.rollback()
        return None

    monkeypatch.setattr(notify, "send_email", inspect_provider_io)
    assert notifications.sweep_due_operations(limit=10) == 1
    assert checks == [True, True, True]


def test_dispatch_delivers_explicit_ids_while_the_sweep_holds_the_lock(
    monkeypatch, dispatched
):
    """Final review R4-001: a deferred scan must never drop a fresh alert."""
    import threading
    import time as _time

    _add("emergencies", "E1", "email", "one@example.com")
    _add("emergencies", "E2", "email", "two@example.com")
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        case, customer, conversation = _load(session, case_id)
        notify.send_emergency_notification(
            session, case, customer, conversation, context="gas"
        )
        session.commit()
        operation_ids = [
            operation.id
            for operation in session.scalars(
                select(NotificationOperation)
                .where(NotificationOperation.source_entity == "case")
                .order_by(NotificationOperation.id)
            )
        ]

    first_entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking_send(session, to, subject, body, **kwargs):
        calls.append(to)
        if to == "one@example.com":
            first_entered.set()
            assert release.wait(10)
        return None

    monkeypatch.setattr(notify, "send_email", blocking_send)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)
    sweep_thread = threading.Thread(
        target=lambda: notifications.sweep_due_operations(limit=1)
    )
    sweep_thread.start()
    assert first_entered.wait(10)

    # The sweep is blocked inside a provider call; the fresh operation
    # committed meanwhile must still be delivered promptly.
    notifications.dispatch_emergency_operations([operation_ids[1]], limit=10)
    deadline = _time.time() + 10
    while _time.time() < deadline and len(calls) < 2:
        _time.sleep(0.05)
    assert calls == ["one@example.com", "two@example.com"]

    release.set()
    sweep_thread.join(10)
    for handle in list(spawned):
        handle.join(10)
        assert not handle.is_alive()
    assert sorted(calls) == ["one@example.com", "two@example.com"]
    with SessionLocal() as session:
        statuses = {
            operation.id: operation.status
            for operation in session.scalars(select(NotificationOperation))
        }
    assert statuses == {operation_ids[0]: "sent", operation_ids[1]: "sent"}


def test_concurrent_dispatch_delivers_other_emergencies_while_one_provider_is_slow(
    monkeypatch, dispatched
):
    """R4-002: a slow recipient/provider does not block subsequent emergencies."""
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)
    now = datetime.now(timezone.utc)
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        slow = notifications.create_operation(
            session,
            recipient="slow@example.com",
            channel="email",
            content="slow emergency",
            source_entity="case",
            source_id=str(case_id),
            idempotency_key=f"case:{case_id}:emergency:email:slow@example.com",
            next_attempt_at=now - timedelta(minutes=1),
        )
        session.commit()
        slow_id = slow.id

    slow_started = threading.Event()
    later_delivered = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        with calls_lock:
            calls.append(to)
        if to == "slow@example.com":
            slow_started.set()
            assert release.wait(10)
        else:
            later_delivered.set()
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    try:
        notifications.dispatch_emergency_operations([slow_id])
        assert slow_started.wait(5)
        # The later emergency arrives while the first provider call is still
        # blocked; it must be delivered without waiting for that slow call.
        with SessionLocal() as session:
            later = notifications.create_operation(
                session,
                recipient="later@example.com",
                channel="email",
                content="later emergency",
                source_entity="case",
                source_id=str(case_id),
                idempotency_key=f"case:{case_id}:emergency:email:later@example.com",
                next_attempt_at=now - timedelta(minutes=1),
            )
            session.commit()
            later_id = later.id
        notifications.dispatch_emergency_operations([later_id])
        assert later_delivered.wait(5), "later emergency must not wait for the slow one"
        import time as _time
        deadline = _time.time() + 5
        while _time.time() < deadline:
            with SessionLocal() as session:
                if session.get(NotificationOperation, later_id).status == "sent":
                    break
            _time.sleep(0.02)
        with SessionLocal() as session:
            assert session.get(NotificationOperation, later_id).status == "sent"
            assert session.get(NotificationOperation, slow_id).status == "sending"
    finally:
        release.set()
        for handle in list(spawned):
            handle.join(10)
            assert not handle.is_alive()
    assert sorted(calls) == ["later@example.com", "slow@example.com"]
    with SessionLocal() as session:
        for operation_id in (slow_id, later_id):
            operation = session.get(NotificationOperation, operation_id)
            assert (operation.status, operation.attempts) == ("sent", 1)


def test_emergency_dispatch_bounds_provider_concurrency(monkeypatch, dispatched):
    """R4-002: dispatcher concurrency is bounded and actually concurrent."""
    import time as _time

    now = datetime.now(timezone.utc)
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        operations = [
            notifications.create_operation(
                session,
                recipient=f"limit{i}@example.com",
                channel="email",
                content=f"emergency {i}",
                source_entity="case",
                source_id=str(case_id),
                idempotency_key=f"case:{case_id}:emergency:email:limit{i}@example.com",
                next_attempt_at=now - timedelta(minutes=1),
            )
            for i in range(8)
        ]
        session.commit()
        operation_ids = [operation.id for operation in operations]

    active = 0
    peak = 0
    state_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        nonlocal active, peak
        with state_lock:
            active += 1
            peak = max(peak, active)
        try:
            _time.sleep(0.1)
        finally:
            with state_lock:
                active -= 1
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)
    notifications.dispatch_emergency_operations(operation_ids, limit=10)
    for handle in list(spawned):
        handle.join(timeout=15)
        assert not handle.is_alive()
    assert peak <= notifications.EMERGENCY_DISPATCH_MAX_CONCURRENCY
    assert peak >= 2
    with SessionLocal() as session:
        for operation_id in operation_ids:
            operation = session.get(NotificationOperation, operation_id)
            assert (operation.status, operation.attempts) == ("sent", 1)


def test_dispatch_bounded_pending_burst_recovers_all_durable_operations_once(
    monkeypatch, dispatched
):
    """R4-002: burst above the pending cap stays bounded and DB recovers all."""
    monkeypatch.setattr(notifications, "EMERGENCY_DISPATCH_MAX_PENDING", 3)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    now = datetime.now(timezone.utc)
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        operations = [
            notifications.create_operation(
                session,
                recipient=f"burst{i}@example.com",
                channel="email",
                content=f"burst emergency {i}",
                source_entity="case",
                source_id=str(case_id),
                idempotency_key=f"case:{case_id}:emergency:email:burst{i}@example.com",
                next_attempt_at=now - timedelta(minutes=1),
            )
            for i in range(8)
        ]
        session.commit()
        operation_ids = [operation.id for operation in operations]

    sent: list[str] = []
    sent_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        with sent_lock:
            sent.append(to)
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    spawned = _spy_dispatch_threads(monkeypatch)
    real_discover = notifications._discover_due_emergency_ids
    entered = threading.Event()
    release = threading.Event()
    gate = {"first": True}

    def gated_discover(now, limit):
        if gate["first"]:
            gate["first"] = False
            entered.set()
            assert release.wait(10)
        return real_discover(now, limit)

    monkeypatch.setattr(
        notifications, "_discover_due_emergency_ids", gated_discover
    )
    notifications.dispatch_emergency_operations([operation_ids[0]], limit=2)
    assert entered.wait(10)
    assert len(spawned) == 1

    # Burst far above the configured in-memory cap while the dispatcher is busy.
    notifications.dispatch_emergency_operations(operation_ids, limit=2)
    assert len(notifications._EMERGENCY_DISPATCH_PENDING) <= 3
    with SessionLocal() as session:
        for operation_id in operation_ids[1:]:
            assert session.get(NotificationOperation, operation_id).status == "pending"

    release.set()
    for handle in list(spawned):
        handle.join(15)
        assert not handle.is_alive()

    expected = sorted(f"burst{i}@example.com" for i in range(8))
    assert sorted(sent) == expected
    assert len(sent) == 8
    assert notifications._EMERGENCY_DISPATCH_PENDING == []
    with SessionLocal() as session:
        for operation_id in operation_ids:
            operation = session.get(NotificationOperation, operation_id)
            assert (operation.status, operation.attempts) == ("sent", 1)


def test_emergency_partial_failure_respects_backoff_and_never_duplicates(
    monkeypatch, dispatched
):
    """R4-002: partial failure, retry backoff and exactly-once still hold."""
    now = datetime.now(timezone.utc)
    case_id, _conversation_id = _seed_case()
    with SessionLocal() as session:
        operations = [
            notifications.create_operation(
                session,
                recipient=recipient,
                channel="email",
                content=f"partial {recipient}",
                source_entity="case",
                source_id=str(case_id),
                idempotency_key=f"case:{case_id}:emergency:email:{recipient}",
                next_attempt_at=now - timedelta(minutes=1),
            )
            for recipient in ("ok1@example.com", "fail@example.com", "ok2@example.com")
        ]
        session.commit()
        by_recipient = {op.recipient: op.id for op in operations}

    calls: list[str] = []
    calls_lock = threading.Lock()
    failing = {"fail@example.com"}

    def fake_send(session, to, subject, body, **kwargs):
        with calls_lock:
            calls.append(to)
        if to in failing:
            raise OSError("temporary SMTP failure")
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    spawned = _spy_dispatch_threads(monkeypatch)

    def run_dispatch(operation_ids):
        import time as _time

        before = len(spawned)
        notifications.dispatch_emergency_operations(operation_ids, limit=10)
        deadline = _time.time() + 10
        while len(spawned) == before and _time.time() < deadline:
            _time.sleep(0.01)
        assert len(spawned) > before
        spawned[-1].join(15)
        assert not spawned[-1].is_alive()

    run_dispatch(list(by_recipient.values()))
    assert sorted(calls) == [
        "fail@example.com",
        "ok1@example.com",
        "ok2@example.com",
    ]
    with SessionLocal() as session:
        failed = session.get(
            NotificationOperation, by_recipient["fail@example.com"]
        )
        assert (failed.status, failed.attempts) == ("retryable", 1)
        assert failed.next_attempt_at > now
        assert failed.next_attempt_at <= now + timedelta(minutes=2)
        for recipient in ("ok1@example.com", "ok2@example.com"):
            operation = session.get(NotificationOperation, by_recipient[recipient])
            assert (operation.status, operation.attempts) == ("sent", 1)
        failed_id = failed.id
        failed_due = failed.next_attempt_at

    # Before the backoff expires neither dispatch nor sweep retries it.
    before_due = list(calls)
    run_dispatch([failed_id])
    assert calls == before_due
    assert notifications.sweep_due_operations(
        limit=10, now=failed_due - timedelta(seconds=1)
    ) == 0
    assert calls == before_due

    # Once due, only the failed operation is retried; successes stay untouched.
    failing.clear()
    assert notifications.sweep_due_operations(
        limit=10, now=failed_due + timedelta(seconds=1)
    ) == 1
    assert calls.count("fail@example.com") == 2
    assert calls.count("ok1@example.com") == 1
    assert calls.count("ok2@example.com") == 1
    with SessionLocal() as session:
        failed = session.get(NotificationOperation, failed_id)
        assert (failed.status, failed.attempts) == ("sent", 2)
        for recipient in ("ok1@example.com", "ok2@example.com"):
            operation = session.get(NotificationOperation, by_recipient[recipient])
            assert (operation.status, operation.attempts) == ("sent", 1)
    assert notifications.sweep_due_operations(
        limit=10, now=failed_due + timedelta(minutes=5)
    ) == 0


def test_slow_provider_heartbeat_prevents_stale_recovery_and_fences_late_success(
    monkeypatch, dispatched
):
    """R3-001: a live slow attempt stays fresh; superseded attempts never overwrite."""
    import time as _time

    monkeypatch.setattr(notifications, "STALE_SENDING_AFTER", timedelta(seconds=0.25))
    monkeypatch.setattr(
        notifications, "SENDING_HEARTBEAT_INTERVAL", timedelta(seconds=0.03)
    )
    operation_id = _enqueue_emergency_operation(monkeypatch)
    first_started = threading.Event()
    release_first = threading.Event()
    calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        with calls_lock:
            calls.append(to)
            first = len(calls) == 1
        if first:
            first_started.set()
            assert release_first.wait(10)
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    first_result: list[int] = []
    first_sweep = threading.Thread(
        target=lambda: first_result.append(notifications.sweep_due_operations(limit=10))
    )
    first_sweep.start()
    try:
        assert first_started.wait(5)
        _time.sleep(0.6)  # well past the stale window while the provider is blocked
        # The live heartbeat keeps the attempt fresh: a concurrent sweep does
        # not recover it and does not duplicate the external send.
        assert notifications.sweep_due_operations(limit=10) == 0
        assert calls == ["resilience@example.com"]
        with SessionLocal() as session:
            operation = session.get(NotificationOperation, operation_id)
            assert (operation.status, operation.attempts) == ("sending", 1)
        # Force a recovery edge (e.g. process pause beyond the lease): a newer
        # attempt succeeds, then the older attempt returns late and must not
        # overwrite the newer state.
        with SessionLocal() as session:
            operation = session.get(NotificationOperation, operation_id)
            operation.status = "retryable"
            operation.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        assert notifications.sweep_due_operations(limit=10) == 1
        release_first.set()
        first_sweep.join(10)
        assert not first_sweep.is_alive()
    finally:
        release_first.set()
        first_sweep.join(10)
    assert first_result == [0]
    assert len(calls) == 2
    with SessionLocal() as session:
        operation = session.get(NotificationOperation, operation_id)
        assert (operation.status, operation.attempts) == ("sent", 2)
        attempts = session.scalars(
            select(NotificationAttempt)
            .where(NotificationAttempt.operation_id == operation_id)
            .order_by(NotificationAttempt.attempt_number)
        ).all()
        assert [(row.attempt_number, row.status) for row in attempts] == [
            (1, "failed"),
            (2, "sent"),
        ]
    assert notifications.sweep_due_operations(limit=10) == 0


@pytest.mark.parametrize("old_raises", [False, True])
def test_forced_supersession_fences_late_old_attempt_while_newer_is_sending(
    monkeypatch, dispatched, old_raises
):
    """R3-001: a superseded attempt returning while the newer attempt is still
    sending must not overwrite the newer operation/attempt state."""
    case_id, _ = _seed_case()
    with SessionLocal() as session:
        op = notifications.create_operation(
            session,
            recipient="fence@example.com",
            channel="email",
            content="fence body",
            source_entity="case",
            source_id=str(case_id),
            idempotency_key=f"case:{case_id}:emergency:email:fence@example.com",
            next_attempt_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        session.commit()
        operation_id = op.id
    first_started = threading.Event()
    second_started = threading.Event()
    release_first = threading.Event()
    release_second = threading.Event()
    calls: list[str] = []
    calls_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        with calls_lock:
            index = len(calls)
            calls.append(to)
        if index == 0:
            first_started.set()
            assert release_first.wait(10)
            if old_raises:
                raise OSError("old provider failure")
            return None
        second_started.set()
        assert release_second.wait(10)
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    results: list[bool] = []

    def run_delivery():
        with SessionLocal() as session:
            results.append(
                notifications.process_operation(
                    session, operation_id, yield_transaction=True
                )
            )

    first = threading.Thread(target=run_delivery)
    first.start()
    second = None
    try:
        assert first_started.wait(5)
        with SessionLocal() as session:
            row = session.get(NotificationOperation, operation_id)
            row.status = "retryable"
            row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        second = threading.Thread(target=run_delivery)
        second.start()
        assert second_started.wait(5)
        release_first.set()
        first.join(10)
        assert not first.is_alive()
        with SessionLocal() as session:
            row = session.get(NotificationOperation, operation_id)
            assert (row.status, row.attempts) == ("sending", 2)
            assert row.error is None and row.delivered_at is None
            attempts = session.scalars(
                select(NotificationAttempt)
                .where(NotificationAttempt.operation_id == operation_id)
                .order_by(NotificationAttempt.attempt_number)
            ).all()
            assert [(a.attempt_number, a.status) for a in attempts] == [
                (1, "failed"),
                (2, "sending"),
            ]
        release_second.set()
        second.join(10)
        assert not second.is_alive()
    finally:
        release_first.set()
        release_second.set()
        first.join(10)
        if second is not None:
            second.join(10)
    assert results == [False, True], results
    with SessionLocal() as session:
        row = session.get(NotificationOperation, operation_id)
        assert (row.status, row.attempts) == ("sent", 2)
        attempts = session.scalars(
            select(NotificationAttempt)
            .where(NotificationAttempt.operation_id == operation_id)
            .order_by(NotificationAttempt.attempt_number)
        ).all()
        assert [(a.attempt_number, a.status) for a in attempts] == [
            (1, "failed"),
            (2, "sent"),
        ]


def test_heartbeat_retries_transient_db_error_and_stops_after_delivery(
    monkeypatch, dispatched
):
    """R3-001/T21: a transient heartbeat DB error must not let a live attempt go stale."""
    import time as _time

    monkeypatch.setattr(notifications, "STALE_SENDING_AFTER", timedelta(seconds=0.3))
    monkeypatch.setattr(
        notifications, "SENDING_HEARTBEAT_INTERVAL", timedelta(seconds=0.04)
    )
    operation_id = _enqueue_emergency_operation(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    entered_at: dict = {}

    def fake_send(session, to, subject, body, **kwargs):
        assert not session.in_transaction()
        entered_at["at"] = datetime.now(timezone.utc)
        entered.set()
        assert release.wait(10)
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    real_scope = notifications.session_scope
    transient = {"failures": 0}

    def flaky_scope():
        if (
            transient["failures"] == 0
            and threading.current_thread().name == "notification-heartbeat"
        ):
            transient["failures"] = 1
            raise RuntimeError("transient heartbeat db error")
        return real_scope()

    monkeypatch.setattr(notifications, "session_scope", flaky_scope)
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(notifications.sweep_due_operations(limit=10))
    )
    thread.start()
    try:
        assert entered.wait(5)
        _time.sleep(0.55)
        assert transient["failures"] == 1
        with SessionLocal() as session:
            row = session.get(NotificationOperation, operation_id)
            assert row.status == "sending"
            assert row.last_attempt_at > entered_at["at"] + timedelta(seconds=0.25)
        assert notifications.sweep_due_operations(limit=10) == 0
        beats = [
            t for t in threading.enumerate() if t.name == "notification-heartbeat"
        ]
        assert len(beats) == 1
        release.set()
        thread.join(10)
        assert not thread.is_alive()
    finally:
        release.set()
        thread.join(10)
    assert result == [1]
    with SessionLocal() as session:
        row = session.get(NotificationOperation, operation_id)
        assert (row.status, row.attempts) == ("sent", 1)
    assert [
        t for t in threading.enumerate() if t.name == "notification-heartbeat"
    ] == []


def test_dispatcher_overflow_retries_scan_when_sweep_lock_is_busy(
    monkeypatch, dispatched
):
    """R4-001: lock contention on scan must not drop overflow emergency ids."""
    import time as _time

    monkeypatch.setattr(notifications, "EMERGENCY_DISPATCH_MAX_PENDING", 1)
    monkeypatch.setattr(
        notifications, "dispatch_emergency_operations", _REAL_DISPATCH
    )
    now = datetime.now(timezone.utc)
    case_id, _ = _seed_case()
    with SessionLocal() as session:
        operations = [
            notifications.create_operation(
                session,
                recipient=f"overflow{i}@example.com",
                channel="email",
                content=f"overflow emergency {i}",
                source_entity="case",
                source_id=str(case_id),
                idempotency_key=(
                    f"case:{case_id}:emergency:email:overflow{i}@example.com"
                ),
                next_attempt_at=now - timedelta(minutes=1),
            )
            for i in range(4)
        ]
        session.commit()
        operation_ids = [operation.id for operation in operations]
    sent: list[str] = []
    sent_lock = threading.Lock()

    def fake_send(session, to, subject, body, **kwargs):
        with sent_lock:
            sent.append(to)
        return None

    monkeypatch.setattr(notify, "send_email", fake_send)
    spawned = _spy_dispatch_threads(monkeypatch)
    with SessionLocal() as lock_session:
        assert lock_session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"),
            {"key": notifications.SWEEP_LOCK_KEY},
        ) is True
        notifications.dispatch_emergency_operations(operation_ids, limit=2)
        assert len(spawned) == 1
        _time.sleep(0.35)  # let the dispatcher hit the busy lock scan
        with SessionLocal() as session:
            pending = [
                op_id
                for op_id in operation_ids
                if session.get(NotificationOperation, op_id).status == "pending"
            ]
        assert len(pending) >= 2
    spawned[0].join(timeout=10)
    assert not spawned[0].is_alive()
    expected = sorted(f"overflow{i}@example.com" for i in range(4))
    assert sorted(sent) == expected
    assert notifications._EMERGENCY_DISPATCH_PENDING == []
    with SessionLocal() as session:
        for op_id in operation_ids:
            operation = session.get(NotificationOperation, op_id)
            assert (operation.status, operation.attempts) == ("sent", 1)
