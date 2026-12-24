"""Functional API tests for admin-only global notification recipients (T1)."""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, NotificationRecipient, Settings
from app.services import settings
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()
URL = "/panel/api/notification-recipients"


def _clean_recipients(conn):
    conn.execute("TRUNCATE notification_recipients RESTART IDENTITY CASCADE")


@pytest.fixture(autouse=True)
def clean_notification_recipients(clean_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        _clean_recipients(conn)
    yield


def _login(client, make_user, username="recipients-admin", password="recipients-admin-pass", role="admin"):
    make_user(username, password, role=role)
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text


def _rows():
    with SessionLocal() as session:
        return list(session.scalars(select(NotificationRecipient).order_by(NotificationRecipient.id)))


def _audits(action=None):
    with SessionLocal() as session:
        query = (
            select(AuditLog)
            .where(AuditLog.entity == "notification_recipient")
            .order_by(AuditLog.id)
        )
        if action is not None:
            query = query.where(AuditLog.action == action)
        return list(session.scalars(query))


def test_notification_recipients_api_requires_an_admin_for_every_route(client, make_user):
    body = {
        "category": "emergencies",
        "name": "Guardia",
        "channel": "email",
        "value": "guardia@example.com",
    }
    assert client.get(URL).status_code == 401
    assert client.post(URL, json=body).status_code == 401
    assert client.put(f"{URL}/1", json={"name": "Changed"}).status_code == 401
    assert client.patch(f"{URL}/1", json={"name": "Changed"}).status_code == 401
    assert client.delete(f"{URL}/1").status_code == 401
    inheritance_body = {
        "category": "emergency_reminders",
        "channel": "email",
        "enabled": False,
    }
    assert client.put(f"{URL}/inheritance", json=inheritance_body).status_code == 401

    for role in ("operador", "tecnico"):
        username = f"recipients-{role}"
        password = f"recipients-{role}-pass"
        _login(client, make_user, username, password, role)
        assert client.get(URL).status_code == 403
        assert client.post(URL, json=body).status_code == 403
        assert client.put(f"{URL}/1", json={"name": "Changed"}).status_code == 403
        assert client.patch(f"{URL}/1", json={"name": "Changed"}).status_code == 403
        assert client.delete(f"{URL}/1").status_code == 403
        assert client.put(f"{URL}/inheritance", json=inheritance_body).status_code == 403
        client.post("/panel/api/logout")

    assert _rows() == []
    assert _audits() == []


def test_admin_can_list_empty_categories_and_create_normalized_recipients(client, make_user):
    _login(client, make_user)

    empty = client.get(URL)
    assert empty.status_code == 200, empty.text
    assert [category["category"] for category in empty.json()["categories"]] == [
        "emergencies",
        "emergency_reminders",
        "costs",
        "operational",
    ]
    assert all(category["missing"] is True for category in empty.json()["categories"])
    assert all(category["recipients"] == [] for category in empty.json()["categories"])

    created = client.post(
        URL,
        json={
            "category": "emergencies",
            "name": "  Guardia  ",
            "channel": "whatsapp",
            "value": " +56 9 1234 5678 ",
        },
    )
    assert created.status_code == 201, created.text
    recipient = created.json()["recipient"]
    assert recipient["category"] == "emergencies"
    assert recipient["name"] == "Guardia"
    assert recipient["channel"] == "whatsapp"
    assert recipient["value"] == "+56912345678"
    assert recipient["created_by"] == "recipients-admin"
    assert recipient["updated_by"] == "recipients-admin"

    listed = client.get(URL)
    assert listed.status_code == 200, listed.text
    by_category = {category["category"]: category for category in listed.json()["categories"]}
    assert by_category["emergencies"]["missing"] is False
    assert by_category["emergencies"]["recipients"] == [recipient]
    assert all(
        by_category[key]["missing"] is True
        for key in ("emergency_reminders", "costs", "operational")
    )
    assert [row.value for row in _rows()] == ["+56912345678"]
    audits = _audits("notification_recipient.created")
    assert len(audits) == 1
    assert audits[0].actor == "recipients-admin"
    assert audits[0].entity == "notification_recipient"
    assert audits[0].entity_id == str(recipient["id"])
    assert audits[0].after == {
        "category": "emergencies",
        "channel": "whatsapp",
        "name": "Guardia",
        "value": "+56912345678",
    }


def test_bulk_create_and_duplicate_inside_one_payload_rejected_without_side_effects(client, make_user):
    _login(client, make_user)

    duplicate_payload = {
        "recipients": [
            {
                "category": "costs",
                "name": "Costos A",
                "channel": "email",
                "value": "costs@example.com",
            },
            {
                "category": "costs",
                "name": "Costos B",
                "channel": "email",
                "value": " COSTS@Example.COM ",
            },
        ]
    }
    rejected = client.post(URL, json=duplicate_payload)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json() == {
        "detail": {
            "code": "duplicate_recipient",
            "field": "value",
            "message": "duplicate recipient for costs email: costs@example.com",
        }
    }
    assert _rows() == []
    assert _audits() == []

    created = client.post(
        URL,
        json={
            "recipients": [
                {
                    "category": "costs",
                    "name": "Costos",
                    "channel": "email",
                    "value": " Costs@Example.COM ",
                },
                {
                    "category": "operational",
                    "name": "Guardia operativa",
                    "channel": "whatsapp",
                    "value": "912345678",
                },
            ]
        },
    )
    assert created.status_code == 201, created.text
    recipients = created.json()["recipients"]
    assert [(row["category"], row["channel"], row["value"]) for row in recipients] == [
        ("costs", "email", "costs@example.com"),
        ("operational", "whatsapp", "+56912345678"),
    ]
    assert len(_rows()) == 2
    assert len(_audits("notification_recipient.created")) == 2


def test_create_rejects_invalid_email_and_phone_relatives_duplicate_and_bad_fields(client, make_user):
    _login(client, make_user)
    baseline = client.post(
        URL,
        json={
            "category": "emergencies",
            "name": "Guardia",
            "channel": "email",
            "value": "guardia@example.com",
        },
    )
    assert baseline.status_code == 201, baseline.text
    baseline_id = baseline.json()["recipient"]["id"]

    cases = [
        (
            {
                "category": "emergencies",
                "name": "Ops",
                "channel": "email",
                "value": "not-an-email",
            },
            {"code": "invalid_value", "field": "value", "message": "not a valid email address"},
        ),
        (
            {
                "category": "emergencies",
                "name": "Ops",
                "channel": "whatsapp",
                "value": "abc",
            },
            {"code": "invalid_value", "field": "value", "message": "not a valid phone number"},
        ),
        (
            {
                "category": "unknown",
                "name": "Ops",
                "channel": "email",
                "value": "ops@example.com",
            },
            {
                "code": "invalid_category",
                "field": "category",
                "message": "category must be one of ['emergencies', 'emergency_reminders', 'costs', 'operational']",
            },
        ),
        (
            {
                "category": "costs",
                "name": "Ops",
                "channel": "sms",
                "value": "+56912345678",
            },
            {
                "code": "invalid_channel",
                "field": "channel",
                "message": "channel must be one of ['whatsapp', 'email']",
            },
        ),
        (
            {
                "category": "costs",
                "name": "   ",
                "channel": "email",
                "value": "ops@example.com",
            },
            {
                "code": "invalid_name",
                "field": "name",
                "message": "name must be a non-empty string",
            },
        ),
        (
            {
                "category": "emergencies",
                "name": "Duplicado",
                "channel": "email",
                "value": " GUARDIA@Example.COM ",
            },
            {
                "code": "duplicate_recipient",
                "field": "value",
                "message": "duplicate recipient for emergencies email: guardia@example.com",
            },
        ),
    ]
    for body, expected_detail in cases:
        response = client.post(URL, json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json() == {"detail": expected_detail}
        assert [row.id for row in _rows()] == [baseline_id]
        assert len(_audits("notification_recipient.created")) == 1


def test_update_put_patch_and_delete_persist_audit_and_404(client, make_user):
    _login(client, make_user)
    created = client.post(
        URL,
        json={
            "category": "operational",
            "name": "Operaciones",
            "channel": "whatsapp",
            "value": "+56 9 1111 2222",
        },
    )
    assert created.status_code == 201, created.text
    recipient_id = created.json()["recipient"]["id"]

    patched = client.patch(f"{URL}/{recipient_id}", json={"name": "  Operaciones noche  "})
    assert patched.status_code == 200, patched.text
    assert patched.json()["recipient"]["name"] == "Operaciones noche"
    assert patched.json()["recipient"]["updated_by"] == "recipients-admin"

    put = client.put(
        f"{URL}/{recipient_id}",
        json={"channel": "email", "value": " OPS@Example.COM "},
    )
    assert put.status_code == 200, put.text
    assert put.json()["recipient"]["channel"] == "email"
    assert put.json()["recipient"]["value"] == "ops@example.com"
    assert put.json()["recipient"]["category"] == "operational"
    assert put.json()["recipient"]["name"] == "Operaciones noche"

    missing = client.patch(f"{URL}/999999", json={"name": "Nadie"})
    assert missing.status_code == 404
    assert missing.json() == {"detail": "notification recipient not found"}

    deleted = client.delete(f"{URL}/{recipient_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"ok": True}
    assert _rows() == []
    assert client.delete(f"{URL}/{recipient_id}").status_code == 404

    audits = _audits()
    assert [audit.action for audit in audits] == [
        "notification_recipient.created",
        "notification_recipient.updated",
        "notification_recipient.updated",
        "notification_recipient.deleted",
    ]
    first_update = audits[1]
    assert first_update.before == {
        "category": "operational",
        "channel": "whatsapp",
        "name": "Operaciones",
        "value": "+56911112222",
    }
    assert first_update.after == {
        "category": "operational",
        "channel": "whatsapp",
        "name": "Operaciones noche",
        "value": "+56911112222",
    }
    second_update = audits[2]
    assert second_update.before == first_update.after
    assert second_update.after == {
        "category": "operational",
        "channel": "email",
        "name": "Operaciones noche",
        "value": "ops@example.com",
    }
    deleted_audit = audits[3]
    assert deleted_audit.actor == "recipients-admin"
    assert deleted_audit.entity_id == str(recipient_id)
    assert deleted_audit.before == second_update.after
    assert deleted_audit.after is None

    listed = client.get(URL)
    by_category = {category["category"]: category for category in listed.json()["categories"]}
    assert by_category["operational"]["missing"] is True
    assert by_category["operational"]["recipients"] == []


def test_effective_config_payload_reports_own_inherited_missing_and_inheritance_toggle(client, make_user):
    _login(client, make_user)
    created_email = client.post(
        URL,
        json={
            "category": "emergencies",
            "name": "Guardia Email",
            "channel": "email",
            "value": "guardia@example.com",
        },
    )
    assert created_email.status_code == 201, created_email.text
    created_wa = client.post(
        URL,
        json={
            "category": "emergency_reminders",
            "name": "Recordatorio WA",
            "channel": "whatsapp",
            "value": "+56 9 3333 4444",
        },
    )
    assert created_wa.status_code == 201, created_wa.text

    listed = client.get(URL)
    assert listed.status_code == 200, listed.text
    reminders = {
        category["category"]: category for category in listed.json()["categories"]
    }["emergency_reminders"]
    assert reminders["missing"] is False
    assert reminders["effective"]["whatsapp"]["configured"] is True
    assert reminders["effective"]["whatsapp"]["source"] == "own"
    assert reminders["effective"]["email"]["configured"] is True
    assert reminders["effective"]["email"]["source"] == "inherited"
    assert [
        row["value"] for row in reminders["effective"]["email"]["recipients"]
    ] == ["guardia@example.com"]
    assert reminders["inheritance"] == {
        "category": "emergencies",
        "label": "Emergencias",
        "channels": {"whatsapp": True, "email": True},
    }

    toggled = client.put(
        f"{URL}/inheritance",
        json={"category": "emergency_reminders", "channel": "email", "enabled": False},
    )
    assert toggled.status_code == 200, toggled.text
    assert toggled.json() == {
        "ok": True,
        "category": "emergency_reminders",
        "channels": {"whatsapp": True, "email": False},
    }

    listed = client.get(URL)
    reminders = {
        category["category"]: category for category in listed.json()["categories"]
    }["emergency_reminders"]
    assert reminders["effective"]["email"]["configured"] is False
    assert reminders["effective"]["email"]["missing"] is True
    assert reminders["effective"]["email"]["source"] == "none"
    assert reminders["effective"]["email"]["recipients"] == []
    assert reminders["inheritance"]["channels"] == {"whatsapp": True, "email": False}


def test_inheritance_toggle_validates_category_channel_and_enabled(client, make_user):
    _login(client, make_user)
    cases = [
        (
            {"category": "emergencies", "channel": "email", "enabled": False},
            {
                "code": "invalid_category",
                "field": "category",
                "message": "category must be one of ['emergency_reminders']",
            },
        ),
        (
            {"category": "emergency_reminders", "channel": "sms", "enabled": False},
            {
                "code": "invalid_channel",
                "field": "channel",
                "message": "channel must be one of ['whatsapp', 'email']",
            },
        ),
        (
            {"category": "emergency_reminders", "channel": "email", "enabled": "no"},
            {
                "code": "invalid_payload",
                "field": "enabled",
                "message": "enabled must be a boolean",
            },
        ),
    ]
    for body, expected_detail in cases:
        response = client.put(f"{URL}/inheritance", json=body)
        assert response.status_code == 422, (body, response.text)
        assert response.json() == {"detail": expected_detail}


def test_legacy_default_is_never_auto_created_and_existing_settings_are_untouched(client, make_user):
    with SessionLocal() as session:
        session.add(
            Settings(key="notify.owner_email", value=settings.DEFAULT_OWNER_EMAIL)
        )
        session.add(Settings(key="notify.owner_whatsapp", value="+56900000999"))
        session.commit()
        email_row = session.get(Settings, "notify.owner_email")
        whatsapp_row = session.get(Settings, "notify.owner_whatsapp")
        email_before = (email_row.value, email_row.updated_at)
        whatsapp_before = (whatsapp_row.value, whatsapp_row.updated_at)

    _login(client, make_user)
    listed = client.get(URL)
    assert listed.status_code == 200
    categories = listed.json()["categories"]
    assert all(category["missing"] is True for category in categories)
    assert all(category["recipients"] == [] for category in categories)
    assert _rows() == []

    with SessionLocal() as session:
        email_after = session.get(Settings, "notify.owner_email")
        whatsapp_after = session.get(Settings, "notify.owner_whatsapp")
        assert (email_after.value, email_after.updated_at) == email_before
        assert (whatsapp_after.value, whatsapp_after.updated_at) == whatsapp_before
    assert _audits() == []
