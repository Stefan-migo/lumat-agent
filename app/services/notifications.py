"""Durable, idempotent notification operations and bounded delivery."""

from __future__ import annotations

import hashlib
import logging
import smtplib
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session, selectinload

from app.db import SessionLocal, session_scope
from app.models import Appointment, AuditLog, AutomationExecution, AutomationInstallation, AutomationRule, Case, Conversation, Customer, DomainEvent, NotificationAttempt, NotificationOperation, NotificationPreference, NotificationTemplateVersion, PanelNotification, PushSubscription, User, UserRole
from app.services.audit import record_audit
from app.services.notification_recipients import CATEGORY_OPERATIONAL, resolve_recipients
from app.services.send import meta_message_cost, send_text
from app.services.push import send_push
from app.services.realtime import stage_event

logger = logging.getLogger(__name__)

SWEEP_LOCK_KEY = 832731
DEFAULT_BATCH_SIZE = 50
_RAW_THREADING = threading
SENDING_HEARTBEAT_INTERVAL = timedelta(seconds=30)
# R4-002: bounded in-memory pending ids and bounded provider concurrency for
# emergency delivery. The database remains the durable source of pending work.
EMERGENCY_DISPATCH_MAX_PENDING = 64
EMERGENCY_DISPATCH_MAX_CONCURRENCY = 4
_EMERGENCY_DISPATCH_LOCK = threading.RLock()
_EMERGENCY_DISPATCH_CONDITION = threading.Condition(_EMERGENCY_DISPATCH_LOCK)
_EMERGENCY_DISPATCH_PENDING: list[int] = []
_EMERGENCY_DISPATCH_LIMIT: int | None = None
_EMERGENCY_DISPATCH_TRIGGERED = False
_EMERGENCY_DISPATCH_SCAN_MORE = False
_EMERGENCY_DISPATCH_RUNNING = False
_EMERGENCY_DISPATCH_THREAD: threading.Thread | None = None
TEST_SEND_SOURCE_ENTITY = "test"
TEST_SEND_EMAIL_SUBJECT = "Prueba de notificación — Lumat"
OPERATIONAL_ALERT_WINDOW_MINUTES = 15
STALE_SENDING_AFTER = timedelta(minutes=15)
OPERATIONAL_ALERT_SOURCE_ENTITY = "operational_alert"
MAX_IDEMPOTENCY_KEY_LENGTH = 255
_IDEMPOTENCY_HASH_MARKER = ":sha256:"


def bounded_idempotency_key(key: str) -> str:
    """Fit an idempotency key inside the varchar(255) columns.

    Keys that already fit are returned verbatim so every historical stored key
    keeps matching. Longer keys keep a readable prefix plus a SHA-256 digest of
    the full original key, so near-identical long recipients cannot collide.
    """
    if len(key) <= MAX_IDEMPOTENCY_KEY_LENGTH:
        return key
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    suffix = f"{_IDEMPOTENCY_HASH_MARKER}{digest}"
    prefix = key[: MAX_IDEMPOTENCY_KEY_LENGTH - len(suffix)]
    return f"{prefix}{suffix}"


EMERGENCY_SOURCE_ENTITY = "case"
EMERGENCY_KEY_PATTERN = "case:%:emergency:%"

NOTIFICATION_EVENTS = {
    "visits.booked": ("visits", "Reservas"),
    "visits.cancelled": ("visits", "Cancelaciones"),
    "visits.rescheduled": ("visits", "Reprogramaciones"),
    "visits.no_show": ("visits", "No presentación"),
    "emergency.detected": ("emergency", "Emergencias"),
    "cost.threshold_alert": ("cost", "Costos"),
    "notification.delivery_failed": ("delivery", "Fallos de entrega"),
}


class MissingReminderEmail(Exception):
    pass


class CustomerEmailBackupBlocked(Exception):
    """The customer's recorded communication preference blocks the email backup."""


def _validated_customer_email(customer: Customer) -> tuple[str | None, str | None]:
    """Return (normalized_email, None) or (None, failure_reason) for a backup send."""
    from app.services.recipient_contacts import normalize_email

    if not customer.consent_status:
        return None, "customer_preference_blocked"
    raw_email = customer.email
    if not isinstance(raw_email, str) or not raw_email.strip():
        return None, "missing_customer_email"
    try:
        return normalize_email(raw_email), None
    except ValueError:
        return None, "invalid_customer_email"


def _require_customer_email_for_backup(customer: Customer) -> str:
    """Validate consent and the customer's registered email before every send."""
    email, reason = _validated_customer_email(customer)
    if reason == "customer_preference_blocked":
        raise CustomerEmailBackupBlocked(
            "customer communication preference blocks email backup"
        )
    if reason == "missing_customer_email":
        raise MissingReminderEmail("customer has no email for appointment reminder fallback")
    if reason == "invalid_customer_email":
        raise MissingReminderEmail("customer email is invalid for appointment reminder fallback")
    assert email is not None
    return email


def _prepare_appointment_reminder(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting
    from app.services.templates import TemplatePolicyError, validate_channel_policy

    appointment = session.get(Appointment, int(operation.source_id))
    customer = session.get(Customer, appointment.customer_id) if appointment else None
    if appointment is None or customer is None or appointment.status.value != "booked":
        raise RuntimeError("appointment reminder no longer references a booked visit")
    template_name = get_setting(session, "notify.reminder_template_name", default="appointment_reminder_24h")
    template = session.scalar(select(NotificationTemplateVersion).where(
        NotificationTemplateVersion.event == "appointment.reminder.24h",
        NotificationTemplateVersion.channel == "whatsapp",
        NotificationTemplateVersion.locale == "es",
    ).order_by(NotificationTemplateVersion.version.desc()).limit(1))
    if template is None:
        raise TemplatePolicyError("appointment reminder WhatsApp template is not published")
    validate_channel_policy(channel="whatsapp", approved=template.approved, business_initiated=True)
    params = [appointment.local_start.strftime("%d/%m/%Y"), appointment.local_start.strftime("%H:%M")]
    recipient = operation.recipient
    # S20/S22: delivery failures flow through the shared retry/fallback policy
    # instead of sending the customer email inline on any WhatsApp exception.
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_reminder(session: Session, operation: NotificationOperation) -> str:
    return _prepare_appointment_reminder(session, operation)()


def _prepare_appointment_followup(
    session: Session, operation: NotificationOperation, outcome: str
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting
    from app.services.templates import TemplatePolicyError, validate_channel_policy

    appointment = session.get(Appointment, int(operation.source_id))
    if appointment is None or appointment.status.value != outcome:
        raise RuntimeError("appointment follow-up no longer references the expected outcome")
    customer = session.get(Customer, appointment.customer_id)
    if customer is None:
        raise RuntimeError("appointment follow-up customer no longer exists")
    settings_key = (
        "notify.followup_template_name" if outcome == "completed"
        else "notify.followup_no_show_template_name"
    )
    event = f"appointment.followup.{outcome}"
    template_name = get_setting(session, settings_key)
    template = session.scalar(select(NotificationTemplateVersion).where(
        NotificationTemplateVersion.event == event,
        NotificationTemplateVersion.channel == "whatsapp",
        NotificationTemplateVersion.locale == "es",
    ).order_by(NotificationTemplateVersion.version.desc()).limit(1))
    if template is None:
        raise TemplatePolicyError(f"{event} WhatsApp template is not published")
    validate_channel_policy(channel="whatsapp", approved=template.approved, business_initiated=True)
    params = [
        notify.customer_display_name(customer),
        appointment.local_start.strftime("%d/%m/%Y"),
        appointment.local_start.strftime("%H:%M"),
    ]
    recipient = operation.recipient
    # S17: a failed team follow-up must not be redirected to any global
    # address. The exception propagates to process_operation, which keeps the
    # operation retryable with backoff and, when attempts are exhausted, ends
    # permanently_failed with the standard audit + admin panel notice.
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_followup(
    session: Session, operation: NotificationOperation, outcome: str
) -> str:
    return _prepare_appointment_followup(session, operation, outcome)()


def _require_approved_whatsapp_template(
    session: Session, event: str
) -> NotificationTemplateVersion:
    from app.services.templates import TemplatePolicyError, validate_channel_policy

    template = session.scalar(select(NotificationTemplateVersion).where(
        NotificationTemplateVersion.event == event,
        NotificationTemplateVersion.channel == "whatsapp",
        NotificationTemplateVersion.locale == "es",
    ).order_by(NotificationTemplateVersion.version.desc()).limit(1))
    if template is None:
        raise TemplatePolicyError(f"{event} WhatsApp template is not published")
    validate_channel_policy(channel="whatsapp", approved=template.approved, business_initiated=True)
    return template


def _operation_payload(session: Session, operation: NotificationOperation) -> dict:
    if operation.event_id is None:
        return {}
    event = session.get(DomainEvent, operation.event_id)
    return (event.payload or {}) if event is not None else {}


def _resolve_appointment(session: Session, operation: NotificationOperation) -> Appointment:
    appointment = None
    try:
        appointment = session.get(Appointment, int(operation.source_id))
    except (TypeError, ValueError):
        appointment = None
    if appointment is None:
        payload = _operation_payload(session, operation)
        if payload.get("appointment_id") is not None:
            appointment = session.get(Appointment, int(payload["appointment_id"]))
    if appointment is None:
        raise RuntimeError("appointment for template notification no longer exists")
    return appointment


def _resolve_customer(
    session: Session, operation: NotificationOperation, appointment: Appointment | None = None
) -> Customer:
    customer = None
    if appointment is not None:
        customer = session.get(Customer, appointment.customer_id)
    else:
        try:
            customer = session.get(Customer, int(operation.source_id))
        except (TypeError, ValueError):
            customer = None
        if customer is None:
            payload = _operation_payload(session, operation)
            if payload.get("customer_id") is not None:
                customer = session.get(Customer, int(payload["customer_id"]))
    if customer is None:
        raise RuntimeError("customer for template notification no longer exists")
    return customer


def _prepare_appointment_confirmation(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    appointment = _resolve_appointment(session, operation)
    _resolve_customer(session, operation, appointment)
    _require_approved_whatsapp_template(session, "appointment.confirmation")
    template_name = get_setting(
        session, "notify.confirmation_template_name", default="appointment_confirmation"
    )
    params = [
        appointment.local_start.strftime("%d/%m/%Y"),
        appointment.local_start.strftime("%H:%M"),
    ]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_confirmation(session: Session, operation: NotificationOperation) -> str:
    return _prepare_appointment_confirmation(session, operation)()


def _prepare_appointment_cancellation(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    appointment = _resolve_appointment(session, operation)
    _resolve_customer(session, operation, appointment)
    _require_approved_whatsapp_template(session, "appointment.cancellation")
    template_name = get_setting(
        session, "notify.cancellation_template_name", default="appointment_cancellation"
    )
    params = [
        appointment.local_start.strftime("%d/%m/%Y"),
        appointment.local_start.strftime("%H:%M"),
    ]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_cancellation(session: Session, operation: NotificationOperation) -> str:
    return _prepare_appointment_cancellation(session, operation)()


def _prepare_appointment_no_show(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    appointment = _resolve_appointment(session, operation)
    customer = _resolve_customer(session, operation, appointment)
    _require_approved_whatsapp_template(session, "appointment.no_show")
    template_name = get_setting(
        session, "notify.no_show_template_name", default="appointment_no_show"
    )
    params = [
        notify.customer_display_name(customer),
        appointment.local_start.strftime("%d/%m/%Y"),
        appointment.local_start.strftime("%H:%M"),
    ]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_no_show(session: Session, operation: NotificationOperation) -> str:
    return _prepare_appointment_no_show(session, operation)()


def _prepare_appointment_review_request(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    appointment = _resolve_appointment(session, operation)
    customer = _resolve_customer(session, operation, appointment)
    _require_approved_whatsapp_template(session, "appointment.review_request")
    template_name = get_setting(
        session, "notify.review_request_template_name", default="appointment_review_request"
    )
    params = [notify.customer_display_name(customer), appointment.local_start.strftime("%d/%m/%Y")]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_appointment_review_request(session: Session, operation: NotificationOperation) -> str:
    return _prepare_appointment_review_request(session, operation)()


def _prepare_customer_maintenance(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    customer = _resolve_customer(session, operation)
    _require_approved_whatsapp_template(session, "customer.maintenance")
    template_name = get_setting(
        session, "notify.maintenance_template_name", default="customer_maintenance"
    )
    params = [notify.customer_display_name(customer)]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_customer_maintenance(session: Session, operation: NotificationOperation) -> str:
    return _prepare_customer_maintenance(session, operation)()


def _prepare_appointment_reminder_email(
    session: Session, operation: NotificationOperation
) -> Callable[[], None]:
    """Deliver a reminder email backup after re-validating consent and address."""
    from app.services import notify

    appointment = _resolve_appointment(session, operation)
    customer = _resolve_customer(session, operation, appointment)
    if appointment.status.value != "booked":
        raise RuntimeError("appointment reminder no longer references a booked visit")
    email = _require_customer_email_for_backup(customer)
    operation.recipient = email
    params = [
        appointment.local_start.strftime("%d/%m/%Y"),
        appointment.local_start.strftime("%H:%M"),
    ]
    subject = "Recordatorio de visita Lumat"
    body = f"Te recordamos tu visita el {params[0]} a las {params[1]}."
    notify.preload_smtp_config(session)

    def send() -> None:
        notify.send_email(session, email, subject, body)
        return None

    return send


def _send_appointment_reminder_email(
    session: Session, operation: NotificationOperation
) -> str | None:
    return _prepare_appointment_reminder_email(session, operation)()


def _resolve_case_customer(
    session: Session, operation: NotificationOperation
) -> Customer:
    case = None
    try:
        case = session.get(Case, int(operation.source_id))
    except (TypeError, ValueError):
        case = None
    customer = session.get(Customer, case.customer_id) if case is not None else None
    if customer is None:
        payload = _operation_payload(session, operation)
        if payload.get("customer_id") is not None:
            customer = session.get(Customer, int(payload["customer_id"]))
    if customer is None:
        raise RuntimeError("customer for case template notification no longer exists")
    return customer


def _prepare_case_new_request(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify
    from app.services.settings import get_setting

    customer = _resolve_case_customer(session, operation)
    _require_approved_whatsapp_template(session, "case.new_request")
    template_name = get_setting(
        session, "notify.case_new_request_template_name", default="case_new_request"
    )
    params = [notify.customer_display_name(customer), customer.phone_e164]
    recipient = operation.recipient
    return lambda: notify.send_template(recipient, params, template_name=template_name)


def _send_case_new_request(session: Session, operation: NotificationOperation) -> str:
    return _prepare_case_new_request(session, operation)()


def is_emergency_operation(operation: NotificationOperation) -> bool:
    """True for any multichannel emergency operation created by `notify`.

    The idempotency key carries channel and recipient
    (`case:{case_id}:emergency:{channel}:{recipient}`), so one emergency case
    owns as many operations as configured destinations.
    """
    key = operation.idempotency_key or ""
    return (
        operation.source_entity == EMERGENCY_SOURCE_ENTITY
        and key.startswith(f"case:{operation.source_id}:emergency:")
    )


def _emergency_case_conversation_id(
    session: Session, operation: NotificationOperation
) -> int:
    try:
        case = session.get(Case, int(operation.source_id))
    except (TypeError, ValueError):
        case = None
    if case is None:
        raise RuntimeError("emergency case no longer exists")
    if case.conversation_id is None:
        raise RuntimeError("emergency case has no conversation")
    return case.conversation_id


def _emergency_email_subject(session: Session, operation: NotificationOperation) -> str:
    return f"EMERGENCIA Lumat - caso #{_emergency_case_conversation_id(session, operation)}"


def _emergency_whatsapp_params(
    session: Session, operation: NotificationOperation
) -> list[str]:
    from app.services import notify

    params = notify.emergency_params_from_content(operation.content or "")
    if len(params) != 4:
        raise RuntimeError("emergency WhatsApp operation content is malformed")
    return params


def _prepare_emergency_whatsapp(
    session: Session, operation: NotificationOperation
) -> Callable[[], str]:
    from app.services import notify

    params = _emergency_whatsapp_params(session, operation)
    recipient = operation.recipient
    return lambda: notify.send_template(
        recipient, params, template_name=notify.EMERGENCY_TEMPLATE_NAME
    )


def _send_emergency_whatsapp(session: Session, operation: NotificationOperation) -> str:
    return _prepare_emergency_whatsapp(session, operation)()


def _prepare_emergency_email(
    session: Session, operation: NotificationOperation
) -> Callable[[], None]:
    from app.services import notify

    subject = _emergency_email_subject(session, operation)
    recipient = operation.recipient
    content = operation.content
    notify.preload_smtp_config(session)

    def send() -> None:
        notify.send_email(session, recipient, subject, content)
        return None

    return send


def _send_emergency_email(
    session: Session, operation: NotificationOperation
) -> str | None:
    return _prepare_emergency_email(session, operation)()


def _record_emergency_audit(
    session: Session, operation: NotificationOperation, action: str, result: dict
) -> None:
    record_audit(
        session,
        actor="system",
        action=action,
        entity="case",
        entity_id=str(operation.source_id),
        after={"channel": operation.channel, "recipient": operation.recipient, **result},
    )
    session.flush()


def _record_emergency_success(
    session: Session,
    operation: NotificationOperation,
    external_id: str | None,
    now: datetime,
) -> None:
    from app.services import notify

    if operation.channel == "whatsapp":
        result = {
            "template": notify.EMERGENCY_TEMPLATE_NAME,
            "wamid": external_id,
            "cost_meta": meta_message_cost(session),
        }
    else:
        try:
            subject = _emergency_email_subject(session, operation)
        except RuntimeError:
            subject = f"EMERGENCIA Lumat - caso #{operation.source_id}"
        result = {"subject": subject}
    try:
        case = session.get(Case, int(operation.source_id))
    except (TypeError, ValueError):
        case = None
    if case is not None:
        case.notified_at = now
    _record_emergency_audit(session, operation, "notification.sent", result)


def _record_emergency_failure(
    session: Session, operation: NotificationOperation, error: str
) -> None:
    result: dict = {"error": error}
    if operation.channel == "whatsapp":
        result["cost_meta"] = 0
    _record_emergency_audit(session, operation, "notification.failed", result)


_TEMPLATE_RENDERERS = {
    "appointment.reminder.24h": _send_appointment_reminder,
    "appointment.followup.completed": lambda session, operation: _send_appointment_followup(session, operation, "completed"),
    "appointment.followup.no_show": lambda session, operation: _send_appointment_followup(session, operation, "no_show"),
    "appointment.confirmation": _send_appointment_confirmation,
    "appointment.cancellation": _send_appointment_cancellation,
    "appointment.no_show": _send_appointment_no_show,
    "appointment.review_request": _send_appointment_review_request,
    "customer.maintenance": _send_customer_maintenance,
    "case.new_request": _send_case_new_request,
}
_BUILTIN_TEMPLATE_RENDERERS = dict(_TEMPLATE_RENDERERS)
_TEMPLATE_PREPARERS = {
    "appointment.reminder.24h": _prepare_appointment_reminder,
    "appointment.followup.completed": lambda session, operation: _prepare_appointment_followup(session, operation, "completed"),
    "appointment.followup.no_show": lambda session, operation: _prepare_appointment_followup(session, operation, "no_show"),
    "appointment.confirmation": _prepare_appointment_confirmation,
    "appointment.cancellation": _prepare_appointment_cancellation,
    "appointment.no_show": _prepare_appointment_no_show,
    "appointment.review_request": _prepare_appointment_review_request,
    "customer.maintenance": _prepare_customer_maintenance,
    "case.new_request": _prepare_case_new_request,
}


def _operation_template_event(session: Session, operation: NotificationOperation) -> str | None:
    """Resolve the template event of the recipe that produced this operation, if any."""
    from app.services.recipes import get_recipe

    recipe_id = session.scalar(
        select(AutomationInstallation.recipe_id)
        .join(AutomationRule, AutomationRule.installation_id == AutomationInstallation.id)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .where(AutomationExecution.operation_id == operation.id)
        .order_by(AutomationExecution.id)
    )
    recipe = get_recipe(recipe_id) if recipe_id else None
    return recipe.template_event if recipe else None


def send_whatsapp(recipient: str, content: str) -> str:
    return send_text(recipient, content)


def send_email(session: Session, recipient: str, content: str) -> None:
    """Deliver a generic email operation.

    Delegates to the single settings-aware transport in `app.services.notify`
    (WU-E/S3): this path used to hardcode `smtplib.SMTP("localhost")` and a
    fixed From, ignoring every configured SMTP value. The import is deferred
    because `notify` imports this module at load time.
    """
    from app.services import notify

    # from_name=None keeps this path's pre-WU-E bare From header.
    notify.send_email(session, recipient, "Notificación Lumat", content, from_name=None)


def _send_operation_email(session: Session, operation: NotificationOperation) -> str | None:
    """Deliver an email operation, preserving the test-send fixed subject."""
    if operation.source_entity == TEST_SEND_SOURCE_ENTITY:
        from app.services import notify

        return notify.send_email(
            session,
            operation.recipient,
            TEST_SEND_EMAIL_SUBJECT,
            operation.content,
            from_name=None,
        )
    return send_email(session, operation.recipient, operation.content)


def _prepare_operation_email(
    session: Session, operation: NotificationOperation
) -> Callable[[], str | None]:
    from app.services import notify

    recipient = operation.recipient
    content = operation.content
    notify.preload_smtp_config(session)
    if operation.source_entity == TEST_SEND_SOURCE_ENTITY:
        subject = TEST_SEND_EMAIL_SUBJECT

        def send_test_email() -> str | None:
            return notify.send_email(
                session, recipient, subject, content, from_name=None
            )

        return send_test_email

    def send_generic_email() -> str | None:
        return send_email(session, recipient, content)

    return send_generic_email


def create_operation(session: Session, **values) -> NotificationOperation:
    existing = session.scalar(
        select(NotificationOperation).where(
            NotificationOperation.idempotency_key == values["idempotency_key"]
        )
    )
    if existing is not None:
        return existing
    operation = NotificationOperation(**values)
    session.add(operation)
    session.flush()
    if operation.user_id is not None:
        session.add(PanelNotification(user_id=operation.user_id, operation_id=operation.id, title=operation.source_entity, content=operation.content, source=operation.source_entity, status=operation.status))
        session.flush()
    return operation


def cancel_stale_reminder_operations(
    session: Session, appointment_id: int | str, *, reason: str
) -> int:
    """Cancel pending/retryable reminders for one changed appointment.

    Only operations linked to ``appointment.reminder_due`` events of this
    appointment are cancelled; already ``sending`` operations and unrelated
    events are untouched.
    """
    operations = session.scalars(
        select(NotificationOperation)
        .join(DomainEvent, NotificationOperation.event_id == DomainEvent.id)
        .where(
            DomainEvent.event_type == "appointment.reminder_due",
            DomainEvent.entity_type == "appointment",
            DomainEvent.entity_id == str(appointment_id),
            NotificationOperation.status.in_(("pending", "retryable")),
        )
        .with_for_update()
    ).all()
    from app.services import contextual_contexts

    for operation in operations:
        operation.status = "cancelled"
        operation.error = reason
        contextual_contexts.cancel_pending_contexts_for_operation(
            session, operation.id, reason=reason
        )
    session.flush()
    return len(operations)


def create_panel_notification(session: Session, *, user_id: int, operation_id: int, title: str, content: str, source: str, event: str) -> PanelNotification | None:
    existing = session.scalar(select(PanelNotification).where(PanelNotification.user_id == user_id, PanelNotification.operation_id == operation_id))
    if existing is not None:
        return existing
    preference = session.scalar(select(NotificationPreference).where(
        NotificationPreference.user_id == user_id,
        NotificationPreference.event == event,
    ))
    if preference is not None and not preference.enabled:
        return None
    operation = session.get(NotificationOperation, operation_id)
    row = PanelNotification(user_id=user_id, operation_id=operation_id, title=title, content=content, source=source, event=event, status=operation.status if operation else "pending")
    session.add(row)
    session.flush()
    return row


def notify_admins(
    session: Session,
    *,
    title: str,
    content: str,
    source: str,
    event: str,
    source_id: str | int,
    dedupe_key: str,
    recipient_user_ids: list[int] | None = None,
    destination_entity: str | None = None,
    destination_id: str | int | None = None,
) -> NotificationOperation:
    """Fan one panel notice out to the admins plus any explicit recipients.

    `source` and `source_id` describe the *category* the panel renders (an icon and a label); they
    are not a destination. The destination is a separate, explicit pair, because those two disagree:
    an emergency is categorised as `emergencia` but is acted on in the conversation it came from, and
    its `source_id` is the case. Whatever a caller does not name stays `panel`, which navigates
    nowhere -- a channel identity is not a business entity, and pretending otherwise is how a
    notification ends up with a link that never resolves.
    """
    now = datetime.now(timezone.utc)
    navigable = destination_entity is not None and destination_id is not None
    operation = create_operation(
        session,
        recipient="panel",
        channel="panel",
        content=content,
        source_entity=destination_entity if navigable else "panel",
        source_id=str(destination_id) if navigable else f"panel:{source_id}",
        idempotency_key=f"panel:{dedupe_key}",
        status="sent",
        delivered_at=now,
    )
    audience_ids = set(session.scalars(select(User.id).where(User.role == UserRole.ADMIN)).all())
    audience_ids.update(recipient_user_ids or ())
    for user_id in sorted(audience_ids):
        create_panel_notification(
            session,
            user_id=user_id,
            operation_id=operation.id,
            title=title,
            content=content,
            source=source,
            event=event,
        )
    subscriptions = session.scalars(
        select(PushSubscription)
        .where(PushSubscription.user_id.in_(audience_ids), PushSubscription.active.is_(True))
    ).all() if audience_ids else []
    for subscription in subscriptions:
        create_operation(
            session,
            recipient=str(subscription.id),
            channel="push",
            content=content,
            source_entity="panel",
            source_id=f"panel:{source_id}",
            idempotency_key=f"panel:{dedupe_key}:push:{subscription.id}",
            user_id=None,
        )
    stage_event(
        session,
        type="notification",
        data={"source": source, "source_id": str(source_id), "dedupe_key": dedupe_key},
    )
    return operation


def list_panel_notifications(session: Session, *, user_id: int, unread: bool | None = None, status: str | None = None, source: str | None = None) -> list[PanelNotification]:
    query = select(PanelNotification).options(selectinload(PanelNotification.operation)).where(PanelNotification.user_id == user_id)
    if unread is True:
        query = query.where(PanelNotification.read_at.is_(None))
    if status:
        query = query.where(PanelNotification.status == status)
    if source:
        query = query.where(PanelNotification.source == source)
    return session.scalars(query.order_by(PanelNotification.created_at.desc(), PanelNotification.id.desc())).all()


def mark_notification_read(session: Session, notification_id: int, *, user_id: int, now: datetime | None = None) -> PanelNotification:
    row = session.scalar(select(PanelNotification).where(PanelNotification.id == notification_id, PanelNotification.user_id == user_id).with_for_update())
    if row is None:
        raise PermissionError("notification not found")
    row.read_at = row.read_at or (now or datetime.now(timezone.utc))
    session.flush()
    return row


def mark_all_notifications_read(session: Session, *, user_id: int, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    rows = session.scalars(select(PanelNotification).where(PanelNotification.user_id == user_id, PanelNotification.read_at.is_(None)).with_for_update()).all()
    for row in rows:
        row.read_at = now
    session.flush()
    return len(rows)


def create_due_reminder(
    session: Session, *, customer_id: int, reminder_kind: str, due_at: datetime,
    recipient: str | None = None, content: str | None = None,
) -> NotificationOperation:
    customer = session.get(Customer, customer_id)
    return create_operation(
        session,
        recipient=recipient or (customer.phone_e164 if customer is not None else str(customer_id)),
        channel="whatsapp",
        content=content or f"Reminder: {reminder_kind}",
        source_entity="customer",
        source_id=str(customer_id),
        idempotency_key=f"customer:{customer_id}:reminder:{reminder_kind}",
        next_attempt_at=due_at,
    )


FALLBACK_REASON_EXHAUSTED = "exhausted"
FALLBACK_REASON_PERMANENT_REJECTION = "permanent_rejection"
FALLBACK_REASON_PROVIDER_FAILED = "provider_failed"


def _customer_email_backup_state(recipe, parameters: dict | None) -> str:
    """Return 'enabled', 'disabled' or 'not_configured' for a customer recipe."""
    from app.services.recipes import CUSTOMER_EMAIL_BACKUP_RECIPES, EMAIL_BACKUP_KEY

    values = parameters or {}
    if (
        recipe is None
        or recipe.recipient_target != "customer"
        or recipe.recipe_id not in CUSTOMER_EMAIL_BACKUP_RECIPES
    ):
        return "not_configured"
    if EMAIL_BACKUP_KEY in values:
        return "enabled" if values.get(EMAIL_BACKUP_KEY) else "disabled"
    # Pre-T7 reminder installations had no email_backup key and kept the email
    # backup. Preserve it, under the same retry/consent/audit policy (S20/S22).
    return "enabled" if recipe.recipe_id == "appointment_reminder" else "not_configured"


def _operation_automation_context(
    session: Session, operation: NotificationOperation
):
    from app.services.recipes import get_recipe

    row = session.execute(
        select(AutomationRule, AutomationInstallation, AutomationExecution)
        .join(
            AutomationExecution,
            AutomationExecution.rule_id == AutomationRule.id,
        )
        .join(
            AutomationInstallation,
            AutomationRule.installation_id == AutomationInstallation.id,
        )
        .where(AutomationExecution.operation_id == operation.id)
        .order_by(AutomationExecution.id)
        .limit(1)
    ).first()
    if row is None:
        return None
    rule, installation, execution = row
    recipe = get_recipe(installation.recipe_id)
    return rule, installation, execution, recipe


def _fallback_plan(session: Session, operation: NotificationOperation, context):
    from app.services.recipes import (
        PRIMARY_CHANNEL_KEY,
        SEND_MODALITY_FALLBACK,
        configured_channels,
        parameters_send_modality,
    )

    rule, installation, execution, recipe = context
    parameters = installation.parameters or {}
    if recipe is not None and recipe.recipient_target == "customer":
        if operation.channel != "whatsapp":
            return None
        state = _customer_email_backup_state(recipe, parameters)
        if state == "disabled":
            return {"kind": "customer_disabled", "secondary": "email"}
        if state != "enabled":
            return None
        return {"kind": "customer", "secondary": "email"}
    if recipe is None or recipe.recipient_target != "admin":
        return None
    if parameters_send_modality(parameters) != SEND_MODALITY_FALLBACK:
        return None
    primary = parameters.get(PRIMARY_CHANNEL_KEY)
    if not isinstance(primary, str) or operation.channel != primary:
        return None
    channels = configured_channels(parameters)
    secondary = next(
        (
            channel
            for channel in channels
            if channel != primary and channel in {"whatsapp", "email"}
        ),
        None,
    )
    if secondary is None:
        return None
    return {"kind": "admin", "primary": primary, "secondary": secondary}


def _admin_fallback_targets(
    session: Session, operation: NotificationOperation, context, plan
) -> tuple[list[str], str]:
    from app.services.recipes import RECIPIENT_ALTERNATES_KEY

    rule, installation, execution, recipe = context
    parameters = installation.parameters or {}
    alternates = parameters.get(RECIPIENT_ALTERNATES_KEY) or []
    for entry in alternates:
        if isinstance(entry, dict) and entry.get("primary") == operation.recipient:
            alternate = entry.get("alternate")
            if isinstance(alternate, str) and alternate:
                return [alternate], "alternate"
            return [], "invalid_alternate"
    from app.services.automation import resolve_recipients

    resolved = resolve_recipients(
        session,
        recipient_target=rule.recipient_target,
        channel=plan["secondary"],
        payload=_operation_payload(session, operation),
        parameters=parameters,
    )
    targets: list[str] = []
    seen: set[str] = set()
    for target in resolved:
        if isinstance(target, str) and target and target not in seen:
            seen.add(target)
            targets.append(target)
    return targets, "backup_list"


def _customer_fallback_targets(
    session: Session, operation: NotificationOperation
) -> tuple[list[str], str]:
    try:
        appointment = _resolve_appointment(session, operation)
        customer = _resolve_customer(session, operation, appointment)
    except RuntimeError:
        return [], "missing_customer"
    email, reason = _validated_customer_email(customer)
    if reason is not None:
        return [], reason
    assert email is not None
    return [email], "customer_email"


def activate_fallback_for_operation(
    session: Session,
    operation: NotificationOperation,
    *,
    reason: str,
    now: datetime | None = None,
) -> dict | None:
    """Create the deduped fallback operation(s) for one failed primary delivery."""
    context = _operation_automation_context(session, operation)
    if context is None:
        return None
    plan = _fallback_plan(session, operation, context)
    if plan is None:
        return None
    rule, installation, execution, recipe = context
    event_id = operation.event_id or execution.event_id
    if plan["kind"] == "customer_disabled":
        targets, source = [], "email_backup_disabled"
    elif plan["kind"] == "customer":
        targets, source = _customer_fallback_targets(session, operation)
    else:
        targets, source = _admin_fallback_targets(session, operation, context, plan)
    if not targets:
        detail = source
        if plan["kind"] == "admin" and source == "backup_list":
            detail = "missing_backup_recipients"
        already_recorded = session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.action == "notification.fallback_unavailable",
                AuditLog.entity == "notification_operation",
                AuditLog.entity_id == str(operation.id),
            )
            .limit(1)
        )
        if already_recorded is None:
            record_audit(
                session,
                actor="system",
                action="notification.fallback_unavailable",
                entity="notification_operation",
                entity_id=str(operation.id),
                after={
                    "reason": reason,
                    "detail": detail,
                    "channel": plan["secondary"],
                    "recipient": operation.recipient,
                },
            )
            if (
                recipe is not None
                and recipe.recipe_id == "appointment_reminder"
                and detail in {"missing_customer_email", "invalid_customer_email"}
            ):
                record_audit(
                    session,
                    actor="system",
                    action="notification.reminder_no_email",
                    entity="notification_operation",
                    entity_id=str(operation.id),
                    after={"appointment_id": operation.source_id, "error": detail},
                )
        return {"status": "unavailable", "detail": detail}

    created = 0
    already_present = False
    secondary = plan["secondary"]
    for target in targets:
        key = bounded_idempotency_key(
            f"automation:{rule.id}:event:{event_id}:{secondary}:{target}"
        )
        existing_operation = session.scalar(
            select(NotificationOperation).where(
                NotificationOperation.idempotency_key == key
            )
        )
        existing_execution = session.scalar(
            select(AutomationExecution).where(AutomationExecution.execution_key == key)
        )
        if existing_operation is not None or existing_execution is not None:
            already_present = True
            continue
        fallback = create_operation(
            session,
            recipient=target,
            channel=secondary,
            content=operation.content,
            source_entity=operation.source_entity,
            source_id=operation.source_id,
            idempotency_key=key,
            event_id=event_id,
            next_attempt_at=now,
        )
        session.add(
            AutomationExecution(
                rule_id=rule.id,
                event_id=event_id,
                execution_key=key,
                outcome="enqueued",
                reason=f"fallback:{reason}",
                operation_id=fallback.id,
            )
        )
        record_audit(
            session,
            actor="system",
            action="notification.fallback_activated",
            entity="notification_operation",
            entity_id=str(fallback.id),
            after={
                "primary_operation_id": operation.id,
                "reason": reason,
                "channel": secondary,
                "recipient": target,
                "source": source,
                "primary_channel": operation.channel,
                "primary_recipient": operation.recipient,
                "rule_id": rule.id,
                "event_id": event_id,
            },
        )
        created += 1
    if created or already_present:
        return {"status": "activated", "created": created}
    return {"status": "unavailable", "detail": "no_backup_recipients"}


def _fallback_channel(session: Session, operation: NotificationOperation) -> str | None:
    """Return the first enabled fallback channel allowed by the operation's rule."""
    if operation.event_id is None:
        return None
    return session.scalar(
        select(AutomationRule.channel)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .where(
            AutomationExecution.event_id == operation.event_id,
            AutomationExecution.operation_id == operation.id,
            AutomationRule.enabled.is_(True),
            AutomationRule.channel.in_(("whatsapp", "email")),
        )
        .order_by(AutomationExecution.id)
    )


def _process_push_fallback(
    session: Session,
    operation: NotificationOperation,
    *,
    deliver_now: bool = True,
) -> int | None:
    """Create the push fallback operation; optionally deliver it immediately.

    The consistency-preserving default delivers inline for callers that own
    the surrounding transaction. The yield-transaction sweep/dispatcher path
    passes `deliver_now=False` so the fallback is delivered by a fresh
    claim/commit cycle outside this transaction instead of running provider
    I/O while holding locks (R4-001).
    """
    channel = _fallback_channel(session, operation)
    if channel is None:
        return None
    fallback = create_operation(
        session,
        recipient=operation.recipient,
        channel=channel,
        content=operation.content,
        source_entity=operation.source_entity,
        source_id=operation.source_id,
        idempotency_key=bounded_idempotency_key(
            f"{operation.idempotency_key}:fallback:{channel}"
        ),
        event_id=operation.event_id,
        user_id=operation.user_id,
    )
    record_audit(
        session,
        actor="system",
        action="notification.fallback_attempt",
        entity="notification_operation",
        entity_id=str(fallback.id),
        after={"from_operation_id": operation.id, "channel": channel},
    )
    if deliver_now:
        process_operation(session, fallback.id)
        return None
    return fallback.id


def _notify_admins_of_permanent_failure(session: Session, operation: NotificationOperation) -> None:
    """Record an exhausted operation in the panel without push or realtime fan-out."""
    if operation.source_entity == "notification_failure":
        return
    notice = create_operation(
        session,
        recipient="panel",
        channel="panel",
        content=f"La operación de notificación {operation.id} falló permanentemente: {operation.error or 'error desconocido'}",
        source_entity="notification_failure",
        source_id=f"notification-failure:{operation.id}",
        idempotency_key=f"notification-failure:{operation.id}",
        status="sent",
        delivered_at=datetime.now(timezone.utc),
    )
    admins = session.scalars(select(User).where(User.role == UserRole.ADMIN)).all()
    for admin in admins:
        create_panel_notification(
            session,
            user_id=admin.id,
            operation_id=notice.id,
            title="Falló una notificación",
            content=notice.content,
            source="notification_failure",
            event="notification.delivery_failed",
        )


def _operational_window_index(now: datetime) -> int:
    window_seconds = OPERATIONAL_ALERT_WINDOW_MINUTES * 60
    return int(now.timestamp()) // window_seconds


def emit_operational_alert(
    session: Session,
    failure_class: str,
    summary: str,
    *,
    now: datetime | None = None,
) -> int:
    """Queue one aggregated alert per (failure_class, 15-min window, channel, recipient).

    S17: operational failures are grouped/deduplicated by failure class and a
    fixed 15-minute window, never one alert per failed operation. Delivery uses
    the resolved global ``operational`` category; an empty category records the
    standard missing-category audit through `resolve_recipients` and returns 0.
    """
    now = now or datetime.now(timezone.utc)
    window_index = _operational_window_index(now)
    class_key = str(failure_class or "unknown")
    created = 0
    for entry in resolve_recipients(session, CATEGORY_OPERATIONAL):
        channel = entry["channel"]
        recipient = entry["value"]
        raw_key = f"operational:{class_key}:{window_index}:{channel}:{recipient}"
        if len(raw_key) > 255:
            digest = hashlib.sha256(raw_key.encode()).hexdigest()
            raw_key = f"operational:{class_key}:{window_index}:{channel}:{digest}"[:255]
        existing = session.scalar(
            select(NotificationOperation.id).where(
                NotificationOperation.idempotency_key == raw_key
            )
        )
        if existing is not None:
            continue
        create_operation(
            session,
            recipient=recipient,
            channel=channel,
            content=str(summary),
            source_entity=OPERATIONAL_ALERT_SOURCE_ENTITY,
            source_id=f"{class_key}:{window_index}",
            idempotency_key=raw_key,
        )
        created += 1
    return created


def _permanent_rejection_class(exc: Exception) -> str | None:
    """Classify a permanent provider/SMTP/template rejection, else None."""
    from app.services.templates import TemplatePolicyError

    if isinstance(exc, CustomerEmailBackupBlocked):
        return "customer_preference_blocked"
    if isinstance(exc, TemplatePolicyError):
        return "template_policy_rejection"
    if isinstance(exc, smtplib.SMTPResponseException):
        if getattr(exc, "smtp_code", 0) >= 500:
            return "smtp_rejection"
        return None
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code if exc.response is not None else None
        if (
            status_code is not None
            and 400 <= status_code < 500
            and status_code not in {408, 429}
        ):
            return "provider_rejection"
    return None


@dataclass
class _ClaimResult:
    claimed: bool
    operation: NotificationOperation | None = None
    attempt: NotificationAttempt | None = None
    installation_id: int | None = None
    cancelled: bool = False


def _customer_for_operation(
    session: Session, operation: NotificationOperation
) -> Customer | None:
    from app.services.customers import resolve_customer_reference

    payload = _operation_payload(session, operation)
    customer = None
    if operation.event_id is not None:
        event = session.get(DomainEvent, operation.event_id)
        if event is not None:
            customer = resolve_customer_reference(
                session,
                entity_type=event.entity_type,
                entity_id=event.entity_id,
                payload=event.payload,
            )
    if customer is None:
        customer = resolve_customer_reference(
            session,
            entity_type=operation.source_entity,
            entity_id=operation.source_id,
            payload=payload,
        )
    return customer


def _archived_customer_target(
    session: Session, operation: NotificationOperation
) -> Customer | None:
    """The archived customer an automated/commercial operation would reach.

    Panel notices, push audience notices, emergency team notifications and admin
    automation recipients are internal and never filtered here, preserving the
    D-1 condition that archived exclusions never hide the recontact notice.
    """
    if operation.channel not in {"whatsapp", "email"}:
        return None
    if is_emergency_operation(operation):
        return None
    if operation.source_entity in {
        TEST_SEND_SOURCE_ENTITY,
        OPERATIONAL_ALERT_SOURCE_ENTITY,
        "notification_failure",
        "panel",
    }:
        return None
    row = session.execute(
        select(AutomationRule.recipient_target, AutomationInstallation.recipe_id)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .outerjoin(
            AutomationInstallation,
            AutomationRule.installation_id == AutomationInstallation.id,
        )
        .where(AutomationExecution.operation_id == operation.id)
        .order_by(AutomationExecution.id)
        .limit(1)
    ).first()
    if row is not None:
        from app.services.recipes import get_recipe

        rule_target, recipe_id = row
        recipe = get_recipe(recipe_id) if recipe_id else None
        effective_target = (
            recipe.recipient_target if recipe is not None else rule_target
        )
        if effective_target == "admin":
            return None
        customer = _customer_for_operation(session, operation)
        if customer is not None and customer.archived_at is not None:
            return customer
        return None
    key = operation.idempotency_key or ""
    if operation.source_entity == "customer" and ":reminder:" in key:
        customer = _customer_for_operation(session, operation)
        if customer is not None and customer.archived_at is not None:
            return customer
    return None


def _claim_operation(
    session: Session, operation_id: int, now: datetime
) -> _ClaimResult:
    """Lock, validate and atomically claim one operation for an attempt."""
    installation_id = session.scalar(
        select(AutomationInstallation.id)
        .join(AutomationRule, AutomationRule.installation_id == AutomationInstallation.id)
        .join(AutomationExecution, AutomationExecution.rule_id == AutomationRule.id)
        .where(AutomationExecution.operation_id == operation_id)
        .order_by(AutomationExecution.id).limit(1)
    )
    installation = None
    if installation_id is not None:
        installation = session.scalar(select(AutomationInstallation).where(
            AutomationInstallation.id == installation_id
        ).with_for_update())
    operation = session.scalar(
        select(NotificationOperation).where(NotificationOperation.id == operation_id).with_for_update()
    )
    if operation is None or operation.status not in {"pending", "retryable"}:
        return _ClaimResult(False)
    if operation.next_attempt_at and operation.next_attempt_at > now:
        return _ClaimResult(False)
    archived_customer = _archived_customer_target(session, operation)
    if archived_customer is not None:
        operation.status = "cancelled"
        operation.error = "customer is archived"
        record_audit(
            session,
            actor="system",
            action="notification.skipped",
            entity="notification_operation",
            entity_id=str(operation.id),
            after={
                "reason": "customer_archived",
                "customer_id": archived_customer.id,
                "channel": operation.channel,
                "recipient": operation.recipient,
            },
        )
        session.flush()
        return _ClaimResult(False, operation=operation, cancelled=True)
    if operation.source_entity == TEST_SEND_SOURCE_ENTITY:
        from app.services.settings import test_send_block_reason

        reason = test_send_block_reason(session, operation.channel, operation.recipient)
        if reason is not None:
            operation.status = "cancelled"
            operation.error = reason
            record_audit(
                session,
                actor="system",
                action="notification.test_send_blocked",
                entity="notification_operation",
                entity_id=str(operation.id),
                after={
                    "channel": operation.channel,
                    "recipient": operation.recipient,
                    "reason": reason,
                },
            )
            session.flush()
            from app.services import contextual_contexts
            contextual_contexts.cancel_pending_contexts_for_operation(
                session, operation.id, reason="test_send_blocked"
            )
            return _ClaimResult(False, operation=operation, cancelled=True)
    if installation is not None and (installation.removed_at is not None or not installation.enabled):
        operation.status = "cancelled"
        operation.error = "Automation is no longer active"
        session.flush()
        from app.services import contextual_contexts
        contextual_contexts.cancel_pending_contexts_for_operation(
            session, operation.id, reason="Automation is no longer active"
        )
        return _ClaimResult(False, operation=operation, cancelled=True)
    claimed = session.execute(update(NotificationOperation).where(
        NotificationOperation.id == operation_id,
        NotificationOperation.status.in_(("pending", "retryable")),
    ).values(status="sending", attempts=NotificationOperation.attempts + 1, last_attempt_at=now))
    if claimed.rowcount != 1:
        return _ClaimResult(False)
    session.flush()
    session.refresh(operation)
    attempt = NotificationAttempt(operation_id=operation.id, attempt_number=operation.attempts, status="sending")
    session.add(attempt)
    session.flush()
    from app.services import contextual_contexts

    contextual_contexts.snapshot_policy_for_claim(session, operation, now)
    return _ClaimResult(
        True,
        operation=operation,
        attempt=attempt,
        installation_id=installation_id,
    )


def _execute_operation_delivery(
    session: Session,
    operation: NotificationOperation,
    template_event: str | None,
    deliver,
) -> str | None:
    """Run one delivery on the caller's open transaction (default path)."""
    execute = _prepare_operation_delivery(
        session, operation, template_event, deliver, defer_session=False
    )
    return execute()


def _deferred_custom_renderer(
    renderer: Callable[[Session, NotificationOperation], str | None],
    operation_id: int,
) -> Callable[[], str | None]:
    """Run a custom template renderer after the claim commit on a fresh session."""
    def send() -> str | None:
        with session_scope() as render_session:
            render_operation = render_session.get(NotificationOperation, operation_id)
            if render_operation is None:
                raise RuntimeError("notification operation no longer exists")
            # Release the read transaction before the renderer runs provider I/O;
            # expire_on_commit=False keeps the loaded operation fields available.
            render_session.commit()
            return renderer(render_session, render_operation)

    return send


def _prepare_operation_delivery(
    session: Session,
    operation: NotificationOperation,
    template_event: str | None,
    deliver,
    *,
    defer_session: bool = True,
) -> Callable[[], str | None]:
    """Decide one delivery and return its provider-only callable.

    The default (`defer_session=True`) is the yield-transaction path: the
    returned callable must not reuse the committed caller session, so no lock
    or DB transaction spans external provider I/O (R4-001). Built-in paths
    carry resolved values only; a custom template renderer gets its own fresh
    short-lived session instead of the stale committed one (R2-002). The
    non-yield path calls this with `defer_session=False` to keep executing on
    the caller's open transaction.
    """
    if is_emergency_operation(operation):
        if operation.channel == "whatsapp":
            return _prepare_emergency_whatsapp(session, operation)
        return _prepare_emergency_email(session, operation)
    if template_event is not None and operation.channel == "whatsapp":
        renderer = _TEMPLATE_RENDERERS.get(template_event)
        if renderer is None:
            from app.services.templates import TemplatePolicyError
            raise TemplatePolicyError(f"no renderer registered for template event {template_event}")
        preparer = _TEMPLATE_PREPARERS.get(template_event)
        if (
            preparer is not None
            and renderer is _BUILTIN_TEMPLATE_RENDERERS.get(template_event)
        ):
            return preparer(session, operation)
        if not defer_session:
            # Non-yield path keeps the pluggable seam on the caller's session.
            return lambda: renderer(session, operation)
        return _deferred_custom_renderer(renderer, operation.id)
    if operation.channel == "email" and template_event == "appointment.reminder.24h":
        return _prepare_appointment_reminder_email(session, operation)
    if operation.channel == "push":
        runner = deliver or send_push
        recipient = operation.recipient
        content = operation.content
        return lambda: runner(recipient, content)
    if deliver is not None:
        recipient = operation.recipient
        content = operation.content
        return lambda: deliver(recipient, content)
    if operation.channel == "whatsapp":
        recipient = operation.recipient
        content = operation.content
        return lambda: send_whatsapp(recipient, content)
    if not defer_session:
        return lambda: _send_operation_email(session, operation)
    return _prepare_operation_email(session, operation)


def _finalize_operation_failure(
    session: Session,
    operation: NotificationOperation,
    attempt: NotificationAttempt,
    exc: Exception,
    now: datetime,
    installation_id: int | None,
    *,
    deliver_push_fallback_now: bool = True,
) -> int | None:
    deferred_fallback_id: int | None = None
    error = str(exc)[:2000]
    if is_emergency_operation(operation):
        _record_emergency_failure(session, operation, error)
    if isinstance(exc, MissingReminderEmail):
        attempt.status = "failed"
        attempt.error = error
        operation.error = error
        operation.status = "permanently_failed"
        record_audit(session, actor="system", action="notification.reminder_no_email",
                     entity="notification_operation", entity_id=str(operation.id),
                     after={"appointment_id": operation.source_id, "error": error})
        record_audit(session, actor="system", action="notification.attempt_failed",
                     entity="notification_operation", entity_id=str(operation.id),
                     after={"attempt": operation.attempts, "error": error, "status": operation.status})
        _notify_admins_of_permanent_failure(session, operation)
        if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
            emit_operational_alert(
                session,
                "delivery_permanent_failure",
                f"La operación de notificación {operation.id} falló permanentemente: {error}",
                now=now,
            )
        session.flush()
        from app.services import contextual_contexts

        contextual_contexts.cancel_pending_contexts_for_operation(
            session, operation.id, reason="missing_reminder_email"
        )
        return None
    if operation.channel == "push":
        record_audit(session, actor="system", action="notification.push_failed", entity="notification_operation", entity_id=str(operation.id), after={"error": error, "fallback": "whatsapp_or_email"})
        deferred_fallback_id = _process_push_fallback(
            session, operation, deliver_now=deliver_push_fallback_now
        )
    attempt.status = "failed"
    attempt.error = error
    operation.error = error
    permanent_class = _permanent_rejection_class(exc)
    if permanent_class is not None:
        record_audit(
            session,
            actor="system",
            action="notification.permanent_rejection",
            entity="notification_operation",
            entity_id=str(operation.id),
            after={
                "channel": operation.channel,
                "recipient": operation.recipient,
                "class": permanent_class,
                "error": error,
            },
        )
    from app.services.notify import outcome_is_unknown

    outcome_unknown = (
        (isinstance(exc, httpx.TransportError) and not isinstance(exc, httpx.HTTPStatusError))
        or "outcome is unknown" in error.lower()
        or "delivery outcome unknown" in error.lower()
        or bool(getattr(exc, "outcome_unknown", False))
        or outcome_is_unknown(exc)
    )
    if outcome_unknown:
        operation.status = "permanently_failed"
        operation.error = f"Unknown delivery outcome; manual review required: {error}"
        attempt.status = "unknown"
        record_audit(session, actor="system", action="notification.outcome_unknown", entity="notification_operation", entity_id=str(operation.id), after={"error": operation.error})
        if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
            emit_operational_alert(
                session,
                "delivery_outcome_unknown",
                f"Resultado de entrega desconocido en operación {operation.id}: {operation.error}",
                now=now,
            )
    else:
        deactivated = False
        if installation_id is not None:
            installation = session.scalar(select(AutomationInstallation).where(AutomationInstallation.id == installation_id).with_for_update().execution_options(populate_existing=True))
            deactivated = installation.removed_at is not None or not installation.enabled
        terminal_reason = None
        if deactivated:
            operation.status = "cancelled"
            operation.error = "Automation deactivated before retry scheduling"
        elif permanent_class is not None:
            operation.status = "permanently_failed"
            terminal_reason = FALLBACK_REASON_PERMANENT_REJECTION
        elif operation.attempts >= operation.max_attempts:
            operation.status = "permanently_failed"
            record_audit(session, actor="system", action="notification.exhausted", entity="notification_operation", entity_id=str(operation.id), after={"attempts": operation.attempts, "error": error})
            terminal_reason = FALLBACK_REASON_EXHAUSTED
        else:
            operation.status = "retryable"
            operation.next_attempt_at = now + timedelta(minutes=2 ** (operation.attempts - 1))
        if terminal_reason is not None:
            activation = None
            if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
                activation = activate_fallback_for_operation(
                    session, operation, reason=terminal_reason, now=now
                )
            if activation is not None and activation["status"] == "activated":
                pass
            elif activation is not None:
                _notify_admins_of_permanent_failure(session, operation)
                if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
                    emit_operational_alert(
                        session,
                        "fallback_unavailable",
                        f"La operación de notificación {operation.id} falló sin un respaldo válido "
                        f"({activation['detail']}): {error}",
                        now=now,
                    )
            elif permanent_class is not None:
                _notify_admins_of_permanent_failure(session, operation)
                if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
                    emit_operational_alert(
                        session,
                        permanent_class,
                        f"Rechazo permanente ({permanent_class}) en operación {operation.id}: {error}",
                        now=now,
                    )
            else:
                _notify_admins_of_permanent_failure(session, operation)
                if operation.source_entity != OPERATIONAL_ALERT_SOURCE_ENTITY:
                    emit_operational_alert(
                        session,
                        "delivery_exhausted",
                        f"La operación de notificación {operation.id} agotó sus reintentos: {error}",
                        now=now,
                    )
    record_audit(session, actor="system", action="notification.attempt_failed", entity="notification_operation", entity_id=str(operation.id), after={"attempt": operation.attempts, "error": error, "status": operation.status})
    if operation.status in ("cancelled", "permanently_failed") and attempt.status != "unknown":
        from app.services import contextual_contexts

        contextual_contexts.cancel_pending_contexts_for_operation(
            session, operation.id, reason=operation.error or operation.status
        )
    for panel_row in session.scalars(select(PanelNotification).where(PanelNotification.operation_id == operation.id)):
        panel_row.status = operation.status
    return deferred_fallback_id


def _finalize_operation_success(
    session: Session,
    operation: NotificationOperation,
    attempt: NotificationAttempt,
    external_id: str | None,
    now: datetime,
) -> None:
    attempt.status = "sent"
    attempt.external_id = external_id
    operation.status = "sent"
    operation.error = None
    operation.delivered_at = now
    for panel_row in session.scalars(select(PanelNotification).where(PanelNotification.operation_id == operation.id)):
        panel_row.status = operation.status
    record_audit(session, actor="system", action="notification.operation_sent", entity="notification_operation", entity_id=str(operation.id), after={"channel": operation.channel, "recipient": operation.recipient, "attempt": operation.attempts})
    if is_emergency_operation(operation):
        _record_emergency_success(session, operation, external_id, now)
    from app.services import contextual_contexts

    contextual_contexts.activate_contexts_for_operation(
        session, operation, accepted_at=now
    )


def _start_sending_heartbeat(
    operation_id: int, attempts: int
) -> tuple[threading.Event, threading.Thread]:
    """Keep a live claim fresh so concurrent sweeps never recover it mid-I/O."""
    stop = _RAW_THREADING.Event()

    def beat() -> None:
        interval = max(0.01, SENDING_HEARTBEAT_INTERVAL.total_seconds())
        while not stop.wait(interval):
            try:
                with session_scope() as session:
                    result = session.execute(update(NotificationOperation).where(
                        NotificationOperation.id == operation_id,
                        NotificationOperation.status == "sending",
                        NotificationOperation.attempts == attempts,
                    ).values(last_attempt_at=datetime.now(timezone.utc)))
                    if result.rowcount != 1:
                        return
            except Exception:
                logger.exception(
                    "notification heartbeat failed for operation %s", operation_id
                )

    thread = _RAW_THREADING.Thread(target=beat, name="notification-heartbeat", daemon=True)
    thread.start()
    return stop, thread


def _lock_current_attempt(
    session: Session, operation_id: int, attempts: int
) -> NotificationOperation | None:
    """Fence finalization: only the current sending attempt may commit state."""
    current = session.scalar(
        select(NotificationOperation)
        .where(NotificationOperation.id == operation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        current is None
        or current.status != "sending"
        or current.attempts != attempts
    ):
        return None
    return current


def process_operation(
    session: Session, operation_id: int, *, now: datetime | None = None, deliver=None,
    yield_transaction: bool = False,
) -> bool:
    """Claim one operation and deliver it.

    `yield_transaction` keeps the production guarantee that no database lock or
    transaction survives into the provider call: claim and delivery preparation
    commit first, the provider runs without a transaction, and the result is
    persisted in a fresh short transaction. Callers that own an outer
    transaction (tests, request handlers) leave it False, so their rollback
    still undoes everything this call touched.
    """
    now = now or datetime.now(timezone.utc)
    claim = _claim_operation(session, operation_id, now)
    if not claim.claimed:
        if yield_transaction:
            if claim.cancelled:
                session.commit()
            else:
                session.rollback()
        return False
    operation = claim.operation
    attempt = claim.attempt
    assert operation is not None and attempt is not None
    claimed_attempts = operation.attempts
    if not yield_transaction:
        try:
            template_event = _operation_template_event(session, operation)
            external_id = _execute_operation_delivery(
                session, operation, template_event, deliver
            )
        except Exception as exc:
            _finalize_operation_failure(
                session, operation, attempt, exc, now, claim.installation_id
            )
            return False
        finally:
            from app.services import notify

            notify.clear_preloaded_smtp_config(session)
        _finalize_operation_success(session, operation, attempt, external_id, now)
        return True

    from app.services import notify

    def _deliver_deferred_fallback(fallback_id: int | None) -> None:
        if fallback_id is None:
            return
        try:
            process_operation(
                session,
                fallback_id,
                now=datetime.now(timezone.utc),
                yield_transaction=True,
            )
        except Exception:
            logger.exception(
                "deferred push fallback delivery failed for operation %s",
                fallback_id,
            )

    try:
        template_event = _operation_template_event(session, operation)
        execute = _prepare_operation_delivery(
            session, operation, template_event, deliver
        )
    except Exception as exc:
        deferred_fallback_id = _finalize_operation_failure(
            session,
            operation,
            attempt,
            exc,
            now,
            claim.installation_id,
            deliver_push_fallback_now=False,
        )
        session.commit()
        _deliver_deferred_fallback(deferred_fallback_id)
        return False
    # Commit the claim, attempt row and any prefetched preparation before the
    # provider call; no DB transaction or lock spans external I/O.
    session.commit()
    heartbeat_stop, heartbeat_thread = _start_sending_heartbeat(
        operation.id, operation.attempts
    )
    try:
        external_id = execute()
    except Exception as exc:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
        notify.clear_preloaded_smtp_config(session)
        current = _lock_current_attempt(session, operation.id, claimed_attempts)
        if current is None:
            attempt.status = "failed"
            attempt.error = "attempt superseded after claim recovery"
            session.commit()
            return False
        deferred_fallback_id = _finalize_operation_failure(
            session,
            current,
            attempt,
            exc,
            now,
            claim.installation_id,
            deliver_push_fallback_now=False,
        )
        session.commit()
        _deliver_deferred_fallback(deferred_fallback_id)
        return False
    except BaseException:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=5)
        raise
    heartbeat_stop.set()
    heartbeat_thread.join(timeout=5)
    notify.clear_preloaded_smtp_config(session)
    current = _lock_current_attempt(session, operation.id, claimed_attempts)
    if current is None:
        attempt.status = "failed"
        attempt.error = "attempt superseded after claim recovery"
        session.commit()
        return False
    _finalize_operation_success(session, current, attempt, external_id, now)
    session.commit()
    return True


def _process_emergency_operation_safely(
    session: Session,
    operation_id: int,
    *,
    now: datetime,
    yield_transaction: bool = False,
) -> bool:
    try:
        if yield_transaction:
            return process_operation(
                session, operation_id, now=now, yield_transaction=True
            )
        with session.begin_nested():
            return process_operation(session, operation_id, now=now)
    except Exception:
        logger.exception(
            "emergency notification processing failed for operation %s", operation_id
        )
        return False


def process_emergency_operations(
    session: Session,
    *,
    operation_ids: Iterable[int] | None = None,
    limit: int = DEFAULT_BATCH_SIZE,
    now: datetime | None = None,
) -> int:
    """Deliver due pending/retryable emergency operations on the caller's session."""
    now = now or datetime.now(timezone.utc)
    query = select(NotificationOperation.id).where(
        NotificationOperation.source_entity == EMERGENCY_SOURCE_ENTITY,
        NotificationOperation.idempotency_key.like(EMERGENCY_KEY_PATTERN),
        NotificationOperation.status.in_(("pending", "retryable")),
        NotificationOperation.next_attempt_at <= now,
    )
    if operation_ids is not None:
        requested = [int(operation_id) for operation_id in operation_ids]
        if not requested:
            return 0
        query = query.where(NotificationOperation.id.in_(requested))
    ids = session.scalars(
        query.order_by(NotificationOperation.id).limit(limit)
    ).all()
    delivered = 0
    for operation_id in ids:
        if _process_emergency_operation_safely(session, operation_id, now=now):
            delivered += 1
    return delivered


def _discover_due_emergency_ids(now: datetime, limit: int) -> list[int] | None:
    """Scan due emergency operations under a short advisory lock.

    Returns None when the lock is busy or the scan fails, so the dispatcher can
    preserve its pending scan-more flag and retry instead of treating it as an
    empty queue. The lock session commits and closes before any provider call
    so a slow provider never keeps SWEEP_LOCK_KEY (R4-001).
    """
    lock_session = SessionLocal()
    try:
        if not lock_session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"),
            {"key": SWEEP_LOCK_KEY},
        ):
            lock_session.rollback()
            return None
        discovered = lock_session.scalars(
            select(NotificationOperation.id)
            .where(
                NotificationOperation.source_entity == EMERGENCY_SOURCE_ENTITY,
                NotificationOperation.idempotency_key.like(EMERGENCY_KEY_PATTERN),
                NotificationOperation.status.in_(("pending", "retryable")),
                NotificationOperation.next_attempt_at <= now,
            )
            .order_by(NotificationOperation.id)
            .limit(limit)
        ).all()
        lock_session.commit()
        return list(discovered)
    except Exception:
        lock_session.rollback()
        logger.exception("emergency notification dispatch discovery failed")
        return None
    finally:
        lock_session.close()


def _deliver_emergency_operation(operation_id: int, started: datetime) -> bool:
    """Deliver one emergency operation; returns True when this pass claimed it."""
    try:
        with session_scope() as session:
            operation = session.get(NotificationOperation, operation_id)
            if operation is None or not is_emergency_operation(operation):
                return False
            previous_attempts = operation.attempts
            process_operation(
                session,
                operation_id,
                now=started,
                yield_transaction=True,
            )
            return operation.attempts > previous_attempts
    except Exception:
        logger.exception(
            "emergency notification delivery failed for operation %s",
            operation_id,
        )
        return False


def _queue_emergency_ids_locked(ids: Iterable[int]) -> bool:
    """Append ids to the bounded pending queue; True when any id was dropped."""
    dropped = False
    pending_cap = max(0, int(EMERGENCY_DISPATCH_MAX_PENDING))
    for operation_id in ids:
        if operation_id in _EMERGENCY_DISPATCH_PENDING:
            continue
        if len(_EMERGENCY_DISPATCH_PENDING) >= pending_cap:
            dropped = True
            continue
        _EMERGENCY_DISPATCH_PENDING.append(operation_id)
    return dropped


def _emergency_dispatcher_loop() -> None:
    global _EMERGENCY_DISPATCH_LIMIT, _EMERGENCY_DISPATCH_RUNNING
    global _EMERGENCY_DISPATCH_THREAD, _EMERGENCY_DISPATCH_TRIGGERED
    global _EMERGENCY_DISPATCH_SCAN_MORE
    executor = ThreadPoolExecutor(
        max_workers=EMERGENCY_DISPATCH_MAX_CONCURRENCY,
        thread_name_prefix="emergency-delivery",
    )
    in_flight: dict = {}
    in_flight_ids: set[int] = set()

    def _wake(_future=None) -> None:
        with _EMERGENCY_DISPATCH_CONDITION:
            _EMERGENCY_DISPATCH_CONDITION.notify_all()

    try:
        while True:
            scan_limit: int | None = None
            with _EMERGENCY_DISPATCH_CONDITION:
                while True:
                    for future, operation_id in list(in_flight.items()):
                        if future.done():
                            in_flight.pop(future, None)
                            in_flight_ids.discard(operation_id)
                            try:
                                future.result()
                            except Exception:
                                logger.exception(
                                    "emergency notification delivery worker failed"
                                )
                    submitted = False
                    while (
                        _EMERGENCY_DISPATCH_PENDING
                        and len(in_flight) < EMERGENCY_DISPATCH_MAX_CONCURRENCY
                    ):
                        operation_id = _EMERGENCY_DISPATCH_PENDING.pop(0)
                        if operation_id in in_flight_ids:
                            continue
                        in_flight_ids.add(operation_id)
                        future = executor.submit(
                            _deliver_emergency_operation,
                            operation_id,
                            datetime.now(timezone.utc),
                        )
                        future.add_done_callback(_wake)
                        in_flight[future] = operation_id
                        submitted = True
                    # A callback can fire inline when the future is already
                    # done; pump again so no completed task blocks the queue.
                    if submitted and any(f.done() for f in in_flight):
                        continue
                    break
                if _EMERGENCY_DISPATCH_TRIGGERED or (
                    _EMERGENCY_DISPATCH_SCAN_MORE and not _EMERGENCY_DISPATCH_PENDING
                ):
                    scan_limit = (
                        _EMERGENCY_DISPATCH_LIMIT
                        if _EMERGENCY_DISPATCH_LIMIT is not None
                        else DEFAULT_BATCH_SIZE
                    )
                    _EMERGENCY_DISPATCH_TRIGGERED = False
                    _EMERGENCY_DISPATCH_LIMIT = None
                elif not _EMERGENCY_DISPATCH_PENDING and not in_flight:
                    _EMERGENCY_DISPATCH_RUNNING = False
                    _EMERGENCY_DISPATCH_THREAD = None
                    return
                if scan_limit is None:
                    _EMERGENCY_DISPATCH_CONDITION.wait()
                    continue
            discovered = _discover_due_emergency_ids(
                datetime.now(timezone.utc), scan_limit
            )
            if discovered is None:
                with _EMERGENCY_DISPATCH_CONDITION:
                    _EMERGENCY_DISPATCH_SCAN_MORE = True
                    _EMERGENCY_DISPATCH_CONDITION.wait(timeout=0.25)
                continue
            with _EMERGENCY_DISPATCH_CONDITION:
                dropped = _queue_emergency_ids_locked(discovered)
                if dropped or (scan_limit > 0 and len(discovered) >= scan_limit):
                    _EMERGENCY_DISPATCH_SCAN_MORE = True
                elif len(discovered) < scan_limit:
                    _EMERGENCY_DISPATCH_SCAN_MORE = False
                _EMERGENCY_DISPATCH_CONDITION.notify_all()
    finally:
        executor.shutdown(wait=True)


def dispatch_emergency_operations(
    operation_ids: list[int] | None = None, *, limit: int = DEFAULT_BATCH_SIZE
) -> None:
    """Schedule prompt, off-path delivery for freshly committed emergency operations.

    At most one dispatcher thread runs per process, with bounded provider
    concurrency (EMERGENCY_DISPATCH_MAX_CONCURRENCY). The in-memory pending
    queue is bounded (EMERGENCY_DISPATCH_MAX_PENDING): overflowed ids stay
    pending in the database and are recovered by the dispatcher's bounded scan
    batches and by the sweep backstop.
    """
    global _EMERGENCY_DISPATCH_LIMIT, _EMERGENCY_DISPATCH_RUNNING
    global _EMERGENCY_DISPATCH_THREAD, _EMERGENCY_DISPATCH_TRIGGERED
    global _EMERGENCY_DISPATCH_SCAN_MORE
    ids = [int(operation_id) for operation_id in (operation_ids or [])]
    thread: threading.Thread | None = None
    with _EMERGENCY_DISPATCH_CONDITION:
        if _queue_emergency_ids_locked(ids):
            _EMERGENCY_DISPATCH_SCAN_MORE = True
        if _EMERGENCY_DISPATCH_LIMIT is None:
            _EMERGENCY_DISPATCH_LIMIT = limit
        else:
            _EMERGENCY_DISPATCH_LIMIT = max(_EMERGENCY_DISPATCH_LIMIT, limit)
        _EMERGENCY_DISPATCH_TRIGGERED = True
        if not _EMERGENCY_DISPATCH_RUNNING:
            _EMERGENCY_DISPATCH_RUNNING = True
            thread = threading.Thread(
                target=_emergency_dispatcher_loop,
                name="emergency-notifications",
                daemon=True,
            )
            _EMERGENCY_DISPATCH_THREAD = thread
        _EMERGENCY_DISPATCH_CONDITION.notify_all()
    if thread is None:
        return
    try:
        thread.start()
    except Exception:
        with _EMERGENCY_DISPATCH_CONDITION:
            _EMERGENCY_DISPATCH_RUNNING = False
            _EMERGENCY_DISPATCH_THREAD = None
        raise


def _recover_stale_sending(session: Session, now: datetime) -> int:
    """Release operations stuck in `sending` by an interrupted delivery attempt.

    A crash between the claim commit and the provider result leaves the
    operation in `sending` forever, which would lose the notification (R4-001).
    Only operations whose attempt started before the stale window are released
    so a live attempt is never duplicated.
    """
    stale_before = now - STALE_SENDING_AFTER
    stale = session.scalars(
        select(NotificationOperation)
        .where(
            NotificationOperation.status == "sending",
            NotificationOperation.last_attempt_at.is_not(None),
            NotificationOperation.last_attempt_at <= stale_before,
        )
        .with_for_update()
    ).all()
    for operation in stale:
        operation.status = "retryable"
        operation.error = "recovered after an interrupted delivery attempt"
        record_audit(
            session,
            actor="system",
            action="notification.stale_sending_recovered",
            entity="notification_operation",
            entity_id=str(operation.id),
            after={
                "channel": operation.channel,
                "recipient": operation.recipient,
                "attempts": operation.attempts,
            },
        )
    if stale:
        session.flush()
    return len(stale)


def sweep_due_operations(limit: int = DEFAULT_BATCH_SIZE, *, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    ids: list[int] = []
    # The advisory lock protects only short DB work: stale recovery and the
    # bounded due scan. It is committed/released before any provider call so a
    # slow provider never blocks another sweep or recovery pass (R4-001).
    lock_session = SessionLocal()
    try:
        if not lock_session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": SWEEP_LOCK_KEY}
        ):
            lock_session.rollback()
            return 0
        _recover_stale_sending(lock_session, now)
        due = (
            NotificationOperation.status.in_(("pending", "retryable")),
            NotificationOperation.next_attempt_at <= now,
        )
        emergency_ids = lock_session.scalars(
            select(NotificationOperation.id)
            .where(
                *due,
                NotificationOperation.source_entity == EMERGENCY_SOURCE_ENTITY,
                NotificationOperation.idempotency_key.like(EMERGENCY_KEY_PATTERN),
            )
            .order_by(NotificationOperation.id)
            .limit(limit)
        ).all()
        remaining = limit - len(emergency_ids)
        other_ids: list[int] = []
        if remaining > 0:
            other_ids = lock_session.scalars(
                select(NotificationOperation.id)
                .where(
                    *due,
                    or_(
                        NotificationOperation.source_entity != EMERGENCY_SOURCE_ENTITY,
                        NotificationOperation.idempotency_key.not_like(EMERGENCY_KEY_PATTERN),
                    ),
                )
                .order_by(NotificationOperation.id)
                .limit(remaining)
            ).all()
        ids = [*emergency_ids, *other_ids]
        lock_session.commit()
    finally:
        lock_session.close()

    delivered = 0
    for operation_id in ids:
        with session_scope() as session:
            if process_operation(
                session, operation_id, now=now, yield_transaction=True
            ):
                delivered += 1
    return delivered
