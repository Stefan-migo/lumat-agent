"""handoff node — deriva bundle + human takeover (HH-1, HH-2, HH-3; T4.4).

Reached from every escalation trigger (handoff_gate pre-LLM triggers,
emergency weak hit, classify/route post-classification escalations — 2x
unknown, injection, SS-1 always_escalate, KB miss). On handoff:

- generates the CM-5 summary (LLM; a failure never blocks the escalation —
  the bundle uses a deterministic captured-data fallback)
- builds the HH-2 deriva bundle (history + summary + customer + captured)
  onto the case row via app/services/cases.py
- transitions the conversation to human through the domain transition gateway
  (`apply_transition`, HH-1 state_change event + audit/version)
- records the escalation trigger event (operador-visible) + an audit entry
- replies that a human will take over; the customer never repeats info (HH-2)

During `human` the webhook keeps persisting messages (HH-5); the bot never
runs again for the conversation (ingest boundary, no panel reply in H1).
"""

from __future__ import annotations

import logging
from app.chat.nodes.replies import render_reply
from app.chat.nodes.orchestrate import asks_for_change
from app.chat.nodes.summary import compose_fallback_summary, generate_summary
from app.chat.state import ConversationState
from app.db import session_scope
from app.models import (
    Conversation,
    ConversationState as ConversationStateEnum,
    Customer,
)
from app.services import prompts
from app.services.audit import record_audit
from app.services.cases import create_handoff_case
from app.services.realtime import record_activity
from app.services.settings import REPLY_TEXT_DEFAULTS, get_reply_texts

logger = logging.getLogger(__name__)

# The shipped generic handoff wording, used by every reason that has no text of
# its own (and as the fallback when a derivation text cannot be filled). This
# alias is the default the tests assert.
HANDOFF_REPLY = REPLY_TEXT_DEFAULTS["handoff"]

# S4: the six escalation reasons whose wording the customer reads. Every other
# reason (injection, emergency, cost limits, KB misses, unclear bookings…) keeps
# the generic `handoff` text, so a reason added later never ships copy nobody
# reviewed. The keys are `reply.texts` entries, editable from the panel.
DERIVATION_REPLY_KEYS: dict[str, str] = {
    "cobertura": "handoff_cobertura",
    "persona": "handoff_persona",
    "unknown_intent_thrice": "handoff_unknown_intent_thrice",
    "campo_sin_respuesta": "handoff_campo_sin_respuesta",
    "booking_unavailable": "handoff_booking_unavailable",
    "consent_declined": "capture_consent_refused",
    "consent_unclear": "capture_consent_unclear",
}


def _escalate_reason(state: ConversationState) -> str:
    """Label the escalation: post-classification reason > gate trigger."""
    return state.escalate_reason or state.handoff_reason or "handoff"


def derivation_reply(
    texts: dict[str, str],
    reason: str,
    captured: dict | None = None,
    *,
    change_request: bool = False,
) -> str:
    """The text the customer reads for this escalation reason (S4).

    Only the slot the chosen text declares is filled, and the coverage text falls
    back to the generic one when the captured comuna is missing: `render_text` is
    strict, so an unfilled `{{comuna}}` would otherwise reach the customer as
    literal braces or break the escalation.
    """
    key = (
        "handoff_ruptura"
        if reason == "ruptura"
        else DERIVATION_REPLY_KEYS.get(reason, "handoff")
    )
    placeholders = prompts.placeholders(texts[key])
    values: dict[str, str] = {}
    if "comuna" in placeholders:
        comuna = (captured or {}).get("comuna")
        if not comuna or comuna == "unknown":
            return render_reply(texts, "handoff")
        values["comuna"] = comuna
    if "equipo" in placeholders:
        captured_equipment = captured or {}
        equipment = captured_equipment.get("equipment_type")
        if (
            not isinstance(equipment, str)
            or not equipment.strip()
            or equipment == "unknown"
        ):
            equipment = captured_equipment.get("equipment")
        if (
            not isinstance(equipment, str)
            or not equipment.strip()
            or equipment == "unknown"
        ):
            equipment = "equipo"
        values["equipo"] = equipment
    reply = render_reply(texts, key, **values)
    if reason == "booking_unavailable" and change_request:
        reply = render_reply(texts, "handoff_booking_change_ack") + reply
    return reply


def handoff(state: ConversationState) -> dict:
    """Escalate to a human: deriva bundle + state -> human + reply + audit."""
    reason = _escalate_reason(state)

    with session_scope() as session:
        customer = session.get(Customer, state.customer_id)
    if state.cost_mode == "blocked":
        # SS-3: under a cost block NO LLM runs anywhere — the escalation
        # summary is skipped and the reply is the deterministic `handoff` text
        # from settings.
        summary_text = compose_fallback_summary(state)
    else:
        try:
            summary_text = generate_summary(state, customer)
        except Exception:
            logger.exception(
                "summary generation failed for handoff of conversation %s",
                state.conversation_id,
            )
            summary_text = compose_fallback_summary(state)

    with session_scope() as session:
        change_request = asks_for_change(
            (state.window[-1].get("text") or "") if state.window else ""
        )
        handoff_reply = derivation_reply(
            get_reply_texts(session),
            reason,
            state.captured,
            change_request=change_request,
        )
        conversation = session.get(Conversation, state.conversation_id)
        case = create_handoff_case(
            session, state, summary_text=summary_text, reason=reason
        )
        if conversation is not None:
            from app.services.conversations import apply_transition

            # Chosen safe behavior when a concurrent close (panel/farewell) won
            # the race and left the conversation CLOSED: the gateway keeps that
            # closure and closed_at intact and returns the locked row without
            # raising. The handoff still completes for this valid incoming
            # message (case bundle, activity, audit and reply) instead of
            # aborting the turn; no new state is invented and CLOSED is never
            # flipped back to HUMAN here.
            conversation = apply_transition(
                session,
                conversation.id,
                ConversationStateEnum.HUMAN,
                cause=f"handoff:{reason}",
                actor="rule",
            )
        record_activity(
            session,
            state.conversation_id,
            "escalation",
            cause=f"handoff:{reason}",
            actor="rule",
        )
        record_audit(
            session,
            actor="rule",
            action="conversation.handoff",
            entity="conversation",
            entity_id=str(state.conversation_id),
            after={"reason": reason, "case_id": case.id},
        )

    return {
        "escalate": True,
        "escalate_reason": reason,
        "summary": summary_text,
        "replies": [handoff_reply],
    }
