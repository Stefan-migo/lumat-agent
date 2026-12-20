"""T1 RED/GREEN coverage — configuration and manual activation are separate (S1/S2/S12/S13)."""

from datetime import datetime, timezone
import time

import pytest
from sqlalchemy import select

from app.chat.assistant.approval import consume_approval, execution_context_inputs, issue_approval
from app.chat.assistant.tools.registry import execute_tool
from app.db import SessionLocal
from app.models import AuditLog, AutomationInstallation, AutomationRule
from app.services.automation import create_rule, evaluate_event, set_rule_enabled
from app.services.automation_installations import install, set_enabled, uninstall
from app.services.events import publish_event


def test_assistant_tool_creates_inactive_installation(migrated_db):
    args = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}
    with SessionLocal() as session:
        approval = issue_approval(
            {"tool": "automation.create_rule", "arguments": args},
            context=execution_context_inputs(
                session,
                "automation.create_rule",
                args,
                actor=None,
                actor_role="admin",
                scope={"thread_id": None, "proyecto": "default"},
            ),
        )
        assert consume_approval(approval, approval["token"])
        result = execute_tool(session, "automation.create_rule", args, approval=approval, role="admin")
        assert result["status"] == "completed", result
        installation = session.scalar(
            select(AutomationInstallation).where(
                AutomationInstallation.recipe_id == "appointment_confirmation"
            )
        )
        assert installation is not None
        assert installation.enabled is False
        assert installation.activated_at is None
        rule = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == installation.id)
        )
        assert rule is not None and rule.enabled is False
        assert result["result"]["enabled"] is False
        assert result["result"]["activated_at"] is None
        event = publish_event(
            session, event_type="appointment.booked", entity_type="appointment",
            entity_id="assistant-inactive",
            payload={"recipient": "+56900000001", "origin": "panel"},
            dedupe_key="assistant:inactive",
        )
        assert evaluate_event(session, event) == []
        session.commit()


def test_legacy_create_rule_is_inactive_until_explicitly_enabled(migrated_db):
    data = {
        "name": "Legacy disabled",
        "event_type": "appointment.cancelled",
        "conditions": {},
        "channel": "whatsapp",
        "cooldown_seconds": 0,
    }
    with SessionLocal() as session:
        rule = create_rule(session, data, actor="admin")
        assert rule.enabled is False
        first_event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="legacy-disabled",
            payload={"recipient": "+56900000002", "content": "legacy"},
            dedupe_key="legacy:disabled",
        )
        assert evaluate_event(session, first_event) == []
        set_rule_enabled(session, rule, True, actor="admin")
        assert rule.enabled is True
        second_event = publish_event(
            session, event_type="appointment.cancelled", entity_type="appointment",
            entity_id="legacy-enabled",
            payload={"recipient": "+56900000003", "content": "legacy"},
            dedupe_key="legacy:enabled",
        )
        assert evaluate_event(session, second_event) == [rule.id]
        session.commit()


def test_install_rejects_enabled_argument_and_creates_inactive(migrated_db):
    with SessionLocal() as session:
        with pytest.raises(TypeError):
            install(
                session,
                "appointment_confirmation",
                {"channel": "whatsapp"},
                actor="admin",
                enabled=True,
            )
        installation = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin"
        )
        assert installation.enabled is False
        assert installation.activated_at is None
        rule = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == installation.id)
        )
        assert rule is not None and rule.enabled is False
        session.commit()


def test_set_enabled_stamps_activation_and_disable_uninstall_preserve_it(migrated_db):
    with SessionLocal() as session:
        installation = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin"
        )
        assert installation.activated_at is None
        before = datetime.now(timezone.utc)
        set_enabled(session, installation, True, actor="admin")
        first = installation.activated_at
        assert first is not None
        assert first.tzinfo is not None
        assert first >= before
        session.flush()
        enable_audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "automation.installation.enable")
        )
        assert enable_audit is not None
        assert enable_audit.after["activated_at"] == first.isoformat()

        set_enabled(session, installation, False, actor="admin")
        assert installation.enabled is False
        assert installation.activated_at == first

        time.sleep(0.01)
        set_enabled(session, installation, True, actor="admin")
        second = installation.activated_at
        assert second is not None and second > first

        set_enabled(session, installation, False, actor="admin")
        assert installation.activated_at == second
        uninstall(session, installation, actor="admin")
        assert installation.enabled is False
        assert installation.activated_at == second
        session.commit()
