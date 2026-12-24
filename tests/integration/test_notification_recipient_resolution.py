"""Integration tests for global recipient resolution and its sender wiring (T2)."""

from __future__ import annotations

import smtplib
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest
from sqlalchemy import select

from _testdb import admin_database_url

from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    AuditLog,
    NotificationAttempt,
    NotificationOperation,
    NotificationRecipient,
    User,
    UserRole,
)
from app.services import costs, notification_recipients as nr, notifications
from app.services.settings import DEFAULT_OWNER_EMAIL, set_setting
from app.services.templates import TemplatePolicyError
from app.webhook.ingest import apply_delivery_statuses

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_resolution_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, notification_attempts, notification_operations, "
            "panel_notifications, push_subscriptions, notification_template_versions, "
            "audit_log, settings, panel_secrets, conversation_events, cases, messages, "
            "conversations, customer_notes, customers, users RESTART IDENTITY CASCADE"
        )
    yield
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE notification_recipients RESTART IDENTITY CASCADE")


def _add(category: str, name: str, channel: str, value: str) -> int:
    with SessionLocal() as session:
        row = nr.create_recipient(
            session,
            category=category,
            name=name,
            channel=channel,
            value=value,
            actor="admin",
        )
        session.commit()
        return row.id


def _audits(action: str | None = None):
    with SessionLocal() as session:
        query = select(AuditLog).order_by(AuditLog.id)
        if action is not None:
            query = query.where(AuditLog.action == action)
        return list(session.scalars(query))


def _operations():
    with SessionLocal() as session:
        return list(session.scalars(select(NotificationOperation).order_by(NotificationOperation.id)))


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def test_resolve_recipients_returns_normalized_rows_per_category_and_channel():
    _add("emergencies", "Guardia WA", "whatsapp", "+56 9 1111 2222")
    _add("emergencies", "Guardia Email", "email", " Guardia@Example.COM ")
    _add("costs", "Costos", "email", "costs@example.com")

    with SessionLocal() as session:
        emergencies = nr.resolve_recipients(session, "emergencies")
        only_email = nr.resolve_recipients(session, "emergencies", channel="email")
        costs_rows = nr.resolve_recipients(session, "costs")

    assert [(row["channel"], row["value"]) for row in emergencies] == [
        ("whatsapp", "+56911112222"),
        ("email", "guardia@example.com"),
    ]
    assert [row["name"] for row in emergencies] == ["Guardia WA", "Guardia Email"]
    assert [(row["channel"], row["value"]) for row in only_email] == [
        ("email", "guardia@example.com")
    ]
    assert [(row["channel"], row["value"]) for row in costs_rows] == [
        ("email", "costs@example.com")
    ]


def test_resolve_recipients_accepts_only_explicit_valid_non_default_legacy_destination():
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", " Owner@Example.COM ")
        set_setting(session, "notify.owner_whatsapp", "9 1234 5678")
        session.commit()

    with SessionLocal() as session:
        emergencies = nr.resolve_recipients(session, "emergencies")
        costs_rows = nr.resolve_recipients(session, "costs")
        only_email = nr.resolve_recipients(session, "emergencies", channel="email")

    assert [(row["channel"], row["value"]) for row in emergencies] == [
        ("whatsapp", "+56912345678"),
        ("email", "owner@example.com"),
    ]
    assert [(row["channel"], row["value"]) for row in costs_rows] == [
        ("whatsapp", "+56912345678"),
        ("email", "owner@example.com"),
    ]
    assert [(row["channel"], row["value"]) for row in only_email] == [
        ("email", "owner@example.com")
    ]


def test_resolve_recipients_rejects_legacy_default_and_audits_missing_deduped():
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", DEFAULT_OWNER_EMAIL)
        set_setting(session, "notify.owner_whatsapp", "")
        session.commit()

    with SessionLocal() as session:
        assert nr.resolve_recipients(session, "emergencies") == []
        session.commit()
        assert nr.resolve_recipients(session, "emergencies") == []
        session.commit()
        assert nr.resolve_recipients(session, "costs") == []
        session.commit()

    missing = _audits("notification_recipients.missing")
    assert [entry.entity_id for entry in missing] == ["emergencies", "costs"]
    assert missing[0].after["category"] == "emergencies"

    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "UPDATE audit_log SET created_at = %s "
            "WHERE action = %s AND entity_id = %s",
            (
                datetime.now(timezone.utc) - timedelta(minutes=16),
                "notification_recipients.missing",
                "emergencies",
            ),
        )
    with SessionLocal() as session:
        assert nr.resolve_recipients(session, "emergencies") == []
        session.commit()
    assert [
        entry.entity_id for entry in _audits("notification_recipients.missing")
    ] == ["emergencies", "costs", "emergencies"]


def test_emergency_reminders_inherits_emergencies_and_own_rows_override_per_channel():
    _add("emergencies", "Guardia WA", "whatsapp", "+56912345678")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")

    with SessionLocal() as session:
        inherited = nr.resolve_recipients(session, "emergency_reminders")
    assert [(row["channel"], row["value"]) for row in inherited] == [
        ("whatsapp", "+56912345678"),
        ("email", "guardia@example.com"),
    ]

    _add("emergency_reminders", "Recordatorio", "email", "reminders@example.com")
    with SessionLocal() as session:
        own = nr.resolve_recipients(session, "emergency_reminders")
    assert [(row["channel"], row["value"]) for row in own] == [
        ("whatsapp", "+56912345678"),
        ("email", "reminders@example.com"),
    ]


def test_emergency_reminders_inherits_per_channel_independently():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")
    _add("emergency_reminders", "Recordatorio WA", "whatsapp", "+56933334444")

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        email_only = nr.resolve_recipients(session, "emergency_reminders", channel="email")
        whatsapp_only = nr.resolve_recipients(session, "emergency_reminders", channel="whatsapp")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("whatsapp", "+56933334444"),
        ("email", "guardia@example.com"),
    ]
    assert [(row["channel"], row["value"]) for row in email_only] == [
        ("email", "guardia@example.com")
    ]
    assert [(row["channel"], row["value"]) for row in whatsapp_only] == [
        ("whatsapp", "+56933334444")
    ]


def test_emergency_reminders_own_email_does_not_block_inherited_whatsapp():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergency_reminders", "Recordatorio Email", "email", "reminders@example.com")

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        whatsapp_only = nr.resolve_recipients(session, "emergency_reminders", channel="whatsapp")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("whatsapp", "+56911112222"),
        ("email", "reminders@example.com"),
    ]
    assert [(row["channel"], row["value"]) for row in whatsapp_only] == [
        ("whatsapp", "+56911112222")
    ]


def test_emergency_reminders_with_both_channels_own_does_not_inherit():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")
    _add("emergency_reminders", "Recordatorio WA", "whatsapp", "+56933334444")
    _add("emergency_reminders", "Recordatorio Email", "email", "reminders@example.com")

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("whatsapp", "+56933334444"),
        ("email", "reminders@example.com"),
    ]


def test_emergency_reminders_without_own_rows_inherits_both_channels():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("whatsapp", "+56911112222"),
        ("email", "guardia@example.com"),
    ]


def test_explicit_inheritance_deactivation_blocks_that_channel_and_never_falls_back():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")
    _add("emergency_reminders", "Recordatorio WA", "whatsapp", "+56933334444")

    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "legacy@example.com")
        nr.set_inheritance_enabled(
            session,
            category="emergency_reminders",
            channel="email",
            enabled=False,
            actor="admin",
        )
        session.commit()

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        email_only = nr.resolve_recipients(session, "emergency_reminders", channel="email")
        whatsapp_only = nr.resolve_recipients(session, "emergency_reminders", channel="whatsapp")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("whatsapp", "+56933334444")
    ]
    assert email_only == []
    assert [(row["channel"], row["value"]) for row in whatsapp_only] == [
        ("whatsapp", "+56933334444")
    ]
    missing = _audits("notification_recipients.missing")
    assert any(
        entry.entity_id == "emergency_reminders" and entry.after["channel"] == "email"
        for entry in missing
    )


def test_explicit_inheritance_deactivation_for_whatsapp_keeps_own_email():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergency_reminders", "Recordatorio Email", "email", "reminders@example.com")

    with SessionLocal() as session:
        nr.set_inheritance_enabled(
            session,
            category="emergency_reminders",
            channel="whatsapp",
            enabled=False,
            actor="admin",
        )
        session.commit()

    with SessionLocal() as session:
        resolved = nr.resolve_recipients(session, "emergency_reminders")
        session.commit()

    assert [(row["channel"], row["value"]) for row in resolved] == [
        ("email", "reminders@example.com")
    ]


def test_list_by_category_reports_effective_configuration_per_channel():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")
    _add("emergency_reminders", "Recordatorio WA", "whatsapp", "+56933334444")

    with SessionLocal() as session:
        listed = nr.list_by_category(session)

    reminders = {entry["category"]: entry for entry in listed}["emergency_reminders"]
    assert reminders["missing"] is False
    assert reminders["effective"]["whatsapp"]["configured"] is True
    assert reminders["effective"]["whatsapp"]["source"] == "own"
    assert [row["value"] for row in reminders["effective"]["whatsapp"]["recipients"]] == [
        "+56933334444"
    ]
    assert reminders["effective"]["email"]["configured"] is True
    assert reminders["effective"]["email"]["source"] == "inherited"
    assert [row["value"] for row in reminders["effective"]["email"]["recipients"]] == [
        "guardia@example.com"
    ]
    assert reminders["inheritance"]["category"] == "emergencies"
    assert reminders["inheritance"]["channels"] == {"whatsapp": True, "email": True}


def test_emergency_reminders_with_only_whatsapp_reports_email_not_configured():
    _add("emergencies", "Guardia WA", "whatsapp", "+56911112222")
    _add("emergency_reminders", "Recordatorio WA", "whatsapp", "+56933334444")

    with SessionLocal() as session:
        listed = nr.list_by_category(session)

    reminders = {entry["category"]: entry for entry in listed}["emergency_reminders"]
    assert reminders["effective"]["whatsapp"]["configured"] is True
    assert reminders["effective"]["whatsapp"]["source"] == "own"
    assert reminders["effective"]["email"]["configured"] is False
    assert reminders["effective"]["email"]["missing"] is True
    assert reminders["effective"]["email"]["source"] == "none"
    assert reminders["effective"]["email"]["recipients"] == []
    assert reminders["missing"] is False
    assert reminders["inheritance"]["channels"] == {"whatsapp": True, "email": True}


def test_emergency_reminders_with_only_email_reports_whatsapp_not_configured():
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")
    _add("emergency_reminders", "Recordatorio Email", "email", "reminders@example.com")

    with SessionLocal() as session:
        listed = nr.list_by_category(session)

    reminders = {entry["category"]: entry for entry in listed}["emergency_reminders"]
    assert reminders["effective"]["email"]["configured"] is True
    assert reminders["effective"]["email"]["source"] == "own"
    assert reminders["effective"]["whatsapp"]["configured"] is False
    assert reminders["effective"]["whatsapp"]["missing"] is True
    assert reminders["effective"]["whatsapp"]["source"] == "none"


def test_list_effective_reflects_explicit_inheritance_deactivation():
    _add("emergencies", "Guardia Email", "email", "guardia@example.com")

    with SessionLocal() as session:
        nr.set_inheritance_enabled(
            session,
            category="emergency_reminders",
            channel="email",
            enabled=False,
            actor="admin",
        )
        session.commit()

    with SessionLocal() as session:
        listed = nr.list_by_category(session)

    reminders = {entry["category"]: entry for entry in listed}["emergency_reminders"]
    assert reminders["effective"]["email"]["configured"] is False
    assert reminders["effective"]["email"]["missing"] is True
    assert reminders["effective"]["email"]["source"] == "none"
    assert reminders["inheritance"]["channels"] == {"whatsapp": True, "email": False}



# ---------------------------------------------------------------------------
# Cost alerts
# ---------------------------------------------------------------------------


def test_cost_alert_resolves_costs_category_and_skips_whatsapp_without_template(monkeypatch):
    _add("costs", "Costos Email", "email", "costs@example.com")
    _add("costs", "Costos WA", "whatsapp", "+56900000222")
    with SessionLocal() as session:
        session.add(User(username="cost-admin", password_hash="unused", role=UserRole.ADMIN))
        session.commit()
    emails: list = []
    template_calls: list = []
    monkeypatch.setattr(
        costs,
        "send_email",
        lambda session, recipient, subject, body: emails.append((recipient, subject, body)),
    )
    monkeypatch.setattr(
        costs,
        "send_template",
        lambda *args, **kwargs: template_calls.append((args, kwargs)),
    )

    with SessionLocal() as session:
        assert costs.maybe_alert_owner(
            session, scope="conversation", entity_id="123", percent=80, spend=1.2
        )
        session.commit()

    assert [recipient for recipient, _subject, _body in emails] == ["costs@example.com"]
    assert template_calls == []
    with SessionLocal() as session:
        assert session.scalar(
            select(NotificationOperation.id).where(
                NotificationOperation.source_entity == "panel",
                NotificationOperation.channel == "panel",
            )
        ) is not None


# ---------------------------------------------------------------------------
# Operational alerts
# ---------------------------------------------------------------------------


def test_emit_operational_alert_dedupes_per_class_and_fixed_window():
    _add("operational", "Ops Email", "email", "ops@example.com")
    _add("operational", "Ops WA", "whatsapp", "+56900000333")
    window = datetime(2030, 1, 1, 12, 7, tzinfo=timezone.utc)

    with SessionLocal() as session:
        assert notifications.emit_operational_alert(
            session, "delivery_exhausted", "first failure", now=window
        ) == 2
        session.commit()
        assert notifications.emit_operational_alert(
            session, "delivery_exhausted", "second failure", now=window + timedelta(minutes=1)
        ) == 0
        session.commit()
        assert notifications.emit_operational_alert(
            session, "provider_rejected", "provider rejection", now=window
        ) == 2
        session.commit()
        assert notifications.emit_operational_alert(
            session, "delivery_exhausted", "next window", now=window + timedelta(minutes=15)
        ) == 2
        session.commit()

    operations = _operations()
    assert len(operations) == 6
    assert sorted((op.channel, op.recipient) for op in operations) == [
        ("email", "ops@example.com"),
        ("email", "ops@example.com"),
        ("email", "ops@example.com"),
        ("whatsapp", "+56900000333"),
        ("whatsapp", "+56900000333"),
        ("whatsapp", "+56900000333"),
    ]
    assert len({op.idempotency_key for op in operations}) == 6
    assert all(op.source_entity == "operational_alert" for op in operations)
    assert sorted(op.content for op in operations).count("first failure") == 2


def test_permanently_failed_operation_emits_aggregated_operational_alert():
    _add("operational", "Ops Email", "email", "ops@example.com")
    now = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        first = notifications.create_operation(
            session,
            recipient="customer@example.com",
            channel="email",
            content="first",
            source_entity="appointment",
            source_id="1",
            idempotency_key="fail:1",
            max_attempts=1,
        )
        second = notifications.create_operation(
            session,
            recipient="customer2@example.com",
            channel="email",
            content="second",
            source_entity="appointment",
            source_id="2",
            idempotency_key="fail:2",
            max_attempts=1,
        )
        first_id, second_id = first.id, second.id
        session.commit()

    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            first_id,
            now=now,
            deliver=lambda *_: (_ for _ in ()).throw(OSError("offline")),
        ) is False
        assert notifications.process_operation(
            session,
            second_id,
            now=now + timedelta(minutes=1),
            deliver=lambda *_: (_ for _ in ()).throw(OSError("offline")),
        ) is False
        session.commit()

    alerts = [
        op for op in _operations() if op.source_entity == "operational_alert"
    ]
    assert len(alerts) == 1
    assert (alerts[0].channel, alerts[0].recipient) == ("email", "ops@example.com")
    assert str(first_id) in alerts[0].content


@pytest.mark.parametrize(
    ("error_factory", "expected_class"),
    [
        (lambda: TemplatePolicyError("WhatsApp template must be approved"), "template_policy_rejection"),
        (
            lambda: httpx.HTTPStatusError(
                "forbidden",
                request=httpx.Request("POST", "https://graph.facebook.com/messages"),
                response=httpx.Response(
                    403, request=httpx.Request("POST", "https://graph.facebook.com/messages")
                ),
            ),
            "provider_rejection",
        ),
        (
            lambda: smtplib.SMTPResponseException(550, b"5.1.1 mailbox unavailable"),
            "smtp_rejection",
        ),
    ],
)
def test_permanent_provider_or_smtp_rejection_emits_operational_alert(
    error_factory, expected_class
):
    _add("operational", "Ops Email", "email", "ops@example.com")
    with SessionLocal() as session:
        operation = notifications.create_operation(
            session,
            recipient="customer@example.com",
            channel="email",
            content="will be rejected",
            source_entity="appointment",
            source_id="77",
            idempotency_key="reject:77",
            max_attempts=5,
        )
        operation_id = operation.id
        session.commit()

    with SessionLocal() as session:
        assert notifications.process_operation(
            session,
            operation_id,
            now=datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc),
            deliver=lambda *_: (_ for _ in ()).throw(error_factory()),
        ) is False
        session.commit()

    rejections = _audits("notification.permanent_rejection")
    assert len(rejections) == 1
    assert rejections[0].entity_id == str(operation_id)
    assert rejections[0].after["class"] == expected_class
    alerts = [
        op for op in _operations() if op.source_entity == "operational_alert"
    ]
    assert len(alerts) == 1
    assert alerts[0].source_id.startswith(expected_class)
    assert alerts[0].channel == "email"
    assert alerts[0].recipient == "ops@example.com"


def test_provider_status_failed_callback_emits_operational_alert():
    _add("operational", "Ops Email", "email", "ops@example.com")
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operation = NotificationOperation(
            recipient="+56911111111",
            channel="whatsapp",
            content="Visit reminder",
            source_entity="appointment",
            source_id="42",
            idempotency_key="provider-callback-failed:1",
            status="sent",
            attempts=1,
            next_attempt_at=now,
            delivered_at=now,
        )
        session.add(operation)
        session.flush()
        attempt = NotificationAttempt(
            operation_id=operation.id,
            attempt_number=1,
            status="sent",
            external_id="wamid.callback-failed",
        )
        session.add(attempt)
        session.commit()
        operation_id = operation.id

    failed_status = {
        "id": "wamid.callback-failed",
        "status": "failed",
        "timestamp": "1723000000",
        "errors": [{"code": 131053, "title": "Media upload error", "message": "Audio rejected"}],
    }
    apply_delivery_statuses([failed_status])
    apply_delivery_statuses([failed_status])

    with SessionLocal() as session:
        assert session.get(NotificationOperation, operation_id).provider_status == "failed"
        alerts = session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.source_entity == "operational_alert"
            )
        ).all()
    assert len(alerts) == 1
    assert alerts[0].source_id.startswith("provider_rejection")
    assert (alerts[0].channel, alerts[0].recipient) == ("email", "ops@example.com")


# ---------------------------------------------------------------------------
# Monitor snapshot
# ---------------------------------------------------------------------------


def test_monitor_snapshot_written_atomically_on_recipient_changes_and_refreshable(
    tmp_path, monkeypatch
):
    snapshot = tmp_path / "ops-recipients.tsv"
    monkeypatch.setenv("OPS_RECIPIENTS_SNAPSHOT_PATH", str(snapshot))
    get_settings.cache_clear()
    try:
        _add("emergencies", "Emergencia", "email", "emergency@example.com")
        email_id = _add("operational", "Ops Email", "email", "ops@example.com")
        _add("operational", "Ops WA", "whatsapp", "+56900000444")

        lines = snapshot.read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith("#")
        assert "format_version" in lines[0]
        assert any(line.startswith("#") and "generated_at" in line for line in lines)
        data = [line for line in lines if not line.startswith("#")]
        assert data == ["email\tops@example.com", "whatsapp\t+56900000444"]
        assert "emergency@example.com" not in snapshot.read_text(encoding="utf-8")
        assert sorted(path.name for path in tmp_path.iterdir()) == [snapshot.name]

        with SessionLocal() as session:
            nr.update_recipient(
                session, email_id, {"value": "ops2@example.com"}, actor="admin"
            )
            session.commit()
        assert "email\tops2@example.com" in snapshot.read_text(encoding="utf-8")

        with SessionLocal() as session:
            nr.delete_recipient(session, email_id, actor="admin")
            session.commit()
        assert "ops2@example.com" not in snapshot.read_text(encoding="utf-8")

        with SessionLocal() as session:
            session.add(
                NotificationRecipient(
                    category="operational",
                    name="Direct",
                    channel="email",
                    value="direct@example.com",
                    created_by="admin",
                    updated_by="admin",
                )
            )
            session.commit()
            assert nr.write_monitor_snapshot(session) is True
        assert "email\tdirect@example.com" in snapshot.read_text(encoding="utf-8")
        assert sorted(path.name for path in tmp_path.iterdir()) == [snapshot.name]
    finally:
        get_settings.cache_clear()


def test_monitor_snapshot_is_disabled_when_path_setting_is_empty(monkeypatch):
    monkeypatch.delenv("OPS_RECIPIENTS_SNAPSHOT_PATH", raising=False)
    get_settings.cache_clear()
    try:
        _add("operational", "Ops Email", "email", "ops@example.com")
        with SessionLocal() as session:
            assert nr.write_monitor_snapshot(session) is False
    finally:
        get_settings.cache_clear()
