"""T5 integration coverage — dynamic global recipient inheritance (S18)."""

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from sqlalchemy import select
from _testdb import admin_database_url

from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    DomainEvent,
    NotificationOperation,
)
from app.services import automation_preview
from app.services.automation import evaluate_event
from app.services.automation_installations import (
    IncompleteRecipientConfiguration,
    install,
    set_enabled,
    update_parameters,
)
from app.services.events import publish_event
from app.services.notification_recipients import (
    CATEGORY_OPERATIONAL,
    create_recipient,
    delete_recipient,
    update_recipient,
)
from app.services.settings import set_setting
from app.services.time_triggers import evaluate_time_triggers


@pytest.fixture(autouse=True)
def _clean_global_recipients(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute("TRUNCATE notification_recipients RESTART IDENTITY CASCADE")
    yield


def _rule(session, installation_id):
    return session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation_id)
    )


def _add_recipient(session, channel, value, name="Operaciones"):
    return create_recipient(
        session,
        category=CATEGORY_OPERATIONAL,
        name=name,
        channel=channel,
        value=value,
        actor="admin",
    )


def _global_installation(session, *, channel="whatsapp"):
    return install(
        session,
        "case_new_request",
        {
            "channel": channel,
            "recipient_source": "global",
            "recipient_category": CATEGORY_OPERATIONAL,
        },
        actor="admin",
    )


def test_admin_recipe_inherits_category_recipients_dynamically_without_editing_recipe():
    with SessionLocal() as session:
        first = _add_recipient(session, "whatsapp", "+56 9 1111 1111")
        second = _add_recipient(session, "whatsapp", "+56 9 2222 2222")
        installation = _global_installation(session)
        assert installation.parameters == {
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "operational",
        }
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id

        event_one = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="inherit-1",
            payload={},
            dedupe_key="t5:inherit:1",
        )
        assert evaluate_event(session, event_one) == [rule_id]
        session.flush()
        operations = session.scalars(
            select(NotificationOperation).where(NotificationOperation.event_id == event_one.id)
            .order_by(NotificationOperation.recipient)
        ).all()
        assert [operation.recipient for operation in operations] == [
            "+56911111111", "+56922222222",
        ]

        update_recipient(session, first.id, {"value": "+56 9 3333 3333"}, actor="admin")
        delete_recipient(session, second.id, actor="admin")
        _add_recipient(session, "whatsapp", "+56 9 4444 4444")
        # The installation configuration is untouched: resolution is dynamic.
        assert installation.parameters == {
            "channel": "whatsapp",
            "recipient_source": "global",
            "recipient_category": "operational",
        }
        assert _rule(session, installation.id).id == rule_id

        event_two = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="inherit-2",
            payload={},
            dedupe_key="t5:inherit:2",
        )
        assert evaluate_event(session, event_two) == [rule_id]
        session.flush()
        operations = session.scalars(
            select(NotificationOperation).where(NotificationOperation.event_id == event_two.id)
            .order_by(NotificationOperation.recipient)
        ).all()
        assert [operation.recipient for operation in operations] == [
            "+56933333333", "+56944444444",
        ]
        session.commit()


def test_customer_recipe_cannot_inherit_internal_recipients():
    with SessionLocal() as session:
        with pytest.raises(ValueError, match="recipient"):
            install(
                session,
                "appointment_confirmation",
                {
                    "channel": "whatsapp",
                    "recipient_source": "global",
                    "recipient_category": "operational",
                },
                actor="admin",
            )
        assert session.scalars(select(AutomationInstallation)).all() == []

        existing = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin"
        )
        with pytest.raises(ValueError, match="recipient"):
            update_parameters(
                session,
                existing,
                {
                    "channel": "whatsapp",
                    "recipient_source": "global",
                    "recipient_category": "operational",
                },
                actor="admin",
            )
        assert existing.parameters == {"channel": "whatsapp"}
        session.commit()


def test_empty_inherited_category_blocks_send_and_records_audit_trace():
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        recipient = _add_recipient(session, "whatsapp", "+56 9 1111 1111")
        installation = _global_installation(session)
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id
        delete_recipient(session, recipient.id, actor="admin")

        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="inherit-empty",
            payload={},
            dedupe_key="t5:empty:1",
        )
        assert evaluate_event(session, event) == []
        session.flush()

        execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == event.id)
        )
        assert execution is not None
        assert (execution.outcome, execution.reason) == (
            "skipped", "inherited_category_empty",
        )
        assert execution.operation_id is None
        assert session.scalars(select(NotificationOperation)).all() == []

        audit_actions = session.scalars(
            select(AuditLog.action).order_by(AuditLog.id)
        ).all()
        assert "notification_recipients.missing" in audit_actions
        evaluated = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "automation.evaluated",
                AuditLog.entity_id == str(rule_id),
            )
        )
        assert evaluated is not None
        assert evaluated.after["outcome"] == "skipped"
        assert evaluated.after["reason"] == "inherited_category_empty"
        assert evaluated.after["recipient_category"] == "operational"
        session.commit()


def test_activation_is_rejected_when_inherited_category_is_empty():
    with SessionLocal() as session:
        installation = _global_installation(session, channel="email")
        with pytest.raises(IncompleteRecipientConfiguration, match="recipient"):
            set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is False
        assert installation.activated_at is None

        _add_recipient(session, "whatsapp", "+56 9 1111 1111")
        with pytest.raises(IncompleteRecipientConfiguration, match="recipient"):
            set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is False

        _add_recipient(session, "email", "ops@example.com")
        set_enabled(session, installation, True, actor="admin")
        assert installation.enabled is True
        assert installation.activated_at is not None
        session.commit()


def test_installations_without_inheritance_field_keep_own_recipients():
    with SessionLocal() as session:
        _add_recipient(session, "whatsapp", "+56 9 9999 9999")
        installation = install(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56955555555"]},
            actor="admin",
        )
        assert installation.parameters == {
            "channel": "whatsapp",
            "recipient_whatsapps": ["+56955555555"],
        }
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="own-legacy-shape",
            payload={},
            dedupe_key="t5:own:1",
        )
        assert evaluate_event(session, event) == [rule_id]
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.recipient for operation in operations] == ["+56955555555"]
        session.commit()


def test_category_edit_does_not_resend_already_served_recipients_for_same_event():
    with SessionLocal() as session:
        first = _add_recipient(session, "whatsapp", "+56 9 1111 1111")
        second = _add_recipient(session, "whatsapp", "+56 9 2222 2222")
        installation = _global_installation(session)
        set_enabled(session, installation, True, actor="admin")
        rule_id = _rule(session, installation.id).id
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="inherit-idempotent",
            payload={},
            dedupe_key="t5:idempotent:1",
        )
        assert evaluate_event(session, event) == [rule_id]
        session.flush()
        assert len(session.scalars(select(NotificationOperation)).all()) == 2

        delete_recipient(session, second.id, actor="admin")
        assert first.id is not None
        assert evaluate_event(session, event) == [rule_id]
        session.flush()
        operations = session.scalars(
            select(NotificationOperation).where(NotificationOperation.event_id == event.id)
        ).all()
        assert sorted(operation.recipient for operation in operations) == [
            "+56911111111", "+56922222222",
        ]
        session.commit()


def test_scheduled_summary_inherits_global_recipients_at_send_time():
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        _add_recipient(session, "email", "ops@example.com")
        installation = install(
            session,
            "admin_daily_summary",
            {
                "channel": "email",
                "time": "11:00",
                "recipient_source": "global",
                "recipient_category": "operational",
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        installation.activated_at = moment - timedelta(days=2)
        session.flush()

        assert evaluate_time_triggers(session, moment) == 1
        event = session.scalar(
            select(DomainEvent).where(DomainEvent.event_type == "admin.daily_summary_due")
        )
        assert event is not None
        rule_id = _rule(session, installation.id).id
        assert evaluate_event(session, event) == [rule_id]
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert [operation.recipient for operation in operations] == ["ops@example.com"]
        session.commit()


def test_preview_reports_empty_inherited_category_without_recording_audit():
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        installation = install(
            session,
            "admin_daily_summary",
            {
                "channel": "email",
                "time": "11:00",
                "recipient_source": "global",
                "recipient_category": "operational",
            },
            actor="admin",
        )
        installation.enabled = True
        installation.activated_at = moment - timedelta(days=2)
        rule = _rule(session, installation.id)
        rule.enabled = True
        session.flush()
        audits_before = list(session.scalars(select(AuditLog.id).order_by(AuditLog.id)).all())

        result = automation_preview.preview_pending(session, installation, now=moment)
        assert [(item["recipient"], item["outcome"], item["reason"]) for item in result["items"]] == [
            (None, "skip", "inherited_category_empty"),
        ]
        audits_after = list(session.scalars(select(AuditLog.id).order_by(AuditLog.id)).all())
        assert audits_after == audits_before
        session.commit()
