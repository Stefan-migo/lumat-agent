"""F2 T7 / L13(a) — durable emergency alert notification (PostgreSQL real).

The emergency safety transaction must enqueue the pending owner alert
(NotificationOperation, channel whatsapp, source case, idempotency key
`case:{case_id}:emergency`) in the same transaction that persists the safety
state, then deliver it after commit without holding business locks. A crash
between commit and delivery must be recovered by the notification sweep
without duplicate sends. Providers are always simulated (monkeypatched
send_template/send_email); no external call ever leaves the test process.
"""

from __future__ import annotations

import smtplib
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import func, select

from app.chat.nodes import emergency as emergency_node
from app.chat.state import ConversationState as ChatState
from app.db import SessionLocal, engine
from app.models import (
    AuditLog,
    Case,
    Conversation,
    ConversationState as ConvState,
    Customer,
    CustomerState,
    NotificationAttempt,
    NotificationOperation,
    PanelNotification,
    User,
    UserRole,
)
from app.services import notifications, notify
from app.services.settings import set_setting
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()
OWNER_WHATSAPP = "+56911112222"
OWNER_EMAIL = "owner@example.com"
EMERGENCY_TEXT = "hay una fuga de gas en el calefont"
_REAL_SEND_EMAIL = notify.send_email


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE panel_notifications, notification_attempts, notification_operations, "
            "push_subscriptions, notification_template_versions, settings, panel_secrets, "
            "audit_log, conversation_events, domain_events, automation_executions, "
            "automation_rules, automation_installations, cases, messages, conversations, "
            "customer_notes, customers, users, ops_heartbeats RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    """Simulated providers; records every attempt and never reaches the network."""
    state = {
        "template_calls": [],
        "email_calls": [],
        "template_outcome": None,
        "email_outcome": None,
        "template_delivery": None,
    }

    def send_template(phone, params, *, template_name="emergency_alert"):
        state["template_calls"].append((phone, list(params), template_name))
        outcome = state["template_outcome"]
        if isinstance(outcome, BaseException):
            raise outcome
        if state["template_delivery"] is not None:
            return state["template_delivery"](phone, params)
        if callable(outcome):
            return outcome(phone, params)
        return "wamid.test-1"

    def send_email(session, to, subject, body, *, from_name="Lumat Emergencias"):
        state["email_calls"].append((to, subject, body))
        outcome = state["email_outcome"]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(session, to, subject, body)
        return None

    monkeypatch.setattr(notify, "send_template", send_template)
    monkeypatch.setattr(notify, "send_email", send_email)
    return state


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _configure_delivery() -> None:
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", OWNER_WHATSAPP)
        set_setting(session, "notify.owner_email", OWNER_EMAIL)
        session.commit()


def _seed_world(*, closed: bool = False, admin: bool = False, phone: str | None = None):
    with SessionLocal() as session:
        customer = Customer(
            phone_e164=phone or f"+569{uuid4().int % 10**8:08d}",
            name="Ana",
            state=CustomerState.FINALIZADO if closed else CustomerState.PENDIENTE,
        )
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        admin_id = None
        if admin:
            admin_user = User(
                username="emergency-admin", password_hash="unused", role=UserRole.ADMIN
            )
            session.add(admin_user)
            session.flush()
            admin_id = admin_user.id
        session.commit()
        return {
            "customer_id": customer.id,
            "conversation_id": conversation.id,
            "phone": customer.phone_e164,
            "admin_id": admin_id,
        }


def _state(world, text: str = EMERGENCY_TEXT) -> ChatState:
    return ChatState(
        customer_id=world["customer_id"],
        conversation_id=world["conversation_id"],
        phone=world["phone"],
        window=[{"id": 1, "direction": "inbound", "msg_type": "text", "text": text}],
    )


def _case_for_conversation(session, conversation_id: int) -> Case:
    case = session.scalar(select(Case).where(Case.conversation_id == conversation_id))
    assert case is not None
    return case


def _emergency_operation(session, case_id: int) -> NotificationOperation | None:
    return session.scalar(
        select(NotificationOperation).where(
            NotificationOperation.idempotency_key == f"case:{case_id}:emergency"
        )
    )


def _panel_operation(session, case_id: int) -> NotificationOperation | None:
    return session.scalar(
        select(NotificationOperation).where(
            NotificationOperation.idempotency_key == f"panel:emergencia:{case_id}"
        )
    )


def _audits(session, action: str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).order_by(AuditLog.id)
    if action is not None:
        statement = statement.where(AuditLog.action == action)
    return list(session.scalars(statement).all())


def _attempts(session, operation_id: int) -> list[NotificationAttempt]:
    return list(
        session.scalars(
            select(NotificationAttempt)
            .where(NotificationAttempt.operation_id == operation_id)
            .order_by(NotificationAttempt.attempt_number)
        ).all()
    )


def _crash_before_notify(monkeypatch) -> None:
    """Simulate a process death after the safety commit, before delivery."""
    monkeypatch.setattr(emergency_node, "_notify_emergency", lambda **_kwargs: None)


# ---------------------------------------------------------------------------
# 1 — normal emergency
# ---------------------------------------------------------------------------


def test_normal_emergency_enqueues_delivers_once_and_publishes_panel_notice(provider):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)

    result = emergency_node.emergency(_state(world))

    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in result["replies"])
    assert provider["template_calls"] == [
        (OWNER_WHATSAPP, ["Ana", world["phone"], "sin ubicación", EMERGENCY_TEXT], "emergency_alert")
    ]
    assert provider["email_calls"] == []

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.emergency is True
        assert case.status == "escalado"
        assert case.notified_at is not None
        assert session.get(Conversation, world["conversation_id"]).state is ConvState.HUMAN

        operation = _emergency_operation(session, case.id)
        assert operation is not None
        assert (operation.channel, operation.source_entity, operation.source_id) == (
            "whatsapp",
            "case",
            str(case.id),
        )
        assert operation.recipient == OWNER_WHATSAPP
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert operation.delivered_at is not None

        attempts = _attempts(session, operation.id)
        assert [(a.attempt_number, a.status, a.external_id) for a in attempts] == [
            (1, "sent", "wamid.test-1")
        ]
        sent = _audits(session, "notification.sent")
        assert len(sent) == 1
        assert sent[0].after["channel"] == "whatsapp"
        assert sent[0].after["recipient"] == OWNER_WHATSAPP
        assert sent[0].after["wamid"] == "wamid.test-1"

        panel_operation = _panel_operation(session, case.id)
        assert panel_operation is not None
        assert panel_operation.status == "sent"
        assert (panel_operation.source_entity, panel_operation.source_id) == (
            "conversation",
            str(world["conversation_id"]),
        )
        panel_rows = session.scalars(select(PanelNotification)).all()
        assert len(panel_rows) == 1
        assert panel_rows[0].user_id == world["admin_id"]
        assert panel_rows[0].event == "emergency.detected"

    # The durable operation is already terminal: the sweep does nothing.
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["template_calls"]) == 1


# ---------------------------------------------------------------------------
# 1b — no business/operation row locks held during the external send
# ---------------------------------------------------------------------------


def test_external_send_runs_without_holding_business_or_operation_locks(provider):
    _configure_delivery()
    world = _seed_world(closed=True)
    lock_checks: list[bool] = []

    def assert_unlocked(phone, params):
        with psycopg.connect(ADMIN_DB_URL) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT id FROM customers WHERE id = %s FOR UPDATE NOWAIT",
                    (world["customer_id"],),
                )
                cursor.execute(
                    "SELECT id FROM conversations WHERE id = %s FOR UPDATE NOWAIT",
                    (world["conversation_id"],),
                )
                cursor.execute(
                    "SELECT id FROM cases WHERE conversation_id = %s FOR UPDATE NOWAIT",
                    (world["conversation_id"],),
                )
                cursor.execute(
                    "SELECT id FROM notification_operations "
                    "WHERE idempotency_key = ("
                    "SELECT 'case:' || id || ':emergency' FROM cases WHERE conversation_id = %s"
                    ") FOR UPDATE NOWAIT",
                    (world["conversation_id"],),
                )
            conn.rollback()
        lock_checks.append(True)
        return "wamid.unlocked"

    provider["template_delivery"] = assert_unlocked
    emergency_node.emergency(_state(world))

    assert lock_checks == [True]
    assert len(provider["template_calls"]) == 1
    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None


# ---------------------------------------------------------------------------
# 2 + 3 — crash after commit before send; sweep recovers once
# ---------------------------------------------------------------------------


def test_crash_after_safety_commit_recovers_via_sweep_once(provider, monkeypatch):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)
    _crash_before_notify(monkeypatch)

    result = emergency_node.emergency(_state(world))
    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in result["replies"])
    assert provider["template_calls"] == []
    assert provider["email_calls"] == []

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.emergency is True
        assert case.status == "escalado"
        assert case.notified_at is None
        operation = _emergency_operation(session, case.id)
        assert operation is not None
        assert operation.status == "pending"
        assert operation.attempts == 0
        now = datetime.now(timezone.utc)
        assert operation.next_attempt_at <= now
        assert operation.source_entity == "case"
        assert operation.source_id == str(case.id)
        assert operation.channel == "whatsapp"
        assert _audits(session, "notification.sent") == []
        # The operator panel notice is already durable from the safety tx.
        assert _panel_operation(session, case.id) is not None
        case_id = case.id

    assert notifications.sweep_due_operations(limit=10) == 1

    assert provider["template_calls"] == [
        (OWNER_WHATSAPP, ["Ana", world["phone"], "sin ubicación", EMERGENCY_TEXT], "emergency_alert")
    ]
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.notified_at is not None
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert _attempts(session, operation.id)[0].status == "sent"
        assert len(_audits(session, "notification.sent")) == 1
        assert len(session.scalars(select(NotificationOperation)).all()) == 2

    # Second sweep finds nothing to re-send.
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["template_calls"]) == 1
    with SessionLocal() as session:
        assert len(_audits(session, "notification.sent")) == 1
        assert len(session.scalars(select(NotificationOperation)).all()) == 2


# ---------------------------------------------------------------------------
# 7 — process restart: fresh engine/session + the startup sweep entry point
# ---------------------------------------------------------------------------


def test_process_restart_recovers_pending_operation_with_startup_sweep(provider, monkeypatch):
    from app.ops.sweep import run as run_startup_sweep

    _configure_delivery()
    world = _seed_world(closed=True)
    _crash_before_notify(monkeypatch)
    emergency_node.emergency(_state(world))
    assert provider["template_calls"] == []

    # Drop pooled connections to model a brand-new process using the persisted row.
    engine.dispose()
    assert run_startup_sweep(limit=10) == 1

    assert len(provider["template_calls"]) == 1
    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert len(_audits(session, "notification.sent")) == 1
    assert notifications.sweep_due_operations(limit=10) == 0


# ---------------------------------------------------------------------------
# 4 — failure before commit rolls back case + operation together
# ---------------------------------------------------------------------------


def test_failure_before_commit_rolls_back_case_state_and_operation(provider, monkeypatch):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)

    def explode(_session):
        raise RuntimeError("boom before commit")

    monkeypatch.setattr(emergency_node, "_protocol_replies", explode)

    with pytest.raises(RuntimeError, match="boom before commit"):
        emergency_node.emergency(_state(world))

    assert provider["template_calls"] == []
    assert provider["email_calls"] == []
    with SessionLocal() as session:
        assert session.scalars(select(Case)).all() == []
        assert session.scalars(select(NotificationOperation)).all() == []
        assert session.scalars(select(PanelNotification)).all() == []
        assert _audits(session, "notification.sent") == []
        assert _audits(session, "conversation.emergency_detected") == []
        assert session.get(Conversation, world["conversation_id"]).state is not ConvState.HUMAN
        assert session.get(Customer, world["customer_id"]).state is CustomerState.FINALIZADO


# ---------------------------------------------------------------------------
# 6 — enqueue failure inside the safety tx is contained and observable
# ---------------------------------------------------------------------------


def test_enqueue_failure_keeps_safety_state_and_still_notifies_best_effort(
    provider, monkeypatch, caplog
):
    _configure_delivery()
    world = _seed_world(closed=True)

    def fail_enqueue(*_args, **_kwargs):
        raise RuntimeError("enqueue write failed")

    monkeypatch.setattr(emergency_node, "enqueue_emergency_notification", fail_enqueue)

    result = emergency_node.emergency(_state(world))

    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in result["replies"])
    assert any(
        "emergency alert enqueue failed" in record.getMessage()
        for record in caplog.records
    )
    # Best-effort delivery after commit still happened.
    assert len(provider["template_calls"]) == 1
    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.emergency is True
        assert case.status == "escalado"
        assert session.get(Conversation, world["conversation_id"]).state is ConvState.HUMAN
        assert case.notified_at is not None
        enqueue_failed = _audits(session, "notification.enqueue_failed")
        assert len(enqueue_failed) == 1
        assert enqueue_failed[0].entity == "case"
        assert enqueue_failed[0].entity_id == str(case.id)
        assert "enqueue write failed" in enqueue_failed[0].after["error"]
        operation = _emergency_operation(session, case.id)
        assert operation is not None
        assert (operation.status, operation.attempts) == ("sent", 1)


# ---------------------------------------------------------------------------
# 5 / 8 — explicit provider error and email fallback
# ---------------------------------------------------------------------------


def test_provider_error_falls_back_to_email_and_does_not_resend_on_sweep(provider):
    _configure_delivery()
    world = _seed_world(closed=True)
    provider["template_outcome"] = RuntimeError("meta rejected emergency_alert")

    emergency_node.emergency(_state(world))

    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 1
    recipient, subject, body = provider["email_calls"][0]
    assert recipient == OWNER_EMAIL
    assert "EMERGENCIA" in body
    assert EMERGENCY_TEXT in body
    assert world["phone"] in body

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        attempts = _attempts(session, operation.id)
        assert [a.status for a in attempts] == ["sent"]
        assert attempts[0].external_id == f"email:{OWNER_EMAIL}"

        failed = _audits(session, "notification.failed")
        assert [(row.after["channel"], row.after["recipient"]) for row in failed] == [
            ("whatsapp", OWNER_WHATSAPP)
        ]
        sent = _audits(session, "notification.sent")
        assert [(row.after["channel"], row.after["recipient"]) for row in sent] == [
            ("email", OWNER_EMAIL)
        ]

    # Email confirmed delivery, so the operation is terminal: no duplicate resend.
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 1


def test_provider_and_email_failure_stays_retryable_then_sweep_recovers_once(provider):
    _configure_delivery()
    world = _seed_world(closed=True)
    provider["template_outcome"] = RuntimeError("meta rejected emergency_alert")
    provider["email_outcome"] = RuntimeError("smtp refused")

    emergency_node.emergency(_state(world))

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("retryable", 1)
        assert operation.error is not None
        assert operation.next_attempt_at > datetime.now(timezone.utc)
        attempts = _attempts(session, operation.id)
        assert [(a.status, bool(a.error)) for a in attempts] == [("failed", True)]
        failed = _audits(session, "notification.failed")
        assert {row.after["channel"] for row in failed} == {"whatsapp", "email"}
        assert len(failed) == 2
        assert _audits(session, "notification.sent") == []
        next_attempt_at = operation.next_attempt_at

    # Not due yet: sweep leaves it pending recovery.
    assert notifications.sweep_due_operations(limit=10) == 0

    provider["template_outcome"] = None
    provider["email_outcome"] = None
    assert notifications.sweep_due_operations(
        limit=10, now=next_attempt_at + timedelta(seconds=1)
    ) == 1

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("sent", 2)
        assert [a.status for a in _attempts(session, operation.id)] == ["failed", "sent"]
        sent = _audits(session, "notification.sent")
        assert len(sent) == 1
        assert sent[0].after["channel"] == "whatsapp"
        assert len(
            session.scalars(
                select(NotificationOperation).where(
                    NotificationOperation.source_entity == "case"
                )
            ).all()
        ) == 1

    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["template_calls"]) == 2
    assert len(provider["email_calls"]) == 1


def test_smtp_greeting_disconnect_stays_retryable_then_sweep_recovers_once(
    provider, monkeypatch
):
    """R3-001: SMTP disconnect before the body is sent is a definitive failure."""
    _configure_delivery()
    world = _seed_world(closed=True)
    provider["template_outcome"] = RuntimeError("meta rejected emergency_alert")
    simulated_send_email = notify.send_email

    class _GreetingDisconnectSMTP:
        def __init__(self, host, port):
            raise smtplib.SMTPServerDisconnected("connection closed during greeting")

    monkeypatch.setattr(notify, "send_email", _REAL_SEND_EMAIL)
    monkeypatch.setattr(notify.smtplib, "SMTP", _GreetingDisconnectSMTP)

    emergency_node.emergency(_state(world))

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is None
        operation = _emergency_operation(session, case.id)
        assert operation.status == "retryable"
        assert operation.status != "permanently_failed"
        assert operation.attempts == 1
        assert operation.error is not None
        assert "Unknown delivery outcome" not in operation.error
        assert operation.next_attempt_at > datetime.now(timezone.utc)
        attempts = _attempts(session, operation.id)
        assert [a.status for a in attempts] == ["failed"]
        assert _audits(session, "notification.outcome_unknown") == []
        assert _audits(session, "notification.sent") == []
        failed = _audits(session, "notification.failed")
        assert {row.after["channel"] for row in failed} == {"whatsapp", "email"}
        next_attempt_at = operation.next_attempt_at

    provider["template_outcome"] = None
    monkeypatch.setattr(notify, "send_email", simulated_send_email)
    assert notifications.sweep_due_operations(
        limit=10, now=next_attempt_at + timedelta(seconds=1)
    ) == 1

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("sent", 2)
        assert [a.status for a in _attempts(session, operation.id)] == ["failed", "sent"]
        sent = _audits(session, "notification.sent")
        assert len(sent) == 1
        assert sent[0].after["channel"] == "whatsapp"
        assert len(
            session.scalars(
                select(NotificationOperation).where(
                    NotificationOperation.source_entity == "case"
                )
            ).all()
        ) == 1

    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["template_calls"]) == 2
    assert len(provider["email_calls"]) == 0


# ---------------------------------------------------------------------------
# 7 — timeout with unknown delivery outcome
# ---------------------------------------------------------------------------


def test_timeout_with_unknown_outcome_is_surfaced_and_never_marked_delivered(provider):
    _configure_delivery()
    world = _seed_world(closed=True)
    request = httpx.Request("POST", "https://graph.facebook.com/v20.0/123456789/messages")
    provider["template_outcome"] = httpx.ReadTimeout("timed out waiting for provider", request=request)
    provider["email_outcome"] = TimeoutError("smtp socket timed out")

    emergency_node.emergency(_state(world))

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is None  # unknown outcome is NOT a confirmed delivery
        operation = _emergency_operation(session, case.id)
        assert operation.status == "permanently_failed"
        assert "Unknown delivery outcome; manual review required" in (operation.error or "")
        assert operation.attempts == 1
        attempts = _attempts(session, operation.id)
        assert [a.status for a in attempts] == ["unknown"]
        outcome_unknown = _audits(session, "notification.outcome_unknown")
        assert any(row.after.get("channel") == "whatsapp" for row in outcome_unknown)
        failed = _audits(session, "notification.failed")
        assert {row.after["channel"] for row in failed} == {"whatsapp", "email"}
        assert _audits(session, "notification.sent") == []

    # Definitive terminal state for manual review: sweep does not silently resend.
    assert notifications.sweep_due_operations(
        limit=10, now=datetime.now(timezone.utc) + timedelta(hours=1)
    ) == 0
    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 1


def test_timeout_with_email_fallback_confirms_delivery_and_surfaces_unknown_whatsapp(
    provider,
):
    _configure_delivery()
    world = _seed_world(closed=True)
    request = httpx.Request("POST", "https://graph.facebook.com/v20.0/123456789/messages")
    provider["template_outcome"] = httpx.ReadTimeout("timed out waiting for provider", request=request)

    emergency_node.emergency(_state(world))

    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 1
    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.notified_at is not None
        operation = _emergency_operation(session, case.id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        outcome_unknown = _audits(session, "notification.outcome_unknown")
        assert any(row.after.get("channel") == "whatsapp" for row in outcome_unknown)
        sent = _audits(session, "notification.sent")
        assert [(row.after["channel"], row.after["recipient"]) for row in sent] == [
            ("email", OWNER_EMAIL)
        ]
    assert notifications.sweep_due_operations(limit=10) == 0
    assert len(provider["email_calls"]) == 1


# ---------------------------------------------------------------------------
# 9 + 10 — reprocessing dedupe and distinct emergencies
# ---------------------------------------------------------------------------


def test_reprocessing_same_emergency_event_does_not_duplicate_any_delivery(provider):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)

    emergency_node.emergency(_state(world))
    with SessionLocal() as session:
        case_id = _case_for_conversation(session, world["conversation_id"]).id
        first_notified_at = session.get(Case, case_id).notified_at
        assert first_notified_at is not None

    # Retried/reprocessed event on the same case: safety state is re-asserted,
    # no second operation, delivery, panel row or success audit.
    emergency_node.emergency(_state(world))

    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 0
    with SessionLocal() as session:
        cases = session.scalars(select(Case)).all()
        assert len(cases) == 1 and cases[0].id == case_id
        assert cases[0].notified_at == first_notified_at
        operations = session.scalars(select(NotificationOperation)).all()
        assert len(operations) == 2  # one owner alert + one panel notice
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert len(_attempts(session, operation.id)) == 1
        assert len(_audits(session, "notification.sent")) == 1
        assert len(session.scalars(select(PanelNotification)).all()) == 1
        assert len(_audits(session, "customer.state_derived")) == 1

    assert notifications.sweep_due_operations(limit=10) == 0

    # A direct replay of the delivery entry point returns the recorded outcome.
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        customer = session.get(Customer, case.customer_id)
        conversation = session.get(Conversation, case.conversation_id)
        replayed = notify.send_emergency_notification(
            session, case, customer, conversation, context=EMERGENCY_TEXT
        )
        session.commit()
    assert replayed == {"channel": "whatsapp", "wamid": "wamid.test-1"}
    assert len(provider["template_calls"]) == 1


def test_two_distinct_emergency_cases_deliver_distinct_alerts(provider):
    _configure_delivery()
    first = _seed_world(closed=True)
    second = _seed_world(closed=True)

    emergency_node.emergency(_state(first, "hay una fuga de gas en la cocina"))
    emergency_node.emergency(_state(second, "sale humo del calefont"))

    assert len(provider["template_calls"]) == 2
    assert {call[1][3] for call in provider["template_calls"]} == {
        "hay una fuga de gas en la cocina",
        "sale humo del calefont",
    }
    with SessionLocal() as session:
        first_case = _case_for_conversation(session, first["conversation_id"])
        second_case = _case_for_conversation(session, second["conversation_id"])
        assert first_case.id != second_case.id
        operations = session.scalars(
            select(NotificationOperation)
            .where(NotificationOperation.source_entity == "case")
            .order_by(NotificationOperation.id)
        ).all()
        assert [(op.idempotency_key, op.status) for op in operations] == [
            (f"case:{first_case.id}:emergency", "sent"),
            (f"case:{second_case.id}:emergency", "sent"),
        ]
        assert first_case.notified_at is not None
        assert second_case.notified_at is not None
        assert len(_audits(session, "notification.sent")) == 2
    assert notifications.sweep_due_operations(limit=10) == 0


# ---------------------------------------------------------------------------
# 8 — concurrency: immediate delivery vs sweep (both orders, deterministic)
# ---------------------------------------------------------------------------


def test_concurrent_sweep_does_not_duplicate_in_flight_immediate_delivery(provider, monkeypatch):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)
    _crash_before_notify(monkeypatch)
    emergency_node.emergency(_state(world))
    with SessionLocal() as session:
        case_id = _case_for_conversation(session, world["conversation_id"]).id

    started = threading.Event()
    release = threading.Event()

    def blocking_template(phone, params):
        started.set()
        assert release.wait(timeout=10)
        return "wamid.immediate"

    provider["template_delivery"] = blocking_template
    results: dict[str, object] = {}
    errors: list[BaseException] = []

    def immediate_delivery():
        try:
            with SessionLocal() as session:
                case = session.get(Case, case_id)
                customer = session.get(Customer, case.customer_id)
                conversation = session.get(Conversation, case.conversation_id)
                results["immediate"] = notify.send_emergency_notification(
                    session,
                    case,
                    customer,
                    conversation,
                    context=EMERGENCY_TEXT,
                    yield_transaction=True,
                )
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
            started.set()

    thread = threading.Thread(target=immediate_delivery)
    thread.start()
    assert started.wait(timeout=10)

    # While the immediate delivery is in flight the row is claimed ('sending'):
    # the sweep must not claim or send it again.
    with SessionLocal() as observer:
        assert _emergency_operation(observer, case_id).status == "sending"
    assert notifications.sweep_due_operations(limit=10) == 0

    release.set()
    thread.join(timeout=15)
    assert not thread.is_alive()
    assert errors == []
    assert results["immediate"]["channel"] == "whatsapp"

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.notified_at is not None
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert len(_audits(session, "notification.sent")) == 1
    assert len(provider["template_calls"]) == 1
    assert len(provider["email_calls"]) == 0
    assert notifications.sweep_due_operations(limit=10) == 0


def test_concurrent_immediate_delivery_does_not_duplicate_in_flight_sweep(provider, monkeypatch):
    _configure_delivery()
    world = _seed_world(closed=True)
    _crash_before_notify(monkeypatch)
    emergency_node.emergency(_state(world))
    with SessionLocal() as session:
        case_id = _case_for_conversation(session, world["conversation_id"]).id

    started = threading.Event()
    release = threading.Event()

    def blocking_template(phone, params):
        started.set()
        assert release.wait(timeout=10)
        return "wamid.sweep"

    provider["template_delivery"] = blocking_template
    sweep_result: list[int] = []
    errors: list[BaseException] = []

    def sweep_delivery():
        try:
            sweep_result.append(notifications.sweep_due_operations(limit=10))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)
            started.set()

    thread = threading.Thread(target=sweep_delivery)
    thread.start()
    assert started.wait(timeout=10)

    # The sweep committed its claim before the provider call; a concurrent
    # immediate delivery finds it already claimed and returns without sending.
    with SessionLocal() as observer:
        assert _emergency_operation(observer, case_id).status == "sending"
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        customer = session.get(Customer, case.customer_id)
        conversation = session.get(Conversation, case.conversation_id)
        immediate = notify.send_emergency_notification(
            session,
            case,
            customer,
            conversation,
            context=EMERGENCY_TEXT,
            yield_transaction=True,
        )
        session.commit()
    assert immediate == {"channel": "none", "wamid": None}
    assert len(provider["template_calls"]) == 1

    release.set()
    thread.join(timeout=15)
    assert not thread.is_alive()
    assert errors == []
    assert sweep_result == [1]

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.notified_at is not None
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("sent", 1)
        assert len(_audits(session, "notification.sent")) == 1
    assert len(provider["template_calls"]) == 1
    assert notifications.sweep_due_operations(limit=10) == 0


# ---------------------------------------------------------------------------
# 12 — operational visibility of pending and permanently failed deliveries
# ---------------------------------------------------------------------------


def test_pending_and_permanently_failed_deliveries_are_operationally_visible(
    provider, monkeypatch
):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)
    _crash_before_notify(monkeypatch)
    emergency_node.emergency(_state(world))
    with SessionLocal() as session:
        case_id = _case_for_conversation(session, world["conversation_id"]).id

    # Pending recovery is queryable before the sweep.
    with SessionLocal() as session:
        operation = _emergency_operation(session, case_id)
        assert operation.status == "pending"
        assert operation.attempts == 0
        assert operation.next_attempt_at <= datetime.now(timezone.utc)
        assert _audits(session, "notification.sent") == []

    # Exhaust the retry budget with a provider outage + failed email fallback.
    provider["template_outcome"] = RuntimeError("meta unavailable")
    provider["email_outcome"] = RuntimeError("smtp unavailable")
    with SessionLocal() as session:
        operation = _emergency_operation(session, case_id)
        operation.max_attempts = 2
        session.commit()
        first_due = operation.next_attempt_at

    assert notifications.sweep_due_operations(limit=10, now=first_due) == 0  # attempted, not delivered
    with SessionLocal() as session:
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("retryable", 1)
        assert operation.error is not None
        assert len(_audits(session, "notification.attempt_failed")) == 1
        second_due = operation.next_attempt_at

    assert notifications.sweep_due_operations(limit=10, now=second_due) == 0
    with SessionLocal() as session:
        operation = _emergency_operation(session, case_id)
        assert (operation.status, operation.attempts) == ("permanently_failed", 2)
        assert operation.error is not None
        assert len(_audits(session, "notification.exhausted")) == 1
        exhausted = _audits(session, "notification.exhausted")[0]
        assert exhausted.after["attempts"] == 2
        # Definitive failure is surfaced to the panel admins (existing mechanism).
        failure_operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == f"notification-failure:{operation.id}"
            )
        )
        assert failure_operation is not None
        assert failure_operation.channel == "panel"
        failure_rows = session.scalars(
            select(PanelNotification).where(
                PanelNotification.operation_id == failure_operation.id
            )
        ).all()
        assert [row.user_id for row in failure_rows] == [world["admin_id"]]
        assert failure_rows[0].title == "Falló una notificación"
        case = session.get(Case, case_id)
        assert case.notified_at is None
        assert _audits(session, "notification.sent") == []

    # Terminal failure is not retried by later sweeps.
    assert notifications.sweep_due_operations(
        limit=10, now=second_due + timedelta(days=1)
    ) == 0
    assert len(provider["template_calls"]) == 2
    assert len(provider["email_calls"]) == 2


def test_post_commit_notify_bookkeeping_error_is_contained_and_alert_stays_recoverable(
    provider, monkeypatch
):
    _configure_delivery()
    world = _seed_world(closed=True, admin=True)

    def fail_delivery(**_kwargs):
        raise RuntimeError("transient database error after safety commit")

    monkeypatch.setattr(emergency_node, "_deliver_emergency_alert", fail_delivery)

    result = emergency_node.emergency(_state(world))

    assert result["emergency"] is True
    assert any("INSTRUCCIONES DE SEGURIDAD" in reply for reply in result["replies"])
    assert provider["template_calls"] == []

    with SessionLocal() as session:
        case = _case_for_conversation(session, world["conversation_id"])
        assert case.emergency is True
        assert case.notified_at is None
        operation = _emergency_operation(session, case.id)
        assert operation is not None
        assert (operation.status, operation.attempts) == ("pending", 0)
        case_id = case.id

    # The durable pending row is what the sweep recovers after the interruption.
    assert notifications.sweep_due_operations(limit=10) >= 1
    assert provider["template_calls"] == [
        (OWNER_WHATSAPP, ["Ana", world["phone"], "sin ubicación", EMERGENCY_TEXT], "emergency_alert")
    ]
    with SessionLocal() as session:
        assert session.get(Case, case_id).notified_at is not None
