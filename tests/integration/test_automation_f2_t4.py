"""F2/T4 coverage — S16 defaults, S17 fallbacks, S18 transition and S20 invariants."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    AutomationExecution,
    AutomationInstallation,
    AutomationRule,
    Case,
    Customer,
    NotificationOperation,
    NotificationTemplateVersion,
    PanelNotification,
    User,
    UserRole,
)
from app.services import automation_preview, notifications, notify
from app.services.automation import evaluate_event
from app.services.automation_installations import (
    IncompleteRecipientConfiguration,
    install,
    installation_snapshot,
    list_installations,
    set_enabled,
    update_parameters,
)
from app.services.events import publish_event
from app.services.settings import DEFAULT_OWNER_WHATSAPP, SETTINGS_DEFAULTS, set_setting


def _admin(session):
    admin = User(
        username=f"t4-admin-{uuid4().hex[:10]}",
        password_hash="x",
        role=UserRole.ADMIN,
    )
    session.add(admin)
    session.flush()
    return admin


def _technician(session):
    technician = User(
        username=f"t4-tech-{uuid4().hex[:10]}",
        password_hash="x",
        role=UserRole.TECNICO,
    )
    session.add(technician)
    session.flush()
    return technician


def _customer(session, *, email=None, name="Ana"):
    suffix = uuid4().int % 10**8
    customer = Customer(
        phone_e164=f"+569{suffix:08d}",
        email=email,
        name=name,
    )
    session.add(customer)
    session.flush()
    return customer


def _appointment(session, customer, *, status=AppointmentStatus.COMPLETED, starts_at=None):
    technician = _technician(session)
    case = Case(customer_id=customer.id, service="calefont")
    session.add(case)
    session.flush()
    starts_at = starts_at or datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc)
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


def _approved_template(session, event):
    session.add(NotificationTemplateVersion(
        event=event,
        channel="whatsapp",
        locale="es",
        version=1,
        content="Template",
        required_variables=[],
        approved=True,
        smtp_allowed=True,
        created_by="test",
    ))
    session.flush()


def _two_recipient_followup_operations(session, recipients=("+56911111111", "+56922222222")):
    """Create a completed appointment + enabled follow-up installation + two operations."""
    customer = _customer(session)
    appointment = _appointment(session, customer, status=AppointmentStatus.COMPLETED)
    _approved_template(session, "appointment.followup.completed")
    installation = install(
        session,
        "appointment_followup",
        {"channel": "whatsapp", "recipient_whatsapps": list(recipients)},
        actor="admin",
    )
    set_enabled(session, installation, True, actor="admin")
    rule = session.scalar(
        select(AutomationRule).where(AutomationRule.installation_id == installation.id)
    )
    event = publish_event(
        session,
        event_type="appointment.completed",
        entity_type="appointment",
        entity_id=str(appointment.id),
        payload={
            "customer_id": customer.id,
            "case_id": appointment.case_id,
            "appointment_id": appointment.id,
            "outcome": "completed",
        },
        dedupe_key=f"t4:followup:{appointment.id}:{uuid4().hex[:8]}",
    )
    assert evaluate_event(session, event) == [rule.id]
    session.flush()
    operations = {
        operation.recipient: operation
        for operation in session.scalars(select(NotificationOperation)).all()
    }
    assert set(operations) == set(recipients)
    return appointment, installation, rule, operations


# ---------------------------------------------------------------------------
# S17 — no implicit redirect of failed team follow-ups to the global owner
# ---------------------------------------------------------------------------


def test_failing_team_followup_exhausts_without_redirect_to_global_owner(migrated_db, monkeypatch):
    emails: list = []
    rendered: list[tuple[str, str | None]] = []

    def flaky_template(phone, params, *, template_name=None):
        rendered.append((phone, template_name))
        if phone == "+56911111111":
            raise RuntimeError("Meta down for first recipient")
        return f"wamid:{phone}"

    monkeypatch.setattr(notify, "send_template", flaky_template)
    monkeypatch.setattr(notify, "send_email", lambda *args, **kwargs: emails.append(args))

    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "owner@global.example")
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        admin = _admin(session)
        appointment, installation, rule, operations = _two_recipient_followup_operations(session)
        first_id = operations["+56911111111"].id
        second_id = operations["+56922222222"].id
        session.get(NotificationOperation, first_id).max_attempts = 2
        due_at = max(op.next_attempt_at for op in operations.values()) + timedelta(seconds=1)
        admin_id = admin.id
        session.commit()

    # First attempt: recipient A fails into retry/backoff; recipient B succeeds.
    with SessionLocal() as session:
        assert notifications.process_operation(session, first_id, now=due_at) is False
        assert notifications.process_operation(session, second_id, now=due_at) is True
        session.commit()
        first = session.get(NotificationOperation, first_id)
        second = session.get(NotificationOperation, second_id)
        assert (first.status, first.attempts) == ("retryable", 1)
        assert first.next_attempt_at > due_at
        assert "Meta down" in (first.error or "")
        assert (second.status, second.attempts) == ("sent", 1)
        assert second.error is None
        # No email redirect exists in any form.
        assert emails == []
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "owner@global.example"
            )
        ).all() == []
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.followup_email_fallback")
        ) is None
        retry_at = first.next_attempt_at

    # Retry exhausts and ends permanently_failed with audit + admin panel notice.
    with SessionLocal() as session:
        assert notifications.process_operation(session, first_id, now=retry_at) is False
        session.commit()
        first = session.get(NotificationOperation, first_id)
        second = session.get(NotificationOperation, second_id)
        assert (first.status, first.attempts) == ("permanently_failed", 2)
        assert "Meta down" in (first.error or "")
        assert (second.status, second.attempts) == ("sent", 1)
        assert emails == []
        assert session.scalar(
            select(AuditLog).where(
                AuditLog.action == "notification.exhausted",
                AuditLog.entity_id == str(first_id),
            )
        ) is not None
        notice = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key == f"notification-failure:{first_id}"
            )
        )
        assert notice is not None and notice.source_entity == "notification_failure"
        panel = session.scalar(
            select(PanelNotification).where(
                PanelNotification.user_id == admin_id,
                PanelNotification.operation_id == notice.id,
            )
        )
        assert panel is not None
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "owner@global.example"
            )
        ).all() == []
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.followup_email_fallback")
        ) is None
        # Sibling delivery is untouched by A's permanent failure.
        assert session.get(NotificationOperation, second_id).status == "sent"
    # Each recipient was contacted only for its own operation.
    assert [phone for phone, _ in rendered] == [
        "+56911111111", "+56922222222", "+56911111111",
    ]


def test_failing_team_followup_retries_then_succeeds_without_email_redirect(migrated_db, monkeypatch):
    emails: list = []
    calls: list[str] = []
    fail_once = {"first": True}

    def flaky_template(phone, params, *, template_name=None):
        calls.append(phone)
        if phone == "+56911111111" and fail_once["first"]:
            fail_once["first"] = False
            raise RuntimeError("transient Meta failure")
        return f"wamid:{phone}"

    monkeypatch.setattr(notify, "send_template", flaky_template)
    monkeypatch.setattr(notify, "send_email", lambda *args, **kwargs: emails.append(args))

    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "owner@global.example")
        appointment, installation, rule, operations = _two_recipient_followup_operations(session)
        first_id = operations["+56911111111"].id
        second_id = operations["+56922222222"].id
        due_at = max(op.next_attempt_at for op in operations.values()) + timedelta(seconds=1)
        session.commit()

    with SessionLocal() as session:
        assert notifications.process_operation(session, first_id, now=due_at) is False
        assert notifications.process_operation(session, second_id, now=due_at) is True
        session.commit()
        first = session.get(NotificationOperation, first_id)
        assert (first.status, first.attempts) == ("retryable", 1)
        retry_at = first.next_attempt_at
        assert session.get(NotificationOperation, second_id).status == "sent"

    with SessionLocal() as session:
        assert notifications.process_operation(session, first_id, now=retry_at) is True
        session.commit()
        first = session.get(NotificationOperation, first_id)
        second = session.get(NotificationOperation, second_id)
        assert (first.status, first.attempts) == ("sent", 2)
        assert first.delivered_at is not None
        assert (second.status, second.attempts) == ("sent", 1)
        assert emails == []
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "owner@global.example"
            )
        ).all() == []
    assert calls == ["+56911111111", "+56922222222", "+56911111111"]


# ---------------------------------------------------------------------------
# Reminder fallback stays on the customer, never the global owner
# ---------------------------------------------------------------------------


def _reminder_operation(session, *, customer_email):
    set_setting(session, "notify.owner_email", "owner@global.example")
    set_setting(session, "notify.owner_whatsapp", "+56900000999")
    customer = _customer(session, email=customer_email)
    appointment = _appointment(
        session,
        customer,
        status=AppointmentStatus.BOOKED,
        starts_at=datetime(2030, 1, 3, 14, 35, tzinfo=timezone.utc),
    )
    _approved_template(session, "appointment.reminder.24h")
    installation = install(session, "appointment_reminder", {"channel": "whatsapp"}, actor="admin")
    set_enabled(session, installation, True, actor="admin")
    event = publish_event(
        session,
        event_type="appointment.reminder_due",
        entity_type="appointment",
        entity_id=str(appointment.id),
        payload={"customer_id": customer.id, "appointment_id": appointment.id, "recipient": customer.phone_e164},
        dedupe_key=f"t4:reminder:{appointment.id}:{uuid4().hex[:8]}",
    )
    assert evaluate_event(session, event) != []
    session.flush()
    operations = session.scalars(
        select(NotificationOperation).where(
            NotificationOperation.source_id == str(appointment.id)
        )
    ).all()
    assert len(operations) == 1
    return customer, appointment, operations[0]


def test_reminder_whatsapp_failure_falls_back_to_customer_email_not_owner(migrated_db, monkeypatch):
    emails: list = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify, "send_email",
        lambda session, to, subject, body: emails.append((to, subject, body)),
    )
    with SessionLocal() as session:
        customer, appointment, operation = _reminder_operation(session, customer_email="cust@example.com")
        customer.consent_status = True
        operation.max_attempts = 2
        session.flush()
        assert notifications.process_operation(
            session, operation.id, now=operation.next_attempt_at
        ) is False
        session.flush()
        assert session.get(NotificationOperation, operation.id).status == "retryable"
        assert emails == []
        assert session.scalars(
            select(NotificationOperation).where(
                NotificationOperation.source_entity == "appointment",
                NotificationOperation.source_id == str(appointment.id),
                NotificationOperation.channel == "email",
            )
        ).all() == []
        retry_at = session.get(NotificationOperation, operation.id).next_attempt_at
        assert notifications.process_operation(
            session, operation.id, now=retry_at + timedelta(seconds=1)
        ) is False
        session.flush()
        assert session.get(NotificationOperation, operation.id).status == "permanently_failed"
        assert emails == []
        fallback = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.source_entity == "appointment",
                NotificationOperation.source_id == str(appointment.id),
                NotificationOperation.channel == "email",
            )
        )
        assert fallback is not None and fallback.status == "pending"
        assert fallback.recipient == "cust@example.com"
        assert notifications.process_operation(
            session, fallback.id, now=fallback.next_attempt_at + timedelta(seconds=1)
        ) is True
        session.commit()
        assert emails and emails[0][0] == "cust@example.com"
        assert emails[0][0] != "owner@global.example"
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.fallback_activated")
        )
        assert audit is not None
        assert audit.after["reason"] == "exhausted"
        assert audit.after["recipient"] == "cust@example.com"


def test_reminder_without_customer_email_never_redirects_to_owner(migrated_db, monkeypatch):
    emails: list = []
    monkeypatch.setattr(
        notify, "send_template",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("Meta down")),
    )
    monkeypatch.setattr(
        notify, "send_email",
        lambda session, to, subject, body: emails.append((to, subject, body)),
    )
    with SessionLocal() as session:
        _admin(session)
        customer, appointment, operation = _reminder_operation(session, customer_email=None)
        customer.consent_status = True
        operation.max_attempts = 1
        session.flush()
        assert notifications.process_operation(
            session, operation.id, now=operation.next_attempt_at
        ) is False
        session.commit()
        operation = session.get(NotificationOperation, operation.id)
        assert operation.status == "permanently_failed"
        assert emails == []
        assert session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.recipient == "owner@global.example"
            )
        ) is None
        assert session.scalar(
            select(AuditLog).where(AuditLog.action == "notification.reminder_no_email")
        ) is not None


# ---------------------------------------------------------------------------
# S16 — no placeholder owner WhatsApp number is a silent destination
# ---------------------------------------------------------------------------


def test_default_owner_whatsapp_has_no_placeholder_number():
    assert DEFAULT_OWNER_WHATSAPP == ""
    assert SETTINGS_DEFAULTS["notify.owner_whatsapp"] == ""
    assert "+56912345678" != DEFAULT_OWNER_WHATSAPP


# ---------------------------------------------------------------------------
# S18 — pre-F2 installations stay readable, blocked until repaired, and use
# only their own recipients (never notify.owner_*)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("channel", "key", "value"),
    [
        ("whatsapp", "recipient_whatsapps", "+56911112222"),
        ("email", "recipient_emails", "team@example.com"),
    ],
)
def test_pre_f2_team_installation_is_listable_blocked_and_repairable(
    migrated_db, channel, key, value
):
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@global.example")
        legacy = AutomationInstallation(
            recipe_id="appointment_no_show",
            parameters={"channel": channel},
            enabled=False,
            created_by="legacy",
        )
        session.add(legacy)
        session.flush()
        legacy_id = legacy.id

        assert [item.id for item in list_installations(session)] == [legacy_id]
        assert installation_snapshot(legacy)["parameters"] == {"channel": channel}

        with pytest.raises(IncompleteRecipientConfiguration, match="recipient"):
            set_enabled(session, legacy, True, actor="admin")
        session.flush()
        legacy = session.get(AutomationInstallation, legacy_id)
        assert legacy.enabled is False
        assert legacy.activated_at is None

        update_parameters(
            session,
            legacy,
            {"channel": channel, key: [value]},
            actor="admin",
        )
        assert legacy.parameters == {"channel": channel, key: [value]}
        set_enabled(session, legacy, True, actor="admin")
        assert legacy.enabled is True
        assert legacy.activated_at is not None

        rule = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == legacy.id)
        )
        event = publish_event(
            session,
            event_type="appointment.no_show",
            entity_type="appointment",
            entity_id=f"legacy-repaired-{channel}",
            payload={"recipient": "+56955555555"},
            dedupe_key=f"t4:legacy:repaired:{channel}",
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert [(op.recipient, op.channel) for op in operations] == [(value, channel)]
        assert all(op.recipient not in {"owner@global.example", "+56900000999"} for op in operations)
        session.commit()


@pytest.mark.parametrize("channel", ["whatsapp", "email"])
def test_pre_f2_team_installation_evaluates_missing_recipient_without_global_owner(
    migrated_db, channel
):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@global.example")
        legacy = AutomationInstallation(
            recipe_id="appointment_no_show",
            parameters={"channel": channel},
            enabled=True,
            activated_at=now - timedelta(days=1),
            created_at=now - timedelta(days=1),
            created_by="legacy",
        )
        session.add(legacy)
        session.flush()
        session.add(AutomationRule(
            installation_id=legacy.id,
            name="Aviso de no presentación",
            event_type="appointment.no_show",
            conditions={},
            channel=channel,
            recipient_target="admin",
            content="Aviso",
            cooldown_seconds=0,
            enabled=True,
            created_by="legacy",
        ))
        session.flush()

        event = publish_event(
            session,
            event_type="appointment.no_show",
            entity_type="appointment",
            entity_id=f"legacy-missing-{channel}",
            payload={"recipient": "+56955555555"},
            dedupe_key=f"t4:legacy:missing:{channel}",
            occurred_at=now,
        )
        assert evaluate_event(session, event) == []
        session.flush()
        execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.event_id == event.id)
        )
        assert (execution.outcome, execution.reason) == ("skipped", "missing_recipient")
        assert session.scalars(select(NotificationOperation)).all() == []
        session.commit()


@pytest.mark.parametrize(
    ("recipe_id", "event_type", "channel", "parameters"),
    [
        ("admin_daily_summary", "admin.daily_summary_due", "email",
         {"channel": "email", "time": "11:00"}),
        ("admin_weekly_summary", "admin.weekly_summary_due", "whatsapp",
         {"channel": "whatsapp", "weekday": 6, "time": "11:00"}),
    ],
)
def test_pre_f2_schedule_installation_preview_reports_missing_recipient(
    migrated_db, recipe_id, event_type, channel, parameters
):
    moment = datetime(2026, 10, 10, 15, 0, tzinfo=timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "UTC")
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@global.example")
        legacy = AutomationInstallation(
            recipe_id=recipe_id,
            parameters=parameters,
            enabled=True,
            activated_at=moment - timedelta(days=2),
            created_at=moment - timedelta(days=2),
            created_by="legacy",
        )
        session.add(legacy)
        session.flush()
        session.add(AutomationRule(
            installation_id=legacy.id,
            name=recipe_id,
            event_type=event_type,
            conditions={},
            channel=channel,
            recipient_target="admin",
            content="",
            cooldown_seconds=0,
            enabled=True,
            created_by="legacy",
        ))
        session.flush()

        result = automation_preview.preview_pending(session, legacy, now=moment)
        assert len(result["items"]) == 1
        item = result["items"][0]
        assert (item["recipient"], item["outcome"], item["reason"]) == (
            None, "skip", "missing_recipient",
        )
        assert result["summary"] == {"total": 1, "enqueue": 0, "skip": 1}
        session.commit()


def test_customer_targeted_recipe_destination_is_unchanged(migrated_db):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        set_setting(session, "notify.owner_whatsapp", "+56900000999")
        set_setting(session, "notify.owner_email", "owner@global.example")
        customer = _customer(session)
        appointment = _appointment(session, customer, status=AppointmentStatus.BOOKED, starts_at=now)
        installation = install(
            session, "appointment_confirmation", {"channel": "whatsapp"}, actor="admin"
        )
        set_enabled(session, installation, True, actor="admin")
        rule = session.scalar(
            select(AutomationRule).where(AutomationRule.installation_id == installation.id)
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
            dedupe_key=f"t4:customer-recipe:{appointment.id}",
            occurred_at=datetime.now(timezone.utc),
        )
        assert evaluate_event(session, event) == [rule.id]
        session.flush()
        operations = session.scalars(select(NotificationOperation)).all()
        assert [op.recipient for op in operations] == [customer.phone_e164]
        session.commit()


def test_complete_admin_installation_keeps_configured_recipients(migrated_db):
    with SessionLocal() as session:
        set_setting(session, "notify.owner_email", "owner@global.example")
        installation = install(
            session,
            "case_new_request",
            {
                "channel": "email",
                "recipient_emails": ["ops@team.example", "second@team.example"],
            },
            actor="admin",
        )
        set_enabled(session, installation, True, actor="admin")
        event = publish_event(
            session,
            event_type="case.created",
            entity_type="case",
            entity_id="complete-admin",
            payload={},
            dedupe_key="t4:complete-admin",
        )
        assert evaluate_event(session, event) != []
        session.flush()
        operations = session.scalars(
            select(NotificationOperation).order_by(NotificationOperation.recipient)
        ).all()
        assert [(op.recipient, op.channel) for op in operations] == [
            ("ops@team.example", "email"),
            ("second@team.example", "email"),
        ]
        session.commit()
