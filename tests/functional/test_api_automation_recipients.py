"""F2/T1 API coverage — recipient validation, persistence, audit and auth."""

from app.db import SessionLocal
from app.models import AuditLog, AutomationInstallation


def _login(client, make_user, username, password, role):
    make_user(username, password, role=role)
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def test_recipient_validation_errors_return_field_detail(client, make_user):
    _login(client, make_user, "recipient-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    cases = [
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "whatsapp", "recipient_whatsapps": ["abc"]}},
            "recipient_whatsapps",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "whatsapp", "recipient_whatsapps": ["+56 9 123"]}},
            "recipient_whatsapps",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "whatsapp", "recipient_whatsapps": []}},
            "recipient_whatsapps",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "whatsapp"}},
            "recipient_whatsapps",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "whatsapp", "recipient_emails": ["ops@example.com"]}},
            "recipient_emails",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "email", "recipient_whatsapps": ["+56912345678"]}},
            "recipient_whatsapps",
        ),
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "email", "recipient_emails": ["not-an-email"]}},
            "recipient_emails",
        ),
    ]
    for body, field in cases:
        response = client.post(url, json=body)
        assert response.status_code == 422, (body, response.text)
        assert field in response.json()["detail"], (body, response.text)
    assert client.get(url).json()["installations"] == []


def test_api_persists_normalized_recipients_and_audits_snapshots(client, make_user):
    _login(client, make_user, "recipient-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    created = client.post(
        url,
        json={
            "recipe_id": "case_new_request",
            "parameters": {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56 9 1234 5678", "56912345678", "+56 9 8765 4321"],
            },
        },
    )
    assert created.status_code == 201, created.text
    installation = created.json()["installation"]
    assert installation["parameters"] == {
        "channel": "whatsapp",
        "recipient_whatsapps": ["+56912345678", "+56987654321"],
    }

    updated = client.patch(
        f"{url}/{installation['id']}",
        json={
            "parameters": {
                "channel": "email",
                "recipient_emails": [" Ops@Example.COM ", "ops@example.com", "Team@Example.com"],
            },
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["installation"]["parameters"] == {
        "channel": "email",
        "recipient_emails": ["ops@example.com", "team@example.com"],
    }

    with SessionLocal() as session:
        installs = session.query(AutomationInstallation).all()
        assert len(installs) == 1
        create_audit = session.query(AuditLog).filter_by(
            action="automation.installation.create"
        ).one()
        update_audit = session.query(AuditLog).filter_by(
            action="automation.installation.update"
        ).one()
    assert create_audit.after["parameters"]["recipient_whatsapps"] == [
        "+56912345678", "+56987654321",
    ]
    assert update_audit.before["parameters"]["recipient_whatsapps"] == [
        "+56912345678", "+56987654321",
    ]
    assert update_audit.after["parameters"]["recipient_emails"] == [
        "ops@example.com", "team@example.com",
    ]


def test_enable_rejects_incomplete_admin_configuration(client, make_user):
    _login(client, make_user, "recipient-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    created = client.post(
        url,
        json={
            "recipe_id": "appointment_no_show",
            "parameters": {"channel": "whatsapp", "recipient_whatsapps": ["+56912345678"]},
        },
    )
    assert created.status_code == 201, created.text
    installation_id = created.json()["installation"]["id"]
    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation_id)
        installation.parameters = {"channel": "whatsapp"}
        session.commit()

    response = client.post(f"{url}/{installation_id}/enable")
    assert response.status_code in {409, 422}, response.text
    assert "recipient" in response.json()["detail"].lower()
    with SessionLocal() as session:
        installation = session.get(AutomationInstallation, installation_id)
        assert installation.enabled is False
        assert installation.activated_at is None

    repaired = client.patch(
        f"{url}/{installation_id}",
        json={
            "parameters": {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56912345678", "+56987654321"],
            },
        },
    )
    assert repaired.status_code == 200, repaired.text
    enabled = client.post(f"{url}/{installation_id}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["installation"]["enabled"] is True


def test_recipient_flows_keep_admin_only_permissions(client, make_user):
    url = "/panel/api/automation-installations"
    body = {
        "recipe_id": "appointment_no_show",
        "parameters": {"channel": "whatsapp", "recipient_whatsapps": ["+56912345678"]},
    }
    assert client.post(url, json=body).status_code == 401

    _login(client, make_user, "recipient-operator", "operator-pass", "operador")
    assert client.post(url, json=body).status_code == 403
    assert client.patch(f"{url}/1", json={"parameters": body["parameters"]}).status_code == 403
    assert client.post(f"{url}/1/enable").status_code == 403
    assert client.get(url).status_code == 403
    assert client.get("/panel/api/automation-recipes").status_code == 403
    client.post("/panel/api/logout")

    _login(client, make_user, "recipient-admin", "admin-pass", "admin")
    created = client.post(url, json=body)
    assert created.status_code == 201, created.text
