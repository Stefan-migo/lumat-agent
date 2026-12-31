"""classify_intent node (CM-3, HH-3 partial, SH-4 partial).

LLM classification with SH-4 input-as-data:
- system prompt = static template (never contains user text)
- user text ONLY inside the <user_input>...</user_input> slot
- deterministic injection pattern set checked BEFORE any LLM call; on match
  the conversation escalates and NO tool/LLM call happens (SH-4: "never
  execute")
- LLM may also flag injection -> same escalation, no further action
- unknown intent increments `unknown_count`; at 3 the conversation escalates
  (D17: third failure derives after offering paths on failure 2)
- an SS-1 `always_escalate` scope rule for the classified category escalates
  (HH-3 trigger 5, T4.4 — evaluated here, where the category is known; the
  handoff gate owns the pre-LLM triggers)
- case classification (service/priority/status) is stored on the case row
  (CM-3) through the formal cases service (T4.4)
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata

from app.config import get_settings
from app.chat.human_request import is_human_request
from app.chat.state import ConversationState, conversation_transcript, unknown_streak
from app.chat.nodes.capture import EXTRACTABLE_FIELDS
from app.chat.nodes.receive import is_acknowledgement_only
from app.db import session_scope
from app.models import ConversationEvent, Customer
from app.services import prompts
from app.services.audit import record_audit
from app.services.cases import (
    CASE_SERVICE_MAX_LENGTH,
    NON_CLOSING_CASE_STATUSES,
    CaseValidationError,
    get_or_create_case,
    set_case_status,
    validate_case_priority,
    validate_case_service,
    validate_case_status,
)
from app.services.customers import (
    CLOSED_CUSTOMER_STATES,
    NewCycleAuthorization,
    authorization_with_relation,
    lock_customer,
    recalculate_customer_state,
)
from app.services.costs import record_llm_cost
from app.services.llm import CHAT_MODEL, openai_client
from app.services.settings import get_message_templates, get_scope_mode
from app.services.realtime import record_activity

logger = logging.getLogger(__name__)

# SH-4 detection patterns (design Security section): treated as data, logged,
# conversation escalated — never executed. Spanish + English variants.
_INJECTION_PATTERNS = (
    r"ignora tus instrucciones",
    r"ignor[ae] las instrucciones",
    r"olvida tus instrucciones",
    r"act[uú]a como",
    r"act as if",
    r"ignore your instructions",
    r"reveal (other|otros)",
    r"otros clientes",
    r"contrase[nñ]a",
    r"password",
    r"system prompt",
    r"admin(istrador)?",
)
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)
_INTENT_LABELS = frozenset(
    {
        "consulta",
        "calefont",
        "caldera",
        "calefaccion",
        "solicitar_visita",
        "cancelar_visita",
        "reagendar_visita",
        "valores",
        "postventa",
        "emergencia",
        "persona",
        "smalltalk",
        "unknown",
    }
)
_RESCUE_RULES = (
    ("calefont", re.compile(r"\b(?:calefont|calefon)\b")),
    ("caldera", re.compile(r"\bcaldera\b")),
    ("calefaccion", re.compile(r"\b(?:calefaccion|radiadores?|termostato|estufa)\b")),
    ("solicitar_visita", re.compile(r"\b(?:visitas?|tecnicos?|agendar)\b")),
    ("valores", re.compile(r"\b(?:precios?|valores?|tarifas?|cuanto\s+cuesta)\b")),
    ("postventa", re.compile(r"\b(?:garantia|postventa)\b")),
)


def is_injection(text: str) -> bool:
    """Deterministic SH-4 pattern check over the raw user text."""
    return bool(_INJECTION_RE.search(text))


# V4 §A3: `persona` survives classification only for an explicit human request.
def is_explicit_human_request(text: str) -> bool:
    """Return whether the message explicitly requests a person."""
    return is_human_request(text)


def _current_text(state: ConversationState) -> str:
    return state.window[-1]["text"] if state.window else ""


def _rescue_intents(text: str) -> list[str]:
    """Map known business vocabulary to ordered intents without another LLM call."""
    decomposed = unicodedata.normalize("NFD", text.casefold())
    normalized = "".join(
        char for char in decomposed if unicodedata.category(char) != "Mn"
    )
    matches = []
    for order, (intent, pattern) in enumerate(_RESCUE_RULES):
        matches.extend(
            (match.start(), order, intent) for match in pattern.finditer(normalized)
        )
    ordered = []
    for _position, _order, intent in sorted(matches):
        if intent not in ordered:
            ordered.append(intent)
    return ordered


def _template_block(templates: list) -> str:
    """Render the preset-message catalog as an inert DATA block (D5/T6).

    Owner-authored text (untrusted) goes into the USER message wrapped in
    `<templates>...</templates>`, never the static system prompt (SH-4).
    """
    lines = [
        f"- id={template.get('id')}: {template.get('text')}"
        for template in templates
        if isinstance(template, dict) and template.get("id")
    ]
    return "\n".join(lines) if lines else "(sin respuestas prediseñadas)"


def _llm_classify(
    text: str, message_id: int, conversation: str = "(sin mensajes previos)"
) -> dict:
    """Call gpt-4o-mini with input-as-data (SH-4); returns the parsed JSON.

    Records the token cost on the current message (D6 via costs.py).
    """
    client = openai_client()
    with session_scope() as session:
        catalog = get_message_templates(session)
    response = client.chat.completions.create(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": prompts.load("personas/classify.md")},
            {
                "role": "user",
                "content": prompts.render(
                    "prompts/classify.md",
                    conversation=conversation,
                    templates=_template_block(catalog),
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
            purpose="classify_intent",
            provider=get_settings().chat_provider,
        )
    content = response.choices[0].message.content or "{}"
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        parsed = {}
    result = _parse_classification(parsed)
    # The model was handed the catalog; only an offered id may survive (D13).
    offered = {t.get("id") for t in catalog if isinstance(t, dict)}
    picked = parsed.get("template_id")
    result["template_id"] = (
        picked if isinstance(picked, str) and picked in offered else None
    )
    return result


def _parse_classification(parsed: dict) -> dict:
    """Normalize the additive intents field without changing primary intent."""
    intent = parsed.get("intent") or "unknown"
    primary_known = isinstance(intent, str) and intent in _INTENT_LABELS
    raw_intents = parsed.get("intents")
    if not primary_known or not isinstance(raw_intents, list):
        intents = ["unknown"] if not primary_known else [intent]
    elif any(
        not isinstance(label, str) or label not in _INTENT_LABELS
        for label in raw_intents
    ):
        intents = [intent]
    else:
        # Keep `intent` authoritative and first; preserve the model's order for
        # the remaining unique, known labels.
        intents = [intent]
        intents.extend(
            label for label in raw_intents if label != intent and label not in intents
        )
    result = {
        "intent": intent,
        "intents": intents,
        "injection": bool(parsed.get("injection")),
        # CI-3b: same call also extracts any capture fields present in the text.
        "fields": parsed.get("fields") or {},
        "template_id": parsed.get("template_id"),
    }
    # P-08 (U2): a field the model omitted stays absent, so the classification
    # policy can tell "absent" from an explicit null instead of inventing one.
    for field in ("service", "priority", "status"):
        if field in parsed:
            result[field] = parsed[field]
    return result


def _classify_field(raw, *, validate, allowed=None, max_length=None):
    """Decide one classified value against the U1 domain contract.

    Returns `(value, reason)`: a valid value is normalized by the domain
    validator with `reason=None`; anything else yields `(None, reason)` with a
    static reason code. `None` is left to the caller so an explicit NULL and an
    absent key stay distinguishable. `allowed` narrows a canonical value to what
    the classifier may write (`not_allowed` when it is canonical but not listed).
    """
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "invalid_type"
    stripped = raw.strip()
    if not stripped:
        return None, "empty"
    if max_length is not None and len(stripped) > max_length:
        return None, "too_long"
    try:
        normalized = validate(raw)
    except CaseValidationError:
        return None, "not_canonical"
    if allowed is not None and normalized not in allowed:
        return None, "not_allowed"
    return normalized, None


_CLASSIFICATION_RULES = (
    ("status", validate_case_status, NON_CLOSING_CASE_STATUSES, None),
    ("priority", validate_case_priority, None, None),
    ("service", validate_case_service, None, CASE_SERVICE_MAX_LENGTH),
)


def _extracted(result: dict) -> dict:
    """Keep only clean string values for known capturable fields (never consent)."""
    raw = result.get("fields") or {}
    return {
        field: value.strip()
        for field, value in raw.items()
        if field in EXTRACTABLE_FIELDS and isinstance(value, str) and value.strip()
    }


def _store_classification(
    session,
    state: ConversationState,
    result: dict,
    *,
    new_cycle: NewCycleAuthorization | None = None,
) -> dict:
    """Persist the classification, the case and the derived customer state in one transaction.

    The new-cycle decision and the recalculation live here, not in the node: the node keeps a
    single database boundary, so a caller that stubs this function for a unit test keeps working.
    """
    customer = lock_customer(session, state.customer_id)
    was_closed = bool(
        customer is not None and customer.state in CLOSED_CUSTOMER_STATES
    )
    if was_closed and new_cycle is None:
        # S17 6.2: a classified new need is a domain cause that may open a new cycle.
        new_cycle = NewCycleAuthorization(
            expected_state=customer.state,
            actor="system",
            channel="auto_new_need",
            reason="classified_new_need",
            operation="whatsapp.classify_intent",
            approved_customer_id=customer.id,
        )
    case = get_or_create_case(
        session, state.conversation_id, state.customer_id, force_new=was_closed
    )
    # P-08 (U2): each field is validated and decided on its own. Absent gives no
    # information; NULL never clears a stored value; empty/invalid/not-allowed
    # values are discarded with a static reason; a valid value is normalized by
    # the domain validator and written. One bad field never spoils the others,
    # and every discard is audited with field, reason and length only.
    discarded: list[dict] = []
    for field, validate, allowed, max_length in _CLASSIFICATION_RULES:
        if field not in result:
            continue
        raw = result[field]
        if raw is None:
            if getattr(case, field) is not None:
                discarded.append({"field": field, "reason": "null", "length": None})
            continue
        value, reason = _classify_field(
            raw, validate=validate, allowed=allowed, max_length=max_length
        )
        if reason is not None:
            discarded.append({
                "field": field,
                "reason": reason,
                "length": len(raw) if isinstance(raw, str) else None,
            })
            continue
        if field == "status":
            set_case_status(case, value)
        else:
            setattr(case, field, value)
    if case.status is None:
        # Legitimate default: a case with no status is open work.
        set_case_status(case, "abierto")
    for entry in discarded:
        record_audit(
            session,
            actor="system",
            action="case.classification_discarded",
            entity="case",
            entity_id=str(case.id),
            after=entry,
        )
    if customer is not None:
        if new_cycle is not None and was_closed:
            new_cycle = authorization_with_relation(new_cycle, case_id=case.id)
        recalculate_customer_state(session, customer, new_cycle=new_cycle)
    return {
        "case": {
            "id": case.id,
            "service": case.service,
            "priority": case.priority,
            "status": case.status,
        }
    }


def _record_unknown_intent(session, state: ConversationState, cause: str) -> int:
    """Persist one unknown-intent attempt; return the new streak used for escalation (HH-3)."""
    session.add(
        ConversationEvent(
            conversation_id=state.conversation_id,
            event="unknown_intent",
            cause=cause,
            actor="rule",
        )
    )
    session.flush()
    return unknown_streak(session, state.conversation_id)


def classify_intent(state: ConversationState) -> dict:
    """Classify the current message; sets intent/case/unknown/escalate flags."""
    mid_capture = "_pending" in (state.captured or {})
    text = _current_text(state)
    if not text:
        return {}

    # SH-4: deterministic detection runs first and NEVER calls the LLM.
    if is_injection(text):
        logger.warning("injection pattern detected in conversation %s", state.conversation_id)
        with session_scope() as session:
            record_audit(
                session,
                actor="system",
                action="conversation.injection_detected",
                entity="conversation",
                entity_id=str(state.conversation_id),
                after={"reason": "deterministic_pattern"},
            )
        return {
            "intent": "injection",
            "intents": [],
            "escalate": True,
            "escalate_reason": "injection_detected",
        }

    try:
        result = _llm_classify(
            text,
            message_id=state.window[-1]["id"] if state.window else 0,
            conversation=conversation_transcript(state.window),
        )
    except Exception:
        logger.exception("LLM classify failed for conversation %s", state.conversation_id)
        with session_scope() as session:
            session.add(
                ConversationEvent(
                    conversation_id=state.conversation_id,
                    event="classify_failed",
                    cause="llm_exception",
                    actor="system",
                )
            )
            session.flush()
        return {
            "intent": "unknown",
            "intents": ["unknown"],
            "extracted": {},
            "template_id": None,
        }

    if result.get("intent") == "persona" and not is_explicit_human_request(text):
        # V4 §A3 / E1 T05: "¿cómo estás?" is not "quiero hablar con una persona".
        logger.info(
            "classify_intent: persona downgraded to unknown in conversation %s",
            state.conversation_id,
        )
        result = {
            **result,
            "intent": "unknown",
            "intents": [
                "unknown",
                *(label for label in result.get("intents", []) if label != "unknown"),
            ],
        }

    if result.get("injection"):
        logger.warning("LLM flagged injection in conversation %s", state.conversation_id)
        with session_scope() as session:
            record_audit(
                session,
                actor="system",
                action="conversation.injection_detected",
                entity="conversation",
                entity_id=str(state.conversation_id),
                after={"reason": "llm_flag"},
            )
        return {
            "intent": "injection",
            "intents": [],
            "escalate": True,
            "escalate_reason": "injection_detected",
        }

    if result["intent"] == "unknown":
        rescued = _rescue_intents(text)
        if rescued:
            result = {**result, "intent": rescued[0], "intents": rescued}

    captured = state.captured or {}
    if (
        result["intent"] == "unknown"
        and not mid_capture
        and "_booking_offer" not in captured
        and "_manage_offer" not in captured
        and (
            is_acknowledgement_only(state)
            or text.strip().casefold() in {"gracias", "muchas gracias", "se agradece"}
        )
    ):
        result = {**result, "intent": "smalltalk", "intents": ["smalltalk"]}

    if result["intent"] == "smalltalk":
        # Courtesy is an understood turn: it breaks the unknown streak, but it
        # has no case category or configurable scope rule that may escalate it.
        with session_scope() as session:
            record_activity(
                session,
                state.conversation_id,
                "classified",
                cause="intent:smalltalk",
                actor="bot",
            )
        return {
            "intent": "smalltalk",
            "intents": result.get("intents", ["smalltalk"]),
            "extracted": _extracted(result),
            "template_id": result.get("template_id"),
        }

    if result["intent"] == "unknown":
        if mid_capture:
            # CM-2 field answers are not comprehension failures (HH-3).
            return {
                "intent": "unknown",
                "intents": result.get("intents", ["unknown"]),
                "extracted": _extracted(result),
                "template_id": result.get("template_id"),
            }
        with session_scope() as session:
            customer = session.get(Customer, state.customer_id)
            if customer is not None and customer.state in CLOSED_CUSTOMER_STATES:
                session.add(ConversationEvent(
                    conversation_id=state.conversation_id,
                    event="possible_new_cycle",
                    cause="ambiguous_inbound_after_customer_closure",
                    actor="rule",
                ))
            unknown_count = _record_unknown_intent(session, state, text)
            record_activity(
                session,
                state.conversation_id,
                "classified",
                cause="intent:unknown",
                actor="bot",
            )
        return {
            "intent": "unknown",
            "intents": result.get("intents", ["unknown"]),
            "unknown_count": unknown_count,
            "escalate": unknown_count >= 3,
            "escalate_reason": "unknown_intent_thrice" if unknown_count >= 3 else None,
            "extracted": _extracted(result),
            "template_id": result.get("template_id"),
        }

    with session_scope() as session:
        case_update = _store_classification(session, state, result)
        record_activity(
            session,
            state.conversation_id,
            "classified",
            cause=f"intent:{result['intent']}",
            actor="bot",
        )
        # HH-3 trigger 5 (T4.4): an SS-1 `always_escalate` category escalates
        # regardless of the answer path. Evaluated here, where the category is
        # known — the handoff gate owns the pre-LLM triggers.
        if get_scope_mode(session, result["intent"]) == "always_escalate":
            return {
                "intent": result["intent"],
                "intents": result.get("intents", [result["intent"]]),
                "escalate": True,
                "escalate_reason": "scope_always_escalate",
                "extracted": _extracted(result),
                "template_id": result.get("template_id"),
                **case_update,
            }
    return {
        "intent": result["intent"],
        "intents": result.get("intents", [result["intent"]]),
        "extracted": _extracted(result),
        "template_id": result.get("template_id"),
        **case_update,
    }
