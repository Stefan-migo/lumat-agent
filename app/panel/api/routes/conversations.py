"""Panel JSON API conversations (B3/T3.1; PDW-API, PDW-API-3, D4).

Thin JSON wrapper over the read-only conversation thread (same data the
Jinja route renders — AP-4/HH-1): one conversation + its messages in
chronological order (`created_at`, then `id` for same-timestamp ties), with
`media_url` files exposed as plain URLs so the SPA renders them as links
(PDW-TST-3 pattern). Read-only by design (H1: no reply-from-panel, HH-5).

Errors are JSON {"detail": ...} (PDW-API-3): 401 from the JSON-401 dep (D4,
PDW-AUTH-1), 404 for a missing conversation. No redirects, no CORS (D1).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import and_, case as sql_case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.errors import CodedDomainError, ErrorCode
from app.models import Case, Conversation, ConversationState, Customer, DeliveryStatus, Message, MessageDirection, User
from app.config import get_settings
from app.panel.api.deps import require_operator_json
from app.panel.api.serializers import (
    to_active_conversation_dict,
    to_conversation_dict,
    to_message_dict,
    to_pending_emergency_dict,
)
from app.panel.deps import get_db
from app.services.conversations import (
    RetryRejectedError,
    assign,
    change_state,
    delivery_outcome_http_error,
    list_operator_templates,
    reply_window,
    retry_eligibility_for_message,
    retry_rejection_http_error,
    send_operator_media,
    send_operator_message,
    send_operator_template,
)
from app.services.send import deliver_message, deliver_retry_message
from app.webhook.ingest import _safe_filename
from app.services.cases import (
    case_is_open_expr,
    not_simulated_expr,
    pending_emergency_expr,
)
router = APIRouter(tags=["panel-api-conversations"])

_INLINE_MEDIA_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "video/mp4",
    "video/3gpp",
    "audio/ogg",
    "audio/mpeg",
    "audio/mp4",
    "audio/aac",
    "audio/amr",
}


class StateCommand(BaseModel):
    state: ConversationState
    expected_version: int = Field(ge=0)
    request_id: str = Field(min_length=1)


class AssignmentCommand(BaseModel):
    responsible_id: int | None
    expected_version: int = Field(ge=0)
    request_id: str = Field(min_length=1)


class MessageCommand(BaseModel):
    text: str
    request_id: str = Field(min_length=1)


class TemplateMessageCommand(BaseModel):
    event: str
    variables: dict[str, str]
    request_id: str = Field(min_length=1)


class RetryCommand(BaseModel):
    request_id: str = Field(min_length=1)
    expected_status: str


def _conversation_or_404(session: Session, conversation_id: int) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    return conversation


def _retry_http_error(exc: RetryRejectedError) -> HTTPException:
    """Structured HTTP error for a retry domain rejection (D4)."""
    return retry_rejection_http_error(exc)


def _message_response(message: Message) -> dict:
    """Map one delivery outcome to the approved panel HTTP contract (D4)."""
    error = delivery_outcome_http_error(message.delivery_status)
    if error is not None:
        raise error
    return {"ok": True, "message": to_message_dict(message)}


def _retry_projection(session: Session, conversation: Conversation, message: Message):
    if message.direction != MessageDirection.OUTBOUND:
        return None
    return retry_eligibility_for_message(
        session, message, conversation, consumer="panel"
    )


def _redacted_locked_conversation(payload: dict) -> dict:
    """Keep only what the mandatory acknowledgement gate needs (R1-001).

    Before the team acknowledges a pending emergency, the detail endpoint must not
    expose conversational content or captured data; the gate only renders the
    customer name and the pending-emergency motive (served by
    `pending_emergencies`). The payload keeps its keys with restricted values so
    existing consumers stay type-compatible.
    """
    customer = payload.get("customer")
    return {
        **payload,
        "summary": None,
        "captured_data": None,
        "wa_phone": None,
        "customer": (
            {"id": customer.get("id"), "name": customer.get("name")}
            if isinstance(customer, dict)
            else None
        ),
    }


def _conversation_payload(session: Session, conversation: Conversation) -> dict:
    window = reply_window(session, conversation)
    delivery_summary = {status.value: 0 for status in DeliveryStatus}
    for status in session.scalars(
        select(Message.delivery_status).where(
            Message.conversation_id == conversation.id,
            Message.direction == MessageDirection.OUTBOUND,
            Message.delivery_status.is_not(None),
        )
    ):
        delivery_summary[status.value] += 1
    return to_conversation_dict(
        conversation,
        customer=session.get(Customer, conversation.customer_id),
        case=_selected_case(session, conversation.id),
        latest_inbound_at=window["latest_inbound_at"],
        reply_window_open=window["open"],
        delivery_summary=delivery_summary,
        reply_window_expires_at=window["expires_at"],
    )


def _ranked_case_ids():
    priority = sql_case(
        (pending_emergency_expr(Case), 0),
        (
            and_(
                case_is_open_expr(Case),
                Case.acknowledged_at.is_(None),
            ),
            1,
        ),
        else_=2,
    )
    return select(
        Case.id.label("case_id"),
        Case.conversation_id.label("conversation_id"),
        func.row_number().over(
            partition_by=Case.conversation_id,
            order_by=(priority, Case.created_at.desc(), Case.id.desc()),
        ).label("case_rank"),
    ).where(not_simulated_expr(Case)).subquery("ranked_cases")


def _selected_case(session: Session, conversation_id: int) -> Case | None:
    ranked = _ranked_case_ids()
    return session.scalar(
        select(Case)
        .join(ranked, ranked.c.case_id == Case.id)
        .where(ranked.c.case_rank == 1, Case.conversation_id == conversation_id)
    )


def _queue_base(
    session: Session,
    *,
    q: str | None,
    state: ConversationState | None,
    responsible_id: int | None,
    exclude_closed: bool = False,
    emergency: bool = False,
    has_case: bool = False,
):
    ranked = _ranked_case_ids()
    selected_case = aliased(Case)
    pending_emergency = pending_emergency_expr(selected_case)
    query = (
        select(
            Conversation,
            Customer,
            selected_case,
            selected_case.id.label("selected_case_id"),
            pending_emergency.label("selected_case_pending_emergency"),
        )
        .join(Customer, Customer.id == Conversation.customer_id)
        .outerjoin(
            ranked,
            and_(ranked.c.case_rank == 1, ranked.c.conversation_id == Conversation.id),
        )
        .outerjoin(selected_case, selected_case.id == ranked.c.case_id)
    )
    # The ranked subquery is joined through the case primary key so each
    # conversation contributes at most one row, without per-row case queries.
    filters = [not_simulated_expr(Conversation)]
    if state is not None:
        filters.append(Conversation.state == state)
    if exclude_closed:
        filters.append(Conversation.state != ConversationState.CLOSED)
    if emergency:
        filters.append(pending_emergency)
    if has_case:
        filters.append(selected_case.id.is_not(None))
    if responsible_id is not None:
        filters.append(Conversation.responsible_id == responsible_id)
    if q:
        term = f"%{q}%"
        filters.append(or_(Customer.name.ilike(term), Customer.phone_e164.ilike(term), Conversation.summary.ilike(term)))
    return query.where(*filters)


def _queue_counts(session: Session, base) -> dict[str, int]:
    filtered = base.subquery()
    row = session.execute(
        select(
            func.count().filter(filtered.c.state != ConversationState.CLOSED).label("all"),
            func.count().filter(filtered.c.state == ConversationState.HUMAN).label("human"),
            func.count().filter(filtered.c.selected_case_pending_emergency.is_(True)).label("emergency"),
            func.count().filter(filtered.c.state != ConversationState.CLOSED, filtered.c.selected_case_id.is_not(None)).label("case"),
            func.count().filter(filtered.c.state == ConversationState.CLOSED).label("closed"),
        ).select_from(filtered)
    ).one()
    return {key: int(getattr(row, key)) for key in ("all", "human", "emergency", "case", "closed")}


def _queue_response(
    session: Session,
    *,
    q: str | None = None,
    state: ConversationState | None = None,
    responsible_id: int | None = None,
    exclude_closed: bool = False,
    emergency: bool = False,
    has_case: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    limit = min(max(limit, 1), 100)
    counts_base = _queue_base(session, q=q, state=None, responsible_id=responsible_id)
    base = _queue_base(
        session, q=q, state=state, responsible_id=responsible_id,
        exclude_closed=exclude_closed, emergency=emergency, has_case=has_case,
    )
    filtered = base.subquery()
    total = session.scalar(select(func.count()).select_from(filtered)) or 0
    rows = session.execute(
        base.order_by(Conversation.last_message_at.desc().nulls_last(), Conversation.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    items = [
        to_conversation_dict(conversation, customer=customer, case=case)
        for conversation, customer, case, _, _ in rows
    ]
    return {
        "items": items,
        "conversations": items,
        "total": int(total),
        "offset": offset,
        "limit": limit,
        "counts": _queue_counts(session, counts_base),
    }


@router.get("/conversations")
def conversations_list(
    state: ConversationState | None = None,
    responsible_id: int | None = None,
    q: str | None = None,
    exclude_closed: bool = False,
    emergency: bool = False,
    has_case: bool = False,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """List conversation metadata, most recently active first."""
    return _queue_response(
        session, q=q, state=state, responsible_id=responsible_id,
        exclude_closed=exclude_closed, emergency=emergency, has_case=has_case,
        limit=limit, offset=offset
    )


@router.get("/conversations/active")
def active_conversations(
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """List bot/human conversations with activity in the last 24 hours."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = session.execute(
        select(Conversation, Customer.name)
        .join(Customer, Customer.id == Conversation.customer_id)
        .where(
            Conversation.state.in_((ConversationState.BOT, ConversationState.HUMAN)),
            not_simulated_expr(Conversation),
            Conversation.last_message_at.is_not(None),
            Conversation.last_message_at >= cutoff,
        )
        .order_by(Conversation.last_message_at.desc(), Conversation.id.desc())
    ).all()
    return {
        "conversations": [
            to_active_conversation_dict(conversation, customer_name=customer_name)
            for conversation, customer_name in rows
        ]
    }


@router.post("/conversations/{conversation_id}/state")
def state_command(conversation_id: int, body: StateCommand, session: Session = Depends(get_db), current: User = Depends(require_operator_json)) -> dict:
    conversation = change_state(session, conversation_id, current, body.state, body.expected_version, body.request_id)
    return {"ok": True, "conversation": _conversation_payload(session, conversation)}


@router.post("/conversations/{conversation_id}/assignment")
def assignment_command(conversation_id: int, body: AssignmentCommand, session: Session = Depends(get_db), current: User = Depends(require_operator_json)) -> dict:
    try:
        conversation = assign(session, conversation_id, current, body.responsible_id, body.expected_version, body.request_id)
    except HTTPException as exc:
        if getattr(exc, "response_error_code", None) == ErrorCode.INELIGIBLE_RESPONSIBLE:
            raise CodedDomainError(ErrorCode.INELIGIBLE_RESPONSIBLE, exc.detail) from exc
        raise
    return {"ok": True, "conversation": _conversation_payload(session, conversation)}


@router.get("/conversations/{conversation_id}/templates")
def conversation_templates(
    conversation_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """List approved local WhatsApp templates the operator may send."""
    _conversation_or_404(session, conversation_id)
    return {"ok": True, "templates": list_operator_templates(session)}


@router.post("/conversations/{conversation_id}/messages/template")
def template_message_command(
    conversation_id: int,
    body: TemplateMessageCommand,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Send one approved template from the conversation (outside the 24 h window; it does not reopen it)."""
    message = send_operator_template(
        session,
        conversation_id,
        current,
        body.event,
        body.variables,
        body.request_id,
    )
    return _message_response(message)


@router.post("/conversations/{conversation_id}/messages")
def message_command(conversation_id: int, body: MessageCommand, session: Session = Depends(get_db), current: User = Depends(require_operator_json)) -> dict:
    if not body.text.strip():
        _conversation_or_404(session, conversation_id)
        from app.services.audit import record_audit
        record_audit(session, actor=current.username, action="message.send_rejected", entity="conversation", entity_id=str(conversation_id), after={"request_id": body.request_id, "detail": "message text must not be blank"})
        session.commit()
        raise HTTPException(status_code=422, detail="message text must not be blank")
    message = send_operator_message(session, conversation_id, current, body.text, body.request_id)
    return _message_response(message)


@router.post("/conversations/{conversation_id}/media")
def media_command(
    conversation_id: int,
    file: UploadFile = File(...),
    request_id: str = Form(..., min_length=1),
    caption: str | None = Form(None),
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    media_dir = Path(get_settings().media_dir).resolve()
    media_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "").suffix
    safe_filename = _safe_filename(f"{request_id}{suffix}")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f"{safe_filename}-", suffix=".upload",
            dir=media_dir, delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            size = 0
            while chunk := file.file.read(64 * 1024):
                temporary.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=422, detail="file must not be empty")
        try:
            message = send_operator_media(
                session, conversation_id, path=temporary_path,
                content_type=file.content_type or "application/octet-stream",
                filename=safe_filename, caption=caption, actor=current, request_id=request_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _message_response(message)
    finally:
        file.file.close()
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


@router.post("/conversations/{conversation_id}/messages/{message_id}/retry")
def retry_message(conversation_id: int, message_id: int, body: RetryCommand, current: User = Depends(require_operator_json)) -> dict:
    try:
        result = deliver_retry_message(
            message_id,
            conversation_id=conversation_id,
            request_id=body.request_id,
            actor_id=current.id,
            expected_status=body.expected_status,
        )
    except RetryRejectedError as exc:
        raise _retry_http_error(exc) from exc
    if not result.created:
        recorded = result.outcome or {}
        error = delivery_outcome_http_error(recorded.get("delivery_status"))
        if error is not None:
            raise error
        live = to_message_dict(result.message)
        same_attempt = live.get("delivery_attempts") == recorded.get("delivery_attempts")
        for key in ("delivery_status", "delivery_attempts", "last_attempt_at", "delivered_at"):
            if key in recorded:
                live[key] = recorded[key]
        # The recorded projection bounds previews; a replay still returns the full
        # immutable message fields and the full error when it belongs to this attempt.
        if not same_attempt and "delivery_error" in recorded:
            live["delivery_error"] = recorded["delivery_error"]
        return {"ok": True, "message": live}
    return _message_response(result.message)


@router.get("/conversations/{conversation_id}/messages/{message_id}/media")
def conversation_message_media(
    conversation_id: int,
    message_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> FileResponse:
    message = session.scalar(select(Message).where(
        Message.id == message_id, Message.conversation_id == conversation_id
    ))
    if message is None or not message.stored_path:
        raise HTTPException(status_code=404, detail="media not found")
    root = Path(get_settings().media_dir).resolve()
    path = Path(message.stored_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404, detail="media not found")
    content_type = message.content_type or "application/octet-stream"
    disposition = "inline" if content_type.lower() in _INLINE_MEDIA_TYPES else "attachment"
    return FileResponse(
        path,
        filename=message.filename or path.name,
        media_type=content_type,
        content_disposition_type=disposition,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/conversations/{conversation_id}")
def conversation_thread(
    conversation_id: int,
    messages_limit: int | None = None,
    session: Session = Depends(get_db),
    current: User = Depends(require_operator_json),
) -> dict:
    """Conversation metadata + chronological messages (media as URL links)."""
    conversation = _conversation_or_404(session, conversation_id)
    pending_cases = list(
        session.scalars(
            select(Case)
            .where(
                Case.conversation_id == conversation_id,
                pending_emergency_expr(),
            )
            .order_by(Case.escalated_at.asc().nulls_last(), Case.id.asc())
        )
    )
    if pending_cases:
        content_locked = True
        messages = []
        messages_total = 0
    else:
        content_locked = False
        messages_query = select(Message).where(Message.conversation_id == conversation_id)
        messages_total = session.scalar(
            select(func.count(Message.id)).where(Message.conversation_id == conversation_id)
        )
        if messages_limit is not None and messages_limit > 0:
            messages = list(
                session.scalars(
                    messages_query.order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(messages_limit)
                )
            )
            messages.reverse()
        else:
            messages = list(
                session.scalars(messages_query.order_by(Message.created_at, Message.id))
            )
    conversation_payload = _conversation_payload(session, conversation)
    if pending_cases:
        conversation_payload = _redacted_locked_conversation(conversation_payload)
    return {
        "conversation": conversation_payload,
        "messages": [
            to_message_dict(m, retry=_retry_projection(session, conversation, m))
            for m in messages
        ],
        "messages_total": messages_total,
        "pending_emergencies": [
            to_pending_emergency_dict(case) for case in pending_cases
        ],
        "content_locked": content_locked,
    }
