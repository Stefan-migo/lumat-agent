"""Transactional commands for the production human inbox."""

from __future__ import annotations

from fastapi import HTTPException
from dataclasses import dataclass
from enum import Enum
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import logging
import shutil
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.chat.state import _apply_conversation_state
from app.config import get_settings
from app.errors import DomainError, ErrorCode
from app.models import AuditLog, Case, Conversation, ConversationEvent, ConversationState, Customer, DeliveryStatus, Message, MessageDirection, MessageStatus, MessageType, NotificationTemplateVersion, PanelNotification, User, UserRole
from app.services.audit import record_audit
from app.services.commitments import record_from_message
from app.services.audio_format import AUDIO_SUFFIXES, normalize_audio
from app.services.meta_templates import META_TEMPLATE_CATALOG, MetaTemplateBinding
from app.services.send import deliver_message, deliver_template_message
from app.services.settings import get_setting
from app.services.templates import MissingTemplateVariable, TemplatePolicyError, render_content
from app.webhook.ingest import _safe_filename

logger = logging.getLogger(__name__)

# The Meta reply window the panel already enforces for operator sends/retries: a
# conversation can only be answered within 24 hours of the customer's latest inbound.
ASSISTANT_REPLY_WINDOW = timedelta(hours=24)
TEMPLATE_LANGUAGE = "es"


def _to_conversation_dict(conversation: Conversation) -> dict:
    # Defer the serializer -> project_config -> tool-registry cycle back to conversations.
    from app.panel.api.serializers import to_conversation_dict

    return to_conversation_dict(conversation)


# S1/P-01: explicit transition matrix. BOT -> CLOSED is the farewell auto-close
# emitted by the closure gate; same-state transitions are not transitions and are
# rejected by the panel/assistant command path (node calls treat them as a no-op).
EMERGENCY_TRANSITION_CAUSE = "emergency_strong_hit"

LEGAL_TRANSITIONS = {
    ConversationState.BOT: {ConversationState.HUMAN, ConversationState.CLOSED},
    ConversationState.HUMAN: {ConversationState.BOT, ConversationState.CLOSED},
    ConversationState.CLOSED: {ConversationState.BOT},
}

CONVERSATION_STATE_VALUES = frozenset(state.value for state in ConversationState)


class ConversationValidationError(ValueError):
    def __init__(
        self,
        detail: str,
        *,
        status: int = 422,
        code: ErrorCode | str | None = None,
    ):
        super().__init__(detail)
        self.detail = detail
        self.status = status
        self.code = code


class ConversationClosedError(ConversationValidationError, DomainError):
    """Assignment refusal on a CLOSED conversation (409, error.code CONVERSATION_CLOSED).

    It is also a `ConversationValidationError` so the assistant tool boundary keeps
    its typed validation path; the `DomainError` half carries the U0 error channel
    with a 409 override while `ERROR_SPECS[CONVERSATION_CLOSED]` stays 422 for retry.
    """

    code = ErrorCode.CONVERSATION_CLOSED
    http_status = 409

    def __init__(self, message: str = "conversation is closed"):
        super().__init__(message, status=409, code=ErrorCode.CONVERSATION_CLOSED)
        self.message = message
        self.details = None


def validate_conversation_state(value) -> ConversationState:
    if isinstance(value, ConversationState):
        return value
    if isinstance(value, str) and value in CONVERSATION_STATE_VALUES:
        return ConversationState(value)
    raise ConversationValidationError("state must be one of: bot, closed, human")


def assert_legal_transition(
    conversation,
    state: ConversationState,
    *,
    cause: str | None = None,
) -> None:
    if cause == EMERGENCY_TRANSITION_CAUSE and state == ConversationState.HUMAN:
        # Documented H.3 exception: an emergency strong hit may reach a human from
        # any state, including CLOSED.
        return
    if state not in LEGAL_TRANSITIONS.get(conversation.state, set()):
        raise ConversationValidationError("illegal conversation state transition", status=409)


def validate_assignment(
    session: Session,
    *,
    actor: User,
    responsible_id: int | None,
    current_responsible_id: int | None,
    lock_target: bool = False,
) -> User | None:
    if responsible_id is not None and (
        isinstance(responsible_id, bool) or not isinstance(responsible_id, int)
    ):
        raise ConversationValidationError("responsible_id must be an integer or null")
    if actor.role.value == "operador" and responsible_id not in (None, actor.id):
        raise ConversationValidationError("operators may assign only themselves", status=403)
    if (
        actor.role.value == "operador"
        and responsible_id is None
        and current_responsible_id not in (None, actor.id)
    ):
        raise ConversationValidationError(
            "operators may clear only their own assignment", status=403
        )
    if responsible_id is None:
        return None
    from app.services import users

    target = users.eligible_responsible_user(
        session,
        domain="conversations",
        user_id=responsible_id,
        actor=actor,
        for_update=lock_target,
    )
    if target is None:
        raise ConversationValidationError(
            "assignment target must be an active operator",
            code=ErrorCode.INELIGIBLE_RESPONSIBLE,
        )
    return target


def list_conversations(session: Session, query: str | None = None, limit: int = 20) -> list[tuple[Conversation, str | None]]:
    """Return conversations with only the joined customer name needed by the assistant tool."""
    statement = select(Conversation, Customer.name).join(Customer, Customer.id == Conversation.customer_id)
    if query:
        statement = statement.where(
            Customer.name.ilike(f"%{query}%")
            | Conversation.wa_phone.contains(query)
            | Conversation.summary.ilike(f"%{query}%")
        )
    return list(session.execute(
        statement.order_by(Conversation.last_message_at.desc().nulls_last(), Conversation.id.desc()).limit(limit)
    ).all())


# One detail tool may not exceed what the box can hold alone, so this mirrors `web.fetch`'s own
# `MAX_PAYLOAD = 3_600`: reading one conversation is the answer for that turn, and starving it to a
# listing's share would cut twenty messages to fifty characters each. The rendered evidence adds its
# provenance header on top, which is why the bound sits one header below the detail share.
TRANSCRIPT_JSON_LIMIT = 4_200
TRANSCRIPT_MESSAGE_BODY_LIMIT = 500
_TRANSCRIPT_TRUNCATION_MARKER = "…[truncated]"


def conversation_transcript(session: Session, conversation_id: int, limit: int = 20) -> dict:
    """Return the newest messages and events, retaining every selected row within a text budget."""
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise ValueError("conversation not found")

    # Minute precision: forty rows of microseconds cost more than the bodies they timestamp, and the
    # order of a transcript is carried by its position, not by its seconds.
    def _iso(value):
        return value.strftime("%Y-%m-%dT%H:%M") if value is not None else None

    total = session.scalar(
        select(func.count(Message.id)).where(Message.conversation_id == conversation_id)
    ) or 0
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
    )
    messages.reverse()
    events = list(
        session.scalars(
            select(ConversationEvent)
            .where(ConversationEvent.conversation_id == conversation_id)
            .order_by(ConversationEvent.created_at.desc(), ConversationEvent.id.desc())
            .limit(limit)
        )
    )
    events.reverse()
    payload = {
        "conversation": {
            "id": conversation.id,
            "customer_id": conversation.customer_id,
            "wa_phone": conversation.wa_phone,
            "state": conversation.state.value,
            "summary": conversation.summary,
            "last_message_at": _iso(conversation.last_message_at),
            "closed_at": _iso(conversation.closed_at),
        },
        "messages": [
            {
                "direction": message.direction.value,
                "msg_type": message.msg_type.value,
                "text": message.text,
                "created_at": _iso(message.created_at),
            }
            for message in messages
        ],
        "messages_total": int(total),
        "events": [
            {"event": event.event, "cause": event.cause, "created_at": _iso(event.created_at)}
            for event in events
        ],
    }

    def bound(value: str | None, cap: int) -> str | None:
        if value is None or len(value) <= cap:
            return value
        return value[: max(0, cap - len(_TRANSCRIPT_TRUNCATION_MARKER))] + _TRANSCRIPT_TRUNCATION_MARKER

    # Keep every selected message and event. One cap, applied to every text field, lowered until the
    # serialized payload fits: an even cut is predictable and repeats the same amount of each body,
    # where shaving only the longest field until the total fits would leave one message long and its
    # neighbours butchered. Each field that was cut carries the marker.
    slots = [(payload["conversation"], "summary", payload["conversation"]["summary"])]
    slots.extend((message, "text", message["text"]) for message in payload["messages"])
    slots.extend((event, "cause", event["cause"]) for event in payload["events"])
    cap = TRANSCRIPT_MESSAGE_BODY_LIMIT
    while True:
        for row, key, original in slots:
            row[key] = bound(original, cap)
        size = len(json.dumps(payload, ensure_ascii=False, default=str))
        if size <= TRANSCRIPT_JSON_LIMIT or cap <= len(_TRANSCRIPT_TRUNCATION_MARKER):
            break
        cap = max(len(_TRANSCRIPT_TRUNCATION_MARKER), cap * TRANSCRIPT_JSON_LIMIT // size)

    return payload


def _audits(session: Session, conversation_id: int) -> list[AuditLog]:
    return list(session.scalars(select(AuditLog).where(AuditLog.entity_id == str(conversation_id))))


def _duplicate(
    session: Session,
    conversation: Conversation,
    actor: User,
    request_id: str,
    operation: str,
    payload: dict,
    *,
    commit: bool = True,
):
    for entry in _audits(session, conversation.id):
        after = entry.after or {}
        if after.get("request_id") != request_id:
            continue
        if after.get("operation") == operation and after.get("payload") == payload:
            return True
        _reject(
            session,
            conversation,
            actor,
            "conversation.request_rejected",
            request_id,
            "request_id already used for another command",
            payload,
            409,
            commit=commit,
        )
    return False


def _reject(session: Session, conversation: Conversation, actor: User, action: str, request_id: str, detail: str, payload: dict, status: int | None = None, *, commit: bool = True, code: ErrorCode | str | None = None, domain_error: type[DomainError] | None = None):
    """Audit and refuse a command.

    `commit=False` keeps the rejection inside the caller's transaction (the assistant
    boundary savepoint), so an outer rollback also reverts this audit row. Panel callers
    keep the default commit so the rejection stays durable after the HTTP error.
    """
    record_audit(
        session, actor=actor.username, action=action, entity="conversation",
        entity_id=str(conversation.id), before=_to_conversation_dict(conversation),
        after={"request_id": request_id, "operation": action, "payload": payload, "detail": detail},
    )
    if commit:
        session.commit()
    else:
        session.flush()
    if domain_error is not None:
        raise domain_error(detail)
    error = HTTPException(status_code=status or (409 if "version" in detail or "transition" in detail else 403), detail=detail)
    if code is not None:
        error.response_error_code = code
    raise error


def _lock_conversation(session: Session, conversation_id: int) -> Conversation | None:
    """Lock the conversation row and force a fresh read of the identity map.

    Chat nodes and panel commands often loaded the Conversation earlier in the
    same Session. `with_for_update` serializes concurrent writers on the row and
    `populate_existing` overwrites that cached instance from the row read under
    the lock, so the matrix decision, version bump, closed_at and audit always
    read the locked committed state. Callers must continue on the returned
    instance rather than a previously captured copy.
    """
    return session.get(
        Conversation,
        conversation_id,
        with_for_update=True,
        populate_existing=True,
    )


def _open_case_count_for_conversation(session: Session, conversation_id: int) -> int:
    """Open cases attached to one conversation, using the canonical U3 predicate."""
    from app.services import impact

    return int(
        session.scalar(
            select(func.count(Case.id)).where(
                Case.conversation_id == conversation_id,
                *impact.open_case_conditions(),
            )
        )
        or 0
    )


def _run_precondition_check(session, conversation, precondition_check, actor, action, request_id, payload, *, commit):
    if precondition_check is None:
        return
    try:
        precondition_check(session, conversation)
    except ConversationValidationError as exc:
        _reject(session, conversation, actor, action, request_id, exc.detail, payload, exc.status, commit=commit)


def _apply_transition_locked(
    session: Session,
    conversation: Conversation,
    state: ConversationState,
    *,
    cause: str,
    actor: str,
    audit_actor: str | None = None,
    audit_after: dict | None = None,
    on_applied=None,
) -> Conversation:
    """Apply one authorized transition to an already-locked conversation.

    Bumps the version, writes the private state event and side effects, and emits
    exactly one `conversation.state_changed` audit carrying cause/actor/from/to
    (plus optional panel idempotency metadata).
    """
    previous_state = conversation.state
    before = _to_conversation_dict(conversation)
    conversation.version += 1
    _apply_conversation_state(session, conversation, state, cause=cause, actor=actor)
    if on_applied is not None:
        on_applied(conversation)
    after = {
        **_to_conversation_dict(conversation),
        "cause": cause,
        "actor": actor,
        "from": previous_state.value,
        "to": state.value,
    }
    if audit_after:
        after.update(audit_after)
    if state == ConversationState.CLOSED:
        after["open_cases"] = _open_case_count_for_conversation(
            session, conversation.id
        )
    record_audit(
        session,
        actor=audit_actor or actor,
        action="conversation.state_changed",
        entity="conversation",
        entity_id=str(conversation.id),
        before=before,
        after=after,
    )
    session.flush()
    return conversation


def apply_transition(
    session: Session,
    conversation_id: int,
    state: ConversationState,
    *,
    cause: str,
    actor: str = "rule",
    on_applied=None,
) -> Conversation:
    """Single domain gateway for node-driven conversation state transitions.

    Row-locks and refreshes the conversation, enforces the approved matrix
    (including the documented emergency exception), bumps the version, and
    audits the transition exactly once with cause/actor/from/to.

    Node callers degrade to an idempotent no-op when the locked state makes the
    requested transition illegal: a same-state call, or a transition invalidated
    by a concurrent writer (for example a panel close that already won before a
    handoff, or a farewell racing another close). Nothing is written and the
    locked conversation is returned so the node continues from the authoritative
    state. The closure stays intact (state, closed_at and version untouched) and
    the emergency exception still lets `any -> HUMAN` with cause
    `emergency_strong_hit`, clearing closed_at coherently. Strict panel commands
    keep their rejection path through `change_state`/`assert_legal_transition`.
    A same-state call also supports `on_applied` to attach an idempotent side
    effect (the handoff domain uses it to resolve the responsible on the same
    write).
    """
    state = validate_conversation_state(state)
    conversation = _lock_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    if conversation.state == state:
        if on_applied is not None:
            on_applied(conversation)
            session.flush()
        return conversation
    try:
        assert_legal_transition(conversation, state, cause=cause)
    except ConversationValidationError:
        logger.info(
            "node transition ignored for conversation %s: %s -> %s (cause=%s) "
            "is illegal after the locked state was refreshed",
            conversation_id,
            conversation.state.value,
            state.value,
            cause,
        )
        return conversation
    return _apply_transition_locked(
        session,
        conversation,
        state,
        cause=cause,
        actor=actor,
        on_applied=on_applied,
    )


@dataclass(frozen=True)
class HandoffOutcome:
    """Result of one domain handoff to human attention."""

    conversation: Conversation
    responsible_id: int | None
    notified: bool
    unassigned: bool


def _eligible_conversation_responsible(
    session: Session, user_id: int | None, *, lock: bool = False
) -> User | None:
    if user_id is None:
        return None
    from app.services import users

    roles = users.ASSIGNABLE_ROLES_BY_DOMAIN["conversations"]
    statement = select(User).where(User.id == user_id)
    if lock:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    user = session.scalar(statement)
    if user is None or user.active is not True or user.role not in roles:
        return None
    return user


def _resolve_handoff_responsible(
    session: Session,
    conversation: Conversation,
    human_actor: User | None,
) -> int | None:
    """Deterministic responsible for a handoff, preserving every U4 invariant.

    A human actor owns the handoff; a rule/system handoff keeps an existing
    valid eligible responsible; otherwise the first active ADMIN by lowest id.
    No eligible candidate leaves the conversation unassigned (never invents a
    responsible and never silently reassigns a valid one).
    """
    if human_actor is not None:
        target = _eligible_conversation_responsible(
            session, human_actor.id, lock=True
        )
        return target.id if target is not None else None
    current = _eligible_conversation_responsible(
        session, conversation.responsible_id, lock=True
    )
    if current is not None:
        return current.id
    candidate = session.scalar(
        select(User)
        .where(User.role == UserRole.ADMIN, User.active.is_(True))
        .order_by(User.id.asc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        candidate is None
        or candidate.active is not True
        or candidate.role != UserRole.ADMIN
    ):
        return None
    return candidate.id


def _notify_handoff(
    session: Session,
    conversation: Conversation,
    *,
    reason: str,
    responsible_id: int | None,
) -> bool:
    """Send one durable panel notice per (conversation, reason), never duplicated."""
    from app.services.notifications import notify_admins

    dedupe_key = f"handoff:{conversation.id}:{reason}"
    notified = False
    try:
        with session.begin_nested():
            operation = notify_admins(
                session,
                title="Conversación requiere atención humana",
                content=(
                    f"Se derivó la conversación #{conversation.id} a atención "
                    f"humana ({reason})."
                ),
                source="handoff",
                event="conversation.handoff",
                source_id=conversation.id,
                dedupe_key=dedupe_key,
                recipient_user_ids=(
                    [responsible_id] if responsible_id is not None else None
                ),
                destination_entity="conversation",
                destination_id=conversation.id,
            )
            if operation is not None:
                notified = (
                    int(
                        session.scalar(
                            select(func.count(PanelNotification.id)).where(
                                PanelNotification.operation_id == operation.id
                            )
                        )
                        or 0
                    )
                    > 0
                )
    except Exception:
        logger.exception(
            "handoff notification failed for conversation %s", conversation.id
        )
    return notified


def handoff_to_human(
    session: Session,
    conversation_id: int,
    *,
    reason: str,
    actor: User | str = "rule",
    case_id: int | None = None,
) -> HandoffOutcome:
    """Domain human handoff: transition, responsible, team notice and audit.

    Reused by the chatbot handoff node and future archived-recontact flows.
    """
    if isinstance(actor, User):
        human_actor: User | None = actor
        actor_username = actor.username
    else:
        human_actor = None
        actor_username = actor or "rule"

    def _assign_responsible(target: Conversation) -> None:
        target.responsible_id = _resolve_handoff_responsible(
            session, target, human_actor
        )

    conversation = apply_transition(
        session,
        conversation_id,
        ConversationState.HUMAN,
        cause=f"handoff:{reason}",
        actor=actor_username,
        on_applied=_assign_responsible,
    )
    session.flush()
    if conversation.state is not ConversationState.HUMAN:
        # U7 race: a concurrent panel close or farewell won before the handoff
        # transition. Closure stays intact (never CLOSED -> HUMAN here): no
        # responsible assignment and no team notice on a closed conversation; the
        # handoff attempt is still audited so the event stays traceable.
        record_audit(
            session,
            actor=actor_username,
            action="conversation.handoff",
            entity="conversation",
            entity_id=str(conversation.id),
            after={
                "reason": reason,
                "case_id": case_id,
                "responsible_id": conversation.responsible_id,
                "notified": False,
                "state": conversation.state.value,
            },
        )
        session.flush()
        return HandoffOutcome(
            conversation=conversation,
            responsible_id=conversation.responsible_id,
            notified=False,
            unassigned=conversation.responsible_id is None,
        )
    responsible_id = conversation.responsible_id
    notified = _notify_handoff(
        session,
        conversation,
        reason=reason,
        responsible_id=responsible_id,
    )
    record_audit(
        session,
        actor=actor_username,
        action="conversation.handoff",
        entity="conversation",
        entity_id=str(conversation.id),
        after={
            "reason": reason,
            "case_id": case_id,
            "responsible_id": responsible_id,
            "notified": notified,
        },
    )
    unassigned = responsible_id is None
    if unassigned:
        record_audit(
            session,
            actor=actor_username,
            action="conversation.human_unassigned",
            entity="conversation",
            entity_id=str(conversation.id),
            after={
                "reason": reason,
                "case_id": case_id,
                "responsible_id": None,
                "notified": notified,
            },
        )
    session.flush()
    return HandoffOutcome(
        conversation=conversation,
        responsible_id=responsible_id,
        notified=notified,
        unassigned=unassigned,
    )


def change_state(session: Session, conversation_id: int, actor: User, state: ConversationState, expected_version: int, request_id: str, *, commit: bool = True, precondition_check=None) -> Conversation:
    conversation = _lock_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    payload = {"state": state.value, "expected_version": expected_version}
    if _duplicate(session, conversation, actor, request_id, "state", payload, commit=commit):
        return conversation
    if conversation.version != expected_version:
        _reject(session, conversation, actor, "conversation.state_rejected", request_id, "conversation version conflict", payload, commit=commit)
    _run_precondition_check(
        session, conversation, precondition_check, actor,
        "conversation.state_rejected", request_id, payload, commit=commit,
    )
    cause = f"panel:{request_id}"
    try:
        assert_legal_transition(conversation, state, cause=cause)
    except ConversationValidationError as exc:
        _reject(session, conversation, actor, "conversation.state_rejected", request_id, exc.detail, payload, commit=commit)

    def _adjust_responsible(target: Conversation) -> None:
        if state == ConversationState.HUMAN and target.responsible_id is None:
            target.responsible_id = actor.id
        elif state == ConversationState.BOT and target.responsible_id == actor.id:
            target.responsible_id = None

    return _apply_transition_locked(
        session,
        conversation,
        state,
        cause=cause,
        actor=actor.username,
        audit_after={"request_id": request_id, "operation": "state", "payload": payload},
        on_applied=_adjust_responsible,
    )


def assign(session: Session, conversation_id: int, actor: User, responsible_id: int | None, expected_version: int, request_id: str, *, commit: bool = True, precondition_check=None) -> Conversation:
    conversation = _lock_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    payload = {"responsible_id": responsible_id, "expected_version": expected_version}
    if _duplicate(session, conversation, actor, request_id, "assignment", payload, commit=commit):
        return conversation
    if conversation.version != expected_version:
        _reject(session, conversation, actor, "conversation.assignment_rejected", request_id, "conversation version conflict", payload, commit=commit)
    _run_precondition_check(
        session, conversation, precondition_check, actor,
        "conversation.assignment_rejected", request_id, payload, commit=commit,
    )
    if conversation.state == ConversationState.CLOSED:
        _reject(
            session, conversation, actor, "conversation.assignment_rejected",
            request_id, "conversation is closed", payload, 409, commit=commit,
            code=ErrorCode.CONVERSATION_CLOSED, domain_error=ConversationClosedError,
        )
    try:
        validate_assignment(
            session,
            actor=actor,
            responsible_id=responsible_id,
            current_responsible_id=conversation.responsible_id,
            lock_target=True,
        )
    except ConversationValidationError as exc:
        _reject(
            session, conversation, actor, "conversation.assignment_rejected",
            request_id, exc.detail, payload, exc.status, commit=commit,
            code=exc.code,
        )

    before = _to_conversation_dict(conversation)
    conversation.responsible_id = responsible_id
    conversation.version += 1
    record_audit(
        session, actor=actor.username, action="conversation.assignment_changed", entity="conversation",
        entity_id=str(conversation.id), before=before,
        after={**_to_conversation_dict(conversation), "request_id": request_id, "operation": "assignment", "payload": payload},
    )
    session.flush()
    return conversation


def _latest_inbound(session: Session, conversation_id: int) -> Message | None:
    return session.scalar(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.direction == MessageDirection.INBOUND)
        .order_by(Message.created_at.desc(), Message.id.desc())
    )


def _as_utc(value: datetime) -> datetime:
    """Normalize a stored naive timestamp to UTC without inventing a local offset."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_conversation(session: Session, conversation_id: int) -> Conversation | None:
    return session.get(Conversation, conversation_id)


def latest_inbound_at(session: Session, conversation_id: int) -> datetime | None:
    """Timestamp of the customer's latest inbound message, or None when there is none."""
    inbound = _latest_inbound(session, conversation_id)
    return inbound.created_at if inbound is not None else None


def reply_window(
    session: Session,
    conversation: Conversation,
    *,
    now: datetime | None = None,
) -> dict:
    """Deterministic 24h reply window state for one conversation."""
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    inbound = _latest_inbound(session, conversation.id)
    latest_inbound_id = inbound.id if inbound is not None else None
    latest_inbound_at = (
        _as_utc(inbound.created_at)
        if inbound is not None and inbound.created_at is not None
        else None
    )
    expires_at = (
        latest_inbound_at + ASSISTANT_REPLY_WINDOW
        if latest_inbound_at is not None
        else None
    )
    return {
        "open": expires_at is not None and current < expires_at,
        "latest_inbound_id": latest_inbound_id,
        "latest_inbound_at": latest_inbound_at,
        "expires_at": expires_at,
    }


def latest_inbound_times(session: Session, conversation_ids) -> dict[int, datetime]:
    """Latest inbound timestamp per conversation id in one grouped query."""
    ids = [
        conversation_id
        for conversation_id in dict.fromkeys(conversation_ids)
        if conversation_id is not None
    ]
    if not ids:
        return {}
    statement = (
        select(Message.conversation_id, func.max(Message.created_at))
        .where(
            Message.conversation_id.in_(ids),
            Message.direction == MessageDirection.INBOUND,
        )
        .group_by(Message.conversation_id)
    )
    return {
        conversation_id: _as_utc(created_at)
        for conversation_id, created_at in session.execute(statement).all()
        if created_at is not None
    }


def reply_window_open_by_conversation(
    session: Session,
    conversation_ids,
    *,
    now: datetime | None = None,
) -> dict[int, bool]:
    """Whether each conversation's 24h reply window is open; missing means closed."""
    ids = [
        conversation_id
        for conversation_id in dict.fromkeys(conversation_ids)
        if conversation_id is not None
    ]
    if not ids:
        return {}
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    times = latest_inbound_times(session, ids)
    return {
        conversation_id: (
            conversation_id in times
            and current < times[conversation_id] + ASSISTANT_REPLY_WINDOW
        )
        for conversation_id in ids
    }


def reply_window_rejection(latest_inbound_at: datetime | None, *, now: datetime | None = None) -> str | None:
    """Shared 24h reply-window rule: expired message, or None when still open."""
    if latest_inbound_at is None:
        return "customer reply window expired"
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    if current - _as_utc(latest_inbound_at) >= ASSISTANT_REPLY_WINDOW:
        return "customer reply window expired"
    return None


def reply_eligibility_detail(session: Session, conversation: Conversation, *, now: datetime | None = None) -> str | None:
    """Why an operator reply is not allowed right now, or None when it is allowed.

    One rule for the panel send path and the assistant `conversations.reply`: the
    conversation must be HUMAN and the customer's latest inbound must be inside the
    24h reply window.
    """
    if conversation.state != ConversationState.HUMAN:
        return "operator messages require human conversation"
    inbound = _latest_inbound(session, conversation.id)
    if inbound is None or inbound.created_at is None:
        return reply_window_rejection(None, now=now)
    return reply_window_rejection(inbound.created_at, now=now)


def _operator_template_binding(event: str) -> MetaTemplateBinding | None:
    """The sendable catalog binding for one local template event, if any."""
    for binding in META_TEMPLATE_CATALOG.values():
        if binding.renderer and binding.event == event:
            return binding
    return None


def _latest_local_template(session: Session, event: str) -> NotificationTemplateVersion | None:
    return session.scalar(
        select(NotificationTemplateVersion)
        .where(
            NotificationTemplateVersion.event == event,
            NotificationTemplateVersion.channel == "whatsapp",
            NotificationTemplateVersion.locale == TEMPLATE_LANGUAGE,
        )
        .order_by(
            NotificationTemplateVersion.version.desc(),
            NotificationTemplateVersion.id.desc(),
        )
        .limit(1)
    )


def _template_effective_name(session: Session, binding: MetaTemplateBinding) -> str:
    if binding.setting_key:
        return get_setting(session, binding.setting_key, default=binding.meta_name)
    return binding.meta_name


def validate_template_variables(binding: MetaTemplateBinding, variables: dict) -> list[str]:
    """Validate operator variables and return them in positional Meta order."""
    allowed = set(binding.parameters)
    unknown = sorted(set(variables) - allowed)
    if unknown:
        raise ConversationValidationError(f"unknown template variable: {unknown[0]}")
    params: list[str] = []
    for name in binding.parameters:
        value = variables.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ConversationValidationError(f"missing template variable: {name}")
        params.append(value)
    return params


@dataclass(frozen=True)
class StoredTemplateRetry:
    """The stored name and binding-ordered positional params of a failed template."""

    name: str
    params: list[str]


_UNSET = object()


def _stored_template_payload(message: Message):
    payload = message.payload
    if not isinstance(payload, dict) or "template" not in payload:
        return _UNSET
    return payload["template"]


def resolve_stored_template_retry(
    session: Session, message: Message
) -> StoredTemplateRetry | None:
    """Resolve a stored template retry or None for a non-template message.

    A row whose payload carries `template` is always a template attempt, so a
    malformed, unknown or no-longer-approved template fails closed instead of
    letting the retry fall back to sending its rendered text.
    """
    raw = _stored_template_payload(message)
    if raw is _UNSET:
        return None
    if not isinstance(raw, dict):
        raise ConversationValidationError("stored template message is malformed")
    event = raw.get("event")
    name = raw.get("name")
    language = raw.get("language")
    variables = raw.get("variables")
    if (
        not isinstance(event, str)
        or not event.strip()
        or not isinstance(name, str)
        or not name.strip()
        or language != TEMPLATE_LANGUAGE
        or not isinstance(variables, dict)
        or not all(isinstance(key, str) for key in variables)
    ):
        raise ConversationValidationError("stored template message is malformed")
    binding = _operator_template_binding(event)
    if binding is None:
        raise ConversationValidationError("unknown template")
    from app.services import notifications

    try:
        template = notifications._require_approved_whatsapp_template(session, event)
    except TemplatePolicyError as exc:
        raise ConversationValidationError(str(exc)) from exc
    params = validate_template_variables(binding, variables)
    try:
        render_content(template.content, variables)
    except (MissingTemplateVariable, ValueError) as exc:
        raise ConversationValidationError(str(exc)) from exc
    return StoredTemplateRetry(name=name, params=params)


def list_operator_templates(session: Session) -> list[dict]:
    """Approved local WhatsApp templates the operator can send, in catalog order."""
    templates: list[dict] = []
    for binding in META_TEMPLATE_CATALOG.values():
        if not binding.renderer or binding.event is None:
            continue
        template = _latest_local_template(session, binding.event)
        if template is None or not template.approved:
            continue
        templates.append(
            {
                "event": binding.event,
                "name": _template_effective_name(session, binding),
                "language": TEMPLATE_LANGUAGE,
                "parameters": list(binding.parameters),
                "content": template.content,
            }
        )
    return templates


def send_operator_template(
    session: Session,
    conversation_id: int,
    actor: User,
    event: str,
    variables: dict,
    request_id: str,
    *,
    commit: bool = True,
) -> Message:
    """Persist and deliver one operator-approved WhatsApp template message.

    Templates bypass the 24 h WhatsApp window eligibility check, so only the
    human conversation state is required. Sending a template does not itself
    reopen the free-text window: only a later customer inbound reopens it.
    """
    variables = dict(variables or {})
    conversation = _lock_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    approved_phone = conversation.wa_phone
    payload = {"template": {"event": event, "variables": variables}}
    existing = session.scalar(
        select(Message).where(
            Message.request_id == request_id,
            Message.direction == MessageDirection.OUTBOUND,
        )
    )
    if existing is not None:
        existing_payload = existing.payload if isinstance(existing.payload, dict) else {}
        existing_template = existing_payload.get("template")
        if not isinstance(existing_template, dict):
            existing_template = {}
        if (
            existing.conversation_id != conversation_id
            or existing_template.get("event") != event
            or existing_template.get("variables") != variables
        ):
            _reject(
                session,
                conversation,
                actor,
                "message.send_rejected",
                request_id,
                "request_id already used for another message",
                payload,
                409,
                commit=commit,
            )
        error = delivery_outcome_http_error(existing.delivery_status)
        if error is not None:
            raise error
        return existing
    if conversation.state != ConversationState.HUMAN:
        _reject(
            session,
            conversation,
            actor,
            "message.send_rejected",
            request_id,
            "operator messages require human conversation",
            payload,
            422,
            commit=commit,
        )
    binding = _operator_template_binding(event)
    if binding is None:
        _reject(
            session,
            conversation,
            actor,
            "message.send_rejected",
            request_id,
            "unknown template",
            payload,
            422,
            commit=commit,
        )
    from app.services import notifications

    try:
        template = notifications._require_approved_whatsapp_template(session, event)
    except TemplatePolicyError as exc:
        _reject(
            session,
            conversation,
            actor,
            "message.send_rejected",
            request_id,
            str(exc),
            payload,
            422,
            commit=commit,
        )
    template_name = _template_effective_name(session, binding)
    try:
        params = validate_template_variables(binding, variables)
        rendered = render_content(template.content, variables)
    except ConversationValidationError as exc:
        _reject(
            session,
            conversation,
            actor,
            "message.send_rejected",
            request_id,
            exc.detail,
            payload,
            422,
            commit=commit,
        )
    except MissingTemplateVariable as exc:
        _reject(
            session,
            conversation,
            actor,
            "message.send_rejected",
            request_id,
            str(exc),
            payload,
            422,
            commit=commit,
        )
    message_payload = {
        "template": {
            "event": event,
            "name": template_name,
            "language": TEMPLATE_LANGUAGE,
            "variables": variables,
        }
    }
    message = Message(
        conversation_id=conversation_id,
        author_id=actor.id,
        request_id=request_id,
        direction=MessageDirection.OUTBOUND,
        msg_type=MessageType.TEXT,
        text=rendered,
        status=MessageStatus.PROCESSED,
        delivery_status=DeliveryStatus.PENDING,
        payload=message_payload,
    )
    session.add(message)
    session.flush()
    conversation.last_message_at = datetime.now(timezone.utc)
    record_audit(
        session,
        actor=actor.username,
        action="message.send_requested",
        entity="message",
        entity_id=str(message.id),
        after={
            "request_id": request_id,
            "conversation_id": conversation_id,
            **message_payload,
        },
    )
    if not commit:
        session.flush()
        return message
    session.commit()
    return deliver_template_message(
        message.id,
        phone=approved_phone,
        params=params,
        template_name=template_name,
        recipient=approved_phone,
    )


@dataclass(frozen=True)
class RetryPolicy:
    """Legacy retry policy record kept exported until the assistant context migrates.

    The retry delivery flow (`send.deliver_retry_message`) no longer reads these flags: both
    consumers now enforce `retry_eligibility_for_message`. The legacy `policy` argument
    only selects the domain consumer so existing callers keep a coherent contract.
    """
    name: str
    require_human_state: bool
    require_open_window: bool
    text_only: bool


PANEL_RETRY_POLICY = RetryPolicy(
    name="panel", require_human_state=False, require_open_window=False, text_only=False
)
ASSISTANT_RETRY_POLICY = RetryPolicy(
    name="assistant", require_human_state=True, require_open_window=True, text_only=True
)


def retry_policy_rejection(
    policy: RetryPolicy,
    *,
    message: Message,
    conversation: Conversation,
    latest_inbound_at: datetime | None,
    now: datetime | None = None,
) -> str | None:
    """First reason `message` may not be retried under `policy`, or None when eligible."""
    if message.direction != MessageDirection.OUTBOUND or message.delivery_status != DeliveryStatus.FAILED:
        return "only failed outbound messages can be retried"
    if policy.require_human_state and conversation.state != ConversationState.HUMAN:
        return "assistant retries require a human conversation"
    if policy.require_open_window:
        detail = reply_window_rejection(latest_inbound_at, now=now)
        if detail is not None:
            return detail
    if policy.text_only and message.msg_type != MessageType.TEXT:
        return "assistant retries only support text messages"
    return None


def assistant_retry_eligible(
    *,
    message: Message,
    conversation: Conversation,
    latest_inbound_at: datetime | None,
    now: datetime | None = None,
) -> bool:
    """D5: only failed text messages in a HUMAN conversation inside the 24h window retry."""
    return retry_policy_rejection(
        ASSISTANT_RETRY_POLICY,
        message=message,
        conversation=conversation,
        latest_inbound_at=latest_inbound_at,
        now=now,
    ) is None


@dataclass(frozen=True)
class RetryEligibility:
    """Shared retry-eligibility verdict for one message and consumer."""

    eligible: bool
    code: str | None = None
    detail: str | None = None
    next_step: str | None = None


RETRY_REASON_DETAILS = {
    "message_outcome_unknown": (
        "No pudimos confirmar si el mensaje fue entregado. "
        "Revisá su estado antes de volver a enviarlo."
    ),
    "message_in_progress": (
        "El mensaje se está enviando. Esperá a que termine antes de reintentarlo."
    ),
    "message_not_failed": "Solo se pueden reintentar mensajes con entrega fallida.",
    "template_requires_template_flow": (
        "Las plantillas fallidas se reenvían desde el flujo de plantillas aprobadas."
    ),
    "customer_merged": (
        "El cliente fue fusionado con otro registro. Iniciá un nuevo envío verificado."
    ),
    "customer_archived": (
        "El cliente está archivado. Desarchivalo antes de reintentar el envío."
    ),
    "conversation_closed": (
        "La conversación está cerrada. Reactivá la atención desde el flujo "
        "correspondiente antes de reintentar."
    ),
    "conversation_not_human": "Tomá el control de la conversación para reintentar.",
    "reply_window_expired": (
        "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada "
        "para volver a contactar al cliente."
    ),
    "original_recipient_unknown": (
        "No podemos verificar el destinatario del mensaje anterior. "
        "Iniciá un nuevo envío verificado."
    ),
    "recipient_changed": (
        "El destinatario cambió desde el intento anterior. Iniciá un nuevo envío verificado."
    ),
    "media_not_supported": "El asistente solo puede reintentar mensajes de texto.",
    "media_unavailable": (
        "El archivo original ya no está disponible. "
        "Adjuntalo nuevamente para enviar el mensaje."
    ),
    "request_id_reused": "El identificador de solicitud ya se usó para otra operación.",
    "expected_status_mismatch": "El estado esperado del mensaje no coincide.",
    "retry_outcome_unavailable": (
        "No pudimos recuperar el resultado del reintento anterior. "
        "Revisá el estado del mensaje."
    ),
    "delivery_failed": "No pudimos entregar el mensaje.",
}

RETRY_REASON_NEXT_STEP = {
    "message_outcome_unknown": "reconcile_delivery",
    "message_in_progress": "wait_in_progress",
    "message_not_failed": "none",
    "template_requires_template_flow": "use_approved_template",
    "customer_merged": "new_send_required",
    "customer_archived": "unarchive_customer",
    "conversation_closed": "reactivate_attention",
    "conversation_not_human": "take_control",
    "reply_window_expired": "use_approved_template",
    "original_recipient_unknown": "new_send_required",
    "recipient_changed": "new_send_required",
    "media_not_supported": "none",
    "media_unavailable": "attach_media_again",
    "request_id_reused": "none",
    "expected_status_mismatch": "none",
    "retry_outcome_unavailable": "none",
    "delivery_failed": "none",
}

RETRY_REASON_HTTP_STATUS = {
    "message_outcome_unknown": 409,
    "message_in_progress": 409,
    "message_not_failed": 409,
    "template_requires_template_flow": 422,
    "customer_merged": 409,
    "customer_archived": 409,
    "conversation_closed": 422,
    "conversation_not_human": 422,
    "reply_window_expired": 422,
    "original_recipient_unknown": 422,
    "recipient_changed": 409,
    "media_not_supported": 422,
    "media_unavailable": 422,
    "request_id_reused": 409,
    "expected_status_mismatch": 409,
    "retry_outcome_unavailable": 409,
    "delivery_failed": 502,
}

RETRY_CONSUMERS = frozenset({"panel", "assistant"})


def retry_http_status(code: str) -> int:
    """HTTP status mapped to one retry domain reason code."""
    return RETRY_REASON_HTTP_STATUS[code]


class RetryRejectedError(ConversationValidationError):
    """Domain refusal of one operator retry, carrying its reason code and HTTP status."""

    def __init__(self, code: str, *, detail: str | None = None, status: int | None = None):
        self.code = code
        super().__init__(
            detail if detail is not None else RETRY_REASON_DETAILS[code],
            status=status if status is not None else retry_http_status(code),
            code=code,
        )


def retry_rejection_http_error(exc: RetryRejectedError) -> HTTPException:
    """Structured HTTP error for one retry domain rejection (D4)."""
    return HTTPException(
        status_code=exc.status,
        detail={"code": exc.code, "message": exc.detail},
    )


def delivery_outcome_http_error(status) -> HTTPException | None:
    """Structured HTTP error for a non-SENT delivery outcome, or None when SENT (D4)."""
    value = status.value if isinstance(status, DeliveryStatus) else status
    if value == DeliveryStatus.SENT.value:
        return None
    if value == DeliveryStatus.UNKNOWN.value:
        code = "message_outcome_unknown"
    elif value in (DeliveryStatus.PENDING.value, DeliveryStatus.SENDING.value):
        code = "message_in_progress"
    else:
        code = "delivery_failed"
    return HTTPException(
        status_code=retry_http_status(code),
        detail={"code": code, "message": RETRY_REASON_DETAILS[code]},
    )


MESSAGE_WRITE_TEXT_PREVIEW_CHARS = 120
MESSAGE_WRITE_ERROR_PREVIEW_CHARS = 200
MESSAGE_WRITE_FIELDS = (
    "id",
    "conversation_id",
    "direction",
    "msg_type",
    "text",
    "delivery_status",
    "delivery_error",
    "delivery_attempts",
    "last_attempt_at",
    "delivered_at",
)


def _projection_enum(value):
    return value.value if isinstance(value, Enum) else value


def _projection_preview(value, limit: int):
    if value is None:
        return None
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _projection_iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def message_write_projection(message) -> dict:
    """Bounded 10-field write projection shared by panel retry outcome and assistant results."""
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "direction": _projection_enum(message.direction),
        "msg_type": _projection_enum(message.msg_type),
        "text": _projection_preview(message.text, MESSAGE_WRITE_TEXT_PREVIEW_CHARS),
        "delivery_status": _projection_enum(message.delivery_status),
        "delivery_error": _projection_preview(message.delivery_error, MESSAGE_WRITE_ERROR_PREVIEW_CHARS),
        "delivery_attempts": message.delivery_attempts,
        "last_attempt_at": _projection_iso(message.last_attempt_at),
        "delivered_at": _projection_iso(message.delivered_at),
    }


def recorded_retry_outcome(
    session: Session,
    message_id: int,
    request_id: str,
    *,
    conversation_id: int | None = None,
    actor: str | None = None,
) -> tuple[bool, dict | None]:
    """Return whether an outcome audit exists for this retry and its validated projection.

    `actor` bounds the lookup to the idempotency scope (actor + retry operation +
    request_id) so another actor's matching request_id never returns this outcome.
    """
    audits = session.scalars(
        select(AuditLog)
        .where(
            AuditLog.entity_id == str(message_id),
            AuditLog.action == "message.retry_outcome",
        )
        .order_by(AuditLog.id)
    ).all()
    matched = [
        entry
        for entry in audits
        if (entry.after or {}).get("request_id") == request_id
        and (actor is None or entry.actor == actor)
        and (
            conversation_id is None
            or (entry.after or {}).get("conversation_id") == conversation_id
        )
    ]
    if not matched:
        return False, None
    result = (matched[0].after or {}).get("result")
    if isinstance(result, dict) and set(result) == set(MESSAGE_WRITE_FIELDS):
        return True, {field: result[field] for field in MESSAGE_WRITE_FIELDS}
    return True, None


def retry_requested_audits(
    session: Session, request_id: str, *, actor: str | None = None
) -> list[AuditLog]:
    """Retry claims for one request_id, optionally scoped to the actor owning the idempotency scope."""
    statement = select(AuditLog).where(
        AuditLog.action == "message.retry_requested",
        AuditLog.after["request_id"].astext == request_id,
    )
    if actor is not None:
        statement = statement.where(AuditLog.actor == actor)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def record_retry_requested(
    session: Session, message: Message, actor: str, request_id: str
) -> AuditLog:
    """Record one retry claim inside the transaction that claims the delivery attempt."""
    return record_audit(
        session,
        actor=actor,
        action="message.retry_requested",
        entity="message",
        entity_id=str(message.id),
        after={"request_id": request_id, "conversation_id": message.conversation_id},
    )


def record_retry_outcome(
    session: Session, message: Message, request_id: str, *, actor: str | None = None
) -> AuditLog:
    """Record one retry's outcome atomically, once per request_id, without recipient data."""
    actor_name = actor
    existing = session.scalars(
        select(AuditLog)
        .where(
            AuditLog.entity_id == str(message.id),
            AuditLog.action == "message.retry_outcome",
        )
        .order_by(AuditLog.id)
    ).all()
    for entry in existing:
        if (entry.after or {}).get("request_id") == request_id and (
            actor_name is None or entry.actor == actor_name
        ):
            return entry
    if actor_name is None:
        for entry in session.scalars(
            select(AuditLog)
            .where(
                AuditLog.entity_id == str(message.id),
                AuditLog.action == "message.retry_requested",
            )
            .order_by(AuditLog.id.desc())
        ).all():
            if (entry.after or {}).get("request_id") == request_id:
                actor_name = entry.actor
                break
    if actor_name is None and message.author_id is not None:
        actor_name = session.scalar(select(User.username).where(User.id == message.author_id))
    from app.services import audit as audit_service

    return audit_service.record_audit(
        session,
        actor=actor_name or "system",
        action="message.retry_outcome",
        entity="message",
        entity_id=str(message.id),
        after={
            "request_id": request_id,
            "conversation_id": message.conversation_id,
            "result": message_write_projection(message),
        },
    )


def is_template_message(message: Message) -> bool:
    """A message carrying payload.template is a template even when stored as TEXT."""
    payload = getattr(message, "payload", None)
    return isinstance(payload, dict) and "template" in payload


def _retry_rejection(code: str) -> RetryEligibility:
    return RetryEligibility(
        eligible=False,
        code=code,
        detail=RETRY_REASON_DETAILS[code],
        next_step=RETRY_REASON_NEXT_STEP[code],
    )


def retry_eligibility(
    message: Message,
    conversation: Conversation,
    *,
    customer: Customer,
    latest_inbound_at: datetime | None,
    now: datetime | None = None,
    consumer: str = "panel",
    media_available: bool | None = None,
) -> RetryEligibility:
    """First blocking retry reason in the approved precedence order, or eligible."""
    if consumer not in RETRY_CONSUMERS:
        raise ValueError(f"unknown retry consumer: {consumer}")
    if message.delivery_status == DeliveryStatus.UNKNOWN:
        return _retry_rejection("message_outcome_unknown")
    if message.delivery_status in (DeliveryStatus.PENDING, DeliveryStatus.SENDING):
        return _retry_rejection("message_in_progress")
    if message.delivery_status != DeliveryStatus.FAILED:
        return _retry_rejection("message_not_failed")
    if is_template_message(message):
        return _retry_rejection("template_requires_template_flow")
    if customer.merged_into_customer_id is not None:
        return _retry_rejection("customer_merged")
    if customer.archived_at is not None:
        return _retry_rejection("customer_archived")
    if conversation.state == ConversationState.CLOSED:
        return _retry_rejection("conversation_closed")
    if conversation.state != ConversationState.HUMAN:
        return _retry_rejection("conversation_not_human")
    if reply_window_rejection(latest_inbound_at, now=now) is not None:
        return _retry_rejection("reply_window_expired")
    if message.recipient_phone is None:
        return _retry_rejection("original_recipient_unknown")
    if message.recipient_phone != conversation.wa_phone:
        return _retry_rejection("recipient_changed")
    if consumer == "assistant" and message.msg_type != MessageType.TEXT:
        return _retry_rejection("media_not_supported")
    if message.msg_type != MessageType.TEXT:
        if media_available is None:
            media_available = bool(message.stored_path)
        if not media_available:
            return _retry_rejection("media_unavailable")
    return RetryEligibility(eligible=True)


def retry_eligibility_for_message(
    session: Session,
    message: Message,
    conversation: Conversation,
    *,
    consumer: str = "panel",
    now: datetime | None = None,
) -> RetryEligibility:
    """Evaluate retry eligibility with the database and media-file context."""
    customer = session.get(Customer, conversation.customer_id)
    media_available = None
    if message.msg_type != MessageType.TEXT:
        media_available = False
        stored_path = message.stored_path
        if stored_path:
            try:
                with Path(stored_path).open("rb"):
                    pass
            except OSError:
                media_available = False
            else:
                media_available = True
    return retry_eligibility(
        message,
        conversation,
        customer=customer,
        latest_inbound_at=latest_inbound_at(session, conversation.id),
        now=now,
        consumer=consumer,
        media_available=media_available,
    )


def list_failed_messages(
    session: Session,
    *,
    conversation_id: int | None = None,
    customer_id: int | None = None,
    attempt_from: datetime | None = None,
    attempt_to: datetime | None = None,
    limit: int,
) -> list[tuple[Message, Conversation]]:
    """Currently-failed outbound messages by last attempt (created_at fallback).

    `attempt_from` is inclusive and `attempt_to` exclusive over the attempt timestamp.
    """
    attempt_at = func.coalesce(Message.last_attempt_at, Message.created_at)
    statement = (
        select(Message, Conversation)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.direction == MessageDirection.OUTBOUND,
            Message.delivery_status == DeliveryStatus.FAILED,
        )
    )
    if conversation_id is not None:
        statement = statement.where(Message.conversation_id == conversation_id)
    if customer_id is not None:
        statement = statement.where(Conversation.customer_id == customer_id)
    if attempt_from is not None:
        statement = statement.where(attempt_at >= attempt_from)
    if attempt_to is not None:
        statement = statement.where(attempt_at < attempt_to)
    statement = statement.order_by(attempt_at.desc(), Message.id.desc()).limit(limit)
    return [(message, conversation) for message, conversation in session.execute(statement).all()]


def send_operator_message(session: Session, conversation_id: int, actor: User, text: str, request_id: str, *, commit: bool = True, recipient: str | None = None, precondition_check=None) -> Message:
    """Persist and deliver one operator text message.

    With `commit=False` the caller owns the transaction boundary: the pending message row
    and its audit stay in the caller's transaction, and delivery is deferred to after the
    caller commits (the boundary never performs network I/O inside its savepoint). The
    panel keeps the default `commit=True` behavior: commit the pending row first, then
    deliver, so a Meta wait holds no database transaction.

    `precondition_check(session, conversation)` runs under the row lock before the
    conversation is read for eligibility: the assistant passes a check that revalidates
    the approved execution-context snapshot (Slice 4 pattern). `recipient` is the phone
    approved for this send; when present `deliver_message` uses exactly that value.
    """
    conversation = _lock_conversation(session, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    approved_phone = recipient if recipient is not None else conversation.wa_phone
    payload = {"text": text}
    existing = session.scalar(select(Message).where(Message.request_id == request_id, Message.direction == MessageDirection.OUTBOUND))
    if existing is not None:
        if existing.conversation_id != conversation_id or existing.text != text:
            _reject(session, conversation, actor, "message.send_rejected", request_id, "request_id already used for another message", payload, 409, commit=commit)
        error = delivery_outcome_http_error(existing.delivery_status)
        if error is not None:
            raise error
        return existing
    if precondition_check is not None:
        try:
            precondition_check(session, conversation)
        except ConversationValidationError as exc:
            _reject(session, conversation, actor, "message.send_rejected", request_id, exc.detail, payload, exc.status, commit=commit)
    detail = reply_eligibility_detail(session, conversation)
    if detail is not None:
        _reject(session, conversation, actor, "message.send_rejected", request_id, detail, payload, 422, commit=commit)
    message = Message(
        conversation_id=conversation_id, author_id=actor.id, request_id=request_id,
        direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT, text=text,
        status=MessageStatus.PROCESSED, delivery_status=DeliveryStatus.PENDING,
    )
    session.add(message)
    session.flush()
    try:
        with session.begin_nested():
            record_from_message(session, message, actor="operador")
            session.flush()
    except Exception:
        logger.exception("Could not extract commitment from operator message %s", message.id)
    conversation.last_message_at = datetime.now(timezone.utc)
    record_audit(session, actor=actor.username, action="message.send_requested", entity="message", entity_id=str(message.id), after={"request_id": request_id, "conversation_id": conversation_id, "text": text})
    if not commit:
        session.flush()
        return message
    session.commit()
    return deliver_message(message.id, recipient=approved_phone)


MEDIA_SIZE_LIMITS = {"image": 5 * 1024 * 1024, "video": 16 * 1024 * 1024, "audio": 16 * 1024 * 1024, "document": 100 * 1024 * 1024}


def send_operator_media(session: Session, conversation_id: int, *, path: Path, content_type: str, filename: str, caption: str | None, actor: User, request_id: str, commit: bool = True) -> Message:
    """Persist and synchronously deliver one operator-uploaded media message.

    Audio is normalized to a container Meta accepts *before* anything is stored or compared:
    normalizing afterwards would make a retry of the same recording look like a different message
    (the stored row says `audio/ogg`, the retry still says `audio/webm`) and the operator would get
    a 409 for a request that is genuinely the same one.
    """
    path = Path(path)
    kind = content_type.split("/", 1)[0].lower()
    msg_type = {"image": MessageType.IMAGE, "video": MessageType.VIDEO, "audio": MessageType.AUDIO}.get(kind, MessageType.DOCUMENT)
    limit = MEDIA_SIZE_LIMITS[msg_type.value]
    size_bytes = path.stat().st_size
    if size_bytes > limit:
        raise ValueError(f"{msg_type.value} file exceeds the {limit // (1024 * 1024)} MB limit")

    options = {"conversation_id": conversation_id, "caption": caption, "actor": actor, "request_id": request_id, "msg_type": msg_type, "commit": commit}
    if msg_type != MessageType.AUDIO:
        return _persist_operator_media(session, path=path, content_type=content_type, filename=filename, size_bytes=size_bytes, **options)

    original = path
    try:
        path, content_type = normalize_audio(original, content_type)
        filename = f"{Path(filename).stem}{AUDIO_SUFFIXES[content_type]}"
        size_bytes = path.stat().st_size
        return _persist_operator_media(session, path=path, content_type=content_type, filename=filename, size_bytes=size_bytes, **options)
    finally:
        if path != original:
            Path(path).unlink(missing_ok=True)


def _persist_operator_media(
    session: Session, *, conversation_id: int, path: Path, content_type: str, filename: str,
    caption: str | None, actor: User, request_id: str, msg_type: MessageType, size_bytes: int,
    commit: bool = True,
) -> Message:
    """Validate, store and deliver one media message whose file Meta can already accept."""
    conversation = session.scalar(select(Conversation).where(Conversation.id == conversation_id).with_for_update())
    if conversation is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    approved_phone = conversation.wa_phone
    payload = {"content_type": content_type, "filename": filename, "caption": caption, "size_bytes": size_bytes}
    existing = session.scalar(select(Message).where(Message.request_id == request_id, Message.direction == MessageDirection.OUTBOUND))
    if existing is not None:
        if existing.conversation_id != conversation_id or existing.content_type != content_type or existing.filename != filename or existing.caption != caption:
            _reject(session, conversation, actor, "message.send_rejected", request_id, "request_id already used for another message", payload, 409, commit=commit)
        error = delivery_outcome_http_error(existing.delivery_status)
        if error is not None:
            raise error
        return existing
    if conversation.state != ConversationState.HUMAN:
        _reject(session, conversation, actor, "message.send_rejected", request_id, "operator messages require human conversation", payload, 422, commit=commit)
    detail = reply_window_rejection(
        latest_inbound_at(session, conversation_id),
        now=datetime.now(timezone.utc),
    )
    if detail is not None:
        _reject(session, conversation, actor, "message.send_rejected", request_id, detail, payload, 422, commit=commit)

    settings = get_settings()
    media_dir = Path(settings.media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix
    safe_name = _safe_filename(f"{uuid.uuid4().hex}{ext}")
    stored_path = media_dir / safe_name
    shutil.copyfile(path, stored_path)
    message = Message(
        conversation_id=conversation_id, author_id=actor.id, request_id=request_id,
        direction=MessageDirection.OUTBOUND, msg_type=msg_type,
        status=MessageStatus.PROCESSED, delivery_status=DeliveryStatus.PENDING,
        stored_path=str(stored_path), content_type=content_type, filename=filename,
        size_bytes=size_bytes, caption=caption,
    )
    session.add(message)
    session.flush()
    conversation.last_message_at = datetime.now(timezone.utc)
    record_audit(session, actor=actor.username, action="message.send_requested", entity="message", entity_id=str(message.id), after={"request_id": request_id, "conversation_id": conversation_id, **payload})
    if not commit:
        session.flush()
        return message
    session.commit()
    return deliver_message(message.id, recipient=approved_phone)


def _legacy_retry_consumer(policy: RetryPolicy) -> str:
    """Map a legacy retry policy to the domain consumer that enforces the shared rules."""
    if policy.name == "assistant" or policy.text_only or policy.require_human_state:
        return "assistant"
    return "panel"


def _retry_operator_message(
    session: Session,
    conversation_id: int,
    message_id: int,
    actor: User,
    request_id: str,
    expected_status: str,
    *,
    policy: RetryPolicy = PANEL_RETRY_POLICY,
    recipient: str | None = None,
    precondition_check=None,
) -> tuple[Message, bool]:
    """Synchronous retry wrapper over the single retry delivery entry (`deliver_retry_message`).

    `created` is False when the exact `request_id` already claimed this message for this
    actor: the recorded outcome is returned without a new audit, attempt or send.
    """
    from app.services.send import deliver_retry_message

    try:
        result = deliver_retry_message(
            message_id,
            conversation_id=conversation_id,
            request_id=request_id,
            actor_id=actor.id,
            expected_status=expected_status,
            consumer=_legacy_retry_consumer(policy),
            recipient=recipient,
            precondition_check=precondition_check,
            session=session,
        )
    except RetryRejectedError as exc:
        raise retry_rejection_http_error(exc) from exc
    return result.message, result.created


def retry_operator_message(
    session: Session,
    conversation_id: int,
    message_id: int,
    actor: User,
    request_id: str,
    expected_status: str,
    *,
    policy: RetryPolicy = PANEL_RETRY_POLICY,
    recipient: str | None = None,
    precondition_check=None,
) -> Message:
    """Retry one failed outbound message through the single retry delivery entry."""
    message, _created = _retry_operator_message(
        session,
        conversation_id,
        message_id,
        actor,
        request_id,
        expected_status,
        policy=policy,
        recipient=recipient,
        precondition_check=precondition_check,
    )
    return message


def retry_operator_message_outcome(
    session: Session,
    conversation_id: int,
    message_id: int,
    actor: User,
    request_id: str,
    expected_status: str,
    *,
    policy: RetryPolicy = PANEL_RETRY_POLICY,
    recipient: str | None = None,
    precondition_check=None,
) -> tuple[Message, bool]:
    """Same contract as `retry_operator_message`, plus whether this call created the retry."""
    return _retry_operator_message(
        session,
        conversation_id,
        message_id,
        actor,
        request_id,
        expected_status,
        policy=policy,
        recipient=recipient,
        precondition_check=precondition_check,
    )
