import pytest
from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models import AuditLog, AutomationInstallation, AutomationRule
from app.services.automation_installations import install


RULE = {
    "name": "Case created notice",
    "event_type": "case.created",
    "conditions": {"priority": "high", "attempts": 2, "urgent": True, "note": None},
    "channel": "whatsapp",
    "cooldown_seconds": 60,
}


@pytest.fixture(autouse=True)
def clean_automation_rules():
    with SessionLocal() as session:
        session.execute(delete(AutomationRule))
        session.commit()
    yield


def _login(client, make_user, username, password, role):
    make_user(username, password, role=role)
    response = client.post(
        "/panel/api/login", json={"username": username, "password": password}, follow_redirects=False
    )
    assert response.status_code == 200


def _create_rule(client, make_user, username="automation-admin", password="admin-pass"):
    _login(client, make_user, username, password, "admin")
    response = client.post("/panel/api/automation-rules", json=RULE)
    assert response.status_code == 201, response.text
    return response.json()["rule"]


def test_created_rule_starts_disabled(client, make_user):
    rule = _create_rule(client, make_user, username="disabled-admin", password="disabled-pass")
    assert rule["enabled"] is False


def test_legacy_rule_without_installation_still_toggles(client, make_user):
    rule = _create_rule(client, make_user, username="legacy-admin", password="legacy-pass")
    assert rule["enabled"] is False
    enabled = client.post(f"/panel/api/automation-rules/{rule['id']}/enable")
    assert enabled.status_code == 200
    assert enabled.json()["rule"]["enabled"] is True
    disabled = client.post(f"/panel/api/automation-rules/{rule['id']}/disable")
    assert disabled.status_code == 200
    assert disabled.json()["rule"]["enabled"] is False


def test_installation_owned_rule_cannot_be_toggled_through_rule_routes(client, make_user):
    _create_rule(client, make_user, username="install-admin", password="install-pass")
    with SessionLocal() as session:
        installation = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="install-admin"
        )
        session.commit()
        owned = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == installation.id)
        )
        owned_id, installation_id = owned.id, installation.id

    for action in ("enable", "disable"):
        response = client.post(f"/panel/api/automation-rules/{owned_id}/{action}")
        assert response.status_code == 409
        detail = response.json()["detail"].lower()
        assert "installation" in detail
        assert "enable" in detail and "disable" in detail

    with SessionLocal() as session:
        owned = session.get(AutomationRule, owned_id)
        installation = session.get(AutomationInstallation, installation_id)
        assert owned.enabled is False
        assert installation.enabled is False
        assert installation.activated_at is None
        assert session.scalars(
            select(AuditLog.action).where(
                AuditLog.entity == "automation_rule",
                AuditLog.entity_id == str(owned_id),
                AuditLog.action.in_(("automation.rule.enable", "automation.rule.disable")),
            )
        ).all() == []

    activated = client.post(f"/panel/api/automation-installations/{installation_id}/enable")
    assert activated.status_code == 200
    with SessionLocal() as session:
        owned = session.get(AutomationRule, owned_id)
        installation = session.get(AutomationInstallation, installation_id)
        assert installation.enabled is True
        assert installation.activated_at is not None
        assert owned.enabled is True


def test_automation_api_requires_json_auth_and_operator_reads_are_forbidden(client, make_user):
    anonymous = client.get("/panel/api/automation-rules", follow_redirects=False)
    assert anonymous.status_code == 401
    assert anonymous.headers["content-type"].startswith("application/json")
    assert "location" not in anonymous.headers

    rule = _create_rule(client, make_user)
    client.post("/panel/api/logout")
    _login(client, make_user, "automation-operator", "operator-pass", "operador")
    listing = client.get("/panel/api/automation-rules")
    detail = client.get(f"/panel/api/automation-rules/{rule['id']}")
    assert listing.status_code == detail.status_code == 403
    assert "rules" not in listing.json()
    assert "rule" not in detail.json()
    forbidden = client.patch(f"/panel/api/automation-rules/{rule['id']}", json={"name": "changed"})
    assert forbidden.status_code == 403
    assert client.post(f"/panel/api/automation-rules/{rule['id']}/disable").status_code == 403

    client.post("/panel/api/logout")
    _login(client, make_user, "automation-admin-reads", "admin-pass", "admin")
    assert client.get("/panel/api/automation-rules").json()["rules"][0]["id"] == rule["id"]
    assert client.get(f"/panel/api/automation-rules/{rule['id']}").json()["rule"]["created_by"] == "automation-admin"


def test_automation_api_envelopes_404_and_no_hard_delete(client, make_user):
    rule = _create_rule(client, make_user)
    assert client.get("/panel/api/automation-rules/999999").json() == {"detail": "automation rule not found"}
    assert client.delete(f"/panel/api/automation-rules/{rule['id']}").status_code == 405
    assert client.get("/panel/api/automation-rules").json()["rules"][0]["id"] == rule["id"]


def test_admin_crud_preserves_creator_and_audits_snapshots(client, make_user):
    rule = _create_rule(client, make_user)
    update = client.patch(
        f"/panel/api/automation-rules/{rule['id']}",
        json={**RULE, "name": "Updated notice", "cooldown_seconds": 2592000},
    )
    assert update.status_code == 200
    assert update.json()["rule"]["created_by"] == "automation-admin"
    assert update.json()["rule"]["name"] == "Updated notice"
    assert client.post(f"/panel/api/automation-rules/{rule['id']}/disable").json()["rule"]["enabled"] is False
    assert client.post(f"/panel/api/automation-rules/{rule['id']}/disable").json()["rule"]["enabled"] is False
    assert client.post(f"/panel/api/automation-rules/{rule['id']}/enable").json()["rule"]["enabled"] is True

    with SessionLocal() as session:
        audits = session.query(AuditLog).filter(AuditLog.entity == "automation_rule").order_by(AuditLog.id).all()
        assert [entry.action for entry in audits] == [
            "automation.rule.create", "automation.rule.update", "automation.rule.disable",
            "automation.rule.disable", "automation.rule.enable",
        ]
        assert audits[0].before is None
        assert audits[0].after["created_by"] == "automation-admin"
        assert audits[0].after["enabled"] is False
        assert audits[1].before["name"] == RULE["name"]
        assert audits[1].after["name"] == "Updated notice"
        assert audits[2].before["enabled"] is False
        assert audits[2].after["enabled"] is False


def test_automation_validation_is_bounded_and_atomic(client, make_user):
    _login(client, make_user, "validation-admin", "validation-pass", "admin")
    for field, value in (
        ("event_type", "unknown.event"),
        ("channel", "sms"),
        ("cooldown_seconds", -1),
        ("cooldown_seconds", 2592001),
        ("conditions", {"nested": {"operator": "equals"}}),
        ("conditions", {"items": ["unsupported"]}),
    ):
        payload = {**RULE, field: value}
        response = client.post("/panel/api/automation-rules", json=payload)
        assert response.status_code == 422
        assert response.json()["detail"]

    with SessionLocal() as session:
        assert session.query(AutomationRule).count() == 0


def test_automation_detail_and_status_return_not_found(client, make_user):
    _login(client, make_user, "missing-admin", "missing-pass", "admin")
    for method, path in (
        ("get", "/panel/api/automation-rules/999999"),
        ("patch", "/panel/api/automation-rules/999999"),
        ("post", "/panel/api/automation-rules/999999/enable"),
        ("post", "/panel/api/automation-rules/999999/disable"),
    ):
        response = getattr(client, method)(path, **({"json": RULE} if method == "patch" else {}))
        assert response.status_code == 404
        assert response.json() == {"detail": "automation rule not found"}
