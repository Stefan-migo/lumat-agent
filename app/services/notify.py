"""Emergency owner/technician notification (EM-4; T4.3).

`send_emergency_notification` pushes the WhatsApp utility template
`emergency_alert` to the configured owner/technician number — the customer's
phone, location when known and the detected context — and falls back to a
plain-text email (stdlib `smtplib`, no new dependency) when Meta fails
(API error, missing template approval, network). Every attempt is audited
(SH-5); the function NEVER raises, so the emergency node's safety reply is
never blocked by a notification failure (EM-3 "reply regardless").

The WhatsApp template is the only business-initiated channel Meta allows
outside a 24h customer-service window — the owner is exactly that case
(design D9). The ack + reminder escalation live here too (T4.3.2):
`acknowledge_emergency_if_ack` records the customer reply-keyword ack from
the webhook ingest flow, and `send_pending_emergency_reminders` is the
sweep that escalates unacked emergencies after 15 minutes (max 2 reminders).
"""

from __future__ import annotations

import json
import logging
import smtplib
import socket
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Case,
    Conversation,
    Customer,
    NotificationAttempt,
    NotificationOperation,
)
from app.services.audit import record_audit
from app.services.send import (
    META_API_VERSION,
    META_SEND_URL,
    SEND_TIMEOUT_SECONDS,
    meta_message_cost,
)
from app.services.settings import (
    DEFAULT_OWNER_EMAIL,
    DEFAULT_OWNER_WHATSAPP,
    get_setting,
)
from app.services.notifications import create_operation, process_operation

logger = logging.getLogger(__name__)

# EM-4 / design D9: utility template name + language for the owner notification.
EMERGENCY_TEMPLATE_NAME = "emergency_alert"
TEMPLATE_LANGUAGE = "es"

# T4.3.2: reminder escalation window and cap.
REMINDER_DELAY_MINUTES = 15
MAX_REMINDERS = 2

# T4.3.2: customer reply-keyword ack after an emergency (EM-4 ack). The panel
# ack button lands in T5.3 on the same case columns.
ACK_WORDS = frozenset({"ok", "listo", "recibido", "gracias"})
_ACK_PUNCTUATION = " .,!?¿¡;:"


# Meta template parameters are text: `Customer.name` is nullable (a webhook
# customer may never have captured one), and a null parameter is rejected by the
# provider, so every renderer that embeds the customer name uses this fallback.
CUSTOMER_NAME_FALLBACK = "sin nombre"


def customer_display_name(customer: Customer) -> str:
    """Return the customer name a WhatsApp template parameter may carry."""
    return (customer.name or "").strip() or CUSTOMER_NAME_FALLBACK


def send_template(phone_e164: str, body_params: list[str], *, template_name: str = EMERGENCY_TEMPLATE_NAME) -> str:
    """Send a WhatsApp utility template; returns the Meta wamid.

    Same pattern as `send.send_text` (Bearer token, raise_for_status) but with
    type=template — the only business-initiated channel Meta allows (D9).
    """
    settings = get_settings()
    response = httpx.post(
        META_SEND_URL.format(
            version=META_API_VERSION, phone_number_id=settings.meta_phone_number_id
        ),
        headers={"Authorization": f"Bearer {settings.meta_access_token}"},
        json={
            "messaging_product": "whatsapp",
            "to": phone_e164,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": TEMPLATE_LANGUAGE},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": p} for p in body_params],
                    }
                ],
            },
        },
        timeout=SEND_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()["messages"][0]["id"]


def send_email(
    session: Session,
    to: str,
    subject: str,
    body: str,
    *,
    from_name: str | None = "Lumat Emergencias",
) -> None:
    """Send one plain-text email via the configured SMTP host (stdlib only).

    Thin `smtplib` wrapper (tasks.md ponytail guard: no SMTP dependency) so
    tests patch `app.services.notify.smtplib.SMTP` — never a real server.
    Connection settings and the encrypted password come from
    `app.services.smtp` (WU-E); with the defaults this opens the same plain
    localhost:25 connection the hardcoded path used.
    `from_name` keeps each caller's pre-WU-E From header: the emergency and
    reminder paths always showed a display name, the generic operation sender
    showed the bare address. Pass `None` for a bare address.
    Raises on SMTP failure; callers decide the fallback/audit.
    """
    from app.services import smtp

    config = smtp.load_smtp_config(session)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, config.from_address)) if from_name else config.from_address
    msg["To"] = to
    msg.set_content(body)
    server_cls = smtplib.SMTP_SSL if config.tls == "ssl" else smtplib.SMTP
    try:
        connection = server_cls(config.host, config.port)
    except Exception as error:
        # Connection/connect/greeting failed before the body was handed over.
        error.outcome_unknown = False
        raise
    with connection as server:
        try:
            if config.tls == "starttls":
                server.starttls()
            if config.user and config.password:
                server.login(config.user, config.password)
        except Exception as error:
            # STARTTLS/LOGIN failed before sendmail wrote any body bytes.
            error.outcome_unknown = False
            raise
        server.sendmail(config.from_address, [to], msg.as_string())


def _customer_location(conversation: Conversation) -> str | None:
    """Best-known location from the captured-data map (address, else comuna)."""
    captured = conversation.captured_data or {}
    return captured.get("address") or captured.get("comuna")


def _notification_body(
    customer: Customer, conversation: Conversation, context: str
) -> tuple[str, list[str]]:
    """Compose (subject, body) for the email fallback (EN-neutral Spanish).

    Carries the same information as the WhatsApp template: customer phone,
    location when known, and the detected emergency context.
    """
    location = _customer_location(conversation) or "sin ubicación"
    body = (
        "EMERGENCIA detectada por el asistente Lumat.\n\n"
        f"Cliente: {customer.phone_e164}\n"
        f"Ubicación: {location}\n"
        f"Contexto: {context}\n"
        f"Conversación: #{conversation.id}"
    )
    return f"EMERGENCIA Lumat - caso #{conversation.id}", body


def _audit_notification(
    session: Session,
    case: Case,
    *,
    action: str,
    channel: str,
    recipient: str,
    result: dict,
) -> None:
    """One SH-5 audit row per notification attempt (channel + recipient + result)."""
    record_audit(
        session,
        actor="system",
        action=action,
        entity="case",
        entity_id=str(case.id),
        after={"channel": channel, "recipient": recipient, **result},
    )
    session.flush()


def emergency_operation_key(case_id: int | str) -> str:
    """Deterministic idempotency key for the owner alert of one emergency case.

    The case row is the emergency identity: `emergency()` reuses the
    conversation's case row, so retries and reprocessed events hit the same
    key and never queue or deliver a second alert. A genuinely distinct
    emergency lives on its own case row and therefore gets its own key.
    """
    return f"case:{case_id}:emergency"


def is_emergency_operation(operation) -> bool:
    """True only for the durable owner-alert operation of a case emergency."""
    return (
        getattr(operation, "channel", None) == "whatsapp"
        and getattr(operation, "source_entity", None) == "case"
        and getattr(operation, "source_id", None) is not None
        and getattr(operation, "idempotency_key", None)
        == emergency_operation_key(getattr(operation, "source_id"))
    )


def emergency_params(customer, conversation, context: str) -> list[str]:
    """The fixed four positional params of the `emergency_alert` template."""
    location = _customer_location(conversation) or "sin ubicación"
    return [customer_display_name(customer), customer.phone_e164, location, context]


def emergency_content(params: list[str]) -> str:
    """Encode template params losslessly in the operation content."""
    return json.dumps(params, ensure_ascii=False)


def emergency_params_from_content(content: str) -> list[str]:
    """Read template params back from the stored operation content.

    New rows store JSON (`location` or `context` may contain `|`); rows
    written before this change used the legacy `|`-joined format, still
    supported so a pending alert survives the deploy.
    """
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
        return parsed
    parts = content.split("|", 3)
    while len(parts) < 4:
        parts.append("")
    return parts


def outcome_is_unknown(error: BaseException) -> bool:
    """True when a provider failure leaves the delivery outcome unknown.

    Transport/timeout/socket failures after the body was sent may have reached
    the recipient, so they stay ambiguous: an SMTP disconnection after DATA, a
    reset/broken pipe or a read timeout. Failures that provably never sent the
    message are definitive: an explicit HTTP status rejection, an SMTP
    refusal/authentication error, a refused connection or an unresolvable host.
    Mirrors the classification in `process_operation` so the operation never
    looks delivered on uncertainty.
    """
    marker = getattr(error, "outcome_unknown", None)
    if isinstance(marker, bool):
        return marker
    if isinstance(
        error,
        (
            httpx.HTTPStatusError,
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.ProxyError,
            httpx.UnsupportedProtocol,
            smtplib.SMTPConnectError,
            smtplib.SMTPHeloError,
            smtplib.SMTPAuthenticationError,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPDataError,
            ConnectionRefusedError,
            socket.gaierror,
        ),
    ):
        return False
    if isinstance(
        error,
        (
            httpx.TransportError,
            smtplib.SMTPServerDisconnected,
            TimeoutError,
            ConnectionResetError,
            BrokenPipeError,
        ),
    ):
        return True
    message = str(error).lower()
    return "outcome is unknown" in message or "delivery outcome unknown" in message


class EmergencyAlertDeliveryError(Exception):
    """Neither channel confirmed delivery of an emergency alert."""

    def __init__(self, message: str, *, outcome_unknown: bool = False) -> None:
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


def _configured_owner_whatsapp(session: Session) -> str:
    raw_owner_whatsapp = get_setting(
        session, "notify.owner_whatsapp", default=DEFAULT_OWNER_WHATSAPP
    )
    return raw_owner_whatsapp.strip() if isinstance(raw_owner_whatsapp, str) else ""


def enqueue_emergency_notification(
    session: Session,
    *,
    case: Case,
    customer: Customer,
    conversation: Conversation,
    context: str,
) -> NotificationOperation:
    """Enqueue the pending emergency owner alert inside the caller's transaction.

    DB-only (no provider call), so it is safe inside the safety transaction
    that persists the emergency case/state: a crash after commit leaves this
    row for `sweep_due_operations` to recover. Idempotent by
    `case:{id}:emergency`: a retry reuses the existing operation instead of
    creating a second one.
    """
    params = emergency_params(customer, conversation, context)
    return create_operation(
        session,
        recipient=_configured_owner_whatsapp(session),
        channel="whatsapp",
        content=emergency_content(params),
        source_entity="case",
        source_id=str(case.id),
        idempotency_key=emergency_operation_key(case.id),
    )


def deliver_emergency_operation(session: Session, operation) -> str:
    """Deliver a claimed emergency operation (called by `process_operation`).

    WhatsApp `emergency_alert` template first, then the email fallback; returns
    the confirmed channel's external id. `case.notified_at` is set only after a
    confirmed channel delivery. Raises `EmergencyAlertDeliveryError` when
    neither channel confirmed, so `process_operation` keeps the operation
    retryable/permanently failed (or unknown outcome) instead of recording a
    delivery that did not happen.
    """
    case = session.get(Case, int(operation.source_id))
    if case is None:
        raise RuntimeError("emergency alert case no longer exists")
    customer = session.get(Customer, case.customer_id)
    conversation = (
        session.get(Conversation, case.conversation_id)
        if case.conversation_id is not None
        else None
    )
    if customer is None or conversation is None:
        raise RuntimeError("emergency alert customer or conversation no longer exists")
    if case.notified_at is not None:
        # Another confirmed delivery already marked this case; never duplicate.
        return "already-notified"
    params = emergency_params_from_content(operation.content)
    context = params[3] if len(params) > 3 else ""
    recipient = operation.recipient or ""
    if not recipient:
        error = "notify.owner_whatsapp is not configured"
        logger.warning("emergency WhatsApp notification skipped: %s", error)
        _audit_notification(
            session,
            case,
            action="notification.failed",
            channel="whatsapp",
            recipient="",
            result={"error": error, "skipped": True, "cost_meta": 0},
        )
        try:
            _channel, external_id = _deliver_email_fallback(
                session, case, customer, conversation, context
            )
        except Exception as email_error:
            raise EmergencyAlertDeliveryError(
                f"{error}; email fallback failed: {email_error}",
                outcome_unknown=outcome_is_unknown(email_error),
            ) from email_error
        return external_id
    unit_cost = meta_message_cost(session)
    try:
        wamid = send_template(recipient, params)
    except Exception as whatsapp_error:
        logger.warning(
            "emergency WhatsApp notification failed (email fallback): %s", whatsapp_error
        )
        _audit_notification(
            session,
            case,
            action="notification.failed",
            channel="whatsapp",
            recipient=recipient,
            result={"error": str(whatsapp_error), "cost_meta": 0},
        )
        if outcome_is_unknown(whatsapp_error):
            record_audit(
                session,
                actor="system",
                action="notification.outcome_unknown",
                entity="case",
                entity_id=str(case.id),
                after={
                    "channel": "whatsapp",
                    "recipient": recipient,
                    "error": str(whatsapp_error)[:2000],
                },
            )
        try:
            _channel, external_id = _deliver_email_fallback(
                session, case, customer, conversation, context
            )
        except Exception as email_error:
            raise EmergencyAlertDeliveryError(
                f"{whatsapp_error}; email fallback failed: {email_error}",
                outcome_unknown=outcome_is_unknown(whatsapp_error)
                or outcome_is_unknown(email_error),
            ) from email_error
        return external_id
    case.notified_at = datetime.now(timezone.utc)
    _audit_notification(
        session,
        case,
        action="notification.sent",
        channel="whatsapp",
        recipient=recipient,
        result={"template": EMERGENCY_TEMPLATE_NAME, "wamid": wamid, "cost_meta": unit_cost},
    )
    return wamid


def _recorded_emergency_result(session: Session, operation: NotificationOperation) -> dict:
    """Report the recorded confirmed outcome of an already-sent operation."""
    session.flush()
    attempt = session.scalar(
        select(NotificationAttempt)
        .where(
            NotificationAttempt.operation_id == operation.id,
            NotificationAttempt.status == "sent",
        )
        .order_by(NotificationAttempt.id.desc())
        .limit(1)
    )
    if attempt is None or not attempt.external_id:
        return {"channel": "none", "wamid": None}
    if attempt.external_id.startswith("email:"):
        return {"channel": "email", "wamid": None}
    if attempt.external_id == "already-notified":
        return {"channel": "none", "wamid": None}
    return {"channel": "whatsapp", "wamid": attempt.external_id}


def send_emergency_notification(
    session: Session,
    case: Case,
    customer: Customer,
    conversation: Conversation,
    *,
    context: str,
    yield_transaction: bool = False,
) -> dict:
    """EM-4: deliver the durable emergency owner alert; callers contain failures.

    The pending operation is enqueued inside the safety transaction by
    `enqueue_emergency_notification`; this processes that row through
    `process_operation` (immediate post-commit delivery or crash-recovery
    sweep). A direct call with no enqueued row persists the operation first
    (legacy entry point). `yield_transaction=True` commits the claim before the
    provider call, so no database lock spans external I/O.

    Primary channel: the `emergency_alert` WhatsApp template to
    `notify.owner_whatsapp` (customer name + phone + location when known +
    context); an unset/numberless owner skips WhatsApp and is audited (S16).
    Fallback: email to `notify.owner_email` when Meta fails. `case.notified_at`
    is set when a channel delivers (drives the reminder sweep); every attempt
    is audited (SH-5). Returns {"channel": "whatsapp"|"email"|"none",
    "wamid": str|None}.
    """
    key = emergency_operation_key(case.id)
    owner_whatsapp = _configured_owner_whatsapp(session)
    existing = session.scalar(
        select(NotificationOperation).where(NotificationOperation.idempotency_key == key)
    )
    if existing is None and not owner_whatsapp:
        error = "notify.owner_whatsapp is not configured"
        logger.warning("emergency WhatsApp notification skipped: %s", error)
        _audit_notification(
            session,
            case,
            action="notification.failed",
            channel="whatsapp",
            recipient="",
            result={"error": error, "skipped": True, "cost_meta": 0},
        )
        return _send_email_fallback(session, case, customer, conversation, context)
    try:
        operation = existing
        if operation is None:
            operation = enqueue_emergency_notification(
                session,
                case=case,
                customer=customer,
                conversation=conversation,
                context=context,
            )
    except Exception as exc:
        logger.exception(
            "emergency alert enqueue failed for case %s post-commit", case.id
        )
        try:
            _audit_notification(
                session,
                case,
                action="notification.enqueue_failed",
                channel="whatsapp",
                recipient=owner_whatsapp,
                result={"error": str(exc)[:1000]},
            )
        except Exception:
            logger.exception(
                "emergency enqueue failure could not be audited for case %s", case.id
            )
        return _send_email_fallback(session, case, customer, conversation, context)
    if operation.status == "sent":
        return _recorded_emergency_result(session, operation)
    delivered = process_operation(
        session, operation.id, yield_transaction=yield_transaction
    )
    if not delivered:
        return {"channel": "none", "wamid": None}
    return _recorded_emergency_result(session, operation)


def _deliver_email_fallback(
    session: Session,
    case: Case,
    customer: Customer,
    conversation: Conversation,
    context: str,
) -> tuple[str, str]:
    """Email fallback after a WhatsApp failure; audits and may raise."""
    owner_email = get_setting(session, "notify.owner_email", default=DEFAULT_OWNER_EMAIL)
    subject, body = _notification_body(customer, conversation, context)
    try:
        send_email(session, owner_email, subject, body)
    except Exception as exc:
        logger.exception("emergency email notification failed for case %s: %s", case.id, exc)
        _audit_notification(
            session,
            case,
            action="notification.failed",
            channel="email",
            recipient=owner_email,
            result={"error": str(exc)},
        )
        raise

    case.notified_at = datetime.now(timezone.utc)
    _audit_notification(
        session,
        case,
        action="notification.sent",
        channel="email",
        recipient=owner_email,
        result={"subject": subject},
    )
    return "email", f"email:{owner_email}"


def _send_email_fallback(
    session: Session,
    case: Case,
    customer: Customer,
    conversation: Conversation,
    context: str,
) -> dict:
    """Email fallback after a WhatsApp failure; audits and never raises."""
    try:
        _deliver_email_fallback(session, case, customer, conversation, context)
    except Exception:
        return {"channel": "none", "wamid": None}
    return {"channel": "email", "wamid": None}


# ---------------------------------------------------------------------------
# T4.3.2 — ack (reply keyword) + reminder escalation.
# ---------------------------------------------------------------------------


def is_ack_message(text: str) -> bool:
    """True when the customer's reply is a pure ack-keyword message.

    "ok" / "listo" / "recibido" / "gracias" — case- and punctuation-
    insensitive, combinations count ("ok gracias"). A reply carrying any other
    word ("ok pero no funciona") is NOT an ack: the emergency conversation
    continues. Only combined with an unacked emergency case does it record an
    ack (see acknowledge_emergency_if_ack).
    """
    words = [w.strip(_ACK_PUNCTUATION) for w in text.lower().split()]
    return bool(words) and all(w in ACK_WORDS for w in words)


def acknowledge_emergency_if_ack(session: Session, conversation_id: int, text: str) -> bool:
    """Record the customer reply-keyword ack on the emergency case (T4.3.2).

    Deterministic hook called from the webhook ingest flow BEFORE the graph
    runs (minimal hook; the panel ack button lands in T5.3 on the same case
    columns). No-op unless the message is a pure ack keyword AND the
    conversation has an unacknowledged emergency case. Audited (SH-5).
    Returns True when an ack was recorded.
    """
    if not is_ack_message(text):
        return False
    case = session.scalar(
        select(Case)
        .where(
            Case.conversation_id == conversation_id,
            Case.emergency.is_(True),
            Case.acknowledged_at.is_(None),
        )
        .order_by(Case.id.desc())
        .limit(1)
    )
    if case is None:
        return False
    case.acknowledged_at = datetime.now(timezone.utc)
    case.ack_by = "customer_reply"
    record_audit(
        session,
        actor="system",
        action="case.acknowledged",
        entity="case",
        entity_id=str(case.id),
        before={"acknowledged_at": None},
        after={
            "acknowledged_at": case.acknowledged_at.isoformat(),
            "ack_by": case.ack_by,
            "keyword": text,
        },
    )
    session.flush()
    return True


def acknowledge_case(session: Session, case: Case, actor: str) -> bool:
    """EM-4: record the ack on an emergency case (panel button, T5.3).

    Same mechanism as the reply-keyword ack (`acknowledge_emergency_if_ack`):
    acknowledged_at + ack_by on the case, audited with action
    `case.acknowledged`. No-op (False) when the case is not an unacknowledged
    emergency. The caller commits.
    """
    if not case.emergency or case.acknowledged_at is not None:
        return False
    from app.services.cases import validate_actor_identifier

    actor = validate_actor_identifier(actor)
    case.acknowledged_at = datetime.now(timezone.utc)
    case.ack_by = actor
    record_audit(
        session,
        actor=actor,
        action="case.acknowledged",
        entity="case",
        entity_id=str(case.id),
        before={"acknowledged_at": None},
        after={
            "acknowledged_at": case.acknowledged_at.isoformat(),
            "ack_by": case.ack_by,
            "channel": "panel",
        },
    )
    session.flush()
    return True


def send_pending_emergency_reminders(session: Session) -> int:
    """Reminder emails for unacked emergencies: notified >15 min, max 2 (T4.3.2).

    Finds cases with a delivered notification (notified_at set), not
    acknowledged, older than REMINDER_DELAY_MINUTES, with fewer than
    MAX_REMINDERS reminders already sent; sends one reminder email each and
    increments reminder_count. Every reminder is audited (SH-5). Returns the
    number of reminders sent. Deterministic with seeded timestamps (UTC).
    """
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=REMINDER_DELAY_MINUTES)
    cases = session.scalars(
        select(Case).where(
            Case.emergency.is_(True),
            Case.notified_at.is_not(None),
            Case.acknowledged_at.is_(None),
            Case.notified_at <= cutoff,
            Case.reminder_count < MAX_REMINDERS,
        )
    ).all()
    owner_email = get_setting(session, "notify.owner_email", default=DEFAULT_OWNER_EMAIL)
    sent = 0
    for case in cases:
        customer = session.get(Customer, case.customer_id)
        conversation = (
            session.get(Conversation, case.conversation_id)
            if case.conversation_id is not None
            else None
        )
        location = _customer_location(conversation) if conversation is not None else None
        subject = f"Recordatorio: emergencia sin confirmar - caso #{case.id}"
        body = (
            f"El caso #{case.id} (emergencia) aún no ha sido confirmado.\n\n"
            f"Cliente: {customer.phone_e164 if customer is not None else 'desconocido'}\n"
            f"Ubicación: {location or 'sin ubicación'}\n"
            f"Caso: #{case.id}\n"
            "Confirma el caso para detener estos recordatorios."
        )
        try:
            send_email(session, owner_email, subject, body)
        except Exception as exc:
            logger.exception("emergency reminder email failed for case %s: %s", case.id, exc)
            _audit_notification(
                session,
                case,
                action="notification.reminder_failed",
                channel="email",
                recipient=owner_email,
                result={"error": str(exc)},
            )
            continue
        case.reminder_count += 1
        _audit_notification(
            session,
            case,
            action="notification.reminder_sent",
            channel="email",
            recipient=owner_email,
            result={"reminder": case.reminder_count, "subject": subject},
        )
        sent += 1
    return sent
