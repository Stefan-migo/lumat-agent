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
(design D9). The receipt + reminder escalation live here too (T4.3.2):
`record_customer_receipt_if_ack` records a customer reply-keyword receipt as
audit evidence from the webhook ingest flow without acknowledging the case,
and `send_pending_emergency_reminders` is the sweep that escalates unacked
open emergencies after 15 minutes (max 2 reminders).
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
from sqlalchemy import event, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Case, Conversation, Customer
from app.services.audit import record_audit
from app.services.send import (
    META_API_VERSION,
    META_SEND_URL,
    SEND_TIMEOUT_SECONDS,
)
from app.services.notification_recipients import (
    CATEGORY_EMERGENCIES,
    CATEGORY_EMERGENCY_REMINDERS,
    resolve_recipients,
)
from app.services.notifications import (
    bounded_idempotency_key,
    create_operation,
    is_emergency_operation,
)

logger = logging.getLogger(__name__)

EMERGENCY_DISPATCH_INFO_KEY = "emergency_notification_operation_ids"


@event.listens_for(Session, "after_commit")
def _dispatch_emergency_notifications_after_commit(session: Session) -> None:
    # SQLAlchemy fires after_commit for nested savepoint commits too. Only the
    # root commit makes the queued operations visible to the dispatcher, so a
    # savepoint commit must keep the pending ids for the real commit.
    if session.get_nested_transaction() is not None:
        return
    operation_ids = session.info.pop(EMERGENCY_DISPATCH_INFO_KEY, None)
    if not operation_ids:
        return
    try:
        from app.services import notifications

        notifications.dispatch_emergency_operations(operation_ids)
    except Exception:
        logger.exception("emergency notification dispatch scheduling failed")


@event.listens_for(Session, "after_rollback")
def _clear_emergency_notifications_after_rollback(session: Session) -> None:
    # A nested savepoint rollback leaves the outer transaction alive, so the
    # queued operations may still be committed by the root transaction.
    if session.get_nested_transaction() is not None:
        return
    session.info.pop(EMERGENCY_DISPATCH_INFO_KEY, None)


def _schedule_emergency_dispatch(session: Session, operation_ids: list[int]) -> None:
    if not operation_ids:
        return
    queued = session.info.setdefault(EMERGENCY_DISPATCH_INFO_KEY, [])
    for operation_id in operation_ids:
        if operation_id not in queued:
            queued.append(operation_id)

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


_PRELOADED_SMTP_CONFIG_KEY = "_notify_preloaded_smtp_config"


def preload_smtp_config(session: Session) -> None:
    """Load SMTP settings before a transaction is yielded to provider I/O.

    The sweep and emergency dispatcher release their database transaction
    before calling a provider. `send_email` consumes this preloaded snapshot
    (from the session info map, and only from the same session) so it does not
    open a read transaction while talking to SMTP.
    """
    from app.services import smtp

    session.info[_PRELOADED_SMTP_CONFIG_KEY] = smtp.load_smtp_config(session)


def clear_preloaded_smtp_config(session: Session) -> None:
    """Drop a preloaded SMTP snapshot (for mocked or failed deliveries)."""
    if session is not None:
        session.info.pop(_PRELOADED_SMTP_CONFIG_KEY, None)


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

    config = None
    if session is not None:
        config = session.info.pop(_PRELOADED_SMTP_CONFIG_KEY, None)
    if config is None:
        config = smtp.load_smtp_config(session)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, config.from_address)) if from_name else config.from_address
    msg["To"] = to
    msg.set_content(body)
    server_cls = smtplib.SMTP_SSL if config.tls == "ssl" else smtplib.SMTP
    try:
        connection = server_cls(config.host, config.port, timeout=SEND_TIMEOUT_SECONDS)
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


def send_emergency_notification(
    session: Session,
    case: Case,
    customer: Customer,
    conversation: Conversation,
    *,
    context: str,
) -> dict:
    """EM-4 / S13 / R4-001: enqueue every emergency recipient; never blocks or raises.

    Recipients come from the global `emergencies` category (or an explicitly
    configured legacy destination, S19). Each (channel, recipient) pair is an
    independent pending NotificationOperation with channel+recipient in its
    idempotency key: WhatsApp template and email are enqueued together when
    both are configured, but no provider call runs on this response path.
    Operations are persisted in the caller's own session/transaction and
    delivered promptly after commit by `notifications.dispatch_emergency_operations`,
    with `sweep_due_operations` as the restart-safe backstop. A missing
    destination is audited and returns `none`; the emergency flow is never
    blocked (S6). Returns {"channel": "queued"|"none", "wamid": None, ...}.
    """
    recipients = resolve_recipients(session, CATEGORY_EMERGENCIES)
    if not recipients:
        error = "no notification recipients configured for emergencies"
        logger.warning("emergency notification skipped: %s", error)
        _audit_notification(
            session,
            case,
            action="notification.failed",
            channel="none",
            recipient="",
            result={"error": error, "skipped": True, "cost_meta": 0},
        )
        return {"channel": "none", "wamid": None}

    location = _customer_location(conversation) or "sin ubicación"
    _subject, body = _notification_body(customer, conversation, context)
    params = [customer_display_name(customer), customer.phone_e164, location, context]
    operation_ids: list[int] = []
    pending_ids: list[int] = []

    for entry in recipients:
        channel = entry["channel"]
        recipient = entry["value"]
        if channel == "whatsapp":
            try:
                with session.begin_nested():
                    operation = create_operation(
                        session,
                        recipient=recipient,
                        channel="whatsapp",
                        content=emergency_content(params),
                        source_entity="case",
                        source_id=str(case.id),
                        idempotency_key=bounded_idempotency_key(
                            f"case:{case.id}:emergency:whatsapp:{recipient}"
                        ),
                    )
            except Exception as exc:
                logger.warning(
                    "emergency WhatsApp notification could not be queued for %s: %s",
                    recipient,
                    exc,
                )
                _audit_notification(
                    session,
                    case,
                    action="notification.failed",
                    channel="whatsapp",
                    recipient=recipient,
                    result={"error": str(exc), "cost_meta": 0},
                )
                continue
        elif channel == "email":
            try:
                with session.begin_nested():
                    operation = create_operation(
                        session,
                        recipient=recipient,
                        channel="email",
                        content=body,
                        source_entity="case",
                        source_id=str(case.id),
                        idempotency_key=bounded_idempotency_key(
                            f"case:{case.id}:emergency:email:{recipient}"
                        ),
                    )
            except Exception as exc:
                logger.warning(
                    "emergency email notification could not be queued for %s: %s",
                    recipient,
                    exc,
                )
                _audit_notification(
                    session,
                    case,
                    action="notification.failed",
                    channel="email",
                    recipient=recipient,
                    result={"error": str(exc)},
                )
                continue
        else:
            continue
        operation_ids.append(operation.id)
        if operation.status in {"pending", "retryable"}:
            pending_ids.append(operation.id)

    if pending_ids:
        _schedule_emergency_dispatch(session, pending_ids)
        return {
            "channel": "queued",
            "wamid": None,
            "operation_ids": operation_ids,
        }
    return {"channel": "none", "wamid": None, "operation_ids": operation_ids}


# ---------------------------------------------------------------------------
# T4.3.2 — ack (reply keyword) + reminder escalation.
# ---------------------------------------------------------------------------


def is_ack_message(text: str) -> bool:
    """True when the customer's reply is a pure ack-keyword message.

    "ok" / "listo" / "recibido" / "gracias" — case- and punctuation-
    insensitive, combinations count ("ok gracias"). A reply carrying any other
    word ("ok pero no funciona") is not a receipt keyword: the emergency
    conversation continues. Never acknowledges the case (see
    record_customer_receipt_if_ack).
    """
    words = [w.strip(_ACK_PUNCTUATION) for w in text.lower().split()]
    return bool(words) and all(w in ACK_WORDS for w in words)


def record_customer_receipt_if_ack(
    session: Session, conversation_id: int, text: str
) -> bool:
    """Record a customer ack-keyword as receipt evidence, never as acknowledgement.

    Deterministic hook called from the webhook ingest flow BEFORE the graph
    runs. No-op (False) unless the message is a pure ack keyword and the
    conversation has pending emergency cases (open + emergency + no team ack).
    Audited as `case.customer_receipt` without storing the message text and
    without writing `acknowledged_at`/`ack_by`. Returns True when recorded.
    """
    if not is_ack_message(text):
        return False
    from app.services.cases import pending_emergency_expr

    pending_cases = list(
        session.scalars(
            select(Case)
            .where(
                Case.conversation_id == conversation_id,
                pending_emergency_expr(),
            )
            .order_by(Case.id.desc())
        )
    )
    if not pending_cases:
        return False
    record_audit(
        session,
        actor="system",
        action="case.customer_receipt",
        entity="case",
        entity_id=str(pending_cases[0].id),
        after={
            "conversation_id": conversation_id,
            "pending_case_ids": [case.id for case in pending_cases],
            "source": "customer_reply",
            "ack_words": True,
        },
    )
    session.flush()
    return True


def acknowledge_case(session: Session, case: Case, actor: str) -> bool:
    """EM-4: atomically claim the first team acknowledgement on an emergency.

    Validates the actor, rejects cases not acknowledgeable by the team (closed,
    non-emergency, or already acknowledged by a team member), and performs one
    conditional UPDATE so concurrent callers keep the first identity/timestamp.
    A legacy `ack_by='customer_reply'` row may be claimed and overwritten with
    the team identity. Audited with action `case.acknowledged` only by the
    winner. Refreshes `case` so callers expose the current persisted state.
    The caller commits.
    """
    from app.services.cases import (
        CUSTOMER_REPLY_ACTOR,
        case_acknowledgeable_by_team,
        case_is_open_expr,
        validate_actor_identifier,
    )

    actor = validate_actor_identifier(actor)
    if not case_acknowledgeable_by_team(case):
        session.refresh(case)
        return False
    before = {
        "acknowledged_at": (
            case.acknowledged_at.isoformat() if case.acknowledged_at else None
        )
    }
    if case.ack_by is not None:
        before["ack_by"] = case.ack_by
    now = datetime.now(timezone.utc)
    result = session.execute(
        update(Case)
        .where(
            Case.id == case.id,
            Case.emergency.is_(True),
            case_is_open_expr(),
            or_(
                Case.acknowledged_at.is_(None),
                Case.ack_by == CUSTOMER_REPLY_ACTOR,
            ),
        )
        .values(acknowledged_at=now, ack_by=actor)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        session.refresh(case)
        return False
    record_audit(
        session,
        actor=actor,
        action="case.acknowledged",
        entity="case",
        entity_id=str(case.id),
        before=before,
        after={
            "acknowledged_at": now.isoformat(),
            "ack_by": actor,
            "channel": "panel",
        },
    )
    session.flush()
    session.refresh(case)
    return True


def send_pending_emergency_reminders(session: Session) -> int:
    """Reminder emails for unacked open emergencies: notified >15 min, max 2.

    Finds open emergency cases with a delivered notification (notified_at set),
    not acknowledged, older than REMINDER_DELAY_MINUTES, with fewer than
    MAX_REMINDERS reminders already sent; sends one reminder email each and
    increments reminder_count. Every reminder is audited (SH-5). Returns the
    number of reminders sent. Deterministic with seeded timestamps (UTC).
    """
    from app.services.cases import case_is_open_expr

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=REMINDER_DELAY_MINUTES)
    cases = session.scalars(
        select(Case).where(
            case_is_open_expr(),
            Case.emergency.is_(True),
            Case.notified_at.is_not(None),
            Case.acknowledged_at.is_(None),
            Case.notified_at <= cutoff,
            Case.reminder_count < MAX_REMINDERS,
        )
    ).all()
    if not cases:
        return 0
    # S4/T10: resolve the reminder email channel on its own so an own WhatsApp
    # row never blocks inheriting the emergency email recipients.
    email_recipients = [
        entry["value"]
        for entry in resolve_recipients(
            session, CATEGORY_EMERGENCY_REMINDERS, channel="email"
        )
    ]
    if not email_recipients:
        logger.warning("emergency reminders have no email recipients configured")
        return 0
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
        next_reminder = case.reminder_count + 1
        delivered_any = False
        for owner_email in email_recipients:
            try:
                send_email(session, owner_email, subject, body)
            except Exception as exc:
                logger.exception(
                    "emergency reminder email failed for case %s: %s", case.id, exc
                )
                _audit_notification(
                    session,
                    case,
                    action="notification.reminder_failed",
                    channel="email",
                    recipient=owner_email,
                    result={"error": str(exc)},
                )
                continue
            delivered_any = True
            _audit_notification(
                session,
                case,
                action="notification.reminder_sent",
                channel="email",
                recipient=owner_email,
                result={"reminder": next_reminder, "subject": subject},
            )
        if delivered_any:
            case.reminder_count = next_reminder
            sent += 1
    return sent
