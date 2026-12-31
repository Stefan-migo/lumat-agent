"""summary node — conversation summary at completion (CM-5).

Generates a concise summary (motive, issue, classification, outcome) with
gpt-4o-mini, stores it on the conversation AND the case, and records the LLM cost
on the current message (D6 via T3.6 costs). The customer identity and the raw
captured dump are NOT part of it (F2a / S5): the panel prints the identity in
`Datos del cliente` and the captured data as a difference against the ficha.

The escalation path does NOT go through this node since T4.4: the handoff
node calls the same `generate_summary` and owns the escalation reply + state
transition + deriva bundle (HH-2). This node only serves capture completion.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.config import get_settings
from app.chat.nodes.replies import render_reply
from app.chat.slot_window import when_label
from app.chat.state import ConversationState
from app.db import session_scope
from app.models import Appointment, AppointmentStatus, Case, Conversation, Customer
from app.services import prompts
from app.services.costs import record_llm_cost
from app.services.llm import CHAT_MODEL, openai_client
from app.services.settings import get_reply_texts
from app.services.users import technician_display_name

# What the summary prompt states when the agenda holds no visit. Deliberately not a
# `reply.texts` value: those are written in the customer's second person
# ("No tienes visitas agendadas por ahora"), and this line is read by the model
# that writes the operator's summary.
_NO_BOOKED_VISIT = "ninguna"

# State values the capture writes before it knows the answer; they are not facts to print.
_UNUSABLE_VALUES = frozenset({"", "unknown", "_pending", "none", "null"})


def _usable(value: object) -> str | None:
    """A state value worth printing, or None: placeholders and non-strings are not facts."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and text.casefold() not in _UNUSABLE_VALUES else None


def compose_fallback_summary(
    state: ConversationState, booked_visit: str | None = None
) -> str:
    """Compose the summary from the case state without reading conversation text.

    Same contract as the prompt (F2a / S5): motive, classification and next step only. The captured
    dump that used to be printed here is gone — the equipment and the problem are not lost, the
    panel's captured difference view owns them (F2b), and restating them in the summary is exactly
    the duplication this phase removes. Nothing the customer said about themselves appears either:
    the identity belongs to `Datos del cliente`, never to the summary.
    """
    case = state.case or {}
    sentences: list[str] = []
    motive = _usable(case.get("service"))
    if motive:
        sentences.append(f"Motivo: {motive}.")
    classification = ", ".join(
        f"{label} {value}"
        for label, value in (
            ("prioridad", _usable(case.get("priority"))),
            ("estado", _usable(case.get("status"))),
        )
        if value
    )
    if classification:
        sentences.append(f"Clasificación: {classification}.")
    if booked_visit:
        # The one next step the machine can state without inventing it: the visit the agenda holds.
        sentences.append(f"Siguiente paso: visita agendada — {booked_visit}.")
    return " ".join(sentences) or "Solicitud registrada sin detalle del problema."


def _booked_visit(session, state: ConversationState) -> str | None:
    """The earliest upcoming booked visit, rendered for a reader, or None.

    Read from the agenda the booking wrote, never from `captured["availability"]`:
    that is the preference the customer named, and a preference is not a booking.
    Measured in production, conversation 52 — the stored summary said «aún no
    agendada» while the appointment was `booked`.
    """
    customer_id = getattr(state, "customer_id", None)
    if not customer_id:
        return None
    appointment = session.scalar(
        select(Appointment)
        .where(
            Appointment.customer_id == customer_id,
            Appointment.status == AppointmentStatus.BOOKED,
            Appointment.starts_at > datetime.now(timezone.utc),
        )
        .order_by(Appointment.starts_at)
        .limit(1)
    )
    if appointment is None:
        return None
    texts = get_reply_texts(session)
    technician = technician_display_name(
        session, appointment.technician_id
    ) or render_reply(texts, "appointment_technician_unassigned")
    return render_reply(
        texts,
        "appointment_line",
        fecha=when_label(appointment.local_start),
        servicio=appointment.service,
        tecnico=technician,
    )


def _summary_context(
    state: ConversationState,
    booked_visit: str = _NO_BOOKED_VISIT,
) -> dict:
    """Return the prompt-template slot values for a summary render (task 3.3).

    ``generate_summary`` renders these into ``prompts/summary.md``. `booked_visit`
    is the agenda fact of S1, read by the caller so this function stays pure and
    the prompt never has to infer a visit from the captured preference.

    F2a (S5): no customer identity and no captured dump. The identity belongs to
    `Datos del cliente` and the captured data surfaces where it differs from the
    ficha (F2b); the summary states the motive, the classification and the next
    step only. The template renders strictly, so a key left here without a slot
    is a ``KeyError`` — the removal is enforced by both sides.
    """
    return {
        "conversation_id": state.conversation_id,
        "turn": state.turn,
        "intent": state.intent,
        "case": state.case or {},
        "booked_visit": booked_visit,
        "escalate": state.escalate,
        "escalate_reason": state.escalate_reason or "-",
    }


def generate_summary(state: ConversationState, customer: Customer | None) -> str:
    """LLM summary persisted on conversation + case (CM-5); returns the text.

    Shared by the summary node (completion) and the handoff node (escalation,
    T4.4). Records the LLM cost on the current message (D6). ``customer`` stays in
    the signature because the nodes resolve it, but F2a (S5) removed the identity
    from the summary contract: the model never sees it, so it cannot repeat it.
    """
    del customer  # F2a (S5): the summary no longer states the customer identity.
    with session_scope() as session:
        booked_visit = _booked_visit(session, state)
    context = _summary_context(state, booked_visit or _NO_BOOKED_VISIT)

    client = openai_client()
    response = client.chat.completions.create(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": prompts.load("personas/summary.md")},
            {"role": "user", "content": prompts.render("prompts/summary.md", **context)},
        ],
        temperature=0,
    )
    summary_text = (response.choices[0].message.content or "").strip()
    if not summary_text:
        # Only a real visit is a fact worth stating here; «ninguna» is the prompt's
        # empty form, and a fallback that says nothing but that is worse than the
        # generic sentence below.
        summary_text = compose_fallback_summary(state, booked_visit)

    with session_scope() as session:
        conv = session.get(Conversation, state.conversation_id)
        if conv is not None:
            conv.summary = summary_text
        case = session.scalar(
            select(Case)
            .where(Case.conversation_id == state.conversation_id)
            .order_by(Case.id.desc())
            .limit(1)
        )
        if case is not None:
            case.summary = summary_text
        record_llm_cost(
            session,
            message_id=state.window[-1]["id"] if state.window else 0,
            model=CHAT_MODEL,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            origin="chatbot",
            purpose="summary",
            provider=get_settings().chat_provider,
        )
    return summary_text


def summary(state: ConversationState) -> dict:
    """CM-5: summary at completion (capture finished); escalation summaries
    are generated by the handoff node."""
    with session_scope() as session:
        customer = session.get(Customer, state.customer_id)
    return {"summary": generate_summary(state, customer)}
