"""Conversation state — rebuilt from the DB per message (design D2).

The conversation graph runs without a LangGraph checkpointer: every message
reconstructs the state from Postgres (messages table is the source of truth,
D2). `ConversationState` doubles as the LangGraph state schema (dataclass),
so nodes mutate/return field updates and `from_db` seeds the initial dict.

CM-1: on first contact the bot sends an open greeting; on repeat
the flow resumes from the stored state (window/turn/captured), never from
scratch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from operator import add
from typing import Annotated

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.chat.slot_window import when_label
from app.models import (
    Appointment,
    AppointmentStatus,
    Conversation,
    ConversationEvent,
    ConversationState as ConvState,
    Customer,
    Message,
    MessageDirection,
    MessageType,
)
from app.services.customers import get_or_create_customer
from app.services.memory import load_customer_context, close_conversation
from app.services.realtime import stage_event
from app.services.settings import MESSAGE_DEFAULTS
from app.services.users import technician_display_name

# Context window: last N messages of the conversation (design Data Flow).
WINDOW_SIZE = 10

# F6b/S3 (automatizaciones-f6): 24 h of conversation inactivity resets the
# bot flow (turn counter + stale pending capture marker) while keeping
# history, customer data and memories.
INACTIVITY_RESET = timedelta(hours=24)

# Standard replies (SS-5 settings source).
GREETING_HEADER = MESSAGE_DEFAULTS["greeting"]
# First turn where the customer already stated their need (no re-ask).
GREETING_SHORT_HEADER = MESSAGE_DEFAULTS["greeting_short"]


def collapse_trailing_burst(window: list[dict]) -> list[dict]:
    """Merge the customer's trailing inbound run into ONE utterance.

    chat-rafagas S1: every message the customer sent before the bot answered is
    one turn. Merging here, in the window the whole graph reads, keeps the blast
    radius to one place: `window[-1]["text"]` still means "what the customer is
    saying now", and the transcript shows the burst as one line instead of two
    user turns with no bot reply in between (which is what production answered
    badly on 2026-11-06).

    Only the in-flight burst is merged: `processing` is the marker the webhook
    sweep sets on the messages of the turn it is about to run. History keeps the
    rows it already wrote, so a conversation whose inbound history has no bot
    replies between messages (a human takeover, an older crash) is not rewritten
    into a single blob.
    """
    if len(window) < 2 or window[-1].get("direction") != "inbound":
        return window
    if window[-1].get("status") != "processing":
        return window
    if window[-1].get("msg_type") == "other":
        # Meta onboarding/system text is not the customer speaking: merging it into
        # the utterance is the "onboarding text entered as customer content" defect
        # the ingest guard already avoids for the graph run.
        return window
    start = len(window) - 1
    while (
        start > 0
        and window[start - 1].get("direction") == "inbound"
        and window[start - 1].get("status") == "processing"
        and window[start - 1].get("msg_type") != "other"
    ):
        start -= 1
    if start == len(window) - 1:
        return window
    burst = window[start:]
    texts = [message["text"] for message in burst if message.get("text")]
    if not texts:
        return window
    merged = dict(burst[-1])
    merged["text"] = "\n".join(texts)
    return [*window[:start], merged]


def _transcript_line(direction: str, text: str) -> str:
    return f"{'Cliente' if direction == 'inbound' else 'Asistente'}: {text}"


def conversation_transcript(window: list[dict], limit: int = 6) -> str:
    """Render recent prior turns, excluding the current message."""
    prior_messages = window[:-1]
    messages = prior_messages[-limit:] if limit > 0 else []
    if not messages:
        return "(sin mensajes previos)"
    return "\n".join(
        _transcript_line(message["direction"], message["text"])
        for message in messages
    )


def previous_conversation_context(session: Session, conversation: Conversation) -> str | None:
    """F6b/T4 (S4): summary + last messages of the closed thread this one continues."""
    previous_id = conversation.previous_conversation_id
    if previous_id is None:
        return None
    previous = session.get(Conversation, previous_id)
    if previous is None or previous.customer_id != conversation.customer_id:
        return None
    parts: list[str] = []
    if previous.summary:
        parts.append(f"Resumen de la conversación anterior: {previous.summary}")
    messages = session.scalars(
        select(Message)
        .where(Message.conversation_id == previous_id)
        .order_by(Message.id.desc())
        .limit(WINDOW_SIZE)
    ).all()
    if messages:
        lines = []
        for message in reversed(messages):
            text = (
                message.transcript
                if message.msg_type == MessageType.AUDIO and message.transcript
                else message.text or ""
            )
            direction = (
                "inbound" if message.direction == MessageDirection.INBOUND else "outbound"
            )
            lines.append(_transcript_line(direction, text))
        parts.append("Conversación anterior:\n" + "\n".join(lines))
    return "\n\n".join(parts) or None


def greeting(header: str = GREETING_HEADER) -> str:
    """The CM-1 first-contact open greeting."""
    return header


def get_or_create_conversation(session: Session, customer: Customer, phone_e164: str) -> Conversation:
    """Return the open conversation for a customer; create it if none is open.

    Closed conversations are never reopened: a new inbound after close opens a
    new conversation on the same customer (CR-5), keeping history linked.

    S2/P-02: the lookup/creation runs under a transaction-scoped advisory lock
    keyed on the customer id, so concurrent inbound messages, retries or
    repeated deliveries cannot create two open conversations for one customer.
    """
    from app.services.idempotency import acquire_conversation_creation_lock

    if customer.id is not None:
        acquire_conversation_creation_lock(session, customer_id=customer.id)
    conversation = session.scalar(
        select(Conversation)
        .where(
            Conversation.customer_id == customer.id,
            Conversation.state != ConvState.CLOSED,
        )
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        .limit(1)
    )
    if conversation is None:
        previous = session.scalar(
            select(Conversation)
            .where(
                Conversation.customer_id == customer.id,
                Conversation.state == ConvState.CLOSED,
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(1)
        )
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=phone_e164,
            previous_conversation_id=previous.id if previous is not None else None,
        )
        session.add(conversation)
        session.flush()
    return conversation


def unknown_streak(session: Session, conversation_id: int) -> int:
    """Count unknown intents since the last understood classified turn.

    H06/D6 measured the counter as an accumulated total, so two failures
    separated by an understood turn still escalated. Only the current
    consecutive streak should count.
    """
    events = session.scalars(
        select(ConversationEvent)
        .where(ConversationEvent.conversation_id == conversation_id)
        .order_by(ConversationEvent.id.desc())
        .limit(50)
    )
    streak = 0
    for event in events:
        if event.event == "unknown_intent":
            streak += 1
        elif (
            event.event == "classified"
            and event.cause
            and event.cause.startswith("intent:")
            and event.cause != "intent:unknown"
        ):
            break
    return streak


def drop_pending_capture(captured: dict | None) -> dict | None:
    """Return captured data without the stale `_pending` flow marker.

    A copy without `_pending` is returned only when the marker is present, so
    every other captured field, `_skipped` and `_asked` survive untouched and
    data without the marker keeps its identity (a no-op).
    """
    if isinstance(captured, dict) and "_pending" in captured:
        updated = dict(captured)
        updated.pop("_pending", None)
        return updated
    return captured


def _apply_conversation_state(
    session: Session,
    conversation: Conversation,
    new_state: ConvState,
    *,
    cause: str,
    actor: str = "rule",
) -> Conversation:
    """Private apply step for one already-authorized conversation transition.

    Only the domain gateway (`app.services.conversations`) calls this: it owns
    the transition matrix, row lock, version bump, and `conversation.state_changed`
    audit. This helper writes the `state_change` operador-visible event
    (timestamp + cause + actor), stamps or clears `closed_at` coherently, runs
    the close handler, and stages the realtime event. A no-op writes nothing.
    """
    if conversation.state == new_state:
        return conversation
    previous_state = conversation.state
    before = previous_state.value
    if previous_state == ConvState.HUMAN and new_state == ConvState.BOT:
        # F6b/T5 (S5): returning attention to the bot drops the stale capture
        # marker while keeping every captured field, `_skipped` and turn_count
        # so the flow resumes instead of re-asking answered questions.
        updated_captured = drop_pending_capture(conversation.captured_data)
        if updated_captured is not conversation.captured_data:
            conversation.captured_data = updated_captured
    conversation.state = new_state
    if new_state == ConvState.CLOSED:
        conversation.closed_at = datetime.now(timezone.utc)
        # MEM-4/CM-9: fire the close handler — upsert the customer_memo
        # (reusing conversation.summary VERBATIM) + persist observations.
        # The summary is consumed, never rewritten (CM-9 boundary).
        close_conversation(
            session,
            conversation,
            acta_text=conversation.summary or "",
        )
    elif previous_state == ConvState.CLOSED or new_state == ConvState.BOT:
        # S1/P-01: reopening clears the stale closure timestamp; leaving CLOSED
        # through the emergency exception must keep state and closed_at coherent.
        conversation.closed_at = None
    session.add(
        ConversationEvent(
            conversation_id=conversation.id,
            event="state_change",
            cause=f"{before}->{new_state.value}: {cause}",
            actor=actor,
        )
    )
    session.flush()
    stage_event(
        session,
        type="conversation",
        conversation_id=conversation.id,
        data={
            "conversation_id": conversation.id,
            "from_state": before,
            "state": new_state.value,
            "cause": cause,
            "actor": actor,
        },
    )
    return conversation


@dataclass
class ConversationState:
    """Per-conversation state (design Data Model: state.py).

    `case` holds the case classification dict {service, priority, status};
    `captured` holds the progressive capture fields (CM-2); `window` is the
    last WINDOW_SIZE messages; `replies` accumulates bot replies produced by
    the graph run (persisted/sent by run_conversation).
    """

    customer_id: int
    conversation_id: int
    phone: str
    turn: int = 0
    intent: str | None = None
    # D9: topics detected in this turn, retained for downstream multi-topic handling.
    intents: list[str] = field(default_factory=list)
    case: dict = field(default_factory=dict)
    captured: dict = field(default_factory=dict)
    # CI-3b: capturable fields extracted from this turn's free text by the
    # classifier (never consent); merged into `captured` by the capture node.
    extracted: dict = field(default_factory=dict)
    summary: str | None = None
    # F6b/T4 (S4): closed-thread summary + transcript injected for a new
    # conversation; None for an original thread (or one with no linked history).
    previous_context: str | None = None
    emergency: bool = False
    # set by the emergency_gate: "strong" | "weak" | None (EM-1/EM-5, T4.2)
    emergency_hit: str | None = None
    # set by the handoff_gate: deterministic pre-LLM trigger (HH-3, T4.4)
    handoff_reason: str | None = None
    # set by the cost_gate (SS-3, T4.5): "normal" | "conservative" | "blocked".
    # Computed fresh from the DB sums every run — never persisted (D2).
    cost_mode: str = "normal"
    escalate: bool = False
    escalate_reason: str | None = None
    # S7 (`odd/tasks/emergencia-turno-siguiente.md`): set by the ownership gate when
    # a human or a closure owns the conversation. The turn produces no reply and does
    # not advance the counter; the emergency strong hit never reaches that gate.
    channel_muted: bool = False
    unknown_count: int = 0
    next_step: str = "receive"
    # CI-2: set by orchestrate when a mid-capture deviation was dispatched to a
    # sub-graph; the sub-graph's answer is followed by resuming the pending field.
    capture_paused: bool = False
    # A prior graph node already answered this turn; capture still stores data and
    # routes derivations, but does not send or charge an unsent field question.
    capture_silent: bool = False
    # H2 orchestrator (design.md line 47): which sub-agent the orchestrator
    # dispatched to for this turn (None when no sub-graph runs).
    active_sub_agent: str | None = None
    # AO-8: bounded KB retry counter consumed by the research_triage sub-graph
    # (≤1 retry, then handoff) — never grows unbounded in a single turn.
    triage_retry: int = 0
    # S4/H04: the chunk set this turn's retrieval returned, recorded by the
    # research_triage sub-graph and consumed by `respond` so the turn retrieves
    # once instead of twice. `None` means "no retrieval yet" (a turn routed
    # straight to `respond`); `[]` means "retrieved and missed". Rebuilt per
    # message (D2), so it never leaks into the next turn.
    retrieval: list[dict] | None = None
    window: list[dict] = field(default_factory=list)
    # accumulator: nodes append their replies (reducer merges, last-write-wins off)
    replies: Annotated[list, add] = field(default_factory=list)
    # CM-1 first-turn greeting chosen by `receive` (full greeting for a bare
    # greeting, short greeting when the customer already stated their need).
    # `run_conversation` fuses it with the turn's answer into one message.
    first_turn_greeting: str = ""
    # CM-7: the customer's persistent memory context, loaded from the DB for
    # this message (empty string on first contact -> reply never blocked).
    memory_context: str = ""
    booking: dict | None = None
    # T4/D3: the preset-message id the classifier picked this turn (None = none).
    template_id: str | None = None

    @classmethod
    def from_db(
        cls,
        session: Session,
        conversation_id: int,
        through_message_id: int | None = None,
    ) -> "ConversationState":
        """Rebuild the state from the DB for one message (D2, no checkpointer)."""
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            raise ValueError(f"conversation {conversation_id} not found")

        window_query = select(Message).where(Message.conversation_id == conversation_id)
        if through_message_id is not None:
            window_query = window_query.where(Message.id <= through_message_id)
        last_messages = session.scalars(
            window_query
            .order_by(Message.id.desc())
            .limit(WINDOW_SIZE)
        ).all()
        window = collapse_trailing_burst([
            {
                "id": m.id,
                "direction": m.direction.value,
                "msg_type": m.msg_type.value,
                "transcript": m.transcript,
                **({"payload": m.payload} if m.msg_type == MessageType.LOCATION else {}),
                "text": (
                    m.transcript
                    if m.msg_type == MessageType.AUDIO and m.transcript
                    else m.text
                ),
                "status": m.status.value,
                "created_at": m.created_at,
            }
            for m in reversed(last_messages)
        ])
        appointment = session.scalar(
            select(Appointment)
            .where(
                Appointment.customer_id == conversation.customer_id,
                Appointment.status == AppointmentStatus.BOOKED,
                # S11 (chatbot-realismo-conversacional): "the visit the customer has"
                # means one that has not started. Without this filter production #23
                # answered a 2026-10-29 conversation with "Tienes una visita agendada
                # para el 28/10": yesterday, injected into the KB prompt as current.
                Appointment.starts_at > datetime.now(timezone.utc),
            )
            .order_by(Appointment.starts_at.desc())
            .limit(1)
        )
        # S3 (chat-rafagas): a turn is a burst, not a message. Counting inbound
        # rows made a first contact that arrived as two messages look like turn 2,
        # which silently disabled every `turn <= 1` first-contact rule. The counter
        # holds the turns already answered, so this run is the next one.
        turn = conversation.turn_count + 1
        # HH-3: persist the consecutive unknown-intent streak across state rebuilds (D2).
        unknown_count = unknown_streak(session, conversation_id)
        return cls(
            customer_id=conversation.customer_id,
            conversation_id=conversation_id,
            phone=conversation.wa_phone,
            turn=int(turn),
            unknown_count=int(unknown_count),
            captured=dict(conversation.captured_data or {}),
            window=window,
            summary=conversation.summary,
            previous_context=previous_conversation_context(session, conversation),
            memory_context=load_customer_context(session, conversation.customer_id),
            booking=(
                {
                    "service": appointment.service,
                    "label": when_label(appointment.local_start),
                    "status": appointment.status.value,
                    # D4 (odd/tasks/appointment-status-query.md): who is coming is
                    # part of the visit. Empty string means nobody is named on it,
                    # which each caller renders in its own words.
                    "technician": technician_display_name(
                        session, appointment.technician_id
                    ),
                }
                if appointment
                else None
            ),
        )
