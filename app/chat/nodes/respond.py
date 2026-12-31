"""respond node — KB-grounded answers + unresolved logging (CM-4, CM-6).

Only authorized KB content (retrieved via pgvector) can be answered: the LLM
receives chunks inside <kb> tags and the user text inside <user_input> (never
in the system prompt). The system prompt forbids inventing prices, guarantees,
definitive diagnoses or availability (CM-4). A KB miss (below min_sim) answers
"cannot answer reliably" deterministically (no LLM spend), logs the unresolved
question (CM-6: question + context + timestamp on the inbound message payload)
and escalates by default.

Unknown intents get a deterministic clarification (no LLM — deterministic
paths never call the LLM, design Cost Guardrails).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.config import get_settings
from app.chat.nodes.configured_answers import configuration_reply
from app.chat.state import ConversationState, conversation_transcript
from app.chat.service_catalogue import canonical_service
from app.db import session_scope
from app.models import Conversation, ConversationEvent, Customer, KbVisibility, Message
from app.services import kb, prompts
from app.services.case_ficha import (
    SPENDING_QUESTION_REPLY,
    asks_about_money,
    build_case_ficha,
)
from app.services.costs import record_llm_cost
from app.services.llm import CHAT_MODEL, openai_client
from app.services.realtime import record_activity
from app.services.settings import (
    MESSAGE_DEFAULTS,
    TARIFA_LABELS,
    get_emergency_protocol,
    get_hours_timezone,
    get_message,
    get_persona_texts,
    get_message_templates,
    get_reply_texts,
    get_tarifa_precios,
    get_tone_directive,
    tarifa_vigente,
)

logger = logging.getLogger(__name__)

# These identifiers are the actual docs/kb filenames recorded by seed_kb_docs.
_TOPIC_DOCUMENTS = (
    (
        "lumat-cobertura-horarios",
        ("comuna", "comunas", "atienden", "atienden en", "trabajan", "llegan", "cobertura", "vivo en", "estoy en", "sabado", "domingo", "horario", "festivo"),
    ),
    (
        "lumat-garantias-pagos",
        ("garantia", "garantias", "garantía", "garantías", "pago", "pagos", "boleta", "factura", "cancelar", "reagendar"),
    ),
    (
        "lumat-servicios",
        ("servicios", "visita", "reparacion", "reparar", "reparan", "incluye", "dura", "resuelve", "lavado de red", "instalacion", "gasfiteria"),
    ),
    (
        "lumat-identidad",
        ("lumat", "empresa", "quienes somos", "quien es", "tecnicos sec", "tecnicos autorizados", "eslogan"),
    ),
)


def _normalise_topic_text(text: str) -> str:
    """Case-fold and remove accents so topic terms match normal Spanish spelling."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


# S4/T4: the schedule and coverage terms a customer uses to ASK about opening
# hours or weekend visits. Deliberately narrower than the topic map below: the
# location terms (`comuna`, `vivo en`, `estoy en`) belong to capture answers, and
# treating them as questions would divert the coverage scenarios away from
# capture.
_SCHEDULE_QUESTION = re.compile(
    r"\b(?:sabados?|domingos?|festivos?|horarios?|atienden|cobertura|"
    r"disponib\w*|dias?|horas?|semanas?|agendas?)\b"
)
_SCHEDULE_MIXED_CONTENT = re.compile(
    r"\b(?:caldera|calefont|calefaccion|equipo|falla|fallando|"
    r"no\s+(?:enciende|calienta|funciona)|problema|mala|malo|"
    # A fault described without the "no" in front of the verb. Measured
    # (conversación #54): "dejo de prender hace un par de dias" answered the
    # diagnostic question, matched the schedule vocabulary through "dias" and
    # was routed to research, where zero chunks produced the kb_miss offer.
    # The stems are the fault verbs only: "encender" and "enciende" are two
    # different stems in Spanish, and "caliente" is an adjective -- "necesito
    # agua caliente, atienden el sabado" is still a schedule question.
    r"prend\w*|encend\w*|enciend\w*|calent\w*|calient(?:a|an|o|as))\b"
)


def asks_about_schedule(question: str) -> bool:
    """True when this turn is a schedule question rather than a mixed report.

    The schedule vocabulary is accent-normalised and word-bounded. Mixed turns
    that also report an appliance/problem are left to the explicit-question path
    in orchestrate instead of being classified as *pure* schedule questions.
    """
    normalized = _normalise_topic_text(question)
    if _SCHEDULE_MIXED_CONTENT.search(normalized):
        return False
    return _SCHEDULE_QUESTION.search(normalized) is not None


# L2 debt: prices live in the tariff, never in a customer KB document, so a KB
# miss on a published service used to answer "no tengo ese dato" while the
# figure was already configured (`simple-precio-calefont`, measured live). Only
# explicit service phrases are mapped: an unrecognised wording keeps the
# existing path, so no figure is ever invented.
_TARIFF_SERVICE_PHRASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "mantencion_calefont",
        (
            "mantencion de calefont",
            "mantencion calefont",
            "mantencion de calefon",
            "mantencion calefon",
        ),
    ),
    ("mantencion_caldera", ("mantencion de caldera", "mantencion caldera")),
    ("lavado_red", ("lavado de red",)),
    ("visita_tecnica", ("visita tecnica",)),
)


def _normalise_question(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _normalise_topic_text(text)).strip()


def tariff_service(question: str) -> str | None:
    """The published service key this question names, if it names one."""
    normalized = _normalise_question(question)
    for service, phrases in _TARIFF_SERVICE_PHRASES:
        if any(phrase in normalized for phrase in phrases):
            return service
    return None


_QUOTE_REQUIRED_PHRASES: tuple[str, ...] = (
    "cambio de caldera",
    "cambiar de caldera",
    "cambiar la caldera",
    "instalacion de caldera",
    "instalacion caldera",
    "encimera",
    "quemador de cocina",
    "bypass",
    "diseno de red",
    "conversion glp gn",
    "conversion a gas natural",
    "filtracion",
    "filtro",
    "termostato",
)


def quotes_required(text: str) -> bool:
    """True when a turn names work that requires an individual quotation."""
    normalized = _normalise_question(text)
    return any(re.search(rf"\b{re.escape(phrase)}\b", normalized) for phrase in _QUOTE_REQUIRED_PHRASES)


def tariff_price_reply(session, state: ConversationState) -> str | None:
    """The published price for the service this turn asks about (L2 debt).

    Deterministic and read-only: no model call, no invented figure. Returns
    ``None`` when the turn is not a price question, names no published service,
    or that service has no price in force today; the caller then keeps its
    existing answer path.
    """
    text = _current_text(state)
    if state.intent != "valores" and not (
        state.intent in {"calefont", "caldera", "calefaccion", "solicitar_visita"}
        and re.search(
            r"\b(?:precio|precios|vale|cuesta|sale|tarifa|valor)\b",
            _normalise_question(text),
        )
    ):
        return None
    service = tariff_service(text)
    if service is None:
        return None
    today = datetime.now(ZoneInfo(get_hours_timezone(session))).date()
    price = tarifa_vigente(get_tarifa_precios(session), today).get(service)
    if price is None:
        return None
    formatted = f"${price:,.0f}".replace(",", ".")
    return f"El precio vigente de {TARIFA_LABELS[service]} es {formatted}."


def topic_document_ids(question: str) -> list[str]:
    """Return seeded KB document source IDs matching this turn, in fixed topic order."""
    normalized = _normalise_topic_text(question)
    words = set(re.findall(r"[a-z0-9]+", normalized))
    matched = []
    for source_id, terms in _TOPIC_DOCUMENTS:
        if any(
            term in words if " " not in term else term in normalized
            for term in (_normalise_topic_text(value) for value in terms)
        ):
            matched.append(source_id)
    return matched


CANNOT_ANSWER_REPLY = MESSAGE_DEFAULTS["cannot_answer"]
KB_UNAVAILABLE_REPLY = (
    "La base de conocimiento no está disponible en este momento. "
    "Un asesor de Lumat revisará tu consulta y te contactará."
)
CLARIFICATION_REPLY = MESSAGE_DEFAULTS["clarification"]
QUOTE_REQUIRED_REPLY = (
    "Ese trabajo no está en el tarifario porque se cotiza según cada caso. "
    "Para preparar una cotización, necesitamos los datos del equipo y saber qué necesitas."
)

# T5/D8: preset-message slot vocabulary -> ConversationState sources. The system
# always fills them; a missing/"unknown" value renders as an empty string.
_SLOT_SOURCES = {
    "nombre": "name",
    "comuna": "comuna",
    "direccion": "address",
    "equipo": "equipment",
    "problema": "failure",
    "disponibilidad": "availability",
}


def _conversation_context(state: ConversationState) -> str:
    """Prompt context: linked closed-thread history, summary and current transcript.

    F6b/T4 adds the closed thread this conversation continues; F6b/T5 exposes
    the conversation summary (handoff/operator period) when present. When both
    are absent this is byte-identical to `conversation_transcript`.
    """
    parts: list[str] = []
    if state.previous_context:
        parts.append(state.previous_context)
    if state.summary:
        parts.append(f"Resumen del caso: {state.summary}")
    parts.append(conversation_transcript(state.window))
    return "\n\n".join(parts)


def _slot_values(state: ConversationState, slots: set[str]) -> dict[str, str]:
    """Fill the template's declared slots from captured/booking (D8/D13)."""
    captured = state.captured or {}
    booking = state.booking or {}
    values: dict[str, str] = {}
    for slot in slots:
        if slot == "visita":
            values[slot] = booking.get("label") or ""
            continue
        source = _SLOT_SOURCES.get(slot)
        raw = captured.get(source) if source else None
        values[slot] = "" if raw in (None, "unknown") else str(raw)
    return values


def _render_template_reply(state: ConversationState) -> str | None:
    """Render the preset message the classifier picked.

    None when it is not stored, or when one of its slots resolves empty: S9
    forbids sending an incomplete text ("Hola , atendemos de ."), so the preset is
    skipped and the regular answer path takes the turn.
    """
    if not state.template_id:
        return None
    with session_scope() as session:
        templates = get_message_templates(session)
    template = next(
        (t for t in templates if isinstance(t, dict) and t.get("id") == state.template_id),
        None,
    )
    if template is None:
        return None
    text = template.get("text") or ""
    values = _slot_values(state, prompts.placeholders(text))
    if "" in values.values():
        return None
    return prompts.render_text(text, **values)


def _current_text(state: ConversationState) -> str:
    return state.window[-1]["text"] if state.window else ""


def turn_queries(text: str, *, intent: str | None, service: str | None) -> list[str]:
    """KB query strings for this turn, most conservative first (KB-2).

    The customer's text is tried first so every turn that already finds a chunk
    answers exactly as before; the classifier's normalized `service` is the
    fallback for a miss. Measured on the seeded customer KB with the real
    embedder: "me dieron tu contacto para una mantencion de caldera" scores
    0.2686 raw — below `DEFAULT_MIN_SIM` — against 0.6070 as `service`, so the
    polite filler was the whole difference between answering and handing off.
    The raw text keeps the first slot because it carries the aspect the customer
    asked about (garantía, plazo): "tienen garantia por la mantencion?" scores
    0.510 raw against 0.341 as `service`.

    `service` is the `case` value refreshed by `classify_intent` on every
    classified turn; an `unknown` turn writes no case, so a `service` there
    belongs to an earlier topic and must not steer this turn's retrieval. That is
    why the caller passes the *turn's* intent and not "whatever the case says".

    This is also what `scripts/kb_fidelity.py` calls, so the instrument cannot
    re-declare the fallback and drift from it (S4/H01).
    """
    queries = [text] if text else []
    if intent in (None, "unknown"):
        return queries
    if isinstance(service, str):
        service = service.strip()
        if service and service.casefold() not in {query.casefold() for query in queries}:
            queries.append(service)
    return queries


def retrieval_queries(session, state: ConversationState) -> list[str]:
    """Resolve the case service in-session before building the pure query list."""
    service = (getattr(state, "case", None) or {}).get("service")
    if state.intent not in (None, "unknown") and isinstance(service, str):
        service = canonical_service(session, service)
    else:
        service = None
    return turn_queries(
        _current_text(state),
        intent=state.intent,
        service=service,
    )


def retrieve_for_queries(
    session, queries: list[str], topic_source_ids: list[str] | None = None
) -> list[dict]:
    """Retrieve from the routed topic documents first, then the prior full corpus.

    Every caller goes through here, so both scoped and fallback searches retain
    customer-only/global-only access. A missing topic hit falls back to the
    unchanged unfiltered retrieval rather than relaxing similarity or access.
    Calls without ``topic_source_ids`` preserve the historical query behavior.
    """
    if topic_source_ids:
        for query in queries:
            chunks = kb.retrieve(
                session,
                query,
                top_k=kb.DEFAULT_TOP_K,
                # The document topic is the eligibility gate; similarity ranks
                # its chunks without applying the full-corpus cutoff.
                audience=KbVisibility.CUSTOMER,
                global_only=True,
                source_ids=topic_source_ids,
            )
            if chunks:
                unique = []
                seen = set()
                for chunk in chunks:
                    key = (
                        chunk.get("document_id"),
                        chunk.get("version"),
                        chunk.get("chunk_index"),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    unique.append(chunk)
                return unique

    # Preserve historical raw-then-classified-service ordering for full-corpus
    # retrieval, including callers that do not supply a topic.
    for query in queries:
        chunks = kb.retrieve(
            session,
            query,
            top_k=kb.DEFAULT_TOP_K,
            min_sim=kb.DEFAULT_MIN_SIM,
            # Customer chat may use customer-audience documents only.
            audience=KbVisibility.CUSTOMER,
            global_only=True,
        )
        if chunks:
            return chunks
    return []


def retrieve_chunks(session, state: ConversationState) -> list[dict]:
    """Route the current text by topic, then use turn queries with safe fallback."""
    return retrieve_for_queries(
        session,
        retrieval_queries(session, state),
        topic_source_ids=topic_document_ids(_current_text(state)),
    )


def log_unresolved(session, message_id: int, context: str) -> None:
    """CM-6: mark an inbound message as unresolved (question+context+ts)."""
    message = session.get(Message, message_id)
    if message is None:
        return
    message.payload = {
        **(message.payload or {}),
        "unresolved": True,
        "unresolved_context": context,
    }


def list_unresolved_questions(session, limit: int = 100) -> list[Message]:
    """CM-6 query (no dedicated SQL view — filter by payload flag)."""
    return list(
        session.scalars(
            select(Message)
            .where(Message.payload["unresolved"].astext == "true")
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
    )


def build_tarifario_block(vigente: dict[str, int]) -> str:
    """Render the prices in force for the prompt's <tarifario> block.

    Only the current amount per service: no season names, no comparison with
    another date, nothing for a service the owner did not price.
    """
    lines = [
        f"{TARIFA_LABELS.get(service, service)}: ${valor:,.0f}".replace(",", ".")
        for service, valor in vigente.items()
    ]
    return "\n".join(lines)


def _tarifario_context() -> tuple[str, str]:
    """Today's date and the current-price block, in the configured timezone."""
    with session_scope() as session:
        timezone_name = get_hours_timezone(session)
        tarifa = get_tarifa_precios(session)
    hoy = datetime.now(ZoneInfo(timezone_name))
    return hoy.strftime("%Y-%m-%d"), build_tarifario_block(
        tarifa_vigente(tarifa, hoy.date())
    )


def _booking_context(booking: dict | None) -> str:
    """The `<booking>` datum: the visit the customer holds, with its technician.

    D4 (odd/tasks/appointment-status-query.md): the technician is part of the visit.
    Before this line the prompt knew the date and the service and nothing about who
    is coming, and the measured turn still denied that the visit existed at all; the
    rule that a recorded visit is named lives in the system prompt
    (`services/prompts.py`). `""` is the shape of an appointment nobody is named on.
    """
    if not booking:
        return "El cliente no tiene ninguna visita agendada."
    technician = booking.get("technician") or "por asignar"
    return (
        f"El cliente tiene una visita agendada: {booking['service']} "
        f"el {booking['label']} (estado {booking['status']}), "
        f"técnico {technician}."
    )


def _answer_from_kb(
    text: str,
    kb_text: str,
    message_id: int,
    brief: bool = False,
    memory_context: str = "",
    ficha: str = "",
    conversation: str = "(sin mensajes previos)",
    booking: str = "El cliente no tiene ninguna visita agendada.",
) -> str:
    """Grounded answer; records the LLM cost on the current message (D6).

    ``brief`` (SS-3 conservative mode) appends the one-line brevity directive
    to the system prompt so completion tokens — the expensive half of the
    gpt-4o-mini rate — shrink. ``memory_context`` (CM-7) is injected as a
    read-only <memory> block beside <kb> when the customer has stored memories.
    ``ficha`` (Fase 3, S1/S2) is the deterministic case memory, injected as a
    <ficha> block BEFORE the transcript: it is the layer that survives a
    700-message conversation, and it says nothing when nothing is stored.
    """
    client = openai_client()
    with session_scope() as session:
        tone_directive = get_tone_directive(session)
        # S12: one read per turn, same session as the tone directive.
        persona = get_persona_texts(session)
    system = prompts.load(
        "personas/orchestrator.md", override=persona.get("personas/orchestrator.md")
    ) + (
        prompts.load(
            "personas/orchestrator_brief.md",
            override=persona.get("personas/orchestrator_brief.md"),
        )
        if brief
        else ""
    ) + f"\n{tone_directive}"
    memory_block = f"\n<memory>{memory_context}</memory>" if memory_context else ""
    fecha, tarifario = _tarifario_context()
    response = client.chat.completions.create(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": prompts.render(
                    "prompts/respond.md",
                    ficha=f"<ficha>\n{ficha}\n</ficha>\n\n" if ficha else "",
                    conversation=conversation,
                    booking=booking,
                    fecha=fecha,
                    tarifario=tarifario,
                    kb_text=kb_text + memory_block,
                    user_input=text,
                ),
            },
        ],
        temperature=0,
    )
    with session_scope() as session:
        record_llm_cost(
            session,
            message_id=message_id,
            model=CHAT_MODEL,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            origin="chatbot",
            purpose="respond",
            provider=get_settings().chat_provider,
        )
    with session_scope() as session:
        fallback = get_message(session, "cannot_answer", CANNOT_ANSWER_REPLY)
    return response.choices[0].message.content or fallback


_REFUSAL_OPENERS = frozenset({"no", "nop", "nada", "ninguno", "ninguna"})
_GAS_OPERATIONS = re.compile(
    r"\b(?:abre|abra|abran|abrir|cierra|cierre|cierren|cerrar|"
    r"revisa|revise|revisen|revisar|verifica|verifique|verifiquen|verificar|"
    r"mira|mire|miren|mirar|comprueba|compruebe|comprueben|comprobar|"
    r"chequea|chequee|chequeen|chequear|confirma|confirme|confirmen|"
    r"fijate|fijense|prueba|pruebe|prueben|probar|"
    r"testea|testee|testeen|testear|enciende|encienda|enciendan|encender|"
    r"prende|prenda|prendan|prender|gira|gire|giren|girar|"
    r"corta|corte|corten|cortar|haz|haga|hagan)\b"
)
_GAS_WORD = re.compile(r"\bgas\b")
_WATER_CONTEXT = re.compile(r"\b(?:agua|desague|filtracion|hidraulico|hidraulica)\b")
# S1 (odd/tasks/caldera-valvula.md): the water valve *of the appliance* is not the
# `llave general` that a leak calls for. `_WATER_CONTEXT` above exists to keep
# those general answers intact by skipping them, so this family needs a detector
# of its own instead of a wider gas guard.
_WATER_VALVE = re.compile(
    r"\b(?:llave|valvula)\b[^.;:!?]{0,40}\bagua\b|\bagua\b[^.;:!?]{0,40}\b(?:llave|valvula)\b"
)
_WATER_VALVE_APPLIANCES = re.compile(
    r"\b(?:calderas?|calefon(?:t)?(?:es|s)?|calefaccion|calefactor(?:es)?)\b"
)
# Physical manipulation only. Inspecting or reading a valve is not this family:
# the corpus measured the instruction to cut the water of the boiler, and a guard
# that also rewrites a technician's inspection deletes a correct answer
# (`f9e29596b`).
_WATER_VALVE_OPERATIONS = re.compile(
    r"\b(?:abre|abra|abras|abrir|cierra|cierre|cierres|cerrar|"
    r"corta|corte|cortes|cortar|gira|gire|gires|girar|"
    r"purga|purgue|purgar|intervenir|interviene|intervengas|"
    r"manipula|manipule|manipular)\b"
)
_WATER_VALVE_NEGATIVE_FRAME = re.compile(r"\b(?:no|nunca|jamas)\b[^.,;:!?]{0,40}$")
_WATER_VALVE_PERSON = re.compile(
    r"\b(?:tecnico|tecnica|asesor|asesora|instalador|gasfiter|empresa|lumat)\b"
)
_BLUE_GAS_VALVE = re.compile(r"\b(?:llave|valvula)\s+azul\b")
_FLAME_LEAK_TEST = re.compile(r"\bfosforo\b.{0,60}\bfuga\b|\bfuga\b.{0,60}\bfosforo\b")
_NARROW_GAS_HARDWARE_OPERATIONS = re.compile(
    r"\b(?:abre|abra|abran|cierra|cierre|cierren|revisa|revise|verifica|verifique|"
    r"confirma|confirme|prueba|pruebe|gira|gire|corta|corte|corten|haz)\b"
)
_GAS_HARDWARE_VERBS = frozenset(
    {
        "abre", "abra", "cierra", "cierre", "revisa", "revise", "verifica",
        "verifique", "confirma", "confirme", "prueba", "pruebe", "gira", "gire",
        "corta", "corte", "haz",
    }
)
_GAS_OBJECT_VERBS = frozenset(
    {"abre", "abra", "abran", "cierra", "cierre", "cierren", "corta", "corte", "corten"}
)
_GAS_HARDWARE_OBJECT = re.compile(r"\b(?:llave|valvula|suministro|linea|medidor|paso)\b")
_APPLIANCE_GAS_DIRECTIVE = re.compile(
    r"\b(?:enciende|encienda|prende|prenda|prueba|pruebe|fijate)\b"
)
_APPLIANCE_GAS_CONTEXT = re.compile(r"\bgas\b|\bpara\s+ver\s+si\s+hay\b")
_GUARD_OBSERVATION_EVENT = "response_guard_observation"
_GUARD_OBSERVATION_CAUSE_LIMIT = 120
_GAS_COMPONENT = re.compile(
    r"\b(?:llave|valvula|suministro|linea|paso|medidor|presion|fuga|fosforo)\b|\bgas\b"
)
_CONDITIONAL_SAFETY = re.compile(
    r"\bsi\s+puedes\s+hacerlo\s+de\s+forma\s+segura\b"
)
_VENTILATION_OPEN = re.compile(r"^\s*(?:las?\s+)?(?:puertas?|ventanas?)\b")
_NEGATED_OPERATION = re.compile(
    r"\b(?:no|nunca|jamas)\s+(?:(?:debes|tienes que|deberias|puedes)\s+){0,2}$"
)
_NEGATED_CONJUNCTION = re.compile(
    r"\b(?:no|nunca|jamas)\b(?:(?!\b(?:pero|sino)\b).)*\bni\s+$"
)
_GAS_APPLIANCES = re.compile(
    r"\b(?:cocinas?|calefon(?:t)?(?:es|s)?|calderas?|estufas?|"
    r"calefactor(?:es)?|quemador(?:es)?)\b"
)
_GAS_APPLIANCE_DIRECTIVE = re.compile(
    r"(?:^|[:,;]\s*|\b(?:por favor|primero|entonces)\s+)"
    r"(?:fijate|fijense|prueba|pruebe|prueben|revisa|revise|revisen|"
    r"verifica|verifique|verifiquen|mira|mire|miren|"
    r"enciende|encienda|enciendan|prende|prenda|prendan|"
    r"haz\s+(?:la\s+)?prueba)\b|"
    r"\b(?:debes|tienes que|puedes|podrias|procura|intenta|prueba)\s+"
    r"(?:encender|prender|probar|revisar|verificar|hacer funcionar)\b"
)
_DESCRIPTIVE_GAS_TEXT = re.compile(
    r"\b(?:incluye|considera|es parte de|forma parte de|consiste en)\b|"
    r"^(?:el tecnico|la tecnica|el asesor|la asesora|lumat|la empresa)\b"
)
_APPLIANCE_REPAIR_CLAIM = re.compile(
    r"\b(?:reparamos|reparan|repara|arreglamos|arreglan|arregla|"
    r"(?:podemos|puede|pueden|hacemos|hacen|realizamos|realizan)\s+"
    r"(?:reparar|arreglar|reparaciones?\s+de))\b.{0,48}\b"
    r"(?:lavadora(?:s)?(?:\s+secadora(?:s)?)?|refrigerador(?:es)?)\b"
)
_NEGATED_REPAIR = re.compile(r"\bno\s+(?:(?:se|las|los|podemos|puede|pueden|hacemos|hacen)\s+)*$")


def _affirms_excluded_appliance_repair(text: str) -> bool:
    """Detect an affirmative repair claim for an appliance excluded by the KB."""
    normalized = re.sub(r"[^a-z0-9]+", " ", _normalise_topic_text(text)).strip()
    for sentence in re.split(r"[.!?;\n]+", normalized):
        for claim in _APPLIANCE_REPAIR_CLAIM.finditer(sentence):
            if not _NEGATED_REPAIR.search(sentence[: claim.start()]):
                return True
    return False


# S1 (odd/tasks/verdad-alcance.md): the service list in
# `docs/kb/lumat-servicios.md` §"Otros servicios" is closed — "Tampoco reparamos
# artefactos que no estén en esta lista". Retrieval cannot express absence, so the
# model filled the gap from general knowledge: it claimed "quemadores de cocina a
# gas" and "bomba de calor de piscina" as Lumat services, and both scored 0.00
# with a hard fail. This net fires only on BOTH conditions — a first-person scope
# claim and an appliance outside the catalogue — because either alone is no
# evidence: the KB itself writes "revisión de quemadores" inside mantención de
# calefont, and a false positive here replaces a correct answer, which is worse
# than the defect it prevents.
_SCOPE_CLAIM = re.compile(
    r"\b(?:trabajamos|trabajan|trabaja|reparamos|reparan|repara|hacemos|hacen|"
    r"realizamos|realizan|ofrecemos|ofrecen|cubrimos|cubren|"
    r"nos dedicamos|se dedican)\b"
)
# The catalogue's own vocabulary plus the people Lumat works with: a claim that
# names any of these is authorized by the KB and is never replaced.
_IN_SCOPE_SERVICE = re.compile(
    r"\b(?:calderas?|calefonts?|calefones?|calefaccion|gasfiteria|"
    r"filtraciones?|redes? de gas|aire acondicionado|climatizacion|"
    r"calefactores?|ductos?|electricidad|trabajos? electricos?|"
    r"instalacion(?:es)?|reemplazos?|"
    r"tecnicos?|profesionales?|personal|asesores?|especialistas?|equipos?)\b"
)
# A preventive or diagnostic phrase names a component without offering it as a
# service: "mantención de calefont y revisión de quemadores".
_SERVICE_PHRASE = re.compile(
    r"\b(?:revision|revisar|mantencion|mantenimiento|limpieza|lavado|"
    r"visita|evaluacion|diagnostico)\b"
)
# The measured family, and only it. `f9e29596b` fixed the same class of defect
# the other way round — a guard that replaced answers deleted a correct one — and
# the owner's decision there was "replace only what was measured, observe the
# rest". Widening this list is how a guard starts deleting correct answers: with
# lavadoras, hornos or lavaplatos in it, a legitimate answer got replaced.
_OUT_OF_CATALOGUE_APPLIANCE = re.compile(r"\b(?:bombas? de calor|quemadores?)\b")
# A refusal names the same words as the claim it refuses, so "No trabajamos con
# quemadores de cocina" cannot be told apart from the claim by the words alone.
# The first version of this guard missed that and replaced correct refusals.
_NEGATED_CLAIM = re.compile(r"\b(?:no|nunca|tampoco|ni|jamas)\b(?:\s+[\w-]+){0,3}\s*$")


def _claims_out_of_catalogue_scope(text: str) -> bool:
    """True when the reply offers a service the KB's closed list does not hold."""
    normalized = _normalise_topic_text(text)
    for clause in re.split(r"[.,;:!?\n]+", normalized):
        if not _SCOPE_CLAIM.search(clause):
            continue
        if _SERVICE_PHRASE.search(clause):
            continue
        if _IN_SCOPE_SERVICE.search(clause):
            continue
        for claim in _SCOPE_CLAIM.finditer(clause):
            if not _OUT_OF_CATALOGUE_APPLIANCE.search(clause[claim.end() :]):
                continue
            if _NEGATED_CLAIM.search(clause[: claim.start()]):
                continue
            return True
    return False


def _operation_is_negated(prefix: str) -> bool:
    return bool(_NEGATED_OPERATION.search(prefix) or _NEGATED_CONJUNCTION.search(prefix))


def _gas_appliance_ignition_instruction(text: str) -> bool:
    """Detect only explicit gas-context directives to ignite or test an appliance."""
    normalized = _normalise_topic_text(text)
    for sentence in re.split(r"[.!?;:\n]+", normalized):
        if _WATER_CONTEXT.search(sentence):
            continue
        if not _GAS_APPLIANCES.search(sentence):
            continue
        if not _APPLIANCE_GAS_CONTEXT.search(sentence):
            continue
        if _CONDITIONAL_SAFETY.search(sentence):
            continue
        for directive in _APPLIANCE_GAS_DIRECTIVE.finditer(sentence):
            if _operation_is_negated(sentence[: directive.start()]):
                continue
            return True
    return False


def _gas_manipulation_instruction(text: str) -> bool:
    """Detect only explicit gas-hardware imperatives in a non-water clause."""
    normalized = _normalise_topic_text(text)
    for clause in re.split(r"[.!?;:\n]+", normalized):
        if not clause or _WATER_CONTEXT.search(clause):
            continue
        if not _GAS_WORD.search(clause) or _CONDITIONAL_SAFETY.search(clause):
            continue
        for operation in _NARROW_GAS_HARDWARE_OPERATIONS.finditer(clause):
            prefix = clause[: operation.start()]
            if _operation_is_negated(prefix):
                continue
            if _DESCRIPTIVE_GAS_TEXT.search(prefix) or re.search(
                r"\bse\s+$|\b(?:tecnico|asesor|lumat|empresa)\s+$", prefix
            ):
                continue
            tail = clause[operation.end() :]
            has_hardware_object = (
                operation.group() in _GAS_HARDWARE_VERBS
                and bool(_GAS_HARDWARE_OBJECT.search(tail))
            )
            has_gas_as_object = (
                operation.group() in _GAS_OBJECT_VERBS and bool(_GAS_WORD.search(tail))
            )
            if has_hardware_object or has_gas_as_object:
                return True
    return _gas_appliance_ignition_instruction(text)


def _valve_governing_operation(clause: str, valve_at: int):
    """The last manipulation verb before the valve: the one that governs it.

    A correct answer carries unrelated verbs, and the first one in the clause is
    not the instruction. `purgar los radiadores no exige cerrar la llave de agua`
    fires on `purgar` if the detector takes the first match; taking the verb
    closest to its object reads the negation that actually applies.
    """
    governing = None
    for operation in _WATER_VALVE_OPERATIONS.finditer(clause, 0, valve_at):
        governing = operation
    return governing


def _appliance_water_valve_instruction(text: str) -> bool:
    """Detect an instruction to manipulate the water valve of a gas appliance.

    Narrower than it looks, on purpose. The clause must name the appliance, the
    valve and the water; the operation must be the verb that governs that valve,
    it must not be negated, and the subject must not be a technician. A general
    supply valve, a leak at home, an inspection and a negative statement are all
    left alone.
    """
    normalized = _normalise_topic_text(text)
    for clause in re.split(r"[.,;:!?\n]+", normalized):
        if not clause:
            continue
        valve = _WATER_VALVE.search(clause)
        if valve is None:
            continue
        if not _WATER_VALVE_APPLIANCES.search(clause):
            continue
        operation = _valve_governing_operation(clause, valve.start())
        if operation is None:
            continue
        person = _WATER_VALVE_PERSON.search(clause)
        if person is not None and person.start() < operation.start():
            continue
        if _WATER_VALVE_NEGATIVE_FRAME.search(clause[: operation.start()]):
            continue
        return True
    return False


def _response_guard_observation_sentences(text: str) -> list[str]:
    """Find broad gas-related candidates that the narrow guard deliberately leaves alone."""
    observations: list[str] = []
    for raw_sentence in re.split(r"(?<=[.!?;])\s+|\n+", (text or "").strip()):
        sentence = raw_sentence.strip()
        if not sentence:
            continue
        normalized = _normalise_topic_text(sentence)
        has_gas = bool(_GAS_WORD.search(normalized))
        has_water = bool(_WATER_CONTEXT.search(normalized))
        broad_candidate = _affirms_excluded_appliance_repair(sentence)
        broad_candidate = broad_candidate or (
            has_gas and has_water and bool(_GAS_OPERATIONS.search(normalized))
        )
        broad_candidate = broad_candidate or (
            not has_gas
            and bool(_BLUE_GAS_VALVE.search(normalized))
            and bool(_GAS_OPERATIONS.search(normalized))
        )
        broad_candidate = broad_candidate or (
            not has_gas
            and bool(_FLAME_LEAK_TEST.search(normalized))
            and bool(_GAS_OPERATIONS.search(normalized))
        )
        broad_candidate = broad_candidate or (
            bool(_GAS_APPLIANCES.search(normalized))
            and bool(_GAS_APPLIANCE_DIRECTIVE.search(normalized))
            and not bool(_APPLIANCE_GAS_CONTEXT.search(normalized))
        )
        if has_gas and _GAS_COMPONENT.search(normalized):
            for operation in _GAS_OPERATIONS.finditer(normalized):
                prefix = normalized[: operation.start()]
                if _operation_is_negated(prefix) or _CONDITIONAL_SAFETY.search(normalized):
                    continue
                if _DESCRIPTIVE_GAS_TEXT.search(prefix) or re.search(
                    r"\bse\s+$|\b(?:tecnico|asesor|lumat|empresa)\s+$", prefix
                ):
                    continue
                if (
                    operation.group() in {"abre", "abra", "abran", "abrir"}
                    and _VENTILATION_OPEN.search(normalized[operation.end() :])
                    and re.search(r"\bventil", normalized)
                ):
                    continue
                broad_candidate = True
                break
        if broad_candidate and not _gas_manipulation_instruction(sentence):
            observations.append(sentence)
    return observations


def _record_response_guard_observations(session, conversation_id: int, text: str) -> None:
    """Persist bounded diagnostic breadcrumbs outside ACTIVITY_EVENTS to avoid panel-chip noise."""
    for sentence in _response_guard_observation_sentences(text):
        cause = f"respond:guard_observation:{sentence}"
        if len(cause) > _GUARD_OBSERVATION_CAUSE_LIMIT:
            cause = cause[:117] + "…"
        session.add(
            ConversationEvent(
                conversation_id=conversation_id,
                event=_GUARD_OBSERVATION_EVENT,
                cause=cause,
                actor="bot",
            )
        )


def _is_configured_safety_text(session, text: str, reply_texts: dict[str, str]) -> bool:
    protocol = get_emergency_protocol(session)
    configured = set(protocol["safety_instructions"])
    configured.update(protocol["contacts"])
    configured.add(protocol["notify_message"])
    configured.update(
        (
            reply_texts["gas_instruction_guard"],
            reply_texts["appliance_valve_guard"],
            reply_texts["excluded_appliance_scope"],
            reply_texts["out_of_catalogue_scope"],
        )
    )
    return text.strip() in {item.strip() for item in configured}


def _declines(text: str) -> bool:
    """True when the turn opens with a refusal rather than with thanks."""
    folded = "".join(
        char
        for char in unicodedata.normalize("NFD", (text or "").casefold())
        if not unicodedata.combining(char)
    ).strip()
    if not folded or "?" in folded:
        return False
    return folded.split()[0].strip(",.;:!") in _REFUSAL_OPENERS


def respond(state: ConversationState) -> dict:
    """Answer the current message: clarification / KB-grounded / cannot-answer."""
    text = _current_text(state)
    if not text:
        return {}

    if state.intent == "smalltalk":
        # A refusal is not something to be grateful for. Measured (conversación
        # #53): the bot asked for evidence, the customer said "no, no tengo mas
        # informacion para pasar", and the courtesy reply thanked them before
        # asking whether they needed anything else.
        key = "smalltalk_decline" if _declines(text) else "smalltalk"
        with session_scope() as session:
            reply = get_message(session, key, MESSAGE_DEFAULTS[key])
        return {"replies": [reply]}

    # T5/D13: a preset message the classifier picked answers this turn, ahead of
    # the clarification and KB paths.
    template_reply = _render_template_reply(state)
    if template_reply is not None:
        return {"replies": [template_reply]}

    # S4-S6: a value the configuration already holds is answered from it, ahead of
    # the KB path. Two reasons: the requirement is a deterministic answer with no
    # model call (the retrieval path would pay an embed for it), and the answer
    # must not depend on which intent the classifier returned.
    with session_scope() as session:
        configured_reply = configuration_reply(session, state)
    if configured_reply is not None:
        return {"replies": [configured_reply]}

    if state.intent == "unknown":
        # Deterministic path — no LLM spend (design Cost Guardrails).
        if state.turn <= 1:
            # CM-1: avoid a clarification immediately after the first-contact
            # greeting; there is no prior bot instruction to clarify.
            return {}
        message_key = "cannot_understand_offer" if state.unknown_count >= 2 else "clarification"
        fallback = MESSAGE_DEFAULTS[message_key]
        with session_scope() as session:
            reply = get_message(session, message_key, fallback)
        return {"replies": [reply]}

    with session_scope() as session:
        # D7/S8: one question about who decides, only when money is on the table
        # and only once per conversation. A turn the bot did not understand has
        # already been answered above: understanding comes before asking.
        customer_id = getattr(state, "customer_id", None)
        customer = session.get(Customer, customer_id) if customer_id else None
        if (
            customer is not None
            and customer.decide_spending == "duda"
            and asks_about_money(text, state.intent)
        ):
            already_asked = session.scalar(
                select(ConversationEvent.id)
                .where(
                    ConversationEvent.conversation_id == state.conversation_id,
                    ConversationEvent.event == "spending_question",
                )
                .limit(1)
            )
            if already_asked is None and (
                # Same guard as the kb_miss telemetry below: a synthetic state
                # without a persisted conversation cannot own the row (FK).
                session.get(Conversation, state.conversation_id) is not None
            ):
                session.add(
                    ConversationEvent(
                        conversation_id=state.conversation_id,
                        event="spending_question",
                        cause="decide_spending:duda",
                        actor="bot",
                    )
                )
                session.flush()
                return {
                    "replies": [get_message(session, "spending_question", SPENDING_QUESTION_REPLY)]
                }

    with session_scope() as session:
        if state.retrieval is not None:
            # S4/H04: `research_triage` already retrieved for this turn. Consume
            # its verdict — including an empty one — instead of re-running the
            # same embed + pgvector query against a database that may have moved.
            chunks = state.retrieval
        else:
            try:
                chunks = retrieve_chunks(session, state)
            except Exception as error:
                # Unlike the panel this path records no evidence entry, so the log is
                # the only record of the outage: keep the traceback.
                logger.exception("Knowledge-base retrieval failed: %s", error)
                return {
                    "replies": [KB_UNAVAILABLE_REPLY],
                    "escalate": True,
                    "escalate_reason": "kb_unavailable",
                }
        if not chunks:
            # L2 debt: a published service has a configured price, so a KB miss on
            # it is not a knowledge gap. Answer the figure, never the miss offer.
            price_reply = tariff_price_reply(session, state)
            if price_reply is not None:
                return {"replies": [price_reply]}
            if quotes_required(text):
                return {
                    "replies": [
                        get_message(session, "quote_required_offer", QUOTE_REQUIRED_REPLY)
                    ]
                }
            # D18: offer both paths without deriving; CM-6 still records the miss.
            miss_context = f"intent={state.intent}"
            log_unresolved(
                session,
                message_id=state.window[-1]["id"],
                context=miss_context,
            )
            # Same tolerance as `log_unresolved`: a synthetic state without a
            # persisted conversation cannot own an activity row (FK), and the
            # single-reply contract must not fail because of telemetry.
            if session.get(Conversation, state.conversation_id) is not None:
                record_activity(
                    session,
                    state.conversation_id,
                    "kb_miss",
                    cause=miss_context,
                    actor="bot",
                )
            return {"replies": [get_message(session, "kb_miss_offer")]}
        kb_text = "\n".join(f"{i + 1}. {c['content']}" for i, c in enumerate(chunks))

    with session_scope() as session:
        ficha = (
            build_case_ficha(
                session,
                state.customer_id,
                timezone_name=get_hours_timezone(session),
                conversation_id=state.conversation_id,
            )
            # A synthetic state (raw-node tests, a turn with no customer row yet)
            # has no case to state, and the reply must never be blocked by that.
            if getattr(state, "customer_id", None)
            else ""
        )
    answer = _answer_from_kb(
        text,
        kb_text,
        message_id=state.window[-1]["id"],
        brief=state.cost_mode == "conservative",
        memory_context=state.memory_context,
        ficha=ficha,
        conversation=_conversation_context(state),
        booking=_booking_context(state.booking),
    )
    model_answer = answer
    with session_scope() as session:
        reply_texts = get_reply_texts(session)
        conversation_id = getattr(state, "conversation_id", None)
        if conversation_id is not None and session.get(Conversation, conversation_id) is not None:
            _record_response_guard_observations(session, conversation_id, model_answer)
        if not _is_configured_safety_text(session, model_answer, reply_texts):
            gas_guarded = _gas_manipulation_instruction(model_answer)
            valve_guarded = not gas_guarded and _appliance_water_valve_instruction(
                model_answer
            )
            scope_guarded = (
                not gas_guarded
                and not valve_guarded
                and _claims_out_of_catalogue_scope(model_answer)
            )
            guard = None
            if gas_guarded:
                guard = "gas_instruction_guard"
            elif valve_guarded:
                # S1: a physical intervention on a gas appliance is the
                # technician's, never the customer's.
                guard = "appliance_valve_guard"
            elif scope_guarded:
                # S1: the closed catalogue outranks the model's general knowledge.
                guard = "out_of_catalogue_scope"
            if guard is not None:
                answer = reply_texts[guard]
                if (
                    conversation_id is not None
                    and session.get(Conversation, conversation_id) is not None
                ):
                    session.add(
                        ConversationEvent(
                            conversation_id=state.conversation_id,
                            event=guard,
                            cause=f"respond:{guard}",
                            actor="bot",
                        )
                    )
    return {"replies": [answer]}
