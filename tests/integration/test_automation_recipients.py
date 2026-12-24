"""F2/T1 RED/GREEN coverage — per-installation admin recipients (S2/S3/S5/S6/S9/S14/S16/S18)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    NotificationOperation,
)
from app.services import automation_preview, recipes
from app.services.automation import evaluate_event
from app.services.automation_installations import install, set_enabled, update_parameters
from app.services.events import publish_event
from app.services.settings import set_setting


def _rule(session, installation_id):
    return session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation_id)
    )


def test_admin_recipe_normalizes_and_dedupes_whatsapp_recipients():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "channel": "whatsapp",
        "recipient_whatsapps": [
            "+56 9 1234 5678",
            "56912345678",
            "+569-1234-5678",
            "+56 9 8765 4321",
            "+54 9 297 254 2298",
        ],
    })
    assert parameters == {
        "channel": "whatsapp",
        "recipient_whatsapps": ["+56912345678", "+56987654321", "+5492972542298"],
    }


def test_admin_recipe_normalizes_and_dedupes_email_recipients():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "channel": "email",
        "recipient_emails": [" Ops@Example.COM ", "ops@example.com", "Team@Example.com"],
    })
    assert parameters == {
        "channel": "email",
        "recipient_emails": ["ops@example.com", "team@example.com"],
    }


def test_admin_recipe_accepts_valid_email_forms_and_normalizes():
    recipe = recipes.get_recipe("case_new_request")
    parameters = recipe.validate_parameters({
        "channel": "email",
        "recipient_emails": [
            " Ops@Example.COM ",
            "ops@example.com",
            "ops+alerts@sub.example.com",
            "Team@my-team.example.com",
        ],
    })
    assert parameters == {
        "channel": "email",
        "recipient_emails": [
            "ops@example.com",
            "ops+alerts@sub.example.com",
            "team@my-team.example.com",
        ],
    }


@pytest.mark.parametrize("value", ["abc", "+56 9 123", "+569123456789", "5691234567"])
def test_admin_recipe_rejects_invalid_phone_numbers(value):
    recipe = recipes.get_recipe("case_new_request")
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({"channel": "whatsapp", "recipient_whatsapps": [value]})


@pytest.mark.parametrize(
    "value",
    [
        "nope",
        "a@",
        "a b@example.com",
        "@example.com",
        "a@b..c",
        ".a@example.com",
        "a.@example.com",
        "a@.example.com",
        "a@example.com.",
        "a@-example.com",
        "a@example-.com",
        "a@b.c",
        "a@b",
    ],
)
def test_admin_recipe_rejects_invalid_emails(value):
    recipe = recipes.get_recipe("case_new_request")
    with pytest.raises(ValueError) as exc_info:
        recipe.validate_parameters({"channel": "email", "recipient_emails": [value]})
    assert str(exc_info.value) == (
        "parameter recipient_emails[0] is not a valid email address"
    )


def test_admin_recipe_rejects_empty_and_mismatched_channel_lists():
    recipe = recipes.get_recipe("case_new_request")
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({"channel": "whatsapp", "recipient_whatsapps": []})
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({"channel": "whatsapp"})
    with pytest.raises(ValueError, match="recipient_emails"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56912345678"],
            "recipient_emails": ["ops@example.com"],
        })
    with pytest.raises(ValueError, match="recipient_whatsapps"):
        recipe.validate_parameters({
            "channel": "email",
            "recipient_emails": ["ops@example.com"],
            "recipient_whatsapps": ["+56912345678"],
        })


def test_customer_recipe_parameters_do_not_include_recipient_lists():
    recipe = recipes.get_recipe("appointment_confirmation")
    assert [parameter.key for parameter in recipe.parameters] == ["channel"]
    assert recipe.validate_parameters({"channel": "whatsapp"}) == {"channel": "whatsapp"}
    with pytest.raises(ValueError, match="unknown parameter"):
        recipe.validate_parameters({
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56912345678"],
        })


def test_install_and_update_persist_normalized_recipients(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56 9 1234 5678", "56912345678", "+56 9 8765 4321"],
            },
            actor="admin",
        )
        assert installation.parameters == {
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56912345678", "+56987654321"],
        }

        update_parameters(
            session,
            installation,
            {
                "channel": "email",
                "recipient_emails": [" Ops@Example.COM ", "team@example.com"],
            },
            actor="admin",
        )
        assert installation.parameters == {
            "channel": "email",
            "recipient_emails": ["ops@example.com", "team@example.com"],
        }
        assert _rule(session, installation.id).channel == "email"
        session.commit()


def test_admin_resolution_uses_only_installation_recipients_and_ignores_global_owner(migrated_db):
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@global.example")
        installation = install(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911112222"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="case-admin-recipient",
            payload={},
            dedupe_key="f2:admin-recipient:1",
        )
        assert evaluate_event(session, event) == [_rule(session, installation.id).id]
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.recipient for operation in operations] == ["+56911112222"]
        session.commit()


def test_admin_email_resolution_ignores_global_owner_email(migrated_db):
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "owner@global.example")
        installation = install(
            session,
            "admin_daily_summary",
            {"channel": "email", "time": "11:00", "recipient_emails": ["ops@team.example"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="admin.daily_summary_due",
            entity_type="summary",
            entity_id="admin_daily_summary",
            payload={"content": "Resumen"},
            dedupe_key="f2:admin-email:1",
        )
        assert evaluate_event(session, event) == [_rule(session, installation.id).id]
        session.flush()
        operation = session.scalar(select(NotificationOperation))
        assert operation.recipient == "ops@team.example"
        session.commit()


def test_two_admin_recipients_enqueue_two_independent_operations(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "whatsapp",
                "recipient_whatsapps": ["+56911111111", "+56922222222"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="case-fanout",
            payload={},
            dedupe_key="f2:fanout:1",
        )
        assert evaluate_event(session, event) == [rule_id]
        assert evaluate_event(session, event) == [rule_id]
        session.flush()

        operations = session.scalars(
            select(NotificationOperation).order_by(NotificationOperation.recipient)
        ).all()
        assert [operation.recipient for operation in operations] == [
            "+56911111111", "+56922222222",
        ]
        assert [operation.idempotency_key for operation in operations] == [
            f"automation:{rule_id}:event:{event.id}:whatsapp:+56911111111",
            f"automation:{rule_id}:event:{event.id}:whatsapp:+56922222222",
        ]
        assert len({operation.id for operation in operations}) == 2
        session.commit()


def test_incomplete_admin_installation_cannot_be_enabled(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        installation = AutomationInstallation(
            recipe_id="appointment_no_show",
            parameters={"channel": "whatsapp"},
            enabled=False,
            created_by="legacy",
        )
        session.add(installation)
        session.flush()
        rule = AutomationRule(
            installation_id=installation.id,
            name="Aviso de no presentación",
            event_type="appointment.no_show",
            conditions={},
            channel="whatsapp",
            recipient_target="admin",
            content="Aviso",
            cooldown_seconds=0,
            enabled=False,
            created_by="legacy",
        )
        session.add(rule)
        session.flush()

        with pytest.raises(ValueError, match="recipient"):
            set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is False
        assert _rule(session, installation.id).enabled is False
        # An incomplete legacy row can still be repaired by editing its recipients.
        update_parameters(
            session,
            installation,
            {"channel": "whatsapp", "recipient_whatsapps": ["+56912345678"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is True
        assert installation.activated_at is not None and installation.activated_at >= now
        session.commit()


def test_legacy_incomplete_admin_installation_evaluates_missing_recipient(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        installation = AutomationInstallation(
            recipe_id="case_new_request",
            parameters={"channel": "whatsapp"},
            enabled=True,
            activated_at=now - timedelta(days=1),
            created_at=now - timedelta(days=1),
            created_by="legacy",
        )
        session.add(installation)
        session.flush()
        rule = AutomationRule(
            installation_id=installation.id,
            name="Nueva solicitud",
            event_type="case.created",
            conditions={},
            channel="whatsapp",
            recipient_target="admin",
            content="Nueva solicitud",
            cooldown_seconds=0,
            enabled=True,
            created_by="legacy",
        )
        session.add(rule)
        session.flush()
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="legacy-case",
            payload={},
            dedupe_key="f2:legacy:missing",
            occurred_at=now,
        )
        assert evaluate_event(session, event) == []
        session.flush()
        execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == event.id)
        )
        assert (execution.outcome, execution.reason) == ("skipped", "missing_recipient")
        assert session.scalar(select(NotificationOperation)) is None
        session.commit()


def test_audit_snapshots_include_normalized_recipients(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56 9 1234 5678"]},
            actor="admin",
        )
        session.flush()
        create_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "automation.installation.create")
        )
        assert create_audit.after["parameters"]["recipient_whatsapps"] == ["+56912345678"]

        update_parameters(
            session,
            installation,
            {"channel": "email", "recipient_emails": ["Ops@Example.com"]},
            actor="admin",
        )
        session.flush()
        update_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "automation.installation.update")
        )
        assert update_audit.before["parameters"] == {
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56912345678"],
        }
        assert update_audit.after["parameters"] == {
            "channel": "email",
            "recipient_emails": ["ops@example.com"],
        }
        session.commit()


def test_preview_fans_out_admin_recipients_without_using_global_owner(migrated_db):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "notify.owner_email", "owner@global.example")
        installation = install(
            session,
            "admin_daily_summary",
            {
                "channel": "email",
                "time": "11:00",
                "recipient_emails": ["ops@team.example", "second@team.example"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = moment - timedelta(days=2)
        session.flush()

        result = automation_preview.preview_pending(session, installation, now=moment)
        assert [item["recipient"] for item in result["items"]] == [
            "ops@team.example", "second@team.example",
        ]
        assert all(item["outcome"] == "enqueue" for item in result["items"])
        assert result["summary"] == {"total": 2, "enqueue": 2, "skip": 0}
        session.commit()


def test_preview_of_legacy_incomplete_admin_schedule_reports_missing_recipient(migrated_db):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = AutomationInstallation(
            recipe_id="admin_daily_summary",
            parameters={"channel": "email", "time": "11:00"},
            enabled=True,
            activated_at=moment - timedelta(days=2),
            created_at=moment - timedelta(days=2),
            created_by="legacy",
        )
        session.add(installation)
        session.flush()
        session.add(AutomationRule(
            installation_id=installation.id,
            name="Resumen diario",
            event_type="admin.daily_summary_due",
            conditions={},
            channel="email",
            recipient_target="admin",
            content="",
            cooldown_seconds=0,
            enabled=True,
            created_by="legacy",
        ))
        session.flush()

        result = automation_preview.preview_pending(session, installation, now=moment)
        assert len(result["items"]) == 1
        item = result["items"][0]
        assert (item["recipient"], item["outcome"], item["reason"]) == (
            None, "skip", "missing_recipient",
        )
        session.commit()
