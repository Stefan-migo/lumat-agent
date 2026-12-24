"""Integration tests for the global notification recipient store (T1)."""

from __future__ import annotations

import pytest
import psycopg
from sqlalchemy import select
from _testdb import admin_database_url

from app.db import SessionLocal
from app.models import AuditLog, NotificationRecipient, Settings
from app.services import notification_recipients, settings

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_notification_recipients(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, audit_log, settings RESTART IDENTITY CASCADE"
        )
    yield


def _rows():
    with SessionLocal() as session:
        return list(session.scalars(select(NotificationRecipient).order_by(NotificationRecipient.id)))


def _audits():
    with SessionLocal() as session:
        return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


def test_create_and_list_grouped_categories_including_missing_flags():
    with SessionLocal() as session:
        initial = notification_recipients.list_by_category(session)
        assert [category["category"] for category in initial] == [
            "emergencies",
            "emergency_reminders",
            "costs",
            "operational",
        ]
        assert all(category["missing"] is True for category in initial)
        assert all(category["recipients"] == [] for category in initial)
        assert [category["label"] for category in initial] == [
            "Emergencias",
            "Recordatorios y escalamiento de emergencias",
            "Alertas de costos",
            "Alertas operativas",
        ]

        created = notification_recipients.create_recipient(
            session,
            category="emergencies",
            name="  Guardia  ",
            channel="email",
            value=" Guardia@Example.COM ",
            actor="admin-user",
        )
        session.commit()
        assert created.value == "guardia@example.com"
        assert created.name == "Guardia"
        assert created.created_by == "admin-user"
        assert created.updated_by == "admin-user"

        listed = notification_recipients.list_by_category(session)
    by_category = {entry["category"]: entry for entry in listed}
    assert by_category["emergencies"]["missing"] is False
    assert by_category["emergencies"]["recipients"] == [
        {
            "id": created.id,
            "category": "emergencies",
            "name": "Guardia",
            "channel": "email",
            "value": "guardia@example.com",
            "created_by": "admin-user",
            "updated_by": "admin-user",
            "created_at": created.created_at.isoformat(),
            "updated_at": created.updated_at.isoformat(),
        }
    ]
    assert all(
        by_category[key]["missing"] is True
        for key in ("emergency_reminders", "costs", "operational")
    )
    assert [row.value for row in _rows()] == ["guardia@example.com"]
    audits = _audits()
    assert len(audits) == 1
    assert audits[0].actor == "admin-user"
    assert audits[0].action == "notification_recipient.created"
    assert audits[0].entity == "notification_recipient"
    assert audits[0].entity_id == str(created.id)
    assert audits[0].before is None
    assert audits[0].after == {
        "category": "emergencies",
        "channel": "email",
        "name": "Guardia",
        "value": "guardia@example.com",
    }


@pytest.mark.parametrize(
    ("category", "name", "channel", "value", "field", "code", "message"),
    [
        ("emergencies", "Ops", "email", "not-an-email", "value", "invalid_value", "not a valid email address"),
        ("emergencies", "Ops", "whatsapp", "abc", "value", "invalid_value", "not a valid phone number"),
        ("unknown", "Ops", "email", "ops@example.com", "category", "invalid_category", "category must be one of ['emergencies', 'emergency_reminders', 'costs', 'operational']"),
        ("costs", "Ops", "sms", "+56912345678", "channel", "invalid_channel", "channel must be one of ['whatsapp', 'email']"),
        ("costs", "   ", "email", "ops@example.com", "name", "invalid_name", "name must be a non-empty string"),
    ],
)
def test_invalid_recipient_is_rejected_without_rows_or_audit(
    category, name, channel, value, field, code, message
):
    with SessionLocal() as session:
        with pytest.raises(notification_recipients.NotificationRecipientValidationError) as exc:
            notification_recipients.create_recipient(
                session,
                category=category,
                name=name,
                channel=channel,
                value=value,
                actor="admin-user",
            )
            session.commit()
        assert exc.value.field == field
        assert exc.value.code == code
        assert str(exc.value) == message
        session.rollback()
    assert _rows() == []
    assert _audits() == []


def test_duplicate_detection_in_db_and_inside_one_bulk_payload_leaves_rows_and_audit_unchanged():
    with SessionLocal() as session:
        created = notification_recipients.create_recipient(
            session,
            category="emergencies",
            name="Guardia",
            channel="email",
            value="guardia@example.com",
            actor="admin-user",
        )
        session.commit()
        created_id = created.id

        with pytest.raises(notification_recipients.NotificationRecipientDuplicate) as duplicate:
            notification_recipients.create_recipient(
                session,
                category="emergencies",
                name="Otro nombre",
                channel="email",
                value=" GUARDIA@Example.com ",
                actor="admin-user",
            )
        assert duplicate.value.code == "duplicate_recipient"
        assert duplicate.value.field == "value"
        assert str(duplicate.value) == (
            "duplicate recipient for emergencies email: guardia@example.com"
        )
        session.rollback()

        with pytest.raises(notification_recipients.NotificationRecipientDuplicate) as in_payload:
            notification_recipients.create_recipients(
                session,
                [
                    {
                        "category": "costs",
                        "name": "Costos A",
                        "channel": "whatsapp",
                        "value": "+56 9 1111 2222",
                    },
                    {
                        "category": "costs",
                        "name": "Costos B",
                        "channel": "whatsapp",
                        "value": "56911112222",
                    },
                ],
                actor="admin-user",
            )
            session.commit()
        assert in_payload.value.code == "duplicate_recipient"
        assert str(in_payload.value) == (
            "duplicate recipient for costs whatsapp: +56911112222"
        )
        session.rollback()

        # Same value in another category is not a duplicate.
        other_category = notification_recipients.create_recipient(
            session,
            category="costs",
            name="Costos",
            channel="email",
            value="guardia@example.com",
            actor="admin-user",
        )
        session.commit()
        assert other_category.id != created_id

    rows = _rows()
    assert [(row.id, row.category, row.value) for row in rows] == [
        (created_id, "emergencies", "guardia@example.com"),
        (other_category.id, "costs", "guardia@example.com"),
    ]
    audits = _audits()
    assert [audit.action for audit in audits] == [
        "notification_recipient.created",
        "notification_recipient.created",
    ]


def test_update_and_delete_record_previous_and_new_values_with_safe_audit_fields():
    with SessionLocal() as session:
        created = notification_recipients.create_recipient(
            session,
            category="operational",
            name="Operaciones",
            channel="whatsapp",
            value="+56 9 1111 2222",
            actor="creator",
        )
        session.commit()
        recipient_id = created.id

        unchanged_duplicate_target = notification_recipients.create_recipient(
            session,
            category="operational",
            name="Backup",
            channel="email",
            value="backup@example.com",
            actor="creator",
        )
        session.commit()

        updated = notification_recipients.update_recipient(
            session,
            recipient_id,
            {"name": "  Operaciones noche  ", "value": " OPS@Example.COM ", "channel": "email"},
            actor="editor",
        )
        session.commit()
        assert updated.name == "Operaciones noche"
        assert updated.channel == "email"
        assert updated.value == "ops@example.com"
        assert updated.created_by == "creator"
        assert updated.updated_by == "editor"

        with pytest.raises(notification_recipients.NotificationRecipientDuplicate):
            notification_recipients.update_recipient(
                session,
                recipient_id,
                {"value": "backup@example.com"},
                actor="editor",
            )
        session.rollback()

        refreshed = session.get(NotificationRecipient, recipient_id)
        assert refreshed.value == "ops@example.com"
        assert refreshed.updated_by == "editor"
        before_delete_audit_count = len(
            list(session.scalars(select(AuditLog).where(AuditLog.action == "notification_recipient.deleted")))
        )
        assert before_delete_audit_count == 0

        removed = notification_recipients.delete_recipient(session, recipient_id, actor="remover")
        session.commit()
        assert removed.id == recipient_id
        assert session.get(NotificationRecipient, recipient_id) is None
        assert session.get(NotificationRecipient, unchanged_duplicate_target.id) is not None

        with pytest.raises(notification_recipients.NotificationRecipientNotFound):
            notification_recipients.update_recipient(
                session, recipient_id, {"name": "Nadie"}, actor="editor"
            )
        with pytest.raises(notification_recipients.NotificationRecipientNotFound):
            notification_recipients.delete_recipient(session, recipient_id, actor="remover")

    audits = _audits()
    assert [audit.action for audit in audits] == [
        "notification_recipient.created",
        "notification_recipient.created",
        "notification_recipient.updated",
        "notification_recipient.deleted",
    ]
    updated_audit = audits[2]
    assert updated_audit.actor == "editor"
    assert updated_audit.entity == "notification_recipient"
    assert updated_audit.entity_id == str(recipient_id)
    assert updated_audit.before == {
        "category": "operational",
        "channel": "whatsapp",
        "name": "Operaciones",
        "value": "+56911112222",
    }
    assert updated_audit.after == {
        "category": "operational",
        "channel": "email",
        "name": "Operaciones noche",
        "value": "ops@example.com",
    }
    deleted_audit = audits[3]
    assert deleted_audit.actor == "remover"
    assert deleted_audit.entity == "notification_recipient"
    assert deleted_audit.entity_id == str(recipient_id)
    assert deleted_audit.before == {
        "category": "operational",
        "channel": "email",
        "name": "Operaciones noche",
        "value": "ops@example.com",
    }
    assert deleted_audit.after is None


def test_legacy_default_recipient_is_never_created_or_imported_and_settings_are_untouched():
    with SessionLocal() as session:
        legacy = Settings(
            key="notify.owner_email",
            value=settings.DEFAULT_OWNER_EMAIL,
        )
        session.add(legacy)
        session.commit()
        legacy_before = session.get(Settings, "notify.owner_email")
        before_value = legacy_before.value
        before_updated_at = legacy_before.updated_at

        categories = notification_recipients.list_by_category(session)
        assert all(category["missing"] is True for category in categories)
        assert session.scalars(select(NotificationRecipient)).all() == []

        created = notification_recipients.create_recipient(
            session,
            category="emergencies",
            name="Guardia",
            channel="whatsapp",
            value="+56912345678",
            actor="admin-user",
        )
        session.commit()
        assert created.value != settings.DEFAULT_OWNER_EMAIL

        after = session.get(Settings, "notify.owner_email")
        assert after.value == before_value
        assert after.updated_at == before_updated_at

    with SessionLocal() as session:
        stored = session.scalars(select(NotificationRecipient)).all()
        assert [row.value for row in stored] == ["+56912345678"]
        assert all(row.value != settings.DEFAULT_OWNER_EMAIL for row in stored)
