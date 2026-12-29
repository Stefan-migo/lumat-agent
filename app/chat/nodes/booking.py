"""Deterministic customer-confirmed appointment booking."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from app.chat.nodes.replies import render_reply
from app.chat.slot_window import (
    SlotWindow,
    choice_clock,
    ordinal_position,
    resolve_window,
    slot_label,
    when_label,
    window_label,
)
from app.chat.state import ConversationState
from app.db import session_scope
from app.models import (
    Appointment,
    AppointmentStatus,
    Case,
    Conversation,
    Message,
    MessageDirection,
    MessageType,
    User,
)
from app.services import customers as customers_service
from app.services import scheduling
from app.services import technician_schedule
from app.services.settings import (
    MESSAGE_DEFAULTS,
    get_booking_lead_minutes,
    get_hours_timezone,
    get_message,
    get_reply_texts,
    get_service_duration,
)
from zoneinfo import ZoneInfo

OFFER_TTL = timedelta(minutes=30)
MAX_INVALID_REPLIES = 1
# S1 (chatbot-experiencia): "más horarios" pages through a frozen offer instead of
# deriving. The universe is built once, when the offer is created, so a later page
# never drifts with the clock and never depends on bookings made by someone else.
PAGE_SIZE = 3
UNIVERSE_LIMIT = 30
# S2 (agenda-preferencia): when the requested day holds nothing, the offer moves
# forward to the nearest day that does. Bounded so a week with no coverage stays a
# handoff instead of an unbounded scan.
FALLBACK_DAYS = 7
SERVICE = "Visita técnica"
DEFAULT_DURATION_MINUTES = 60

# S1: asking for another time is a request this node can serve, not a failed
# understanding. The booking node is deterministic and never asks the model, so the
# vocabulary lives here; the list stays narrow on purpose, because anything it does
# not match still gets the clarification and then a person.
_MORE_SLOTS_MARKERS = (
    "mas horario", "otros horario", "otro horario", "otra hora", "otras horas",
    "mas opcion", "otras opciones", "siguientes horarios",
    "mas tarde", "mas temprano", "cerca de las", "despues de las",
    "otro dia", "otros dias", "otra fecha", "otras fechas",
    "no puedo en esos", "no puedo en esas", "no me sirve", "no me sirven",
    "ninguno me sirve", "ninguna me sirve",
)


def _fold(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", value.casefold())
        if not unicodedata.combining(char)
    ).strip()


def _persist_offer(session, state: ConversationState, offer: dict | None) -> None:
    conversation = session.get(Conversation, state.conversation_id)
    if conversation is None:
        return
    captured = dict(conversation.captured_data or {})
    if offer is None:
        captured.pop("_booking_offer", None)
    else:
        captured["_booking_offer"] = offer
    conversation.captured_data = captured


# The weekday a slot falls on is read from the offer's own wording (`slot_label`
# renders "Sábado 05/12 a las 09:30"), never from a second name table.


def _moment_label(window: SlotWindow | None, slots: list[dict]) -> str:
    """The moment a pick prompt names; window_label already carries the article.

    The previewed-offer path reaches this with no window (the offer is built from
    capture's own availability), so the day the page starts on is what the customer
    recognises: "para el sábado 05/12", not "para ese día".
    """
    if window is not None:
        return window_label(window)
    if slots:
        label = slot_label(date.fromisoformat(slots[0]["date"]), time.fromisoformat(slots[0]["time"]))
        return f"el {label.rsplit(' a las ', 1)[0].lower()}"
    return "ese día"


def _page_key(slots: list[dict]) -> list[list[str]]:
    """A page as the pair that identifies it: date and time."""
    return [[slot["date"], slot["time"]] for slot in slots]


def record_previewed_slots(
    session, state: ConversationState, assignments: list[tuple[int, date, time]], now: datetime
) -> None:
    """Remember the hours a preview just printed, so the offer never repeats them.

    S3 (chat-seleccion-horario): this is a note, not an offer. It creates no
    `_booking_offer`, so it cannot route a later turn into `booking` and cannot
    book anything before capture is complete; it only lets `_new_offer` recognise
    the page it must not print a second time.
    """
    conversation = session.get(Conversation, state.conversation_id)
    if conversation is None:
        return
    captured = dict(conversation.captured_data or {})
    captured["_booking_preview"] = {
        "slots": [[day.isoformat(), clock.isoformat()] for _technician, day, clock in assignments],
        "created_at": now.isoformat(),
    }
    conversation.captured_data = captured


def _previewed_page(session, state: ConversationState, now: datetime) -> list[list[str]] | None:
    """The page a fresh preview listed, or None when there is nothing to compare."""
    conversation = session.get(Conversation, state.conversation_id)
    preview = ((conversation.captured_data if conversation is not None else None) or {}).get(
        "_booking_preview"
    )
    if not preview:
        return None
    try:
        created_at = datetime.fromisoformat(preview["created_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if created_at.tzinfo is None or now - created_at > OFFER_TTL:
        return None
    return preview.get("slots") or None


def _clear_preview(session, state: ConversationState) -> None:
    conversation = session.get(Conversation, state.conversation_id)
    if conversation is None:
        return
    captured = dict(conversation.captured_data or {})
    if captured.pop("_booking_preview", None) is not None:
        conversation.captured_data = captured


def _options(slots: list[dict]) -> str:
    return "\n".join(
        f"{index}. {slot_label(date.fromisoformat(slot['date']), time.fromisoformat(slot['time']))}"
        for index, slot in enumerate(slots, 1)
    )


def _offer_text(slots: list[dict], texts: dict[str, str]) -> str:
    return render_reply(texts, "booking_offer", opciones=_options(slots))


def _requests_more_slots(text: str) -> bool:
    normalized = _fold(text)
    return any(marker in normalized for marker in _MORE_SLOTS_MARKERS)


def _slot_entries(assignments: list[tuple[int, date, time]]) -> list[dict]:
    return [
        {"technician_id": technician_id, "date": day.isoformat(), "time": clock.isoformat()}
        for technician_id, day, clock in assignments
    ]


def local_today(session, now: datetime) -> date:
    """The business-local date: every window the customer speaks is local."""

    return now.astimezone(ZoneInfo(get_hours_timezone(session))).date()


def _requested_window(session, state: ConversationState, now: datetime) -> SlotWindow | None:
    """S1: the day and franja the customer already stated during capture."""

    conversation = session.get(Conversation, state.conversation_id)
    if conversation is None:
        return None
    availability = (conversation.captured_data or {}).get("availability") or ""
    return resolve_window(str(availability), today=local_today(session, now))


def _search_slots(
    session,
    now: datetime,
    today: date,
    duration: int,
    window: SlotWindow | None,
    limit: int = UNIVERSE_LIMIT,
    *,
    customer_id: int | None = None,
) -> list[tuple[int, date, time]]:
    """Slots for a window, widening the day count when the day sits past it.

    A named day is reachable by definition: the request itself extends the search,
    so "para el viernes 30" is answered instead of silently ignored.
    """

    days = 7
    if window is not None and window.day is not None:
        days = max(days, (window.day - today).days + 1)
    assignments = scheduling.open_slots_for_assignment(
        session, now=now, days=days, duration_minutes=duration, limit=limit,
        # S1: a visit offered for "right now" cannot be staffed.
        lead_minutes=get_booking_lead_minutes(session),
        window=window,
        customer_id=customer_id,
    )
    if window is not None and window.desde is not None:
        assignments = [slot for slot in assignments if slot[2] >= window.desde]
    return assignments


def slots_for_window(
    session,
    *,
    now: datetime,
    duration_minutes: int,
    window: SlotWindow | None,
    limit: int = UNIVERSE_LIMIT,
    customer_id: int | None = None,
) -> tuple[list[tuple[int, date, time]], bool]:
    """Slots for a requested window, moving forward when that window holds nothing.

    S2 (agenda-preferencia): moving *forward* is the rule — handing back a day the
    customer already ruled out is worse than saying the day is full. The same
    widening covers a franja that leaves nothing, so a preference never dead-ends.

    Customer eligibility, when supplied, is preserved through every fallback.
    Existing callers without a customer retain technician-only eligibility.

    Returns the assignments and whether the fallback produced them, because the
    reply differs: a widened offer has to say what was asked and is unavailable.
    """

    today = local_today(session, now)
    assignments = _search_slots(
        session, now, today, duration_minutes, window, limit, customer_id=customer_id,
    )
    if assignments or window is None:
        return assignments, False
    if window.day is not None:
        for offset in range(1, FALLBACK_DAYS + 1):
            day = window.day + timedelta(days=offset)
            assignments = _search_slots(
                session, now, today, duration_minutes, SlotWindow(day=day), limit,
                customer_id=customer_id,
            )
            if assignments:
                return assignments, True
        return [], False
    widened_window = SlotWindow(desde=window.desde) if window.desde is not None else None
    widened = _search_slots(
        session, now, today, duration_minutes, widened_window, limit, customer_id=customer_id,
    )
    return widened, bool(widened)


def _new_offer(
    session,
    state: ConversationState,
    now: datetime,
    texts: dict[str, str],
    *,
    attempts: int = 0,
    window: SlotWindow | None = None,
    unchanged_against: dict | None = None,
) -> dict:
    case = session.scalar(
        select(Case).where(
            Case.conversation_id == state.conversation_id,
            Case.customer_id == state.customer_id,
        ).order_by(Case.id.desc()).limit(1)
    )
    if case is None:
        return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_missing_case"}
    if window is None:
        window = _requested_window(session, state, now)
    duration = get_service_duration(session, case.service, default=DEFAULT_DURATION_MINUTES)
    technician_schedule.ensure_horizon(session, now)
    assignments, widened = slots_for_window(
        session, now=now, duration_minutes=duration, window=window, customer_id=state.customer_id,
    )
    if not assignments:
        return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_unavailable"}
    universe = _slot_entries(assignments)
    slots = universe[:PAGE_SIZE]
    offer = {
        "slots": slots, "universe": universe, "shown": len(slots),
        "created_at": now.isoformat(), "attempts": attempts,
    }
    # S3 (chat-seleccion-horario): the preview and this offer are two formatters of
    # the same three hours, so a customer who refined the preview used to read them
    # twice in a row, first unnumbered and then numbered. The marker makes the
    # duplicate impossible without turning the preview into a booking offer: it
    # grants no authority, it only names the page that must not be printed again.
    if _previewed_page(session, state, now) == _page_key(slots):
        _clear_preview(session, state)
        _persist_offer(session, state, offer)
        return {"next_step": "end", "replies": [
            render_reply(texts, "booking_pick_offered", momento=_moment_label(window, slots))
        ]}
    # S10: a preference the parser cannot read rebuilds the offer for the day it did
    # read, which can be the very page already on screen. Printing it again is the
    # loop production #23 sat in for four turns, so the caller is told instead.
    if unchanged_against is not None and slots == (unchanged_against.get("slots") or []):
        return {"next_step": "end", "_unchanged_offer": True}
    _persist_offer(session, state, offer)
    if widened:
        return {"next_step": "end", "replies": [
            render_reply(
                texts, "booking_window_unavailable",
                momento=window_label(window), opciones=_options(slots),
            )
        ]}
    return {"next_step": "end", "replies": [_offer_text(slots, texts)]}


def _invalid_offer(
    session, state: ConversationState, offer: dict, texts: dict[str, str], attempts: int
) -> dict:
    """Count a preference the offer could not serve; the limit hands off.

    S10: the counter used to restart every time the offer was rebuilt, so
    `MAX_INVALID_REPLIES` was unreachable and the customer could be shown the same
    list indefinitely.
    """
    if attempts > MAX_INVALID_REPLIES:
        _persist_offer(session, state, None)
        return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_unclear"}
    offer = {**offer, "attempts": attempts}
    _persist_offer(session, state, offer)
    return {"next_step": "end", "replies": [render_reply(texts, "booking_unclear")]}


def _more_slots(session, state: ConversationState, offer: dict, texts: dict[str, str]) -> dict:
    """Serve the next page of the frozen offer, or escalate when nothing is left.

    The page keeps the numbering the customer replies with, and when it no longer
    falls on the same day the answered offer was for, the reply says so instead of
    silently jumping to another day.
    """
    current = offer.get("slots") or []
    shown = int(offer.get("shown", len(current)))
    page = (offer.get("universe") or [])[shown:shown + PAGE_SIZE]
    if not page:
        _persist_offer(session, state, None)
        return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_unavailable"}
    offer = {**offer, "slots": page, "shown": shown + len(page), "attempts": 0}
    _persist_offer(session, state, offer)
    if current and date.fromisoformat(page[0]["date"]) > date.fromisoformat(current[-1]["date"]):
        return {"next_step": "end", "replies": [
            render_reply(texts, "booking_no_more_today", opciones=_options(page))
        ]}
    return {"next_step": "end", "replies": [_offer_text(page, texts)]}


def is_offer_answer(text: str, slots: list[dict], *, today: date) -> bool:
    """Whether ``text`` answers an open offer: a choice, a day, or a page request.

    S3 (agenda-preferencia): the handoff gate and this node must agree on what
    counts as answering the offer. Before this, "no me sirve" was a page request
    here and a complaint in the gate, and the gate ran first.
    """

    if _resolve(text, slots, today=today) is not None:
        return True
    if resolve_window(text, today=today) is not None:
        return True
    return _requests_more_slots(text)


def _resolve(text: str, slots: list[dict], *, today: date) -> int | None:
    """The one slot the customer chose, or None when the message names none.

    S1/S2 (chat-seleccion-horario): the number is a shortcut, not the obligation.
    The owner's decision was to accept the natural shapes —"sí, a las 9:30", "la
    segunda", "el sábado a las 9 y media"— resolved against the page on screen.
    Before this, only the number and the exact label selected, so a spoken hour fell
    through to `resolve_window`, rebuilt the window and, when the rebuild landed on
    the same page, was reported as a misunderstanding that spent the single
    clarification.

    `choice_clock` decides whether the hour in a sentence is the choice; a day the
    message names must also be the day of the slot, never the day of the page.
    """
    normalized = _fold(text)
    match = re.fullmatch(r"\s*(?:(?:la|el|opcion|horario|numero|nro\.?)\s*)?(\d+)\s*", normalized)
    if match:
        index = int(match.group(1)) - 1
        return index if 0 <= index < len(slots) else None
    position = ordinal_position(normalized)
    if position is not None:
        return position - 1 if 0 <= position - 1 < len(slots) else None
    matches = [
        index for index, slot in enumerate(slots)
        if normalized in _accepted_slot_spellings(slot)
    ]
    if matches:
        return matches[0] if len(matches) == 1 else None
    clock = choice_clock(normalized)
    if clock is None:
        return None
    candidates = [
        index for index, slot in enumerate(slots)
        if time.fromisoformat(slot["time"]) == clock
    ]
    # Independent verification (2026-12-03): "el lunes a las 9:30" booked the
    # Saturday slot on screen, because the day only filtered when two slots shared
    # the clock. A day that no slot matches names another day, not this page.
    requested = resolve_window(normalized, today=today)
    if requested is not None and requested.day is not None:
        candidates = [index for index in candidates if _matches_day(slots[index], requested.day)]
    return candidates[0] if len(candidates) == 1 else None


def _matches_day(slot: dict, day: date) -> bool:
    """Whether this slot falls on the day the customer named."""
    return date.fromisoformat(slot["date"]) == day


def _accepted_slot_spellings(slot: dict) -> set[str]:
    """Every spelling of one slot a customer may type back (S5, agenda-horarios).

    The offer now reads "Viernes 06/11 a las 13:00", so that shape has to resolve,
    alongside the ISO pair and the older "06/11 13:00".
    """
    day = date.fromisoformat(slot["date"])
    clock = time.fromisoformat(slot["time"])
    return {
        _fold(f"{slot['date']} {slot['time']}"),
        _fold(f"{day:%d/%m} {slot['time'][:5]}"),
        _fold(slot_label(day, clock)),
    }


# S1 (chatbot-experiencia): the confirmation names the technician that will attend.
# A technician without a loaded name must not leave a hole in the sentence.
TEAM_FALLBACK = "nuestro equipo técnico"


def _technician_name(session, technician_id: int) -> str:
    technician = session.get(User, technician_id)
    name = technician.name.strip() if technician and technician.name else ""
    return name or TEAM_FALLBACK


# Conversación #54: una visita ya confirmada no se vuelve a ofertar sola.
# `_booking_offer` se limpia al confirmar, así que sin este guard cualquier turno
# que el clasificador mandara a `booking` abría una oferta desde cero -- el cliente
# respondió "no tengo mas informacion" al pedido de evidencia y recibió horarios
# otra vez, como si nada estuviera agendado. El pedido explícito de otra visita sí
# abre una oferta: por eso la lista es de frases, no de "cualquier turno".
_ANOTHER_VISIT_MARKERS = (
    "otra visita", "nueva visita", "otra cita", "agendar otra", "agendar de nuevo",
    "segunda visita", "reagendar",
)


def _asks_another_visit(text: str) -> bool:
    normalized = _fold(text)
    return any(marker in normalized for marker in _ANOTHER_VISIT_MARKERS)


def _booked_appointment(session, state: ConversationState) -> Appointment | None:
    """The visit this conversation already holds, if any."""
    return session.scalar(
        select(Appointment)
        .join(Case, Case.id == Appointment.case_id)
        .where(Case.conversation_id == state.conversation_id)
        .where(Appointment.status == AppointmentStatus.BOOKED)
        .order_by(Appointment.starts_at.asc())
        .limit(1)
    )


def booking(state: ConversationState) -> dict:
    """Offer frozen slots or commit exactly one customer-selected slot."""
    message = state.window[-1] if state.window else {}
    text = message.get("text") or ""
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        texts = get_reply_texts(session)
        conversation = session.get(Conversation, state.conversation_id)
        offer = dict((conversation.captured_data or {}).get("_booking_offer") or {}) if conversation else {}
        if not offer:
            if _booked_appointment(session, state) is not None and not _asks_another_visit(text):
                # No offer to reuse and nothing to book: invite the customer to
                # continue instead of re-opening the agenda. A refusal must not be
                # thanked, so the decline text is the one without "Con gusto".
                return {
                    "replies": [
                        get_message(
                            session, "smalltalk_decline", MESSAGE_DEFAULTS["smalltalk_decline"]
                        )
                    ]
                }
            return _new_offer(session, state, now, texts)
        try:
            created_at = datetime.fromisoformat(offer["created_at"])
            if created_at.tzinfo is None or now - created_at > OFFER_TTL:
                _persist_offer(session, state, None)
                return _new_offer(session, state, now, texts)
        except (KeyError, ValueError):
            _persist_offer(session, state, None)
            return _new_offer(session, state, now, texts)

        slots = offer.get("slots") or []
        attempts = int(offer.get("attempts", 0))
        selected = _resolve(text, slots, today=local_today(session, now))
        if selected is None:
            # S1/S4: naming a day — or asking whether one has room — is a request
            # this node can serve, so it rebuilds the offer for that day instead of
            # spending the single clarification the handoff sits behind.
            requested = resolve_window(text, today=local_today(session, now))
            if requested is not None:
                captured_window = _requested_window(session, state, now)
                if requested.day is None and captured_window is not None:
                    requested = SlotWindow(
                        day=captured_window.day,
                        franja=requested.franja or captured_window.franja,
                        desde=requested.desde,
                    )
                rebuilt = _new_offer(
                    session, state, now, texts,
                    window=requested, attempts=attempts + 1, unchanged_against=offer,
                )
                if rebuilt.pop("_unchanged_offer", False):
                    return _invalid_offer(session, state, offer, texts, attempts + 1)
                return rebuilt
            if _requests_more_slots(text):
                return _more_slots(session, state, offer, texts)
            if attempts >= MAX_INVALID_REPLIES:
                _persist_offer(session, state, None)
                return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_unclear"}
            offer["attempts"] = attempts + 1
            _persist_offer(session, state, offer)
            return {"next_step": "end", "replies": [render_reply(texts, "booking_unclear")]}

        selected_slot = slots[selected]
        # Only a confirmed visit reaches here; lock/read the customer now so the
        # automatic new-cycle authorization is derived from the locked state and
        # never written for an availability query or a failed booking.
        customer = customers_service.lock_customer(session, state.customer_id)
        case = session.scalar(
            select(Case).where(
                Case.conversation_id == state.conversation_id,
                Case.customer_id == state.customer_id,
            ).order_by(Case.id.desc()).limit(1)
        )
        if (
            customer is None
            or case is None
            or conversation is None
            or conversation.customer_id != state.customer_id
        ):
            _persist_offer(session, state, None)
            return {"next_step": "handoff", "escalate": True, "escalate_reason": "booking_missing_case"}
        new_cycle = None
        if customer.state in customers_service.CLOSED_CUSTOMER_STATES:
            new_cycle = customers_service.NewCycleAuthorization(
                expected_state=customer.state,
                actor="assistant",
                channel="auto_chat_booking",
                reason="chat_confirmed_new_visit",
                operation="chat.booking",
                approved_customer_id=customer.id,
            )
        duration = get_service_duration(session, case.service, default=DEFAULT_DURATION_MINUTES)
        timezone_name = get_hours_timezone(session)
        local_date = date.fromisoformat(selected_slot["date"])
        local_time = time.fromisoformat(selected_slot["time"])
        try:
            appointment = scheduling.book(
                session, service=SERVICE, customer_id=state.customer_id, case_id=case.id,
                technician_id=int(selected_slot["technician_id"]), local_date=local_date,
                local_time=local_time, timezone_name=timezone_name,
                duration_minutes=duration, actor="assistant",
                operation="chat.booking", new_cycle=new_cycle,
            )
        except (
            scheduling.Unavailable,
            scheduling.AppointmentConflict,
            scheduling.TechnicianNotFound,
            scheduling.IneligibleTechnician,
            scheduling.TechnicianNotConfigured,
        ):
            _persist_offer(session, state, None)
            return _new_offer(session, state, now, texts)
        _persist_offer(session, state, None)
        fecha = when_label(appointment.local_start)
        technician_name = _technician_name(session, appointment.technician_id)
        confirmation = render_reply(
            texts, "booking_confirmed", fecha=fecha, tecnico=technician_name
        )
        # C2: booking confirmation is the point at which the appointment is real;
        # ask for optional evidence immediately afterwards, never during capture.
        # L20: a photo/audio (or other evidence media) already received makes the
        # invitation unnecessary.
        has_evidence = session.scalar(
            select(Message.id).where(
                Message.conversation_id == state.conversation_id,
                Message.direction == MessageDirection.INBOUND,
                Message.msg_type.in_(
                    [MessageType.IMAGE, MessageType.VIDEO, MessageType.AUDIO,
                     MessageType.DOCUMENT, MessageType.STICKER]
                ),
            ).limit(1)
        ) is not None
        replies = [confirmation]
        captured = dict(conversation.captured_data or {})
        if not has_evidence and not captured.get("_evidence_asked"):
            replies.append(render_reply(texts, "capture_evidence"))
            captured["_evidence_asked"] = True
            conversation.captured_data = captured
        return {"next_step": "summary", "replies": replies}
