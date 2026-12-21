"""emergency node (EM-2, EM-3; T4.2, weak path migrated in T4.4).

Runs ONLY via the emergency gate on a STRONG hit — the full deterministic
safety protocol. No LLM on this path (design D4: no LLM validation on
emergency). The weak hit no longer lands here: since T4.4 the gate routes
`weak` straight to the handoff node, so EM-5 escalation and every other
escalation share the same human/escalate flow (HH-2 deriva bundle + state ->
human). This node is the protocol, not the handoff.

Strong hit (EM-3):
- abandons capture (EM-2): the reply is the safety protocol, never the next
  capture question
- delivers settings `emergency.protocol` (approved safety steps, contacts and
  the technician-notified confirmation; the owner/technician notification fires
  below). The content is editable from the panel but is never the gate: a
  strong hit fires from `emergency.keywords` before any of this is read.
- flags the case row (emergency, status=escalado, escalated_at) through the
  cases service (T4.4)
- conversation.state -> human through `set_conversation_state` (HH-1:
  transition recorded with actor=system)
- audit entry (SH-5) + operador-visible conversation_event
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.chat.state import ConversationState, set_conversation_state
from app.db import session_scope
from app.models import (
    Case,
    Conversation,
    ConversationEvent,
    ConversationState as ConversationStateEnum,
    Customer,
)
from app.services.audit import record_audit
from app.services.cases import get_or_create_case, lock_case, set_case_status
from app.services.customers import (
    CLOSED_CUSTOMER_STATES,
    NewCycleAuthorization,
    authorization_with_relation,
    lock_customer,
    recalculate_customer_state,
)
from app.services.notify import (
    enqueue_emergency_notification,
    send_emergency_notification,
)
from app.services.notifications import notify_admins
from app.services.realtime import record_activity
from app.services.settings import get_emergency_protocol

logger = logging.getLogger(__name__)


def _protocol_replies(session) -> list[str]:
    """EM-3: safety instructions + contacts + technician-notified blocks."""
    protocol = get_emergency_protocol(session)
    instructions = protocol["safety_instructions"]
    contacts = protocol["contacts"]
    notify = protocol["notify_message"]
    safety_reply = "INSTRUCCIONES DE SEGURIDAD:\n" + "\n".join(
        f"- {step}" for step in instructions
    )
    contacts_reply = "CONTACTOS DE EMERGENCIA:\n" + "\n".join(
        f"- {contact}" for contact in contacts
    )
    return [safety_reply, contacts_reply, notify]


def _notify_emergency(*, case_id: int, conversation_id: int, customer_id: int, context: str) -> None:
    """Deliver the EM-4 alert after the safety transaction has committed.

    The pending operation was enqueued inside the safety transaction, so a
    crash before this call leaves a durable row that the notification sweep
    recovers. The customer/case locks are released before this network-capable
    step, and `process_operation` releases its own claim before provider I/O,
    so no database lock spans an external send. Any bookkeeping error in this
    post-commit step (session open, lookup, claim commit, flush) is contained
    here so it never escapes into the safety response.
    """
    try:
        _deliver_emergency_alert(
            case_id=case_id,
            conversation_id=conversation_id,
            customer_id=customer_id,
            context=context,
        )
    except Exception:
        logger.exception(
            "emergency notification failed for conversation %s",
            conversation_id,
        )


def _deliver_emergency_alert(*, case_id: int, conversation_id: int, customer_id: int, context: str) -> None:
    """Post-commit durability handoff; errors are contained by `_notify_emergency`."""
    with session_scope() as session:
        case = session.get(Case, case_id)
        conversation = session.get(Conversation, conversation_id)
        customer = session.get(Customer, customer_id)
        if (
            case is None
            or conversation is None
            or customer is None
            or case.notified_at is not None
        ):
            return
        send_emergency_notification(
            session,
            case,
            customer,
            conversation,
            context=context,
            yield_transaction=True,
        )


def emergency(state: ConversationState) -> dict:
    """Run the safety protocol (EM-3). The gate only routes strong hits here."""
    context = state.window[-1]["text"] if state.window else ""
    with session_scope() as session:
        # Global lock order: Customer -> Case. The safety transaction stays
        # tight; notification runs after commit so no row lock spans the call.
        customer = lock_customer(session, state.customer_id)
        was_closed = bool(
            customer is not None and customer.state in CLOSED_CUSTOMER_STATES
        )
        conversation = session.get(Conversation, state.conversation_id)
        if conversation is not None:
            set_conversation_state(
                session,
                conversation,
                ConversationStateEnum.HUMAN,
                cause="emergency_strong_hit",
                actor="system",
            )
        case = get_or_create_case(session, state.conversation_id, state.customer_id)
        locked_case = lock_case(session, case.id)
        if locked_case is not None:
            case = locked_case
        case.emergency = True
        set_case_status(case, "escalado")
        case.escalated_at = datetime.now(timezone.utc)
        if was_closed and customer is not None:
            # S17 6.4: an emergency may reopen operational attention, audited
            # under its own cause and never represented as a commercial chance.
            authorization = NewCycleAuthorization(
                expected_state=customer.state,
                actor="system",
                channel="auto_emergency",
                reason="emergency_case",
                operation="chat.emergency",
                approved_customer_id=customer.id,
            )
            authorization = authorization_with_relation(
                authorization, case_id=case.id
            )
            recalculate_customer_state(
                session,
                customer,
                actor=authorization.actor,
                new_cycle=authorization,
            )
        record_activity(
            session,
            state.conversation_id,
            "escalation",
            # `origin:reason`, the shape `handoff` already writes (`handoff:<reason>`)
            # and the one analytics filters on. The state change above keeps its own
            # `emergency_strong_hit` cause; this event names its origin instead.
            cause="emergency:strong_hit",
            actor="system",
        )
        session.add(
            ConversationEvent(
                conversation_id=state.conversation_id,
                event="emergency",
                cause="strong_hit",
                actor="system",
            )
        )
        record_audit(
            session,
            actor="system",
            action="conversation.emergency_detected",
            entity="conversation",
            entity_id=str(state.conversation_id),
            after={"hit": "strong"},
        )
        case_id = case.id
        if customer is not None and conversation is not None:
            # S17 6.4 / L13(a): enqueue the owner alert in this same safety
            # transaction so a crash after commit cannot silently lose it. The
            # savepoint keeps the safety state even if the enqueue write fails.
            try:
                with session.begin_nested():
                    enqueue_emergency_notification(
                        session,
                        case=case,
                        customer=customer,
                        conversation=conversation,
                        context=context,
                    )
            except Exception as exc:
                logger.exception(
                    "emergency alert enqueue failed for case %s; safety state kept",
                    case.id,
                )
                try:
                    with session.begin_nested():
                        record_audit(
                            session,
                            actor="system",
                            action="notification.enqueue_failed",
                            entity="case",
                            entity_id=str(case.id),
                            after={
                                "channel": "whatsapp",
                                "idempotency_key": f"case:{case.id}:emergency",
                                "error": str(exc)[:1000],
                            },
                        )
                except Exception:
                    logger.exception(
                        "emergency enqueue failure audit could not be recorded for case %s",
                        case.id,
                    )
            # The operator panel notice is durable with the safety state as
            # well (dedupe key `emergencia:{case.id}`); it is DB-only, no
            # external call happens under the customer/case locks.
            try:
                with session.begin_nested():
                    notify_admins(
                        session,
                        title="Emergencia detectada",
                        content=f"Se detectó una emergencia en el caso #{case.id}.",
                        source="emergencia",
                        event="emergency.detected",
                        source_id=case.id,
                        dedupe_key=f"emergencia:{case.id}",
                        # The notice is about the case, but the place to act on it is the conversation
                        # where it happened: that is where the operator reads it and answers.
                        destination_entity="conversation",
                        destination_id=conversation.id,
                        # `responsible_id` is the assignment the panel already owns: the operator who
                        # took this conversation. No new field, no second notion of ownership.
                        recipient_user_ids=(
                            [conversation.responsible_id]
                            if conversation.responsible_id is not None else None
                        ),
                    )
            except Exception:
                logger.exception(
                    "emergency panel notice failed for case %s", case.id
                )
        else:
            logger.error(
                "emergency alert skipped: missing customer or conversation for case %s",
                case.id,
            )
        replies = _protocol_replies(session)

    # EM-4: notify the owner/technician (WhatsApp template, email fallback)
    # after the safety state is durable. A notification failure, including a
    # bookkeeping error in its own transaction, never blocks the safety reply.
    try:
        _notify_emergency(
            case_id=case_id,
            conversation_id=state.conversation_id,
            customer_id=state.customer_id,
            context=context,
        )
    except Exception:
        logger.exception(
            "emergency notification failed for conversation %s",
            state.conversation_id,
        )

    return {
        "emergency": True,
        "escalate": True,
        "escalate_reason": "emergency",
        "replies": replies,
    }
