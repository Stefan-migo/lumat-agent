"""Meta Cloud API outbound send (design: app/services/send.py; SS-4 basis).

`send_text` POSTs one WhatsApp text message and returns the Meta wamid.
`deliver_outbound` sends the pending outbound message rows of a conversation
and records `cost_meta` on each row using the service-message unit cost from
settings (`meta_pricing.service_message_cost` — SS-4: Meta service-message
pricing effective 2026-10-01; the default is a reference placeholder verified
at activation).

All requests go through httpx; tests intercept them with respx (no real Meta
calls — the token comes from env, SH-2).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal, session_scope
from app.models import (
    Conversation,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
)
from app.services.audit import record_audit
from app.services.settings import get_setting

logger = logging.getLogger(__name__)

META_API_VERSION = "v20.0"
META_SEND_URL = "https://graph.facebook.com/{version}/{phone_number_id}/messages"
META_MEDIA_URL = "https://graph.facebook.com/{version}/{phone_number_id}/media"
SEND_TIMEOUT_SECONDS = 30.0

# SS-4 reference unit cost per service message (USD), used when settings do
# not define `meta_pricing.service_message_cost`. Verify at activation.
DEFAULT_META_COST = 0.01


def send_text(phone_e164: str, text: str) -> str:
    """Send one WhatsApp text message; returns the Meta wamid.

    Raises httpx.HTTPStatusError on a Meta error (caller decides retry).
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
            "type": "text",
            "text": {"body": text},
        },
        timeout=SEND_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()["messages"][0]["id"]


def upload_media(path: Path, content_type: str) -> str:
    """Upload one media file to WhatsApp and return Meta's media id."""
    settings = get_settings()
    with path.open("rb") as media_file:
        response = httpx.post(
            META_MEDIA_URL.format(version=META_API_VERSION, phone_number_id=settings.meta_phone_number_id),
            headers={"Authorization": f"Bearer {settings.meta_access_token}"},
            data={"messaging_product": "whatsapp", "type": content_type},
            files={"file": (path.name, media_file, content_type)},
            timeout=SEND_TIMEOUT_SECONDS,
        )
    response.raise_for_status()
    return response.json()["id"]


def send_media(phone_e164: str, media_id: str, msg_type: str, caption: str | None, filename: str | None = None) -> str:
    """Send a previously uploaded WhatsApp media id; return its wamid."""
    settings = get_settings()
    media = {"id": media_id}
    if caption and msg_type != "audio":
        media["caption"] = caption
    if msg_type == "document" and filename:
        media["filename"] = filename
    response = httpx.post(
        META_SEND_URL.format(version=META_API_VERSION, phone_number_id=settings.meta_phone_number_id),
        headers={"Authorization": f"Bearer {settings.meta_access_token}"},
        json={"messaging_product": "whatsapp", "to": phone_e164, "type": msg_type, msg_type: media},
        timeout=SEND_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    return response.json()["messages"][0]["id"]


APPROVED_RECIPIENT_CHANGED_ERROR = (
    "approved recipient no longer matches the conversation phone; message not sent"
)


class _DeliveryAttemptSuperseded(Exception):
    """Internal signal: the media attempt was superseded before send_media."""


def _record_delivery_outcome_audit(
    session,
    row: Message,
    status: DeliveryStatus,
    error: str | None,
    *,
    cause: str,
) -> None:
    actor = session.scalar(select(User.username).where(User.id == row.author_id))
    after = {
        "conversation_id": row.conversation_id,
        "request_id": row.request_id,
        "status": status.value,
        "error": error,
        "cause": cause,
    }
    if status == DeliveryStatus.SENT:
        after["wamid"] = row.wamid
    record_audit(
        session,
        actor=actor or "system",
        action=f"message.delivery_{status.value}",
        entity="message",
        entity_id=str(row.id),
        after=after,
    )


def _locked_message(session, message_id: int) -> Message | None:
    return session.scalar(
        select(Message)
        .where(Message.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def deliver_message(message_id: int, *, recipient: str | None = None, on_finalized=None) -> Message:
    """Claim one operator message, call Meta, and durably finalize its outcome.

    `recipient` is the phone approved for this send (assistant path). The provider call
    then uses exactly that value and never re-derives it from the conversation row, and a
    conversation phone that no longer equals it fails the delivery without calling Meta.
    Without `recipient` the legacy behavior re-reads `Conversation.wa_phone` (panel).

    A message whose payload stores a template is routed to `deliver_template_message`
    instead of sending its rendered text, so no caller can fall back to free text.

    The claim increments `delivery_attempts` inside the locked transaction; every
    finalization is fenced by that attempt generation so a late outcome from an older
    attempt can never overwrite a newer state or audit a stale result.

    `on_finalized(session, row)` runs inside the same transaction that persists a newly
    finalized outcome (payload recipient rejection, SENT, FAILED or UNKNOWN), so a caller's
    recorded result commits atomically with it and is never missing after a persisted outcome.
    """
    template_delivery = None
    with SessionLocal() as session:
        earlier = session.get(Message, message_id)
        if earlier is not None and isinstance(earlier.payload, dict) and "template" in earlier.payload:
            from app.services import conversations

            try:
                resolved = conversations.resolve_stored_template_retry(session, earlier)
            except conversations.ConversationValidationError as exc:
                raise ValueError(exc.detail) from exc
            template_delivery = (resolved.params, resolved.name)
    if template_delivery is not None:
        params, template_name = template_delivery
        return deliver_template_message(
            message_id,
            phone=recipient,
            params=params,
            template_name=template_name,
            recipient=recipient,
            on_finalized=on_finalized,
        )
    customer_id = None
    accepted_reply = False
    finalized_message = None
    finalized_callback_done = False

    def notify_finalized(session, row):
        nonlocal finalized_callback_done
        if on_finalized is not None and not finalized_callback_done:
            on_finalized(session, row)
            finalized_callback_done = True

    with session_scope() as session:
        message = _locked_message(session, message_id)
        if message is None:
            raise ValueError("message not found")
        if message.delivery_status == DeliveryStatus.SENT:
            notify_finalized(session, message)
            return message
        if message.delivery_status in (DeliveryStatus.SENDING, DeliveryStatus.UNKNOWN):
            notify_finalized(session, message)
            return message
        phone = session.scalar(
            select(Conversation.wa_phone).where(Conversation.id == message.conversation_id)
        )
        if recipient is not None and phone != recipient:
            # Detection and rejection persistence share the claim transaction and its row
            # lock: no provider call, no attempt increment, and no intermediate state.
            message.delivery_status = DeliveryStatus.FAILED
            message.delivery_error = APPROVED_RECIPIENT_CHANGED_ERROR[:2000]
            _record_delivery_outcome_audit(
                session,
                message,
                DeliveryStatus.FAILED,
                message.delivery_error,
                cause="Meta rejected delivery",
            )
            notify_finalized(session, message)
            return message
        message.delivery_status = DeliveryStatus.SENDING
        message.delivery_attempts += 1
        message.last_attempt_at = datetime.now(timezone.utc)
        attempt = message.delivery_attempts
        if recipient is not None:
            phone = recipient
        if message.recipient_phone is None:
            message.recipient_phone = phone
        msg_type = message.msg_type
        text = message.text or ""
        stored_path = message.stored_path
        content_type = message.content_type
        caption = message.caption
        filename = message.filename
        meta_media_id = message.meta_media_id

    try:
        if msg_type == MessageType.TEXT:
            wamid = send_text(phone, text)
        else:
            if not stored_path:
                raise ValueError("media message has no stored_path")
            if not meta_media_id:
                media_id = upload_media(Path(stored_path), content_type or "application/octet-stream")
                stale = False
                with session_scope() as session:
                    row = _locked_message(session, message_id)
                    if (
                        row is None
                        or row.delivery_status != DeliveryStatus.SENDING
                        or row.delivery_attempts != attempt
                    ):
                        stale = True
                    else:
                        row.meta_media_id = media_id
                if stale:
                    raise _DeliveryAttemptSuperseded
            else:
                media_id = meta_media_id
            wamid = send_media(phone, media_id, msg_type.value, caption, filename)
    except _DeliveryAttemptSuperseded:
        with session_scope() as session:
            row = _locked_message(session, message_id)
            if row is not None:
                notify_finalized(session, row)
            return row
    except httpx.HTTPStatusError as exc:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.FAILED, str(exc), attempt=attempt,
            on_finalized=notify_finalized,
        )
    except ValueError as exc:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.FAILED, str(exc), attempt=attempt,
            on_finalized=notify_finalized,
        )
    except httpx.HTTPError as exc:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.UNKNOWN, "Meta transport outcome is unknown", attempt=attempt,
            on_finalized=notify_finalized,
        )
        logger.warning("Meta transport outcome is unknown for outbound message %s", message_id)
    except Exception:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.UNKNOWN, "Meta response outcome is unknown", attempt=attempt,
            on_finalized=notify_finalized,
        )
        logger.exception("Meta response outcome is unknown for outbound message %s", message_id)
    else:
        with session_scope() as session:
            row = _locked_message(session, message_id)
            if (
                row is not None
                and row.delivery_status == DeliveryStatus.SENDING
                and row.delivery_attempts == attempt
            ):
                row.delivery_status = DeliveryStatus.SENT
                row.wamid = wamid
                row.delivery_error = None
                row.delivered_at = datetime.now(timezone.utc)
                row.cost_meta = meta_message_cost(session)
                conversation = session.get(Conversation, row.conversation_id)
                customer_id = conversation.customer_id if conversation is not None else None
                accepted_reply = row.direction == MessageDirection.OUTBOUND and row.msg_type == MessageType.TEXT
                _record_delivery_outcome_audit(
                    session,
                    row,
                    DeliveryStatus.SENT,
                    None,
                    cause="Meta delivery succeeded",
                )
                notify_finalized(session, row)
                finalized_message = row
    # Recalculate only after Meta acceptance and durable delivery recording. This is
    # a separate short transaction after the network call; ingest never sends here.
    if accepted_reply and customer_id is not None:
        with session_scope() as session:
            from app.services.customers import lock_customer, recalculate_customer_state
            # Lock the Customer row (global order Customer -> Case -> User; no Case
            # lock is taken here) after provider I/O, so the derivation reads facts
            # and writes the derived state atomically with respect to concurrent F2
            # writers (close/create/book/reopen/merge); stale state cannot overwrite
            # a newer committed state or leave a closed customer with open work.
            customer = lock_customer(session, customer_id)
            if customer is not None:
                recalculate_customer_state(session, customer, actor="system")
    if finalized_message is not None:
        return finalized_message
    with session_scope() as session:
        row = _locked_message(session, message_id)
        if row is not None:
            notify_finalized(session, row)
        return row


def _finalize_delivery(
    message_id: int, status: DeliveryStatus, error: str, *, attempt: int, on_finalized=None
) -> Message | None:
    """Finalize the claimed delivery only if `attempt` is still the current generation."""
    with session_scope() as session:
        row = _locked_message(session, message_id)
        if (
            row is None
            or row.delivery_status != DeliveryStatus.SENDING
            or row.delivery_attempts != attempt
        ):
            return None
        row.delivery_status = status
        row.delivery_error = error[:2000]
        if status == DeliveryStatus.FAILED:
            # Meta 131053 rejects the send for an uploaded media id it will never process.
            row.meta_media_id = None
        cause = (
            "Meta rejected delivery"
            if status == DeliveryStatus.FAILED
            else "Meta transport outcome is unknown"
        )
        _record_delivery_outcome_audit(
            session, row, status, row.delivery_error, cause=cause
        )
        if on_finalized is not None:
            on_finalized(session, row)
        return row


def deliver_template_message(
    message_id: int,
    *,
    phone: str | None = None,
    params: list[str],
    template_name: str,
    recipient: str | None = None,
    on_finalized=None,
) -> Message:
    """Deliver one persisted operator template row and record its outcome.

    The caller commits the pending row before this runs. The claim transaction
    releases the row lock before the provider I/O; success and failure are
    finalized in their own short transactions with the template audit cause.
    With `recipient` the approved phone is checked against the conversation
    before Meta is called, mirroring `deliver_message`.
    """
    finalized_callback_done = False

    def notify_finalized(session, row):
        nonlocal finalized_callback_done
        if on_finalized is not None and not finalized_callback_done:
            on_finalized(session, row)
            finalized_callback_done = True

    with session_scope() as session:
        message = _locked_message(session, message_id)
        if message is None:
            raise ValueError("message not found")
        if message.delivery_status == DeliveryStatus.SENT:
            notify_finalized(session, message)
            return message
        if message.delivery_status in (DeliveryStatus.SENDING, DeliveryStatus.UNKNOWN):
            notify_finalized(session, message)
            return message
        if recipient is not None:
            conversation_phone = session.scalar(
                select(Conversation.wa_phone).where(Conversation.id == message.conversation_id)
            )
            if conversation_phone != recipient:
                message.delivery_status = DeliveryStatus.FAILED
                message.delivery_error = APPROVED_RECIPIENT_CHANGED_ERROR[:2000]
                _record_delivery_outcome_audit(
                    session,
                    message,
                    DeliveryStatus.FAILED,
                    message.delivery_error,
                    cause="Meta rejected delivery",
                )
                notify_finalized(session, message)
                return message
            phone = recipient
        elif phone is None:
            phone = session.scalar(
                select(Conversation.wa_phone).where(Conversation.id == message.conversation_id)
            )
            if phone is None:
                raise ValueError("conversation not found")
        message.delivery_status = DeliveryStatus.SENDING
        message.delivery_attempts += 1
        message.last_attempt_at = datetime.now(timezone.utc)
        attempt = message.delivery_attempts
        if message.recipient_phone is None:
            message.recipient_phone = phone
    try:
        from app.services import notify

        wamid = notify.send_template(phone, params, template_name=template_name)
    except Exception as exc:
        error = str(exc)[:2000]
        with session_scope() as session:
            row = _locked_message(session, message_id)
            if (
                row is None
                or row.delivery_status != DeliveryStatus.SENDING
                or row.delivery_attempts != attempt
            ):
                if row is not None:
                    notify_finalized(session, row)
                return row
            row.delivery_status = DeliveryStatus.FAILED
            row.delivery_error = error
            row.last_attempt_at = datetime.now(timezone.utc)
            _record_delivery_outcome_audit(
                session,
                row,
                DeliveryStatus.FAILED,
                error,
                cause="template",
            )
            notify_finalized(session, row)
            return row
    with session_scope() as session:
        row = _locked_message(session, message_id)
        if (
            row is not None
            and row.delivery_status == DeliveryStatus.SENDING
            and row.delivery_attempts == attempt
        ):
            row.delivery_status = DeliveryStatus.SENT
            row.wamid = wamid
            row.delivery_error = None
            row.delivered_at = datetime.now(timezone.utc)
            row.last_attempt_at = datetime.now(timezone.utc)
            _record_delivery_outcome_audit(
                session,
                row,
                DeliveryStatus.SENT,
                None,
                cause="template",
            )
            notify_finalized(session, row)
            return row
        if row is not None:
            notify_finalized(session, row)
        return row


def meta_message_cost(session) -> float:
    """Service-message unit cost from settings (SS-4), default reference.

    T4.5 consolidation (T4.1.1 ponytail debt): reads through the settings
    service (`get_setting`) instead of touching the `settings` row directly
    — one settings read path for the whole codebase. A stored pricing dict
    without `service_message_cost` (or any non-dict value) falls back to the
    reference default; the effective-2026-10-01 price is verified at
    activation.
    """
    pricing = get_setting(
        session, "meta_pricing", default={"service_message_cost": DEFAULT_META_COST}
    )
    if isinstance(pricing, dict):
        unit = pricing.get("service_message_cost")
        if unit is not None:
            return float(unit)
    return DEFAULT_META_COST


def deliver_outbound(session, conversation_id: int) -> int:
    """Send pending outbound rows of a conversation; record wamid + cost_meta.

    Only rows without a wamid are sent (already-delivered rows are skipped, so
    a retry never double-sends). The recipient is the conversation wa_phone.
    """
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        return 0
    rows = session.scalars(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.direction == MessageDirection.OUTBOUND,
            Message.wamid.is_(None),
            Message.status == MessageStatus.PROCESSED,
            Message.request_id.is_(None),
            Message.delivery_status.is_(None),
        )
    ).all()
    unit = meta_message_cost(session)
    sent = 0
    for row in rows:
        if row.msg_type != MessageType.TEXT:
            # The legacy sweep has no durable two-step media claim; fail closed
            # rather than silently delivering the media row as empty text.
            continue
        if row.recipient_phone is None:
            row.recipient_phone = conversation.wa_phone
        wamid = send_text(conversation.wa_phone, row.text or "")
        row.wamid = wamid
        row.cost_meta = unit
        row.delivered_at = datetime.now(timezone.utc)
        sent += 1
    if sent:
        session.flush()
        from app.services.customers import lock_customer, recalculate_customer_state
        # Provider I/O for every pending row is already complete above. Lock the
        # Customer row before deriving state, in the caller's transaction, so the
        # recalculation serializes with concurrent F2 writers (global lock order
        # Customer -> Case -> User; no Case lock here) and commits atomically with
        # the delivered rows recorded just above.
        customer = lock_customer(session, conversation.customer_id)
        if customer is not None:
            recalculate_customer_state(session, customer, actor="system")
    return sent


def deliver_all_pending() -> int:
    """Send every pending outbound message across conversations (sweep path)."""
    sent = 0
    with session_scope() as session:
        conversation_ids = session.scalars(
            select(Message.conversation_id)
            .where(
                Message.direction == MessageDirection.OUTBOUND,
                Message.wamid.is_(None),
                Message.status == MessageStatus.PROCESSED,
                Message.request_id.is_(None),
                Message.delivery_status.is_(None),
            )
            .distinct()
        ).all()
        for conversation_id in conversation_ids:
            sent += deliver_outbound(session, conversation_id)
    return sent
