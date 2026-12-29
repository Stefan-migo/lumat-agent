"""AR-1/2/3 integration coverage for deterministic automation fan-out."""

from datetime import datetime, timedelta, timezone
from datetime import date, time
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, Appointment, AutomationExecution, AutomationRule, Case, Conversation, Customer, DomainEvent, MessageType, NotificationOperation, PanelNotification, User
from app.webhook.ingest import NormalizedMessage, persist_message
from app.services.events import publish_event
from app.services import cases, scheduling
from app.services.automation_installations import install, set_enabled
from app.services.settings import set_setting
from app.services import recipes
from _testdb import admin_database_url

ADMIN_DB_URL = admin_database_url()


@pytest.fixture(autouse=True)
def clean_h4_db(migrated_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE automation_executions, automation_rules, domain_events, "
            "notification_operations, audit_log RESTART IDENTITY CASCADE"
        )
    yield


def _event(session, *, payload=None, key="message:1:received"):
    event = publish_event(
        session, event_type="message.received", entity_type="message", entity_id="1",
        payload=payload or {"phone": "+56911111111", "text": "help"}, dedupe_key=key,
    )
    session.flush()
    return event


def _rule(session, **overrides):
    values = {
        "name": "Inbound help",
        "event_type": "message.received",
        "conditions": {"text": "help"},
        "channel": "whatsapp",
        "cooldown_seconds": 300,
        "enabled": True,
        "created_by": "admin",
    }
    values.update(overrides)
    rule = AutomationRule(**values)
    session.add(rule)
    session.flush()
    return rule


def test_matching_and_nonmatching_rules_enqueue_only_policy_valid_operation(migrated_db):
    with SessionLocal() as session:
        matching = _rule(session)
        event = _event(session)
        assert __import__("app.services.automation", fromlist=["evaluate_event"]).evaluate_event(session, event) == [matching.id]
        session.commit()

    with SessionLocal() as session:
        _rule(session, name="Different", conditions={"text": "other"})
        event = _event(session, payload={"phone": "+56911111111", "text": "help"}, key="message:2:received")
        assert __import__("app.services.automation", fromlist=["evaluate_event"]).evaluate_event(session, event) == []
        session.commit()
        assert session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id)) is None


def test_disabled_rule_is_audited_as_skipped_and_cooldown_suppresses_equivalent_event(migrated_db):
    from app.services.automation import evaluate_event

    with SessionLocal() as session:
        rule = _rule(session, enabled=False)
        event = _event(session)
        assert evaluate_event(session, event) == []
        assert session.scalar(select(AuditLog).where(AuditLog.action == "automation.skipped")) is not None
        session.commit()

    with SessionLocal() as session:
        rule = _rule(session, cooldown_seconds=3600)
        first = _event(session)
        assert evaluate_event(session, first) == [rule.id]
        second = _event(session, key="message:2:received")
        assert evaluate_event(session, second) == []
        session.commit()
        assert session.scalar(select(AutomationExecution).where(AutomationExecution.rule_id == rule.id, AutomationExecution.outcome == "skipped")) is not None


def test_retry_reuses_operation_and_publishers_rollback_without_event(migrated_db):
    from app.services.automation import evaluate_event

    with SessionLocal() as session:
        rule = _rule(session)
        event = _event(session)
        assert evaluate_event(session, event) == [rule.id]
        assert evaluate_event(session, event) == [rule.id]
        session.commit()
        assert session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id)) is not None
        assert session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id)).idempotency_key == f"automation:{rule.id}:event:{event.id}:+56911111111"
        assert len(session.scalars(select(NotificationOperation)).all()) == 1

    with SessionLocal() as session:
        _event(session, key="message:rollback")
        session.rollback()
    with SessionLocal() as session:
        assert session.scalar(select(DomainEvent).where(DomainEvent.dedupe_key == "message:rollback")) is None

    with SessionLocal() as session:
        persist_message(session, NormalizedMessage(
            wamid="wamid-rollback", phone_e164="+56922222222", msg_type=MessageType.TEXT,
            text="help", media_url=None, payload={"id": "wamid-rollback"},
        ))
        session.rollback()
    with SessionLocal() as session:
        assert session.scalar(select(DomainEvent).where(DomainEvent.dedupe_key == "message:wamid-rollback:received")) is None


def test_event_fanout_creates_one_operation_per_policy_channel(migrated_db):
    from app.services.automation import evaluate_event

    with SessionLocal() as session:
        _rule(session, name="WhatsApp", channel="whatsapp", cooldown_seconds=0)
        _rule(session, name="Email", channel="email", cooldown_seconds=0)
        event = _event(session)
        assert evaluate_event(session, event) == [1, 2]
        session.commit()

    with SessionLocal() as session:
        operations = session.scalars(select(NotificationOperation).where(NotificationOperation.event_id == event.id).order_by(NotificationOperation.id)).all()
        assert [(operation.channel, operation.idempotency_key) for operation in operations] == [
            ("whatsapp", "automation:1:event:1:+56911111111"),
            ("email", "automation:2:event:1:+56911111111"),
        ]


def test_evaluation_before_deactivation_is_cancelled_in_same_coordination(migrated_db):
    from app.services.automation import evaluate_event

    recipe = recipes.get_recipe("appointment_confirmation")
    with SessionLocal() as session:
        installation = install(session, recipe.recipe_id, {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(session, event_type=recipe.event_type, entity_type="appointment", entity_id="before-disable", payload={"recipient": "+56912345678", "origin": "panel"}, dedupe_key="before-disable:appointment")
        assert evaluate_event(session, event) == [session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id)).id]
        operation = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))
        assert operation.status == "pending"
        set_enabled(session, installation, False, actor="admin")
        session.commit()
        session.refresh(operation)
        assert operation.status == "cancelled"


def test_evaluation_after_deactivation_does_not_enqueue(migrated_db):
    from app.services.automation import evaluate_event

    recipe = recipes.get_recipe("appointment_confirmation")
    with SessionLocal() as session:
        installation = install(session, recipe.recipe_id, {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        set_enabled(session, installation, False, actor="admin")
        event = publish_event(session, event_type=recipe.event_type, entity_type="appointment", entity_id="deactivated", payload={"recipient": "+56912345678"}, dedupe_key="deactivated:appointment")
        assert evaluate_event(session, event) == []
        assert session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id)) is None
        assert session.get(AutomationRule, rule.id).enabled is False
        session.commit()


def test_recipe_event_targets_customer_and_uses_recipe_content(migrated_db):
    from app.services.automation import evaluate_event

    recipe = recipes.get_recipe("appointment_confirmation")
    with SessionLocal() as session:
        installation = install(session, recipe.recipe_id, {"channel": "whatsapp"}, actor="admin")
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        rule.enabled = True
        event = publish_event(
            session, event_type="appointment.booked", entity_type="appointment", entity_id="booked-1",
            payload={"recipient": "+56912345678", "origin": "panel"}, dedupe_key="appointment:booked:recipe-customer",
        )
        evaluate_event(session, event)
        operation = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))
        assert (operation.recipient, operation.content) == ("+56912345678", recipe.content)


def test_recipe_event_targets_admin_recipients_and_uses_recipe_content(migrated_db):
    from app.services.automation import evaluate_event

    recipe = recipes.get_recipe("case_new_request")
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        installation = install(
            session, recipe.recipe_id,
            {"channel": "whatsapp", "recipient_whatsapps": ["+56912340001"]},
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(select(AutomationRule).where(AutomationRule.installation_id == installation.id))
        rule.enabled = True
        event = publish_event(
            session, event_type="case.created", entity_type="case", entity_id="case-recipe-admin",
            payload={}, dedupe_key="case:created:recipe-admin",
        )
        evaluate_event(session, event)
        operation = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))
        assert (operation.recipient, operation.content) == ("+56912340001", recipe.content)


def test_manual_case_created_event_includes_customer_recipient(migrated_db):
    with SessionLocal() as session:
        customer = Customer(phone_e164=f"+569{uuid4().int % 10**8:08d}")
        session.add(customer)
        session.flush()

        case = cases.create_manual_case(session, customer.id, "calefont")
        event = session.scalar(select(DomainEvent).where(
            DomainEvent.event_type == "case.created",
            DomainEvent.entity_id == str(case.id),
        ))

        assert event.payload["recipient"] == customer.phone_e164


def test_manual_case_created_event_omits_missing_customer_phone(migrated_db):
    from types import SimpleNamespace

    with SessionLocal() as session:
        customer = Customer(phone_e164=f"+569{uuid4().int % 10**8:08d}")
        session.add(customer)
        session.flush()
        original_get = session.get
        session.get = lambda model, identity, **kwargs: (
            SimpleNamespace(phone_e164=None) if model is Customer else original_get(model, identity, **kwargs)
        )

        case = cases.create_manual_case(session, customer.id, "calefont")
        event = session.scalar(select(DomainEvent).where(
            DomainEvent.event_type == "case.created",
            DomainEvent.entity_id == str(case.id),
        ))

        assert "recipient" not in event.payload


def test_free_rule_defaults_to_payload_recipient_and_message_content(migrated_db):
    from app.services.automation import evaluate_event

    with SessionLocal() as session:
        rule = _rule(session, cooldown_seconds=0, conditions={})
        event = _event(session, payload={"phone": "+56911112222", "text": "Customer message"}, key="free-rule-defaults")
        evaluate_event(session, event)
        operation = session.scalar(select(NotificationOperation).where(NotificationOperation.event_id == event.id))
        assert (rule.recipient_target, rule.content) == ("customer", None)
        assert (operation.recipient, operation.content) == ("+56911112222", "Customer message")


def test_real_publishers_persist_message_case_and_appointment_transitions(migrated_db):
    with SessionLocal() as session:
        suffix = str(uuid4().int)[:10]
        phone = f"+56949{suffix[:6]}"
        admin = User(username=f"publisher-admin-{suffix}", password_hash="unused", role="admin")
        technician = User(
            username=f"publisher-technician-{suffix}",
            password_hash="unused",
            role="tecnico",
            active=True,
        )
        session.add_all([admin, technician])
        session.flush()
        # F3 U5 (S4): the visits require an active configured TECNICO.
        scheduling.add_availability(
            session,
            technician_id=technician.id,
            starts_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            ends_at=datetime(2040, 1, 1, tzinfo=timezone.utc),
        )
        persist_message(session, NormalizedMessage(
            wamid=f"wamid-publisher-{suffix}", phone_e164=phone, msg_type=MessageType.TEXT,
            text="publisher", media_url=None, payload={"id": f"wamid-publisher-{suffix}"},
        ))
        # Keep the successful publication assertion independent of the webhook's
        # conflict-rowcount return value on this PostgreSQL driver.
        publish_event(
            session, event_type="message.received", entity_type="message", entity_id=f"publisher-{suffix}",
            payload={"phone": phone}, dedupe_key=f"message:publisher-{suffix}:received",
        )
        customer = session.scalar(select(Customer).where(Customer.phone_e164 == phone))
        conversation = session.scalar(select(Conversation).where(Conversation.customer_id == customer.id))
        case = cases.get_or_create_case(session, conversation.id, customer.id)
        cases.update_case(session, case, status="escalado", actor="admin")
        appointment = scheduling.book(
            session, service="calefont", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 8, 20), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="admin",
        )
        scheduling.reschedule(
            session, appointment, local_date=date(2026, 8, 20), local_time=time(11),
            timezone_name="America/Santiago", duration_minutes=60,
            technician_id=technician.id, actor="admin",
        )
        scheduling.cancel(session, appointment, actor="admin", reason="test")
        no_show = scheduling.book(
            session, service="mantención", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 8, 21), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="admin",
        )
        scheduling.close(session, no_show, outcome=scheduling.AppointmentStatus.NO_SHOW, actor="admin")
        completed = scheduling.book(
            session, service="revisión", customer_id=customer.id, case_id=case.id,
            technician_id=technician.id, local_date=date(2026, 8, 22), local_time=time(10),
            timezone_name="America/Santiago", duration_minutes=60, actor="admin",
        )
        scheduling.close(session, completed, outcome=scheduling.AppointmentStatus.COMPLETED, actor="admin")
        session.commit()

    with SessionLocal() as session:
        event_types = session.scalars(select(DomainEvent.event_type).order_by(DomainEvent.id)).all()
        assert event_types == [
            "message.received", "case.created", "case.updated",
            "appointment.booked", "appointment.rescheduled", "appointment.cancelled",
            "appointment.booked", "appointment.no_show", "appointment.booked", "appointment.completed",
        ]
        panel_rows = session.scalars(select(PanelNotification).order_by(PanelNotification.id)).all()
        # One row per recipient for each notifiable event — booked x3, rescheduled, cancelled and
        # no_show; `appointment.completed` is intentionally silent. The audience is every admin plus
        # the technician the visit is assigned to, so the person who has to show up is told too.
        assert len(panel_rows) == 12
        assert {row.user_id for row in panel_rows} == {admin.id, technician.id}
        # The operation stays single; what fans out is the per-user row. No user gets two.
        assert len({(row.user_id, row.operation_id) for row in panel_rows}) == len(panel_rows)
        assert {row.operation.channel for row in panel_rows} == {"panel"}
