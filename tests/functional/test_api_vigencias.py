"""Functional tests — admin API for contextual vigencias (F1-E1 S1).

Reuses the existing Settings contract: admin-only, explicit validation,
audit and per-key versions/diff/restore. The default of every vigencia comes
from the canonical catalog; version 0 means the bundled default.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import SessionLocal  # noqa: E402
from app.models import AuditLog, Settings  # noqa: E402

VIGENCIAS = "/panel/api/settings/vigencias"
RESET = "/panel/api/settings/vigencias/reset"
VERSION_SCOPE = "vigencias.appointment_confirmation"


def _login(client, username: str = "adm", password: str = "adm-pass") -> None:
    resp = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
def admin(client, make_user):
    make_user("adm", "adm-pass", role="admin")
    _login(client)
    return client


def test_settings_get_lists_all_eight_vigencias_with_effective_values(admin):
    payload = admin.get("/panel/api/settings").json()
    vigencias = {item["id"]: item for item in payload["vigencias"]}
    assert len(vigencias) == 8
    reminder = vigencias["appointment_reminder"]
    assert reminder["value"] == 2
    assert reminder["default"] == 2
    assert reminder["unit"] == "hours"
    assert reminder["status"] == "default"
    assert vigencias["arrived"]["value"] == 1
    assert vigencias["customer_maintenance"]["value"] == 30


def test_admin_updates_vigencia_and_audit_records_it(admin):
    resp = admin.post(VIGENCIAS, json={"values": {"appointment_review_request": 10}})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    item = {entry["id"]: entry for entry in body["vigencias"]}["appointment_review_request"]
    assert item["value"] == 10
    assert item["status"] == "custom"

    with SessionLocal() as session:
        assert session.get(Settings, "vigencias.appointment_review_request").value == 10
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "settings.change")
        )
        assert audit.actor == "adm"
        assert audit.after == {"value": 10}


@pytest.mark.parametrize(
    "values",
    [
        {"appointment_confirmation": 0},
        {"appointment_confirmation": 73},
        {"appointment_confirmation": "24"},
        {"appointment_confirmation": True},
        {"unknown_vigencia": 5},
    ],
)
def test_invalid_values_or_unknown_ids_are_rejected_without_partial_writes(
    admin, values
):
    resp = admin.post(VIGENCIAS, json={"values": values})
    assert resp.status_code == 400, resp.text
    with SessionLocal() as session:
        assert session.scalars(
            select(Settings).where(Settings.key.like("vigencias.%"))
        ).all() == []


def test_mixed_valid_and_invalid_section_save_is_atomic(admin):
    resp = admin.post(
        VIGENCIAS,
        json={"values": {"appointment_confirmation": 12, "en_route": 0}},
    )
    assert resp.status_code == 400
    with SessionLocal() as session:
        assert session.get(Settings, "vigencias.appointment_confirmation") is None


def test_reset_specific_and_all_vigencias(admin):
    admin.post(
        VIGENCIAS,
        json={"values": {"appointment_confirmation": 12, "en_route": 4}},
    )
    resp = admin.post(RESET, json={"ids": ["en_route"]})
    assert resp.status_code == 200
    payload = {item["id"]: item for item in resp.json()["vigencias"]}
    assert payload["en_route"]["value"] == 3
    assert payload["en_route"]["status"] == "default"
    assert payload["appointment_confirmation"]["value"] == 12

    resp = admin.post(RESET, json={})
    assert resp.status_code == 200
    payload = {item["id"]: item for item in resp.json()["vigencias"]}
    assert payload["appointment_confirmation"]["value"] == 24
    with SessionLocal() as session:
        assert session.scalars(
            select(Settings).where(Settings.key.like("vigencias.%"))
        ).all() == []


def test_versions_diff_and_restore_for_a_vigencia(admin):
    admin.post(VIGENCIAS, json={"values": {"appointment_confirmation": 12}})
    admin.post(VIGENCIAS, json={"values": {"appointment_confirmation": 36}})

    versions = admin.get(f"/panel/api/settings/versions/{VERSION_SCOPE}").json()["versions"]
    assert [item["version"] for item in versions] == [1, 2]
    assert versions[0]["content"] == {"value": 12}
    assert versions[1]["content"] == {"value": 36}

    diff = admin.get(
        f"/panel/api/settings/versions/{VERSION_SCOPE}/diff", params={"from": 0, "to": 1}
    ).json()["diff"]
    assert "24" in diff["value"] and "12" in diff["value"]

    restored = admin.post(
        f"/panel/api/settings/versions/{VERSION_SCOPE}/restore", json={"version": 1}
    )
    assert restored.status_code == 200, restored.text
    with SessionLocal() as session:
        assert session.get(Settings, "vigencias.appointment_confirmation").value == 12
    versions = admin.get(f"/panel/api/settings/versions/{VERSION_SCOPE}").json()["versions"]
    assert len(versions) == 3
    assert versions[-1]["content"] == {"value": 12}

    # Version 0 deletes the override: back to the catalog default.
    restored = admin.post(
        f"/panel/api/settings/versions/{VERSION_SCOPE}/restore", json={"version": 0}
    )
    assert restored.status_code == 200
    with SessionLocal() as session:
        assert session.get(Settings, "vigencias.appointment_confirmation") is None


def test_restoring_an_invalid_historical_value_is_rejected(admin):
    with SessionLocal() as session:
        session.add(
            AuditLog(
                actor="legacy",
                action="settings.change",
                entity="settings",
                entity_id=VERSION_SCOPE,
                after={"value": 999},
            )
        )
        session.commit()
    resp = admin.post(
        f"/panel/api/settings/versions/{VERSION_SCOPE}/restore", json={"version": 1}
    )
    assert resp.status_code == 400
    with SessionLocal() as session:
        assert session.get(Settings, VERSION_SCOPE) is None


def test_vigencias_endpoints_are_admin_only(client, make_user):
    make_user("oper", "oper-pass", role="operador")
    _login(client, "oper", "oper-pass")
    assert client.post(VIGENCIAS, json={"values": {"en_route": 4}}).status_code == 403
    assert client.post(RESET, json={}).status_code == 403
    # The read section in GET /settings stays admin-only too.
    assert client.get("/panel/api/settings").status_code == 403
