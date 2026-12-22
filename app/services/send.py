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
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import HTTPException
from sqlalchemy import select, text

from app.config import get_settings
from app.db import SessionLocal, session_scope
from app.models import (
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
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
CUSTOMER_ARCHIVED_ERROR = "customer is archived; message not sent"
CUSTOMER_MERGED_ERROR = "customer was merged into another customer; message not sent"
MEDIA_PATH_MISSING_ERROR = "media message has no stored_path"
MEDIA_FILE_UNAVAILABLE_ERROR = "media file is missing or unreadable"
TEMPLATE_APPROVAL_MISMATCH_ERROR = (
    "stored template approval no longer matches the requested template; message not sent"
)


class _DeliveryAttemptSuperseded(Exception):
    """Internal signal: the media attempt was superseded before send_media."""


def _media_file_error(stored_path: str | None) -> str | None:
    """Return a local pre-I/O error for a missing/unreadable media file, else None."""
    if not stored_path:
        return MEDIA_PATH_MISSING_ERROR
    try:
        with Path(stored_path).open("rb"):
            pass
    except OSError:
        return MEDIA_FILE_UNAVAILABLE_ERROR
    return None


def _transport_delivery_status(exc: httpx.HTTPError) -> DeliveryStatus:
    """No request reached Meta for connect/pool/proxy failures: a confirmed failure."""
    if isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            httpx.ProxyError,
            httpx.UnsupportedProtocol,
        ),
    ):
        return DeliveryStatus.FAILED
    return DeliveryStatus.UNKNOWN


def _revalidate_claim(
    session,
    message: Message,
    conversation: Conversation | None,
    *,
    recipient: str | None,
    phone: str | None = None,
    template_name: str | None = None,
    params: list[str] | None = None,
    is_template: bool = False,
) -> tuple[str | None, str | None]:
    """Revalidate delivery preconditions under the Message -> Conversation locks.

    Returns `(error, effective_phone)`; a non-None error is a local rejection that must
    persist FAILED without calling the provider. No full phone number is ever placed in
    the returned error string.
    """
    if conversation is None:
        return "conversation not found", None
    if conversation.state != ConversationState.HUMAN:
        return "operator messages require human conversation", None
    customer = session.get(Customer, conversation.customer_id)
    if customer is not None:
        if customer.merged_into_customer_id is not None:
            return CUSTOMER_MERGED_ERROR, None
        if customer.archived_at is not None:
            return CUSTOMER_ARCHIVED_ERROR, None
    if not is_template:
        from app.services.conversations import latest_inbound_at, reply_window_rejection

        window_error = reply_window_rejection(latest_inbound_at(session, conversation.id))
        if window_error is not None:
            return window_error, None
    if recipient is not None:
        if conversation.wa_phone != recipient:
            return APPROVED_RECIPIENT_CHANGED_ERROR, None
        effective_phone = recipient
    elif phone is not None:
        effective_phone = phone
    else:
        effective_phone = conversation.wa_phone
    if effective_phone is None:
        return "conversation has no phone", None
    if message.recipient_phone is not None and message.recipient_phone != effective_phone:
        return APPROVED_RECIPIENT_CHANGED_ERROR, None
    if is_template:
        from app.services import conversations

        try:
            resolved = conversations.resolve_stored_template_retry(session, message)
        except conversations.ConversationValidationError as exc:
            return exc.detail, None
        if (
            resolved is None
            or resolved.name != template_name
            or resolved.params != params
        ):
            return TEMPLATE_APPROVAL_MISMATCH_ERROR, None
    elif message.msg_type != MessageType.TEXT:
        if not message.stored_path:
            return MEDIA_PATH_MISSING_ERROR, None
        if not message.meta_media_id:
            media_error = _media_file_error(message.stored_path)
            if media_error is not None:
                return media_error, None
    return None, effective_phone


LOCAL_REJECTION_CAUSES = {
    "conversation not found": "local precondition: conversation not found",
    "operator messages require human conversation": "local precondition: conversation not human",
    "customer reply window expired": "local precondition: reply window expired",
    CUSTOMER_ARCHIVED_ERROR: "local precondition: customer archived",
    CUSTOMER_MERGED_ERROR: "local precondition: customer merged",
    APPROVED_RECIPIENT_CHANGED_ERROR: "local precondition: recipient changed",
    "conversation has no phone": "local precondition: conversation phone missing",
    MEDIA_PATH_MISSING_ERROR: "local precondition: media unavailable",
    MEDIA_FILE_UNAVAILABLE_ERROR: "local precondition: media unavailable",
    TEMPLATE_APPROVAL_MISMATCH_ERROR: "local precondition: template approval mismatch",
}
LOCAL_REJECTION_DEFAULT_CAUSE = "local precondition rejected delivery"
TRANSPORT_FAILED_BEFORE_SEND_CAUSE = "Meta transport failed before delivery"
TRANSPORT_OUTCOME_UNKNOWN_CAUSE = "Meta transport outcome is unknown"


def _local_rejection_cause(error: str) -> str | None:
    """Audit cause for a local pre-send rejection, or None for a provider failure."""
    return LOCAL_REJECTION_CAUSES.get(error)


def _reject_claim_delivery(session, message: Message, error: str) -> None:
    """Persist a locally rejected claim; never reported as a Meta rejection."""
    message.delivery_status = DeliveryStatus.FAILED
    message.delivery_error = error[:2000]
    message.last_attempt_at = datetime.now(timezone.utc)
    _record_delivery_outcome_audit(
        session,
        message,
        DeliveryStatus.FAILED,
        message.delivery_error,
        cause=_local_rejection_cause(error) or LOCAL_REJECTION_DEFAULT_CAUSE,
    )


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


def _deliver_claimed_attempt(
    message_id: int,
    *,
    attempt: int,
    phone: str,
    msg_type: MessageType,
    text: str,
    stored_path: str | None,
    content_type: str | None,
    caption: str | None,
    filename: str | None,
    meta_media_id: str | None,
    on_finalized=None,
) -> Message | None:
    """Provider I/O and fenced finalization for an attempt already claimed and committed.

    No database transaction or row lock is held across the provider call; every write
    after it is fenced by `attempt`, and `on_finalized(session, row)` runs inside the
    same transaction that persists a newly finalized outcome.
    """
    customer_id = None
    accepted_reply = False
    finalized_message = None
    finalized_callback_done = False

    def notify_finalized(session, row):
        nonlocal finalized_callback_done
        if on_finalized is not None and not finalized_callback_done:
            on_finalized(session, row)
            finalized_callback_done = True

    try:
        if msg_type == MessageType.TEXT:
            wamid = send_text(phone, text)
        else:
            if not meta_media_id:
                media_error = _media_file_error(stored_path)
                if media_error is not None:
                    raise ValueError(media_error)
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
                if not stored_path:
                    raise ValueError(MEDIA_PATH_MISSING_ERROR)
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
            cause=_local_rejection_cause(str(exc)),
        )
    except httpx.HTTPError as exc:
        status = _transport_delivery_status(exc)
        error = (
            TRANSPORT_FAILED_BEFORE_SEND_CAUSE
            if status == DeliveryStatus.FAILED
            else TRANSPORT_OUTCOME_UNKNOWN_CAUSE
        )
        finalized_message = _finalize_delivery(
            message_id, status, error, attempt=attempt,
            on_finalized=notify_finalized,
            cause=error,
        )
        if status == DeliveryStatus.FAILED:
            logger.warning("Meta transport failed before delivery for outbound message %s", message_id)
        else:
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


def deliver_message(
    message_id: int,
    *,
    recipient: str | None = None,
    on_finalized=None,
) -> Message:
    """Claim one operator message, call Meta, and durably finalize its outcome.

    `recipient` is the phone approved for this send (assistant path). The provider call
    then uses exactly that value and never re-derives it from the conversation row, and a
    conversation phone that no longer equals it fails the delivery without calling Meta.
    Without `recipient` the legacy behavior re-reads `Conversation.wa_phone` (panel).

    A message whose payload stores a template is routed to `deliver_template_message`
    instead of sending its rendered text, so no caller can fall back to free text.

    The claim increments `delivery_attempts` inside the locked transaction; every
    finalization is fenced by that attempt generation so a late outcome from an older
    attempt can never overwrite a newer state or audit a stale result. The claim
    transaction commits before the provider call: no row lock or transaction is held
    across the network wait, and this is the only owner of the attempt.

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

    def notify_finalized(session, row):
        if on_finalized is not None:
            on_finalized(session, row)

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
        conversation = session.scalar(
            select(Conversation)
            .where(Conversation.id == message.conversation_id)
            .with_for_update()
        )
        error, effective_phone = _revalidate_claim(
            session,
            message,
            conversation,
            recipient=recipient,
        )
        if error is not None:
            _reject_claim_delivery(session, message, error)
            notify_finalized(session, message)
            return message
        phone = effective_phone
        message.delivery_status = DeliveryStatus.SENDING
        message.delivery_attempts += 1
        message.last_attempt_at = datetime.now(timezone.utc)
        attempt = message.delivery_attempts
        if message.recipient_phone is None:
            message.recipient_phone = phone
        msg_type = message.msg_type
        text = message.text or ""
        stored_path = message.stored_path
        content_type = message.content_type
        caption = message.caption
        filename = message.filename
        meta_media_id = message.meta_media_id

    return _deliver_claimed_attempt(
        message_id,
        attempt=attempt,
        phone=phone,
        msg_type=msg_type,
        text=text,
        stored_path=stored_path,
        content_type=content_type,
        caption=caption,
        filename=filename,
        meta_media_id=meta_media_id,
        on_finalized=notify_finalized,
    )


@dataclass(frozen=True)
class RetryDeliveryResult:
    """One retry request: a replay of a recorded outcome, or a newly delivered attempt."""

    message: Message
    created: bool
    outcome: dict | None = None


def retry_request_lock_key(*, actor_id: int, request_id: str) -> str:
    """Advisory-lock key for one actor's retry idempotency scope."""
    return f"message-retry:{actor_id}:{request_id}"


def _acquire_retry_request_lock(session, *, actor_id: int, request_id: str) -> None:
    """Serialize retry claims of one actor and request_id before any row lock.

    The lock is transaction-scoped: it is released when the claim transaction commits,
    before the provider call, and never spans the external I/O.
    """
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": retry_request_lock_key(actor_id=actor_id, request_id=request_id)},
    )


def _record_retry_outcome_if_current(
    conversations, session, row, *, attempt: int, request_id: str, actor_username: str
) -> None:
    """Record this retry's outcome only for the attempt generation it claimed.

    A stale or superseded attempt is fenced out of the row, but the delivery callback
    still reports the live row once; attributing a newer attempt's state to an older
    request_id would make its replay return a result it never produced.
    """
    if row.delivery_attempts != attempt:
        return
    conversations.record_retry_outcome(
        session, row, request_id, actor=actor_username
    )


def deliver_retry_message(
    message_id: int,
    *,
    conversation_id: int,
    request_id: str,
    actor_id: int,
    expected_status: str = "failed",
    consumer: str = "panel",
    recipient: str | None = None,
    precondition_check=None,
    session=None,
) -> RetryDeliveryResult:
    """Retry one failed outbound message through the single delivery owner.

    Idempotency scope is `(actor, retry operation, request_id)`: the transaction-scoped
    advisory lock is taken first, before any row lock, then the Message row (and, for a
    fresh claim, the Conversation row) in the existing Message -> Conversation order.
    Deduplication, authorization, eligibility, attempt increment, recipient capture and the
    `message.retry_requested` audit commit together in the same transaction that commits
    `SENDING`, and the provider I/O runs immediately after that commit with the values
    captured under the lock. There is no intermediate commit that leaves the row `SENDING`
    before delivery takes control of the attempt.

    With `session` the claim runs in and commits that caller session, so pending caller
    writes and row locks are visible to validation and no independent transaction splits
    the caller's work; without it a short claim transaction of its own is used. Either way
    the claim commits before the provider call and no lock spans the external I/O.

    A replay of an already claimed request_id returns the outcome recorded by the original
    operation (`created=False`) after checking the actor's current authorization to read
    it; it never re-sends, never adds an audit and never re-checks temporal eligibility.
    Every other refusal raises `RetryRejectedError` with the canonical domain code.
    """
    from app.services import conversations

    @contextmanager
    def _claim_transaction():
        if session is not None:
            yield session
            return
        with session_scope() as own_session:
            yield own_session

    caller_session = session
    with _claim_transaction() as session:
        _acquire_retry_request_lock(session, actor_id=actor_id, request_id=request_id)
        actor = session.get(User, actor_id)
        role = getattr(getattr(actor, "role", None), "value", getattr(actor, "role", None))
        if actor is None or not actor.active or role not in {"admin", "operador"}:
            raise HTTPException(status_code=403, detail="panel role required")
        actor_username = actor.username
        message = _locked_message(session, message_id)
        if (
            message is None
            or message.conversation_id != conversation_id
            or message.direction != MessageDirection.OUTBOUND
        ):
            raise HTTPException(status_code=404, detail="message not found")

        prior = conversations.retry_requested_audits(session, request_id, actor=actor_username)
        if any(entry.entity_id != str(message.id) for entry in prior):
            raise conversations.RetryRejectedError("request_id_reused")
        if prior:
            has_outcome, recorded = conversations.recorded_retry_outcome(
                session,
                message.id,
                request_id,
                conversation_id=message.conversation_id,
                actor=actor_username,
            )
            if has_outcome and recorded is not None:
                return RetryDeliveryResult(message=message, created=False, outcome=recorded)
            if message.delivery_status in (DeliveryStatus.SENDING, DeliveryStatus.PENDING):
                raise conversations.RetryRejectedError("message_in_progress")
            if message.delivery_status == DeliveryStatus.UNKNOWN:
                raise conversations.RetryRejectedError("message_outcome_unknown")
            raise conversations.RetryRejectedError("retry_outcome_unavailable")

        if expected_status != "failed":
            raise conversations.RetryRejectedError("expected_status_mismatch")

        conversation = session.scalar(
            select(Conversation)
            .where(Conversation.id == conversation_id)
            .with_for_update()
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="conversation not found")
        if precondition_check is not None:
            precondition_check(session, conversation, message)
        verdict = conversations.retry_eligibility_for_message(
            session, message, conversation, consumer=consumer
        )
        if not verdict.eligible:
            raise conversations.RetryRejectedError(verdict.code)
        if recipient is not None and recipient != conversation.wa_phone:
            raise conversations.RetryRejectedError("recipient_changed")

        approved_phone = recipient if recipient is not None else conversation.wa_phone
        # D2: a retry never backfills or overwrites the original recipient. Eligibility
        # already refused an unknown or changed original recipient, so recipient_phone is
        # left exactly as recorded by the attempt that first captured it.
        message.delivery_status = DeliveryStatus.SENDING
        message.delivery_attempts = (message.delivery_attempts or 0) + 1
        message.last_attempt_at = datetime.now(timezone.utc)
        conversations.record_retry_requested(session, message, actor_username, request_id)
        attempt = message.delivery_attempts
        msg_type = message.msg_type
        text = message.text or ""
        stored_path = message.stored_path
        content_type = message.content_type
        caption = message.caption
        filename = message.filename
        meta_media_id = message.meta_media_id
    if caller_session is not None:
        # Commit the caller's claim transaction (and its pending writes) before provider I/O.
        caller_session.commit()

    delivered = _deliver_claimed_attempt(
        message_id,
        attempt=attempt,
        phone=approved_phone,
        msg_type=msg_type,
        text=text,
        stored_path=stored_path,
        content_type=content_type,
        caption=caption,
        filename=filename,
        meta_media_id=meta_media_id,
        on_finalized=lambda outcome_session, row: _record_retry_outcome_if_current(
            conversations,
            outcome_session,
            row,
            attempt=attempt,
            request_id=request_id,
            actor_username=actor_username,
        ),
    )
    return RetryDeliveryResult(message=delivered, created=True)


def _finalize_delivery(
    message_id: int,
    status: DeliveryStatus,
    error: str,
    *,
    attempt: int,
    on_finalized=None,
    cause: str | None = None,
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
        audit_cause = cause or (
            "Meta rejected delivery"
            if status == DeliveryStatus.FAILED
            else "Meta transport outcome is unknown"
        )
        _record_delivery_outcome_audit(
            session, row, status, row.delivery_error, cause=audit_cause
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
    before Meta is called, mirroring `deliver_message`. The claim revalidates
    the stored template approval (name and params) before any provider call.
    """
    finalized_callback_done = False
    finalized_message = None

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
        conversation = session.scalar(
            select(Conversation)
            .where(Conversation.id == message.conversation_id)
            .with_for_update()
        )
        error, effective_phone = _revalidate_claim(
            session,
            message,
            conversation,
            recipient=recipient,
            phone=phone,
            template_name=template_name,
            params=params,
            is_template=True,
        )
        if error is not None:
            _reject_claim_delivery(session, message, error)
            notify_finalized(session, message)
            return message
        phone = effective_phone
        message.delivery_status = DeliveryStatus.SENDING
        message.delivery_attempts += 1
        message.last_attempt_at = datetime.now(timezone.utc)
        attempt = message.delivery_attempts
        if message.recipient_phone is None:
            message.recipient_phone = phone
    try:
        from app.services import notify

        wamid = notify.send_template(phone, params, template_name=template_name)
    except httpx.HTTPStatusError as exc:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.FAILED, str(exc), attempt=attempt,
            on_finalized=notify_finalized, cause="template",
        )
    except ValueError as exc:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.FAILED, str(exc), attempt=attempt,
            on_finalized=notify_finalized, cause="template",
        )
    except httpx.HTTPError as exc:
        status = _transport_delivery_status(exc)
        error = (
            "Meta transport failed before delivery"
            if status == DeliveryStatus.FAILED
            else "Meta transport outcome is unknown"
        )
        finalized_message = _finalize_delivery(
            message_id, status, error,
            attempt=attempt, on_finalized=notify_finalized, cause="template",
        )
        if status == DeliveryStatus.FAILED:
            logger.warning(
                "Meta transport failed before delivery for outbound template message %s",
                message_id,
            )
        else:
            logger.warning(
                "Meta transport outcome is unknown for outbound template message %s",
                message_id,
            )
    except Exception:
        finalized_message = _finalize_delivery(
            message_id, DeliveryStatus.UNKNOWN, "Meta response outcome is unknown",
            attempt=attempt, on_finalized=notify_finalized, cause="template",
        )
        logger.exception("Meta response outcome is unknown for outbound template message %s", message_id)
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
                row.last_attempt_at = datetime.now(timezone.utc)
                _record_delivery_outcome_audit(
                    session,
                    row,
                    DeliveryStatus.SENT,
                    None,
                    cause="template",
                )
                notify_finalized(session, row)
                finalized_message = row
    if finalized_message is not None:
        return finalized_message
    with session_scope() as session:
        row = _locked_message(session, message_id)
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
