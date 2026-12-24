"""R4-001: emergency fan-out must not block or fail the safety response path.

The emergency notification only enqueues durable notification operations in the
caller's session; delivery is decoupled and processed by the shared operation
machinery. These tests run on the caller's own session (uncommitted rows) to
prove the fix does not depend on a second connection seeing uncommitted data.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select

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
