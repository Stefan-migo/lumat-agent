"""T7 integration coverage — fallback modality and customer email backup.

Covers S10, S20, S21, S22.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import select
from _testdb import admin_database_url

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationRule,
    Case,
    Customer,
    NotificationOperation,
    NotificationTemplateVersion,
    PanelNotification,
    User,
    UserRole,
)
from app.services import notifications, notify
from app.services.automation import evaluate_event
from app.services.automation_installations import install, set_enabled
from app.services.events import publish_event
from app.services.notification_recipients import CATEGORY_OPERATIONAL, create_recipient
from app.services.settings import set_setting
from app.services.templates import TemplatePolicyError


@pytest.fixture(autouse=True)
def _clean_extra_recipient_tables(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE notification_recipients, notification_preferences, "
            "panel_notifications, push_subscriptions RESTART IDENTITY CASCADE"
        )
    yield


def _rule(session, installation_id):
    return session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation_id)
    )


def _operations(session):
    return session.scalars(
        select(NotificationOperation).order_by(NotificationOperation.id)
    ).all()


def _admin(session):
    user = User(
        username=f"t7-admin-{uuid4().hex[:8]}",
        password_hash="x",
        role=UserRole.ADMIN,
    )
    session.add(user)
    session.flush()
    return user


def _approved_template(session, event, *, approved=True, version=1):
    template = NotificationTemplateVersion(
        event=event,
        channel="whatsapp",
        locale="es",
        version=version,
        content="Template",
        required_variables=[],
        approved=approved,
        smtp_allowed=True,
        created_by="test",
    )
    session.add(template)
    session.flush()
    return template


def _customer(session, *, email=None, consent=False, name="Ana"):
    suffix = uuid4().int % 10**8
    customer = Customer(
        phone_e164=f"+569{suffix:08d}",
        name=name,
        email=email,
        consent_status=consent,
    )
    session.add(customer)
    session.flush()
    return customer


def _case(session, customer):
    case = Case(customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    return case


def _appointment(session, customer, *, status=AppointmentStatus.BOOKED):
    starts_at = datetime.now(timezone.utc) + timedelta(days=3)
    technician = User(
        username=f"t7-tech-{uuid4().hex[:8]}",
        password_hash="x",
        role=UserRole.TECNICO,
    )
    case = Case(customer_id=customer.id, service="calefont")
    session.add_all([technician, case])
    session.flush()
    appointment = Appointment(
        service="calefont",
        customer_id=customer.id,
        case_id=case.id,
        technician_id=technician.id,
        local_start=starts_at.replace(tzinfo=None),
        timezone="UTC",
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=1),
        duration_minutes=60,
        status=status,
    )
    session.add(appointment)
    session.flush()
    return appointment


def _enable(session, recipe_id, parameters):
    installation = install(session, recipe_id, parameters, actor="admin")
    set_enabled(session, installation, True, actor="admin")
    rule = _rule(session, installation.id)
    return installation, rule


def _fallback_parameters(
    whatsapps, emails, *, primary="whatsapp", alternates=None
):
    parameters = {
        "send_modality": "fallback",
        "channels": ["whatsapp", "email"],
        "primary_channel": primary,
        "recipient_whatsapps": list(whatsapps),
        "recipient_emails": list(emails),
    }
    if alternates is not None:
        parameters["recipient_alternates"] = alternates
    return parameters


def _case_event(session, key):
    customer = _customer(session)
    case = _case(session, customer)
    event = publish_event(
        session,
        event_type="case.created",
        entity_type="case",
        entity_id=str(case.id),
        payload={"customer_id": customer.id, "content": "Nueva solicitud"},
        dedupe_key=key,
    )
    session.flush()
    return customer, case, event


def _fail_renderer(exception_factory):
    def renderer(session, operation):
        raise exception_factory()

    return renderer


def test_exhausted_primary_activates_personal_alternate_once_and_stops_retrying(
    migrated_db, monkeypatch
):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(lambda: OSError("meta offline")),
    )
    emails = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: emails.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        _admin(session)
        _approved_template(session, "case.new_request")
        installation, rule = _enable(
            session,
            "case_new_request",
            _fallback_parameters(
                ["+56911111111"],
                ["backup@example.com"],
                alternates=[
                    {"primary": "+56 9 1111 1111", "alternate": "Person@Example.com"}
                ],
            ),
        )
        _, _, event = _case_event(session, "t7:exhausted-alternate")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        assert (primary.channel, primary.recipient) == ("whatsapp", "+56911111111")
        primary.max_attempts = 2
        primary_id = primary.id
        rule_id = rule.id
        event_id = event.id
        now = primary.next_attempt_at
        session.flush()

        # First transient failure stays on the retry policy; no fallback yet.
        assert notifications.process_operation(session, primary_id, now=now) is False
        session.flush()
        assert session.get(NotificationOperation, primary_id).status == "retryable"
        assert [op for op in _operations(session) if op.channel == "email"] == []

        retry_at = session.get(NotificationOperation, primary_id).next_attempt_at
        assert notifications.process_operation(
            session, primary_id, now=retry_at + timedelta(seconds=1)
        ) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert (primary.status, primary.attempts) == ("permanently_failed", 2)

        fallbacks = [op for op in _operations(session) if op.channel == "email"]
        assert len(fallbacks) == 1
        fallback = fallbacks[0]
        assert fallback.recipient == "person@example.com"
        assert fallback.status == "pending"
        assert fallback.idempotency_key == (
            f"automation:{rule_id}:event:{event_id}:email:person@example.com"
        )
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallback.id
            )
        )
        assert execution is not None
        assert execution.reason == "fallback:exhausted"
        activations = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ).all()
        assert len(activations) == 1
        assert activations[0].after["reason"] == "exhausted"
        assert activations[0].after["source"] == "alternate"
        assert activations[0].after["primary_operation_id"] == primary_id
        assert activations[0].after["recipient"] == "person@example.com"

        # The activated fallback delivers independently.
        assert notifications.process_operation(
            session, fallback.id, now=fallback.next_attempt_at + timedelta(seconds=1)
        ) is True
        assert emails == ["person@example.com"]
        # The primary is never retried nor activates another fallback.
        assert notifications.process_operation(
            session, primary_id, now=datetime.now(timezone.utc) + timedelta(days=1)
        ) is False
        session.flush()
        assert session.get(NotificationOperation, primary_id).attempts == 2
        assert len([op for op in _operations(session) if op.channel == "email"]) == 1
        assert len(
            session.scalars(
                select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
            ).all()
        ) == 1
        session.commit()


def test_exhausted_primary_without_alternate_uses_backup_recipient_list(
    migrated_db, monkeypatch
):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(lambda: OSError("meta offline")),
    )
    with SessionLocal() as session:
        _approved_template(session, "case.new_request")
        _, rule = _enable(
            session,
            "case_new_request",
            _fallback_parameters(
                ["+56911111111"], ["backup1@example.com", "backup2@example.com"]
            ),
        )
        _, _, event = _case_event(session, "t7:exhausted-backup-list")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        fallbacks = [op for op in _operations(session) if op.channel == "email"]
        assert sorted(op.recipient for op in fallbacks) == [
            "backup1@example.com",
            "backup2@example.com",
        ]
        assert all(op.status == "pending" for op in fallbacks)
        activations = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ).all()
        assert len(activations) == 2
        assert {audit.after["source"] for audit in activations} == {"backup_list"}
        assert {audit.after["reason"] for audit in activations} == {"exhausted"}
        session.commit()


def test_two_failed_primaries_dedupe_shared_backup_recipient(
    migrated_db, monkeypatch
):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(lambda: OSError("meta offline")),
    )
    with SessionLocal() as session:
        _approved_template(session, "case.new_request")
        _, rule = _enable(
            session,
            "case_new_request",
            _fallback_parameters(
                ["+56911111111", "+56922222222"], ["shared@example.com"]
            ),
        )
        _, _, event = _case_event(session, "t7:dedupe-shared-backup")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primaries = session.scalars(
            select(NotificationOperation)
            .where(NotificationOperation.event_id == event.id)
            .order_by(NotificationOperation.id)
        ).all()
        assert len(primaries) == 2
        for primary in primaries:
            primary.max_attempts = 1
        session.flush()
        now = primaries[0].next_attempt_at
        for primary in primaries:
            assert notifications.process_operation(session, primary.id, now=now) is False
        session.flush()

        fallbacks = [op for op in _operations(session) if op.channel == "email"]
        assert [(op.channel, op.recipient) for op in fallbacks] == [
            ("email", "shared@example.com")
        ]
        assert fallbacks[0].idempotency_key == (
            f"automation:{rule.id}:event:{event.id}:email:shared@example.com"
        )
        executions = session.scalars(
            select(AutomationExecution).where(
                AutomationExecution.execution_key == fallbacks[0].idempotency_key
            )
        ).all()
        assert len(executions) == 1
        activations = session.scalars(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ).all()
        assert len(activations) == 1
        session.commit()


def test_permanent_rejection_activates_fallback_without_burning_retries(
    migrated_db, monkeypatch
):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(
            lambda: TemplatePolicyError("WhatsApp template must be approved")
        ),
    )
    with SessionLocal() as session:
        _approved_template(session, "case.new_request")
        _, _ = _enable(
            session,
            "case_new_request",
            _fallback_parameters(
                ["+56911111111"],
                ["backup@example.com"],
                alternates=[
                    {"primary": "+56911111111", "alternate": "alt@example.com"}
                ],
            ),
        )
        _, _, event = _case_event(session, "t7:permanent-rejection")
        assert evaluate_event(session, event) != []
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        assert primary.max_attempts == 3
        primary_id = primary.id
        now = primary.next_attempt_at
        session.flush()
        assert notifications.process_operation(session, primary_id, now=now) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert (primary.status, primary.attempts) == ("permanently_failed", 1)
        fallbacks = [op for op in _operations(session) if op.channel == "email"]
        assert [(op.recipient, op.status) for op in fallbacks] == [
            ("alt@example.com", "pending")
        ]
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallbacks[0].id
            )
        )
        assert execution.reason == "fallback:permanent_rejection"
        activation = session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        )
        assert activation.after["reason"] == "permanent_rejection"

        # No retry is burned after the permanent rejection.
        assert notifications.process_operation(
            session, primary_id, now=now + timedelta(minutes=10)
        ) is False
        session.flush()
        assert session.get(NotificationOperation, primary_id).attempts == 1
        assert len([op for op in _operations(session) if op.channel == "email"]) == 1
        session.commit()


def test_ambiguous_outcome_never_activates_fallback(migrated_db, monkeypatch):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(lambda: httpx.TransportError("timeout, outcome is unknown")),
    )
    with SessionLocal() as session:
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "case.new_request")
        _, _ = _enable(
            session,
            "case_new_request",
            _fallback_parameters(
                ["+56911111111"],
                ["backup@example.com"],
                alternates=[
                    {"primary": "+56911111111", "alternate": "alt@example.com"}
                ],
            ),
        )
        _, _, event = _case_event(session, "t7:ambiguous")
        assert evaluate_event(session, event) != []
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary_id = primary.id
        session.flush()
        assert notifications.process_operation(
            session, primary_id, now=primary.next_attempt_at
        ) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert primary.status == "permanently_failed"
        assert "Unknown delivery outcome" in primary.error
        assert [op for op in _operations(session) if op.channel == "email"
                and op.source_entity != "operational_alert"] == []
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        ) is None
        session.commit()


def test_no_valid_backup_records_failure_and_emits_one_operational_alert(
    migrated_db, monkeypatch
):
    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS,
        "case.new_request",
        _fail_renderer(lambda: OSError("meta offline")),
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "case.new_request")
        installation, _ = _enable(
            session,
            "case_new_request",
            _fallback_parameters(["+56911111111"], ["backup@example.com"]),
        )
        _, _, event = _case_event(session, "t7:no-backup")
        assert evaluate_event(session, event) != []
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        # The secondary list disappeared while the operation was pending (S14).
        parameters = dict(installation.parameters)
        parameters.pop("recipient_emails")
        installation.parameters = parameters
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert [op for op in _operations(session)
                if op.channel == "email" and op.source_entity == "case"] == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable is not None
        assert unavailable.entity_id == str(primary.id)
        assert unavailable.after["reason"] == "exhausted"
        alerts = [
            op for op in _operations(session)
            if op.source_entity == "operational_alert"
        ]
        assert len(alerts) == 1
        assert (alerts[0].channel, alerts[0].recipient) == ("email", "ops@example.com")
        notices = session.scalars(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ).all()
        assert len(notices) == 1
        session.commit()


@pytest.mark.parametrize(
    ("recipe_id", "event_type", "template_event", "entity_type"),
    [
        (
            "appointment_confirmation",
            "appointment.booked",
            "appointment.confirmation",
            "case",
        ),
        (
            "appointment_cancellation",
            "appointment.cancelled",
            "appointment.cancellation",
            "case",
        ),
    ],
)
def test_customer_confirmation_and_cancellation_email_backup_uses_only_customer_email(
    migrated_db, monkeypatch, recipe_id, event_type, template_event, entity_type
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        set_setting(session, "notify.owner_email", "owner@global.example")
        _approved_template(session, template_event)
        customer = _customer(
            session, email="Customer@Example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        installation, rule = _enable(
            session,
            recipe_id,
            {"channel": "whatsapp", "email_backup": True},
        )
        event = publish_event(
            session,
            event_type=event_type,
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
                "origin": "panel",
            },
            dedupe_key=f"t7:customer-backup:{recipe_id}:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = _operations(session)
        assert [(op.channel, op.recipient) for op in operations] == [
            ("whatsapp", customer.phone_e164)
        ]
        primary = operations[0]
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        fallbacks = [op for op in _operations(session) if op.channel == "email"]
        assert [(op.recipient, op.status) for op in fallbacks] == [
            ("customer@example.com", "pending")
        ]
        assert fallbacks[0].idempotency_key == (
            f"automation:{rule.id}:event:{event.id}:email:customer@example.com"
        )
        assert notifications.process_operation(
            session, fallbacks[0].id, now=fallbacks[0].next_attempt_at
        ) is True
        assert sent == ["customer@example.com"]
        session.commit()


@pytest.mark.parametrize(
    ("email", "expected_detail"),
    [(None, "missing_customer_email"), ("not-an-email", "invalid_customer_email")],
)
def test_customer_without_valid_email_records_failure_visible_in_panel(
    migrated_db, monkeypatch, email, expected_detail
):
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "appointment.confirmation")
        customer = _customer(session, email=email, consent=True, name="Bea")
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session,
            "appointment_confirmation",
            {"channel": "whatsapp", "email_backup": True},
        )
        event = publish_event(
            session,
            event_type="appointment.booked",
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
                "origin": "panel",
            },
            dedupe_key=f"t7:no-customer-email:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert [op for op in _operations(session)
                if op.channel == "email" and op.source_entity != "operational_alert"] == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable is not None
        assert unavailable.after["detail"] == expected_detail
        notices = session.scalars(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ).all()
        assert len(notices) == 1
        alerts = [
            op for op in _operations(session)
            if op.source_entity == "operational_alert"
        ]
        assert len(alerts) == 1
        assert (alerts[0].channel, alerts[0].recipient) == ("email", "ops@example.com")
        session.commit()


def test_customer_communication_preference_blocks_email_backup(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "appointment.confirmation")
        customer = _customer(
            session, email="customer@example.com", consent=False, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session,
            "appointment_confirmation",
            {"channel": "whatsapp", "email_backup": True},
        )
        event = publish_event(
            session,
            event_type="appointment.booked",
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
                "origin": "panel",
            },
            dedupe_key=f"t7:preference-blocked:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert [op for op in _operations(session)
                if op.channel == "email" and op.source_entity != "operational_alert"] == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable.after["detail"] == "customer_preference_blocked"
        notices = session.scalars(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ).all()
        assert len(notices) == 1
        alerts = [
            op for op in _operations(session)
            if op.source_entity == "operational_alert"
        ]
        assert len(alerts) == 1
        session.commit()


@pytest.mark.parametrize(
    ("recipe_id", "event_type", "template_event", "parameter"),
    [
        (
            "appointment_review_request",
            "appointment.review_due",
            "appointment.review_request",
            {"channel": "whatsapp"},
        ),
        (
            "customer_maintenance",
            "customer.maintenance_due",
            "customer.maintenance",
            {"channel": "whatsapp"},
        ),
    ],
)
def test_evaluation_and_maintenance_never_get_email_backup(
    migrated_db, monkeypatch, recipe_id, event_type, template_event, parameter
):
    sent_emails = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent_emails.append(to),
    )
    with SessionLocal() as session:
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, template_event)
        customer = _customer(
            session, email="customer@example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(session, recipe_id, parameter)
        event = publish_event(
            session,
            event_type=event_type,
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
            },
            dedupe_key=f"t7:no-email-backup:{recipe_id}:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert [op for op in _operations(session)
                if op.channel == "email" and op.source_entity != "operational_alert"] == []
        assert sent_emails == []
        session.commit()


@pytest.mark.parametrize(
    "parameters",
    [
        {"channel": "whatsapp", "email_backup": True},
        {"channel": "whatsapp"},
    ],
    ids=["configured", "legacy"],
)
def test_configured_reminder_email_backup_respects_communication_preference(
    migrated_db, monkeypatch, parameters
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to),
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "appointment.reminder.24h")
        customer = _customer(
            session, email="customer@example.com", consent=False, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session,
            "appointment_reminder",
            parameters,
        )
        event = publish_event(
            session,
            event_type="appointment.reminder_due",
            entity_type="appointment",
            entity_id=str(appointment.id),
            payload={
                "customer_id": customer.id,
                "appointment_id": appointment.id,
                "recipient": customer.phone_e164,
            },
            dedupe_key=f"t7:reminder-preference:{appointment.id}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert sent == []
        assert session.get(NotificationOperation, primary.id).status == "permanently_failed"
        assert [
            op for op in _operations(session)
            if op.channel == "email" and op.source_entity != "operational_alert"
        ] == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable.after["detail"] == "customer_preference_blocked"
        assert session.scalar(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ) is not None
        session.commit()


# ---------------------------------------------------------------------------
# T12 — visit reminder fallback policy and consent (S20, S22)
# ---------------------------------------------------------------------------


def _reminder_event(session, customer, appointment, *, key=None):
    event = publish_event(
        session,
        event_type="appointment.reminder_due",
        entity_type="appointment",
        entity_id=str(appointment.id),
        payload={
            "customer_id": customer.id,
            "appointment_id": appointment.id,
            "recipient": customer.phone_e164,
        },
        dedupe_key=key or f"t12:reminder:{appointment.id}:{uuid4().hex[:8]}",
    )
    session.flush()
    return event


def _reminder_operations(session, appointment, channel=None):
    query = select(NotificationOperation).where(
        NotificationOperation.source_entity == "appointment",
        NotificationOperation.source_id == str(appointment.id),
    )
    if channel is not None:
        query = query.where(NotificationOperation.channel == channel)
    return session.scalars(query.order_by(NotificationOperation.id)).all()


def test_legacy_reminder_waits_for_retries_then_activates_email_backup_with_audit(
    migrated_db, monkeypatch
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )

    def fake_send_email(session, to, subject, body, **kwargs):
        sent.append((to, subject, body))
        return "smtp:ok"

    monkeypatch.setattr(notify, "send_email", fake_send_email)
    with SessionLocal() as session:
        _approved_template(session, "appointment.reminder.24h")
        customer = _customer(
            session, email="Customer@Example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session, "appointment_reminder", {"channel": "whatsapp"}
        )
        event = _reminder_event(session, customer, appointment)
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        assert primary.channel == "whatsapp"
        primary.max_attempts = 2
        primary_id = primary.id
        event_id = event.id
        rule_id = rule.id
        now = primary.next_attempt_at
        session.flush()

        # Transient failure: retry policy first, no immediate email.
        assert notifications.process_operation(session, primary_id, now=now) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert (primary.status, primary.attempts) == ("retryable", 1)
        assert _reminder_operations(session, appointment, "email") == []
        assert sent == []

        retry_at = primary.next_attempt_at
        assert notifications.process_operation(
            session, primary_id, now=retry_at + timedelta(seconds=1)
        ) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert (primary.status, primary.attempts) == ("permanently_failed", 2)
        fallbacks = _reminder_operations(session, appointment, "email")
        assert len(fallbacks) == 1
        fallback = fallbacks[0]
        assert (fallback.recipient, fallback.status) == (
            "customer@example.com",
            "pending",
        )
        assert fallback.idempotency_key == (
            f"automation:{rule_id}:event:{event_id}:email:customer@example.com"
        )
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallback.id
            )
        )
        assert execution.reason == "fallback:exhausted"
        activation = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_activated"
            )
        )
        assert activation.after["reason"] == "exhausted"
        assert activation.after["primary_operation_id"] == primary_id
        assert activation.after["recipient"] == "customer@example.com"
        assert activation.after["source"] == "customer_email"
        assert sent == []

        assert notifications.process_operation(
            session, fallback.id, now=fallback.next_attempt_at + timedelta(seconds=1)
        ) is True
        assert len(sent) == 1
        to, subject, body = sent[0]
        assert to == "customer@example.com"
        assert subject == "Recordatorio de visita Lumat"
        assert appointment.local_start.strftime("%d/%m/") in body

        # Idempotent: no duplicate to the customer, no primary retry after activation.
        assert notifications.process_operation(
            session, fallback.id, now=datetime.now(timezone.utc) + timedelta(days=1)
        ) is False
        assert notifications.process_operation(
            session, primary_id, now=datetime.now(timezone.utc) + timedelta(days=1)
        ) is False
        session.flush()
        assert len(sent) == 1
        assert len(_reminder_operations(session, appointment, "email")) == 1
        assert session.get(NotificationOperation, primary_id).attempts == 2
        session.commit()


@pytest.mark.parametrize(
    ("failure_kind", "expected_class"),
    [
        ("template", "template_policy_rejection"),
        ("provider", "provider_rejection"),
    ],
)
def test_reminder_permanent_rejection_activates_backup_without_burning_retries(
    migrated_db, monkeypatch, failure_kind, expected_class
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        if failure_kind == "provider":
            _approved_template(session, "appointment.reminder.24h")
            request = httpx.Request("POST", "https://graph.facebook.test/messages")
            response = httpx.Response(401, request=request)

            def fail(*args, **kwargs):
                raise httpx.HTTPStatusError(
                    "Unauthorized", request=request, response=response
                )

            monkeypatch.setattr(notify, "send_template", fail)
        customer = _customer(
            session, email="customer@example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session, "appointment_reminder", {"channel": "whatsapp"}
        )
        event = _reminder_event(session, customer, appointment)
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary_id = primary.id
        event_id = event.id
        rule_id = rule.id
        assert primary.max_attempts == 3
        now = primary.next_attempt_at
        session.flush()

        assert notifications.process_operation(session, primary_id, now=now) is False
        session.flush()
        primary = session.get(NotificationOperation, primary_id)
        assert (primary.status, primary.attempts) == ("permanently_failed", 1)
        fallbacks = _reminder_operations(session, appointment, "email")
        assert [(op.recipient, op.status) for op in fallbacks] == [
            ("customer@example.com", "pending")
        ]
        execution = session.scalar(
            select(AutomationExecution).where(
                AutomationExecution.operation_id == fallbacks[0].id
            )
        )
        assert execution.reason == "fallback:permanent_rejection"
        activation = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_activated"
            )
        )
        assert activation.after["reason"] == "permanent_rejection"
        assert activation.after["primary_operation_id"] == primary_id
        rejection = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.permanent_rejection"
            )
        )
        assert rejection.after["class"] == expected_class

        # No retries burned after permanent rejection.
        assert notifications.process_operation(
            session, primary_id, now=now + timedelta(minutes=10)
        ) is False
        session.flush()
        assert session.get(NotificationOperation, primary_id).attempts == 1
        assert len(_reminder_operations(session, appointment, "email")) == 1

        assert notifications.process_operation(
            session, fallbacks[0].id,
            now=fallbacks[0].next_attempt_at + timedelta(seconds=1),
        ) is True
        assert sent == ["customer@example.com"]
        assert notifications.process_operation(
            session, fallbacks[0].id,
            now=datetime.now(timezone.utc) + timedelta(days=1),
        ) is False
        assert sent == ["customer@example.com"]
        session.commit()


@pytest.mark.parametrize(
    ("email", "expected_detail"),
    [(None, "missing_customer_email"), ("not-an-email", "invalid_customer_email")],
)
def test_reminder_without_valid_customer_email_records_visible_failure(
    migrated_db, monkeypatch, email, expected_detail
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "appointment.reminder.24h")
        customer = _customer(session, email=email, consent=True, name="Bea")
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session, "appointment_reminder", {"channel": "whatsapp"}
        )
        event = _reminder_event(session, customer, appointment)
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert session.get(NotificationOperation, primary.id).status == "permanently_failed"
        assert _reminder_operations(session, appointment, "email") == []
        assert sent == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable.after["reason"] == "exhausted"
        assert unavailable.after["detail"] == expected_detail
        assert session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.reminder_no_email"
            )
        ) is not None
        assert session.scalar(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ) is not None
        alerts = [
            op for op in _operations(session)
            if op.source_entity == "operational_alert"
        ]
        assert [(op.channel, op.recipient) for op in alerts] == [
            ("email", "ops@example.com")
        ]
        session.commit()


def test_reminder_explicit_email_backup_deactivation_never_sends_email(
    migrated_db, monkeypatch
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        admin = _admin(session)
        create_recipient(
            session,
            category=CATEGORY_OPERATIONAL,
            name="Ops",
            channel="email",
            value="ops@example.com",
            actor="admin",
        )
        _approved_template(session, "appointment.reminder.24h")
        customer = _customer(
            session, email="customer@example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session,
            "appointment_reminder",
            {"channel": "whatsapp", "email_backup": False},
        )
        event = _reminder_event(session, customer, appointment)
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        assert session.get(NotificationOperation, primary.id).status == "permanently_failed"
        assert _reminder_operations(session, appointment, "email") == []
        assert sent == []
        unavailable = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.fallback_unavailable"
            )
        )
        assert unavailable.after["reason"] == "exhausted"
        assert unavailable.after["detail"] == "email_backup_disabled"
        assert session.scalar(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ) is not None
        alerts = [
            op for op in _operations(session)
            if op.source_entity == "operational_alert"
        ]
        assert len(alerts) == 1
        session.commit()


@pytest.mark.parametrize("mutation", ["consent_revoked", "email_invalidated"])
def test_reminder_fallback_revalidates_consent_and_email_before_each_send(
    migrated_db, monkeypatch, mutation
):
    sent = []
    monkeypatch.setattr(
        notify,
        "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify,
        "send_email",
        lambda session, to, subject, body, **kwargs: sent.append(to) or "smtp:ok",
    )
    with SessionLocal() as session:
        admin = _admin(session)
        _approved_template(session, "appointment.reminder.24h")
        customer = _customer(
            session, email="customer@example.com", consent=True, name="Bea"
        )
        appointment = _appointment(session, customer)
        _, rule = _enable(
            session, "appointment_reminder", {"channel": "whatsapp"}
        )
        event = _reminder_event(session, customer, appointment)
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        primary = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        primary.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, primary.id, now=primary.next_attempt_at
        ) is False
        session.flush()
        fallbacks = _reminder_operations(session, appointment, "email")
        assert len(fallbacks) == 1
        fallback = fallbacks[0]

        if mutation == "consent_revoked":
            customer.consent_status = False
        else:
            customer.email = "not-an-email"
        session.flush()

        assert notifications.process_operation(
            session, fallback.id,
            now=fallback.next_attempt_at + timedelta(seconds=1),
        ) is False
        session.flush()
        assert sent == []
        fallback = session.get(NotificationOperation, fallback.id)
        assert fallback.status == "permanently_failed"
        assert len(_reminder_operations(session, appointment, "email")) == 1
        if mutation == "consent_revoked":
            rejection = session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "notification.permanent_rejection"
                )
            )
            assert rejection.after["class"] == "customer_preference_blocked"
        else:
            assert session.scalar(
                select(AuditLog).where(
                    AuditLog.action == "notification.reminder_no_email"
                )
            ) is not None
        assert session.scalar(
            select(PanelNotification).where(
                PanelNotification.source == "notification_failure",
                PanelNotification.user_id == admin.id,
            )
        ) is not None
        session.commit()


def test_non_yield_template_delivery_keeps_caller_session_and_missing_renderer_exception(
    migrated_db, monkeypatch
):
    """R2-001: the shared delivery decision preserves the non-yield contract."""
    observed = {}

    def custom_renderer(session, operation):
        observed["session"] = session
        observed["operation_id"] = operation.id
        return "custom-wamid"

    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS, "case.new_request", custom_renderer
    )
    with SessionLocal() as session:
        _approved_template(session, "case.new_request")
        _, rule = _enable(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911111111"]},
        )
        _, _, event = _case_event(session, "r2-001:non-yield-ok")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        operation_id = operation.id
        assert notifications.process_operation(
            session, operation_id, now=datetime.now(timezone.utc)
        ) is True
        assert observed["session"] is session
        assert observed["operation_id"] == operation_id
        assert operation.status == "sent"

        monkeypatch.delitem(notifications._TEMPLATE_RENDERERS, "case.new_request")
        _, _, second_event = _case_event(session, "r2-001:non-yield-missing")
        assert evaluate_event(session, second_event) == [rule.id]
        session.flush()
        second = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == second_event.id
            )
        )
        assert notifications.process_operation(
            session, second.id, now=datetime.now(timezone.utc)
        ) is False
        assert second.error == (
            "no renderer registered for template event case.new_request"
        )


def test_yield_transaction_custom_template_renderer_uses_fresh_session(
    migrated_db, monkeypatch
):
    """R2-002: a custom renderer runs after commit without the stale session."""
    observed = {}
    outer = {}

    def custom_renderer(render_session, operation):
        observed["session"] = render_session
        observed["in_transaction"] = render_session.in_transaction()
        observed["operation_id"] = operation.id
        observed["outer_in_transaction"] = outer["session"].in_transaction()
        return "custom-wamid"

    monkeypatch.setitem(
        notifications._TEMPLATE_RENDERERS, "case.new_request", custom_renderer
    )
    with SessionLocal() as session:
        _approved_template(session, "case.new_request")
        _, rule = _enable(
            session,
            "case_new_request",
            {"channel": "whatsapp", "recipient_whatsapps": ["+56911111111"]},
        )
        _, _, event = _case_event(session, "r2-002:yield-custom")
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.event_id == event.id
            )
        )
        operation_id = operation.id
        session.commit()

    outer_session = SessionLocal()
    outer["session"] = outer_session
    try:
        assert notifications.process_operation(
            outer_session,
            operation_id,
            now=datetime.now(timezone.utc),
            yield_transaction=True,
        ) is True
        assert observed["session"] is not outer_session
        assert observed["in_transaction"] is False
        assert observed["outer_in_transaction"] is False
        assert observed["operation_id"] == operation_id
        stored = outer_session.get(NotificationOperation, operation_id)
        assert (stored.status, stored.attempts) == ("sent", 1)
    finally:
        outer_session.close()


def test_yield_transaction_deferred_push_fallback_claims_with_current_time(
    migrated_db, monkeypatch
):
    """R3-001/R4-002: deferred fallback eligibility uses the current time."""
    delivered = []
    monkeypatch.setattr(
        notifications,
        "send_push",
        lambda *_: (_ for _ in ()).throw(RuntimeError("push unsupported")),
    )
    monkeypatch.setattr(
        notifications,
        "send_whatsapp",
        lambda recipient, content: delivered.append((recipient, content))
        or "fallback-wamid",
    )
    outer_now = datetime.now(timezone.utc) - timedelta(minutes=5)
    with SessionLocal() as session:
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="r3-001-push-fallback",
            payload={"recipient": "+56944444444", "content": "Fallback case"},
            dedupe_key="r3-001:push-fallback",
        )
        rule = AutomationRule(
            name="R3-001 Fallback WhatsApp",
            event_type="case.created",
            conditions={},
            channel="whatsapp",
            created_by="admin",
        )
        session.add(rule)
        session.flush()
        operation = notifications.create_operation(
            session,
            recipient="+56944444444",
            channel="push",
            content="Fallback case",
            source_entity="case",
            source_id="r3-001-push-fallback",
            idempotency_key="r3-001:push",
            event_id=event.id,
            next_attempt_at=outer_now - timedelta(seconds=1),
        )
        session.add(
            AutomationExecution(
                rule_id=rule.id,
                event_id=event.id,
                execution_key="r3-001:execution",
                outcome="enqueued",
                reason="matched",
                operation_id=operation.id,
            )
        )
        operation_id = operation.id
        session.commit()

    with SessionLocal() as session:
        assert notifications.process_operation(
            session, operation_id, now=outer_now, yield_transaction=True
        ) is False
        fallback = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key
                == "r3-001:push:fallback:whatsapp"
            )
        )
        assert fallback is not None
        assert (fallback.status, fallback.attempts) == ("sent", 1)
    assert delivered == [("+56944444444", "Fallback case")]
