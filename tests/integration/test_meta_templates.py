"""Integration coverage: Meta template snapshot sync, state merge, panel routes (S7/S8)."""

from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg
import pytest
import re
import respx
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AuditLog, MetaTemplate, NotificationTemplateVersion, User
from app.services import meta_templates
from app.services.users import hash_password
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_meta_templates_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE meta_templates, notification_template_versions, audit_log "
            "RESTART IDENTITY CASCADE"
        )
    yield


def _template(
    name: str,
    *,
    meta_id: str = "123",
    status: str = "APPROVED",
    language: str = "es",
    category: str = "UTILITY",
    body: str = "Cuerpo {{1}}",
    header: str | None = None,
    rejected_reason: str | None = None,
) -> dict:
    return {
        "name": name,
        "language": language,
        "category": category,
        "status": status,
        "meta_template_id": meta_id,
        "rejected_reason": rejected_reason,
        "header": header,
        "body": body,
        "variable_count": len(set(re.findall(r"\{\{(\d+)\}\}", body))),
    }


def _snapshot_row(name: str, *, body: str = "Cuerpo {{1}}", status: str = "APPROVED") -> MetaTemplate:
    return MetaTemplate(
        name=name,
        language="es",
        category="UTILITY",
        status=status,
        meta_template_id="123",
        rejected_reason=None,
        header=None,
        body=body,
        variable_count=2,
        last_synced_at=datetime.now(timezone.utc),
    )


def _login(client, username: str) -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": "test-pass"})
    assert response.status_code == 200


def _user(username: str, role: str) -> None:
    with SessionLocal() as session:
        session.add(User(username=username, password_hash=hash_password("test-pass"), role=role))
        session.commit()


def test_sync_upserts_updates_deletes_and_audits(migrated_db, monkeypatch):
    batches = [
        [_template("appointment_confirmation", meta_id="1"), _template("hello_world", meta_id="2")],
        [
            _template(
                "appointment_confirmation",
                meta_id="1",
                status="REJECTED",
                body="Nuevo {{1}} {{2}}",
                rejected_reason="INVALID_FORMAT",
            ),
            _template("case_new_request", meta_id="3", body="Solicitud {{1}} {{2}}"),
        ],
    ]
    monkeypatch.setattr(meta_templates, "fetch_meta_templates", lambda: batches.pop(0))

    with SessionLocal() as session:
        rows = meta_templates.sync_meta_templates(session, actor="admin")
        assert [row.name for row in rows] == ["appointment_confirmation", "hello_world"]
        first = {row.name: row for row in rows}
        assert first["appointment_confirmation"].variable_count == 1
        assert first["appointment_confirmation"].status == "APPROVED"
        synced_at = first["appointment_confirmation"].last_synced_at
        assert first["hello_world"].last_synced_at == synced_at
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "meta_templates.synced"))
        assert audit.actor == "admin"
        assert {key: audit.after[key] for key in ("created", "updated", "deleted", "total")} == {
            "created": 2,
            "updated": 0,
            "deleted": 0,
            "total": 2,
        }
        session.commit()

    with SessionLocal() as session:
        rows = meta_templates.sync_meta_templates(session, actor="ops")
        assert [row.name for row in rows] == ["appointment_confirmation", "case_new_request"]
        current = {row.name: row for row in rows}
        assert current["appointment_confirmation"].status == "REJECTED"
        assert current["appointment_confirmation"].rejected_reason == "INVALID_FORMAT"
        assert current["appointment_confirmation"].body == "Nuevo {{1}} {{2}}"
        assert current["appointment_confirmation"].variable_count == 2
        audit = session.scalars(
            select(AuditLog)
            .where(AuditLog.action == "meta_templates.synced")
            .order_by(AuditLog.id.desc())
            .limit(1)
        ).one()
        assert audit.actor == "ops"
        assert {key: audit.after[key] for key in ("created", "updated", "deleted", "total")} == {
            "created": 1,
            "updated": 1,
            "deleted": 1,
            "total": 2,
        }
        session.commit()


def test_templates_state_merges_catalog_missing_extra_and_registry(migrated_db):
    with SessionLocal() as session:
        session.add_all([
            _snapshot_row("appointment_confirmation", body="Tu visita es el {{1}} a las {{2}}."),
            MetaTemplate(
                name="hello_world",
                language="en_US",
                category="UTILITY",
                status="APPROVED",
                meta_template_id="99",
                rejected_reason=None,
                header=None,
                body="Hello World",
                variable_count=0,
                last_synced_at=datetime.now(timezone.utc),
            ),
        ])
        session.flush()
        old = NotificationTemplateVersion(
            event="appointment.confirmation",
            channel="whatsapp",
            locale="es",
            version=1,
            content="old",
            required_variables=["fecha", "hora"],
            approved=False,
            smtp_allowed=True,
            created_by="admin",
        )
        latest = NotificationTemplateVersion(
            event="appointment.confirmation",
            channel="whatsapp",
            locale="es",
            version=2,
            content="new",
            required_variables=["fecha", "hora"],
            approved=True,
            smtp_allowed=True,
            created_by="admin",
        )
        session.add_all([old, latest])
        session.flush()
        latest_id = latest.id
        session.commit()

    with SessionLocal() as session:
        state = meta_templates.templates_state(session)

    entries = {entry["name"]: entry for entry in state["templates"]}
    assert state["last_synced_at"] is not None
    assert len(entries) == len(meta_templates.META_TEMPLATE_CATALOG) + 1
    assert state["templates"][0]["name"] == "appointment_confirmation"
    assert state["templates"][-1]["name"] == "hello_world"

    confirmation = entries["appointment_confirmation"]
    assert confirmation["missing"] is False
    assert confirmation["extra"] is False
    assert confirmation["status"] == "APPROVED"
    assert confirmation["language"] == "es"
    assert confirmation["category"] == "UTILITY"
    assert confirmation["meta_template_id"] == "123"
    assert confirmation["variable_count"] == 2
    assert confirmation["last_synced_at"] is not None
    assert confirmation["event"] == "appointment.confirmation"
    assert confirmation["setting_key"] == "notify.confirmation_template_name"
    assert confirmation["consumer"] == "appointment_confirmation"
    assert confirmation["parameters"] == ["fecha", "hora"]
    assert confirmation["renderer"] is True
    assert confirmation["registry"] == {
        "present": True,
        "approved": True,
        "version": 2,
        "id": latest_id,
    }

    missing = entries["case_new_request"]
    assert missing["missing"] is True
    assert missing["status"] is None
    assert missing["event"] == "case.new_request"
    assert missing["renderer"] is True
    assert missing["registry"] == {"present": False, "approved": False, "version": None, "id": None}

    extra = entries["hello_world"]
    assert extra["extra"] is True
    assert extra["missing"] is False
    assert extra["language"] == "en_US"
    assert extra["event"] is None
    assert extra["parameters"] == []
    assert extra["registry"] == {"present": False, "approved": False, "version": None, "id": None}


def test_meta_template_routes_require_admin(client):
    _user("meta-admin", "admin")
    _user("meta-oper", "operador")

    assert client.get("/panel/api/meta-templates").status_code == 401
    assert client.post("/panel/api/meta-templates/sync").status_code == 401

    _login(client, "meta-oper")
    assert client.get("/panel/api/meta-templates").status_code == 403
    assert client.post("/panel/api/meta-templates/sync").status_code == 403
    assert client.post("/panel/api/meta-templates/appointment_confirmation/register-local").status_code == 403
    client.post("/panel/api/logout")

    _login(client, "meta-admin")
    response = client.get("/panel/api/meta-templates")
    assert response.status_code == 200
    payload = response.json()
    assert payload["last_synced_at"] is None
    assert len(payload["templates"]) == len(meta_templates.META_TEMPLATE_CATALOG)
    assert all(entry["missing"] is True for entry in payload["templates"])


def test_sync_route_returns_state_and_records_audit(client, monkeypatch):
    _user("sync-admin", "admin")
    monkeypatch.setattr(
        meta_templates,
        "fetch_meta_templates",
        lambda: [_template("appointment_confirmation", body="Visita {{1}} {{2}}")],
    )
    _login(client, "sync-admin")

    response = client.post("/panel/api/meta-templates/sync")

    assert response.status_code == 200
    entries = {entry["name"]: entry for entry in response.json()["templates"]}
    assert entries["appointment_confirmation"]["missing"] is False
    assert entries["appointment_confirmation"]["variable_count"] == 2
    assert entries["case_new_request"]["missing"] is True
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(MetaTemplate)) == 1
        audit = session.scalar(select(AuditLog).where(AuditLog.action == "meta_templates.synced"))
        assert audit is not None and audit.actor == "sync-admin"


def test_sync_route_returns_503_when_credentials_missing(client, monkeypatch):
    _user("sync-admin", "admin")
    monkeypatch.setattr(
        meta_templates,
        "get_settings",
        lambda: SimpleNamespace(meta_waba_id=None, meta_templates_access_token="secret-template-token"),
    )
    _login(client, "sync-admin")

    response = client.post("/panel/api/meta-templates/sync")

    assert response.status_code == 503
    assert "META_WABA_ID" in response.json()["detail"]
    assert "secret-template-token" not in response.json()["detail"]
    with SessionLocal() as session:
        assert session.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == "meta_templates.synced")
        ) == 0


@respx.mock
def test_sync_route_returns_503_on_meta_failure_without_token(client, monkeypatch):
    _user("sync-admin", "admin")
    monkeypatch.setattr(
        meta_templates,
        "get_settings",
        lambda: SimpleNamespace(meta_waba_id="waba-123", meta_templates_access_token="secret-template-token"),
    )
    respx.get(meta_templates.templates_url("waba-123")).respond(
        500, json={"error": {"message": "boom secret-template-token"}}
    )
    _login(client, "sync-admin")

    response = client.post("/panel/api/meta-templates/sync")

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "500" in detail
    assert "secret-template-token" not in detail


def test_register_local_route_publishes_and_is_idempotent(client):
    _user("register-admin", "admin")
    with SessionLocal() as session:
        session.add(_snapshot_row(
            "appointment_confirmation", body="Tu visita es el {{1}} a las {{2}}."
        ))
        session.commit()
    _login(client, "register-admin")

    first = client.post("/panel/api/meta-templates/appointment_confirmation/register-local")
    assert first.status_code == 200
    payload = first.json()
    assert payload["ok"] is True
    template = payload["template"]
    assert template["event"] == "appointment.confirmation"
    assert template["channel"] == "whatsapp"
    assert template["locale"] == "es"
    assert template["version"] == 1
    assert template["content"] == "Tu visita es el {fecha} a las {hora}."
    assert template["required_variables"] == ["fecha", "hora"]
    assert template["approved"] is True
    assert template["smtp_allowed"] is True

    second = client.post("/panel/api/meta-templates/appointment_confirmation/register-local")
    assert second.status_code == 200
    assert second.json()["template"]["id"] == template["id"]
    assert second.json()["template"]["version"] == 1
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationTemplateVersion)) == 1
        row = session.scalar(select(NotificationTemplateVersion))
        assert row.created_by == "register-admin"
        published = session.scalars(
            select(AuditLog).where(AuditLog.action == "template.published")
        ).all()
        assert len(published) == 1


def test_register_local_route_preconditions(client):
    _user("register-admin", "admin")
    with SessionLocal() as session:
        session.add_all([
            _snapshot_row("appointment_cancellation", status="PENDING"),
            _snapshot_row("en_route", body="Visita {{1}} {{2}} {{3}} {{4}}"),
            _snapshot_row("appointment_no_show", body="Sin variables"),
            MetaTemplate(
                name="hello_world",
                language="en_US",
                category="UTILITY",
                status="APPROVED",
                meta_template_id="99",
                rejected_reason=None,
                header=None,
                body="Hello World",
                variable_count=0,
                last_synced_at=datetime.now(timezone.utc),
            ),
        ])
        session.commit()
    _login(client, "register-admin")

    unknown = client.post("/panel/api/meta-templates/does_not_exist/register-local")
    assert unknown.status_code == 404

    missing_snapshot = client.post("/panel/api/meta-templates/case_new_request/register-local")
    assert missing_snapshot.status_code == 422
    assert "missing" in missing_snapshot.json()["detail"]

    not_approved = client.post("/panel/api/meta-templates/appointment_cancellation/register-local")
    assert not_approved.status_code == 422
    assert "APPROVED" in not_approved.json()["detail"]

    no_event = client.post("/panel/api/meta-templates/en_route/register-local")
    assert no_event.status_code == 422

    extra = client.post("/panel/api/meta-templates/hello_world/register-local")
    assert extra.status_code == 422

    mismatch = client.post("/panel/api/meta-templates/appointment_no_show/register-local")
    assert mismatch.status_code == 422
    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(NotificationTemplateVersion)) == 0
