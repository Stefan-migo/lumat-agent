"""F2/T1 API coverage — recipient validation, persistence, audit and auth."""

import psycopg
import pytest

from _testdb import admin_database_url

from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationInstallation,
    NotificationRecipient,
    NotificationTemplateVersion,
)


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
        (
            {"recipe_id": "appointment_no_show",
             "parameters": {"channel": "email", "recipient_emails": ["a@b..c"]}},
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


@pytest.mark.parametrize(
    ("channel", "recipe_id", "recipient_key", "recipient"),
    [
        ("whatsapp", "appointment_no_show", "recipient_whatsapps", "+56911112222"),
        ("email", "case_new_request", "recipient_emails", "team@example.com"),
    ],
)
def test_pre_f2_team_installation_is_readable_blocked_and_repairable_over_api(
    client, make_user, channel, recipe_id, recipient_key, recipient
):
    with SessionLocal() as session:
        legacy = AutomationInstallation(
            recipe_id=recipe_id,
            parameters={"channel": channel},
            enabled=False,
            created_by="legacy",
        )
        session.add(legacy)
        session.commit()
        installation_id = legacy.id

    _login(client, make_user, "legacy-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"

    listed = client.get(url)
    assert listed.status_code == 200, listed.text
    entry = next(
        item for item in listed.json()["installations"] if item["id"] == installation_id
    )
    assert entry["parameters"] == {"channel": channel}
    assert entry["enabled"] is False

    blocked = client.post(f"{url}/{installation_id}/enable")
    assert blocked.status_code in {409, 422}, blocked.text
    assert "recipient" in blocked.json()["detail"].lower()
    with SessionLocal() as session:
        assert session.get(AutomationInstallation, installation_id).enabled is False

    repaired = client.patch(
        f"{url}/{installation_id}",
        json={"parameters": {"channel": channel, recipient_key: [recipient]}},
    )
    assert repaired.status_code == 200, repaired.text
    assert repaired.json()["installation"]["parameters"] == {
        "channel": channel,
        recipient_key: [recipient],
    }
    enabled = client.post(f"{url}/{installation_id}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["installation"]["enabled"] is True


def test_api_global_inheritance_configuration_activation_and_customer_rejection(client, make_user):
    def clean_recipients():
        with SessionLocal() as session:
            session.query(NotificationRecipient).delete()
            session.commit()

    clean_recipients()
    try:
        _login(client, make_user, "global-recipient-admin", "admin-pass", "admin")
        recipes_payload = client.get("/panel/api/automation-recipes").json()["recipes"]
        admin_recipe = next(
            item for item in recipes_payload if item["recipe_id"] == "case_new_request"
        )
        category_param = next(
            parameter for parameter in admin_recipe["parameters"]
            if parameter["type"] == "recipient_category"
        )
        assert category_param["choices"] == [
            {"value": "operational", "label": "Alertas operativas"}
        ]
        customer_recipe = next(
            item for item in recipes_payload if item["recipe_id"] == "appointment_confirmation"
        )
        assert all(
            parameter["type"] not in {"recipient_source", "recipient_category"}
            for parameter in customer_recipe["parameters"]
        )

        url = "/panel/api/automation-installations"
        created = client.post(
            url,
            json={
                "recipe_id": "case_new_request",
                "parameters": {
                    "channel": "whatsapp",
                    "recipient_source": "global",
                    "recipient_category": "operational",
                },
            },
        )
        assert created.status_code == 201, created.text
        installation = created.json()["installation"]
        assert installation["parameters"] == {
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "operational",
        }

        blocked = client.post(f"{url}/{installation['id']}/enable")
        assert blocked.status_code == 409, blocked.text
        assert "recipient" in blocked.json()["detail"].lower()

        recipient = client.post(
            "/panel/api/notification-recipients",
            json={
                "category": "operational",
                "name": "Operaciones",
                "channel": "whatsapp",
                "value": "+56 9 1234 5678",
            },
        )
        assert recipient.status_code == 201, recipient.text
        enabled = client.post(f"{url}/{installation['id']}/enable")
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["installation"]["enabled"] is True

        rejected = client.post(
            url,
            json={
                "recipe_id": "appointment_confirmation",
                "parameters": {
                    "channel": "whatsapp",
                    "recipient_source": "global",
                    "recipient_category": "operational",
                },
            },
        )
        assert rejected.status_code == 422, rejected.text
        assert "recipient" in rejected.json()["detail"].lower()
    finally:
        clean_recipients()


def test_api_multichannel_requires_approved_whatsapp_template_and_offers_channels_per_requirement(
    client, make_user
):
    def clean_templates():
        with psycopg.connect(admin_database_url(), autocommit=True) as conn:
            conn.execute(
                "DELETE FROM notification_template_versions "
                "WHERE event = 'case.new_request' AND channel = 'whatsapp'"
            )

    clean_templates()
    try:
        _login(client, make_user, "multi-admin", "admin-pass", "admin")
        recipes_payload = client.get("/panel/api/automation-recipes").json()["recipes"]
        recipe = next(
            item for item in recipes_payload if item["recipe_id"] == "case_new_request"
        )
        assert recipe["channel_allowed"] == ["email"]

        url = "/panel/api/automation-installations"
        created = client.post(
            url,
            json={
                "recipe_id": "case_new_request",
                "parameters": {
                    "send_modality": "single",
                    "channels": ["email"],
                    "recipient_emails": ["ops@example.com"],
                },
            },
        )
        assert created.status_code == 201, created.text
        installation = created.json()["installation"]
        assert installation["send_modality"] == "single"
        assert installation["primary_channel"] is None
        assert installation["parameters"] == {
            "send_modality": "single",
            "channels": ["email"],
            "recipient_emails": ["ops@example.com"],
        }

        rejected = client.patch(
            f"{url}/{installation['id']}",
            json={
                "parameters": {
                    "send_modality": "simultaneous",
                    "channels": ["whatsapp", "email"],
                    "recipient_whatsapps": ["+56911111111"],
                    "recipient_emails": ["ops@example.com"],
                }
            },
        )
        assert rejected.status_code == 422, rejected.text
        assert "template" in rejected.json()["detail"].lower()
        assert "whatsapp" in rejected.json()["detail"].lower()

        with SessionLocal() as session:
            session.add(NotificationTemplateVersion(
                event="case.new_request",
                channel="whatsapp",
                locale="es",
                version=1,
                content="Template",
                required_variables=[],
                approved=True,
                smtp_allowed=True,
                created_by="test",
            ))
            session.commit()

        recipe = next(
            item
            for item in client.get("/panel/api/automation-recipes").json()["recipes"]
            if item["recipe_id"] == "case_new_request"
        )
        assert recipe["channel_allowed"] == ["email", "whatsapp"]

        updated = client.patch(
            f"{url}/{installation['id']}",
            json={
                "parameters": {
                    "send_modality": "fallback",
                    "channels": ["whatsapp", "email"],
                    "primary_channel": "email",
                    "recipient_whatsapps": ["+56911111111"],
                    "recipient_emails": ["ops@example.com"],
                }
            },
        )
        assert updated.status_code == 200, updated.text
        updated_installation = updated.json()["installation"]
        assert updated_installation["send_modality"] == "fallback"
        assert updated_installation["primary_channel"] == "email"
        assert updated_installation["parameters"]["recipient_whatsapps"] == ["+56911111111"]
        assert updated_installation["parameters"]["recipient_emails"] == ["ops@example.com"]
    finally:
        clean_templates()


def test_api_fallback_alternates_and_customer_email_backup_validation(client, make_user):
    _login(client, make_user, "recipient-admin", "admin-pass", "admin")
    url = "/panel/api/automation-installations"
    with SessionLocal() as session:
        session.add(NotificationTemplateVersion(
            event="case.new_request",
            channel="whatsapp",
            locale="es",
            version=1,
            content="Template",
            required_variables=[],
            approved=True,
            smtp_allowed=True,
            created_by="test",
        ))
        session.commit()

    created = client.post(
        url,
        json={
            "recipe_id": "case_new_request",
            "parameters": {
                "send_modality": "fallback",
                "channels": ["whatsapp", "email"],
                "primary_channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111"],
                "recipient_emails": ["backup@example.com"],
                "recipient_alternates": [
                    {"primary": "+56 9 1111 1111", "alternate": " Person@Example.COM "}
                ],
            },
        },
    )
    assert created.status_code == 201, created.text
    installation = created.json()["installation"]
    assert installation["parameters"]["recipient_alternates"] == [
        {"primary": "+56911111111", "alternate": "person@example.com"}
    ]

    invalid_alternate = client.patch(
        f"{url}/{installation['id']}",
        json={
            "parameters": {
                "send_modality": "fallback",
                "channels": ["whatsapp", "email"],
                "primary_channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111"],
                "recipient_emails": ["backup@example.com"],
                "recipient_alternates": [
                    {"primary": "+56911111111", "alternate": "not-an-email"}
                ],
            }
        },
    )
    assert invalid_alternate.status_code == 422
    assert "recipient_alternates" in invalid_alternate.json()["detail"]

    customer_backup = client.post(
        url,
        json={
            "recipe_id": "appointment_confirmation",
            "parameters": {"channel": "whatsapp", "email_backup": True},
        },
    )
    assert customer_backup.status_code == 201, customer_backup.text
    assert customer_backup.json()["installation"]["parameters"] == {
        "channel": "whatsapp",
        "email_backup": True,
    }

    rejected = client.post(
        url,
        json={
            "recipe_id": "appointment_review_request",
            "parameters": {"channel": "whatsapp", "email_backup": True},
        },
    )
    assert rejected.status_code == 422
    assert "email_backup" in rejected.json()["detail"]
