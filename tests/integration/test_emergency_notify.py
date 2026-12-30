"""T4.3 integration tests — emergency owner/technician notification (EM-4).

Scenarios mapped 1:1 from
openspec/changes/hito-1-setup-whatsapp/specs/emergency-detection/spec.md:

- EM-4 "Notification sent": a strong emergency hit sends the WhatsApp
  utility template `emergency_alert` to the configured owner/technician
  number (customer phone, location when known, context) — Meta mocked via
  respx; the case is flagged + notification audited (SH-5)
- EM-4 email fallback: when WhatsApp fails (Meta error / template not
  approved) a plain-text email goes to `notify.owner_email` via stdlib
  smtplib — smtplib.SMTP is patched, never a real SMTP server
- The notification NEVER blocks the safety reply (EM-3): total failure
  audits `notification.failed` and the chat reply still lands
- Settings defaults (notify.owner_email / notify.owner_whatsapp /
  notify.smtp_host / notify.smtp_from) registered per SETTINGS_DEFAULTS

Part 1 (service): direct calls against the migrated pgvector test DB.
Part 2 (graph): full-graph strong hit fires the notification automatically.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import message_from_string
from threading import Barrier
from typing import Callable

import httpx

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation  # noqa: E402
from app.chat.state import get_or_create_conversation  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    Case,
    Conversation,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationOperation,
)
from app.services import notifications, notify  # noqa: E402
from app.services.customers import get_or_create_customer  # noqa: E402
from app.services.settings import (  # noqa: E402
    DEFAULT_OWNER_EMAIL,
    DEFAULT_OWNER_WHATSAPP,
    DEFAULT_SMTP_FROM,
    DEFAULT_SMTP_HOST,
    SETTINGS_DEFAULTS,
    set_setting,
)
from app.webhook import ingest  # noqa: E402
from _testdb import admin_database_url  # noqa: E402

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_db(migrated_db):
    """Reset chat + settings tables before every test (shared test DB)."""
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, notification_attempts, notification_operations, settings, panel_secrets, audit_log, conversation_events, cases, messages, "
            "conversations, customer_notes, customers RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture(autouse=True)
def immediate_emergency_dispatch(monkeypatch):
    """Test double for the after-commit worker: deliver immediately, deterministically."""

    def _dispatch(operation_ids=None, **kwargs):
        with SessionLocal() as session:
            notifications.process_emergency_operations(session, operation_ids=operation_ids)
            session.commit()

    monkeypatch.setattr(notifications, "dispatch_emergency_operations", _dispatch)


# ---------------------------------------------------------------------------
# SMTP fakes — tests MUST never reach a real SMTP server (stdlib smtplib).
# ---------------------------------------------------------------------------


def _capturing_smtp(sent_emails: list) -> Callable:
    """Return an smtplib.SMTP replacement recording (from, tos, msg) tuples."""

    def factory(*args, **kwargs):
        class _Fake:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def sendmail(self, from_addr, to_addrs, msg):
                sent_emails.append((from_addr, to_addrs, msg))

        return _Fake()

    return factory


def _failing_smtp(*args, **kwargs):
    raise OSError("SMTP connection refused")


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------


def _seed_case(**overrides) -> tuple[int, int, int]:
    """Seed customer + conversation + emergency case; returns (case, customer, conv)."""
    values = {"status": "escalado", "emergency": True, **overrides}
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, "+56912345678")
        case = Case(
            conversation_id=conv.id,
            customer_id=customer.id,
            **values,
        )
        session.add(case)
        session.commit()
        return case.id, customer.id, conv.id


def _audit_rows() -> list[AuditLog]:
    with SessionLocal() as session:
        return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


def _template_body(request: httpx.Request) -> dict:
    return json.loads(request.content)


def _start_conversation() -> int:
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, "+56912345678")
        session.commit()
        return conv.id


def _turn(conv_id: int, text: str, wamid: str) -> list[str]:
    """Append an inbound message and run the graph (replies persisted)."""
    with SessionLocal() as session:
        session.add(
            Message(
                wamid=wamid,
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text=text,
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        message = session.scalars(
            select(Message).where(Message.conversation_id == conv_id, Message.wamid == wamid)
        ).one()
        replies = run_conversation(session, message)
        session.commit()
        return replies


# ---------------------------------------------------------------------------
# Part 1 — settings defaults (SETTINGS_DEFAULTS pattern, T4.1)
# ---------------------------------------------------------------------------


OWNER_WHATSAPP = "+56900000999"


def _configure_owner_whatsapp(value: str = OWNER_WHATSAPP) -> None:
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", value)
        session.commit()


OWNER_EMAIL = "owner@example.com"


def _configure_owner_email(value: str = OWNER_EMAIL) -> None:
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", value)
        session.commit()


def test_notify_settings_defaults_registered():
    # unconfigured keys must behave out of the box (SS "works first run")
    assert SETTINGS_DEFAULTS["notify.owner_email"] == DEFAULT_OWNER_EMAIL
    assert SETTINGS_DEFAULTS["notify.owner_whatsapp"] == DEFAULT_OWNER_WHATSAPP == ""
    assert SETTINGS_DEFAULTS["notify.smtp_host"] == DEFAULT_SMTP_HOST
    assert SETTINGS_DEFAULTS["notify.smtp_from"] == DEFAULT_SMTP_FROM


# ---------------------------------------------------------------------------
# Part 1 — send_emergency_notification (EM-4 primary channel: WhatsApp template)
# ---------------------------------------------------------------------------


def _call_notification(case_id: int, context: str, **conv_data) -> dict:
    """Run send_emergency_notification against the seeded case; returns result."""
    with SessionLocal() as session:
        from app.models import Customer

        case = session.get(Case, case_id)
        customer = session.get(Customer, case.customer_id)
        conv = session.get(Conversation, case.conversation_id)
        if conv_data:
            conv.captured_data = conv_data
        result = notify.send_emergency_notification(
            session, case, customer, conv, context=context
        )
        session.commit()
        return result


def test_template_goes_to_owner_with_phone_and_context(mock_meta_send):
    _configure_owner_whatsapp()
    case_id, _, _ = _seed_case()
    result = _call_notification(case_id, "hay una fuga de gas en el calefont")

    assert result["channel"] == "queued"
    assert result["wamid"] is None

    body = _template_body(mock_meta_send.calls.last.request)
    assert body["to"] == OWNER_WHATSAPP
    assert body["type"] == "template"
    assert body["template"]["name"] == "emergency_alert"
    assert body["template"]["language"]["code"] == "es"
    params = [p["text"] for p in body["template"]["components"][0]["parameters"]]
    assert params[0] == "sin nombre"  # customer name fallback
    assert params[1] == "+56912345678"  # customer phone
    assert params[3] == "hay una fuga de gas en el calefont"  # context

    # EM-4: case notified + SH-5 audit with channel/recipient/cost
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.notified_at is not None
    sent = [a for a in _audit_rows() if a.action == "notification.sent"]
    assert len(sent) == 1
    assert sent[0].entity == "case"
    assert sent[0].after["channel"] == "whatsapp"
    assert sent[0].after["recipient"] == OWNER_WHATSAPP
    assert sent[0].after["wamid"] == "wamid.out123"
    assert sent[0].after["cost_meta"] == pytest.approx(0.01)


def test_template_includes_location_from_captured_data(mock_meta_send):
    _configure_owner_whatsapp()
    case_id, _, _ = _seed_case()
    _call_notification(case_id, "hay olor a gas", address="Av. Siempre Viva 123, Providencia")

    body = _template_body(mock_meta_send.calls.last.request)
    params = [p["text"] for p in body["template"]["components"][0]["parameters"]]
    assert params[2] == "Av. Siempre Viva 123, Providencia"


# ---------------------------------------------------------------------------
# Part 1 — email fallback (EM-4; stdlib smtplib, no new dependency)
# ---------------------------------------------------------------------------


def test_email_fallback_on_whatsapp_failure(mock_meta_send, monkeypatch):
    """Meta error -> the explicitly configured legacy email still delivers."""
    _configure_owner_whatsapp()
    _configure_owner_email()
    mock_meta_send.routes[0].mock(
        return_value=httpx.Response(400, json={"error": {"code": 100, "message": "invalid"}})
    )
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))

    case_id, _, _ = _seed_case()
    result = _call_notification(case_id, "hay una fuga de gas en el calefont")

    assert result["channel"] == "queued"
    assert result["wamid"] is None
    assert len(sent_emails) == 1
    assert sent_emails[0][1] == [OWNER_EMAIL]
    # EmailMessage base64-encodes non-ASCII payloads — decode before asserting
    body_text = message_from_string(sent_emails[0][2]).get_payload(decode=True).decode()
    assert "fuga de gas" in body_text
    assert "+56912345678" in body_text  # customer phone in the body

    with SessionLocal() as session:
        assert session.get(Case, case_id).notified_at is not None
    actions = {a.action for a in _audit_rows()}
    assert "notification.failed" in actions  # whatsapp attempt
    assert "notification.sent" in actions  # email delivered independently
    email_audit = next(
        a
        for a in _audit_rows()
        if a.action == "notification.sent" and a.after["channel"] == "email"
    )
    assert email_audit.after["channel"] == "email"
    assert email_audit.after["recipient"] == OWNER_EMAIL


def test_both_channels_fail_audits_and_never_raises(mock_meta_send, monkeypatch):
    """Total failure: audited (SH-5), notified_at stays None, no exception."""
    _configure_owner_whatsapp()
    _configure_owner_email()
    mock_meta_send.routes[0].mock(
        return_value=httpx.Response(400, json={"error": {"code": 100, "message": "invalid"}})
    )
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _failing_smtp)

    case_id, _, _ = _seed_case()
    result = _call_notification(case_id, "hay un incendio en la casa")

    assert result["channel"] == "queued"
    with SessionLocal() as session:
        assert session.get(Case, case_id).notified_at is None
    failed = [a for a in _audit_rows() if a.action == "notification.failed"]
    assert len(failed) == 2  # whatsapp attempt + email attempt
    assert {a.after["channel"] for a in failed} == {"whatsapp", "email"}
    with SessionLocal() as session:
        operations = list(
            session.scalars(
                select(NotificationOperation).where(NotificationOperation.source_id == str(case_id))
            )
        )
        # Meta 400 is a permanent rejection (no retry); the SMTP refusal is transient.
        assert {(op.channel, op.status) for op in operations} == {
            ("whatsapp", "permanently_failed"),
            ("email", "retryable"),
        }


def test_unset_owner_whatsapp_skips_placeholder_and_falls_back_to_email(monkeypatch):
    """No placeholder phone is a destination; explicit legacy email is email-only."""
    _configure_owner_email()
    sent_emails: list = []
    template_calls: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda phone, params, *, template_name="emergency_alert": template_calls.append(
            (phone, params, template_name)
        ) or "wamid-should-not-send",
    )
    case_id, _, _ = _seed_case()

    result = _call_notification(case_id, "hay una fuga de gas en el calefont")

    assert result["channel"] == "queued"
    assert result["wamid"] is None
    assert len(sent_emails) == 1
    assert sent_emails[0][1] == [OWNER_EMAIL]
    assert template_calls == []
    assert [a for a in _audit_rows() if a.action == "notification.failed"] == []
    with SessionLocal() as session:
        operations = session.scalars(select(NotificationOperation)).all()
        assert [(op.channel, op.recipient) for op in operations] == [("email", OWNER_EMAIL)]


# ---------------------------------------------------------------------------
# Part 2 — graph: the emergency node fires the notification on a strong hit
# ---------------------------------------------------------------------------


def test_emergency_node_fires_notification_on_strong_hit(mock_openai_chat, mock_meta_send):
    _configure_owner_whatsapp()
    conv_id = _start_conversation()
    replies = _turn(conv_id, "hay una fuga de gas en el calefont", "wamid.nfy1")

    # EM-3: the safety protocol is still the chat reply
    assert any("INSTRUCCIONES DE SEGURIDAD" in r for r in replies)
    # EM-4: the owner/technician got the WhatsApp template (separate channel)
    template_calls = [
        c for c in mock_meta_send.calls if _template_body(c.request)["type"] == "template"
    ]
    assert len(template_calls) == 1
    assert _template_body(template_calls[0].request)["to"] == OWNER_WHATSAPP

    with SessionLocal() as session:
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        assert case.notified_at is not None
    sent = [a for a in _audit_rows() if a.action == "notification.sent"]
    assert len(sent) == 1
    assert sent[0].after["channel"] == "whatsapp"


def test_notification_failure_never_blocks_safety_reply(mock_openai_chat, mock_meta_send, monkeypatch):
    """EM-3: reply regardless — notification failures are logged, never blocking."""
    _configure_owner_whatsapp()
    _configure_owner_email()
    mock_meta_send.routes[0].mock(
        return_value=httpx.Response(400, json={"error": {"code": 100, "message": "invalid"}})
    )
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _failing_smtp)

    conv_id = _start_conversation()
    replies = _turn(conv_id, "hay una fuga de gas en el calefont", "wamid.nfy2")

    assert any("INSTRUCCIONES DE SEGURIDAD" in r for r in replies)
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        assert conv.state.value == "human"
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        assert case.emergency is True
        assert case.notified_at is None  # nothing delivered -> retry allowed
    failed = [a for a in _audit_rows() if a.action == "notification.failed"]
    assert len(failed) == 2


# ---------------------------------------------------------------------------
# Part 3 — ack via reply keyword (T4.3.2; EM-4 "Notification acknowledged")
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["ok", "listo", "recibido", "gracias", "OK", "Ok, gracias", "gracias!", "recibido, ok"],
)
def test_is_ack_message_true(text):
    assert notify.is_ack_message(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "ok pero no funciona",
        "no gracias",
        "gracias por tu ayuda",
        "hola",
        "sí",
        "",
        "revisa mi calefont",
    ],
)
def test_is_ack_message_false(text):
    assert notify.is_ack_message(text) is False


def test_customer_receipt_records_audit_without_acknowledging_case():
    case_id, _, conv_id = _seed_case()
    with SessionLocal() as session:
        recorded = notify.record_customer_receipt_if_ack(
            session, conv_id, "ok gracias"
        )
        session.commit()
        assert recorded is True
        case = session.get(Case, case_id)
        assert case.acknowledged_at is None
        assert case.ack_by is None

    assert [a for a in _audit_rows() if a.action == "case.acknowledged"] == []
    receipts = [a for a in _audit_rows() if a.action == "case.customer_receipt"]
    assert len(receipts) == 1
    receipt = receipts[0]
    assert receipt.actor == "system"
    assert receipt.entity == "case"
    assert receipt.entity_id == str(case_id)
    assert receipt.after == {
        "conversation_id": conv_id,
        "pending_case_ids": [case_id],
        "source": "customer_reply",
        "ack_words": True,
    }
    assert "ok gracias" not in str(receipt.after)


def test_customer_receipt_audits_recent_pending_case_and_all_pending_ids():
    case_id, customer_id, conv_id = _seed_case()
    with SessionLocal() as session:
        second = Case(
            conversation_id=conv_id,
            customer_id=customer_id,
            status="abierto",
            emergency=True,
        )
        session.add(second)
        session.flush()
        second_id = second.id
        session.commit()

    with SessionLocal() as session:
        assert notify.record_customer_receipt_if_ack(session, conv_id, "listo") is True
        session.commit()

    receipt = [a for a in _audit_rows() if a.action == "case.customer_receipt"][0]
    assert receipt.entity_id == str(second_id)
    assert receipt.after["pending_case_ids"] == [second_id, case_id]
    with SessionLocal() as session:
        assert session.get(Case, case_id).acknowledged_at is None
        assert session.get(Case, second_id).acknowledged_at is None


def test_customer_receipt_ignored_when_already_acknowledged():
    case_id, _, conv_id = _seed_case(
        acknowledged_at=datetime.now(timezone.utc), ack_by="panel"
    )
    with SessionLocal() as session:
        assert (
            notify.record_customer_receipt_if_ack(session, conv_id, "ok") is False
        )
        session.commit()
    assert len([a for a in _audit_rows() if a.action == "case.customer_receipt"]) == 0


def test_emergency_failure_preserves_existing_ack_and_audits_durable_attempt(
    mock_meta_send, monkeypatch
):
    _configure_owner_whatsapp()
    mock_meta_send.routes[0].mock(
        return_value=httpx.Response(400, json={"error": {"message": "invalid"}})
    )
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _failing_smtp)
    acknowledged = datetime.now(timezone.utc)
    case_id, _, _ = _seed_case(acknowledged_at=acknowledged, ack_by="panel")

    result = _call_notification(case_id, "incendio", address="Pasaje 1")

    assert result["channel"] == "queued"
    with SessionLocal() as session:
        case = session.get(Case, case_id)
        operations = list(
            session.scalars(
                select(NotificationOperation).where(NotificationOperation.source_id == str(case_id))
            )
        )
        assert case.acknowledged_at == acknowledged
        assert case.ack_by == "panel"
        # Only WhatsApp is configured (explicit legacy number); Meta 400 is a
        # permanent rejection, so the single operation is terminally failed.
        assert {(op.channel, op.status) for op in operations} == {
            ("whatsapp", "permanently_failed"),
        }


def test_customer_receipt_ignored_without_emergency_case():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, "+56912345678")
        session.commit()
        conv_id = conv.id
    with SessionLocal() as session:
        assert (
            notify.record_customer_receipt_if_ack(session, conv_id, "ok") is False
        )
        session.commit()
    assert len([a for a in _audit_rows() if a.action == "case.customer_receipt"]) == 0


def test_customer_receipt_does_not_select_manual_emergency_case():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conv = get_or_create_conversation(session, customer, "+56912345678")
        session.add(
            Case(
                conversation_id=None,
                customer_id=customer.id,
                status="escalado",
                emergency=True,
                acknowledged_at=None,
            )
        )
        session.commit()

        assert (
            notify.record_customer_receipt_if_ack(session, conv.id, "ok") is False
        )

    assert len([a for a in _audit_rows() if a.action == "case.customer_receipt"]) == 0


def test_customer_receipt_hooked_in_ingest_process_message(mock_meta_send):
    """The customer receipt check runs in webhook ingest without acknowledging."""
    case_id, _, conv_id = _seed_case()
    with SessionLocal() as session:
        session.get(Conversation, conv_id).captured_data = {"_pending": "name"}
        session.commit()
    with SessionLocal() as session:
        session.add(
            Message(
                conversation_id=conv_id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="ok",
                status=MessageStatus.RECEIVED,
            )
        )
        session.commit()
        message = session.scalars(
            select(Message)
            .where(Message.conversation_id == conv_id, Message.direction == MessageDirection.INBOUND)
        ).one()
        ingest.process_message(session, message)
        session.commit()
        case = session.get(Case, case_id)
        assert case.acknowledged_at is None
        assert case.ack_by is None
    assert [a for a in _audit_rows() if a.action == "case.acknowledged"] == []
    assert len([a for a in _audit_rows() if a.action == "case.customer_receipt"]) == 1


def test_operator_acknowledge_persists_identity_time_and_stops_reminders(monkeypatch):
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    case_id, _, _ = _seed_case(notified_at=old)

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert notify.acknowledge_case(session, case, actor="oper") is True
        session.commit()
        acknowledged_at = case.acknowledged_at
        assert acknowledged_at is not None
        assert case.ack_by == "oper"

    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 0
        session.commit()

    assert sent_emails == []
    with SessionLocal() as session:
        row = session.get(Case, case_id)
        assert row.ack_by == "oper"
        assert row.acknowledged_at == acknowledged_at
        assert row.reminder_count == 0
    audits = [a for a in _audit_rows() if a.action == "case.acknowledged"]
    assert len(audits) == 1
    assert audits[0].actor == "oper"
    assert audits[0].after["ack_by"] == "oper"
    assert audits[0].after["channel"] == "panel"


def test_legacy_customer_reply_row_can_be_claimed_by_team_but_closed_cannot():
    legacy_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
    legacy_case_id, customer_id, conv_id = _seed_case(
        acknowledged_at=legacy_at, ack_by="customer_reply"
    )
    closed_id, _, _ = _seed_case()
    with SessionLocal() as session:
        row = session.get(Case, closed_id)
        row.status = "cerrado"
        session.commit()

    with SessionLocal() as session:
        legacy = session.get(Case, legacy_case_id)
        assert notify.acknowledge_case(session, legacy, actor="oper") is True
        session.commit()
        assert legacy.ack_by == "oper"
        assert legacy.acknowledged_at > legacy_at

    with SessionLocal() as session:
        closed = session.get(Case, closed_id)
        assert notify.acknowledge_case(session, closed, actor="oper") is False
        session.commit()
        assert closed.acknowledged_at is None
        assert closed.ack_by is None

    audits = [a for a in _audit_rows() if a.action == "case.acknowledged"]
    assert len(audits) == 1
    assert audits[0].entity_id == str(legacy_case_id)
    assert audits[0].actor == "oper"


def test_concurrent_acknowledge_case_first_wins_and_second_sees_updated_state():
    case_id, _, _ = _seed_case()
    barrier = Barrier(2)

    def attempt(actor: str):
        with SessionLocal() as session:
            case = session.get(Case, case_id)
            barrier.wait()
            won = notify.acknowledge_case(session, case, actor=actor)
            session.commit()
            return actor, won, case.ack_by, case.acknowledged_at

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("oper-one", "oper-two")))

    winners = [result for result in results if result[1]]
    assert len(winners) == 1
    winner_actor, _, _, winner_at = winners[0]
    assert winner_at is not None
    assert all(result[2] == winner_actor for result in results)
    assert all(result[3] == winner_at for result in results)
    with SessionLocal() as session:
        row = session.get(Case, case_id)
        assert row.ack_by == winner_actor
        assert row.acknowledged_at == winner_at
        audits = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "case.acknowledged",
                AuditLog.entity_id == str(case_id),
            )
        ).all()
        assert len(audits) == 1
        assert audits[0].actor == winner_actor


def test_customer_receipt_does_not_stop_reminders(monkeypatch):
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    case_id, _, conv_id = _seed_case(notified_at=old)

    with SessionLocal() as session:
        assert notify.record_customer_receipt_if_ack(session, conv_id, "recibido") is True
        session.commit()
    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 1
        session.commit()

    assert len(sent_emails) == 1
    with SessionLocal() as session:
        row = session.get(Case, case_id)
        assert row.acknowledged_at is None
        assert row.ack_by is None
        assert row.reminder_count == 1


@pytest.mark.parametrize("status", ["cerrado", "finalizado", "cancelado"])
def test_closed_unacknowledged_case_gets_no_reminder(monkeypatch, status):
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    case_id, _, _ = _seed_case(status=status, notified_at=old)

    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 0
        session.commit()

    assert sent_emails == []
    with SessionLocal() as session:
        assert session.get(Case, case_id).reminder_count == 0


# ---------------------------------------------------------------------------
# Part 4 — reminder escalation: unacked > 15 min, reminder email max 2 (T4.3.2)
# ---------------------------------------------------------------------------


def test_reminder_sent_after_15min_and_capped(monkeypatch):
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))

    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    case_id, _, _ = _seed_case(notified_at=old)

    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 1
        session.commit()
        assert session.get(Case, case_id).reminder_count == 1
    assert len(sent_emails) == 1
    assert sent_emails[0][1] == ["reminders@example.com"]

    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 1
        session.commit()
    with SessionLocal() as session:
        # capped at MAX_REMINDERS — the third pass sends nothing
        assert notify.send_pending_emergency_reminders(session) == 0
        session.commit()
        assert session.get(Case, case_id).reminder_count == 2

    reminders = [a for a in _audit_rows() if a.action == "notification.reminder_sent"]
    assert len(reminders) == 2
    assert {r.after["recipient"] for r in reminders} == {"reminders@example.com"}


def test_reminder_skips_fresh_acked_and_capped_cases(monkeypatch):
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))

    now = datetime.now(timezone.utc)
    _seed_case(notified_at=now - timedelta(minutes=5))  # too fresh
    _seed_case(
        notified_at=now - timedelta(minutes=20),
        acknowledged_at=now,
        ack_by="customer_reply",
    )  # already acked
    _seed_case(notified_at=now - timedelta(minutes=20), reminder_count=2)  # capped

    with SessionLocal() as session:
        assert notify.send_pending_emergency_reminders(session) == 0
        session.commit()
    assert sent_emails == []


def test_reminder_tolerates_manual_case_without_conversation(monkeypatch):
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        # create_manual_case never sets notified_at; this defensive row shape
        # only pins that the sweep tolerates a null conversation reference.
        session.add(
            Case(
                conversation_id=None,
                customer_id=customer.id,
                status="escalado",
                emergency=True,
                notified_at=old,
                reminder_count=0,
            )
        )
        session.commit()

        assert notify.send_pending_emergency_reminders(session) == 1

    assert len(sent_emails) == 1
    body = message_from_string(sent_emails[0][2]).get_payload(decode=True).decode()
    assert "Ubicación: sin ubicación" in body


def test_sweep_received_triggers_reminders(monkeypatch):
    """Reminder sweep runs inside the existing webhook sweep (no scheduler)."""
    _configure_owner_email("reminders@example.com")
    sent_emails: list = []
    monkeypatch.setattr("app.services.notify.smtplib.SMTP", _capturing_smtp(sent_emails))

    case_id, _, _ = _seed_case(
        notified_at=datetime.now(timezone.utc) - timedelta(minutes=20)
    )
    ingest.sweep_received()  # no received messages; the reminder pass still runs

    with SessionLocal() as session:
        assert session.get(Case, case_id).reminder_count == 1
    assert len(sent_emails) == 1
