"""Hard-gated optional rewriting of the fixed capture reply catalog."""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any
from uuid import uuid4

from app.services import llm
from app.services.costs import record_llm_usage
from app.services.settings import get_conduct

logger = logging.getLogger(__name__)

PHRASEABLE_KEYS = frozenset({
    "capture_consent", "capture_consent_refused", "capture_consent_unclear",
    "capture_question",
})
_MAX_CHARS = 240
# Only the contact fields are guarded against being pulled forward before their
# turn. Every other field may appear as an already-captured fact inside the
# sentence ("tu caldera no enciende", "para coordinar la visita"), which is the
# whole point of the rewrite; a keyword table over all fields rejected exactly
# those sentences and made the feature dead code that still paid a model call.
_FORWARD_GUARDED = {
    "email": ("correo", "email"),
    "address": ("direccion", "domicilio", "calle"),
}

# S1 (captura-claves-crudas): the rewrite received `Campos pendientes: ['name']` and
# echoed the code identifier back as the question — with production's
# `redaccion: llm` customers read «¿name?» and «¿equipment?»
# (`rebaseline-2026-11-24b`). These are the only field names that mean nothing in
# Spanish. `comuna` and `email` are the customer's own words and stay out of the
# list: rejecting them would throw away the rewrites that read best. The remaining
# guarantee (contact data is never pulled forward) is `_FORWARD_GUARDED`'s job.
_FIELD_IDENTIFIERS = frozenset({
    "failure",
    "equipment",
    "equipment_type",
    "availability",
    "name",
    "address",
})


def facts(captured: dict[str, Any] | None = None, pending: Any = ()) -> dict[str, Any]:
    """Return the ONE fact just captured, plus the fields currently asked.

    S1 (agenda-horarios): this used to hand the rewrite every captured value on
    every turn, so the model faithfully re-sent the whole recap -- "Ramiro, para
    coordinar el calefont en Huechuraba el viernes despues del mediodia, cual es
    tu correo?" -- question after question. The customer had already said all of
    it; the sentence read as a tic.

    Now the rewrite gets the single fact the last answer produced (the most
    recently asked field that has a value), and only once: the capture node
    records what it offered in `_facts_used`, so a fact already named is never
    named again. Everything else stays as known history rather than being
    restated. A fact is never invented and `unknown` is still not a fact.
    """
    captured = captured or {}
    used = {str(key) for key in (captured.get("_facts_used") or ())}
    available: dict[str, str] = {}
    for alias, sources in _FACT_FIELDS.items():
        value = next((captured.get(source) for source in sources), None)
        if isinstance(value, str) and value and value != "unknown":
            available[alias] = value
    fresh = [alias for alias in available if alias not in used]
    safe: dict[str, Any] = {}
    if fresh:
        latest = _latest_asked_alias(captured)
        safe[latest if latest in fresh else fresh[0]] = available[
            latest if latest in fresh else fresh[0]
        ]
    fields = pending if isinstance(pending, (list, tuple, set, frozenset)) else [pending]
    safe["pending"] = [str(field) for field in fields if field]
    return safe


# S1: the aliases the rewrite may name as context, and the capture fields they
# come from. `equipment_type` is the extractor slot for the same fact as
# `equipment`, so both sources map to one alias.
_FACT_FIELDS: dict[str, tuple[str, ...]] = {
    "problema": ("failure",),
    "equipo": ("equipment", "equipment_type"),
    "comuna": ("comuna",),
    "disponibilidad": ("availability",),
    "nombre": ("name",),
}


def _latest_asked_alias(captured: dict[str, Any]) -> str | None:
    """The alias of the most recently asked capture field, when it has one."""
    asked = captured.get("_asked")
    if not isinstance(asked, dict):
        return None
    for field in reversed(list(asked)):
        for alias, sources in _FACT_FIELDS.items():
            if str(field) in sources:
                return alias
    return None


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold())
    return "".join(char for char in text if unicodedata.category(char) != "Mn")


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", _fold(text)))


def validate(draft: str, *, template: str, facts: dict[str, Any], pending: Any) -> bool:
    """Pure mechanical gate for shape, pending fields, and safe facts."""
    if not isinstance(draft, str) or not draft.strip() or len(draft) > _MAX_CHARS:
        return False
    # The machine decided which fields are asked; a rewrite may neither add nor
    # drop a question, so the count must match the template exactly. Combined
    # with the contact-field guard below, this is the decidable form of
    # "batch closed" — intent equivalence is S7's round-trip test, not a
    # mechanical comparison.
    if draft.count("?") != template.count("?"):
        return False
    if re.search(r"(?m)```|`|\[[^]]+\]\([^)]*\)|^\s*#{1,6}\s|[*_]{1,2}", draft):
        return False
    if re.search(r"(?m)^\s*[-+*]\s+", draft):
        return False
    # Our field names are not Spanish, so one of them in the draft is the identifier
    # on screen instead of a question.
    if _terms(draft) & _FIELD_IDENTIFIERS:
        return False
    if any(unicodedata.category(char) in {"So", "Sk"} for char in draft):
        return False

    numbers = set(re.findall(r"\d+(?:[.,:/-]\d+)*", draft))
    fact_values = [str(value) for value in facts.values() if isinstance(value, (str, int, float))]
    allowed_numbers = {number for value in fact_values
                       for number in re.findall(r"\d+(?:[.,:/-]\d+)*", value)}
    if numbers - allowed_numbers:
        return False
    folded = _fold(draft)
    normalized_facts = [_fold(value) for value in fact_values]
    currency_or_price = re.findall(r"(?:[$€£]\s?\d[\d.,]*|\b(?:precio|cuesta|cobramos|pesos?|dolares?)\b)", folded)
    if any(not any(match in value for value in normalized_facts) for match in currency_or_price):
        return False
    date_mentions = re.findall(
        r"\b(?:20\d{2}|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b",
        folded,
    )
    if any(not any(match in value for value in normalized_facts) for match in date_mentions):
        return False

    if re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", draft):
        return False
    # Sensitive values can be supplied to the pure validator by callers/tests,
    # but are never emitted by facts() and therefore never sent to the model.
    for key, value in facts.items():
        if key.casefold() in {"email", "address", "direccion", "dirección"} and isinstance(value, str) and value and value.casefold() in draft.casefold():
            return False

    pending_fields = pending if isinstance(pending, (list, tuple, set, frozenset)) else [pending]
    allowed_fields = {str(field) for field in pending_fields}
    draft_terms = _terms(draft)
    for field, keywords in _FORWARD_GUARDED.items():
        if field not in allowed_fields and draft_terms.intersection(_terms(" ".join(keywords))):
            return False
    return True


def rewrite(template: str, facts: dict[str, Any], *, session=None) -> str | None:
    """Ask once for a concise rewrite; every provider failure is a fallback.

    The pending fields are not sent. The template already asks them in Spanish, and
    naming them in code (`Campos pendientes: ['name']`) is exactly what the model
    echoed back as «¿name?» in production (`captura-claves-crudas`, S1): the input
    was the leak, not only the missing guard. It gets the number of questions to keep
    instead, which is the part of the contract `validate` re-checks.
    """
    questions = template.count("?")
    try:
        response = llm.openai_client().chat.completions.create(
            model=llm.CHAT_MODEL,
            messages=[
                {"role": "system", "content": "Reescribe brevemente el texto en español. Conserva exactamente su intención y los campos preguntados. Usa solo los hechos autorizados. Devuelve únicamente el texto."},
                {"role": "user", "content": f"Plantilla: {template}\nHechos permitidos: {facts!r}\nMantén exactamente {questions} pregunta(s), sin agregar ni quitar ninguna."},
            ],
            temperature=0.1,
            timeout=4.0,
        )
        try:
            usage = getattr(response, "usage", None)
            record_llm_usage(
                session,
                origin="chatbot",
                purpose="phrasing",
                provider=getattr(llm.get_settings(), "chat_provider", None),
                model=llm.CHAT_MODEL,
                prompt_tokens=getattr(usage, "prompt_tokens", None),
                completion_tokens=getattr(usage, "completion_tokens", None),
                dedupe_key=f"chatbot:phrasing:{uuid4()}",
            )
        except Exception:
            logger.warning("capture phrasing usage ledger write failed", exc_info=True)
        text = response.choices[0].message.content
        return text.strip() if isinstance(text, str) and text.strip() else None
    except Exception:
        return None


def phrase(session, key: str, rendered: str, *, facts: dict[str, Any], pending: Any) -> str:
    """Return template unless explicitly enabled and the candidate passes gate."""
    mode = get_conduct(session).get("redaccion", "plantilla")
    if key not in PHRASEABLE_KEYS or mode != "llm":
        logger.info("capture phrase key=%s mode=%s verdict=template", key, mode)
        return rendered
    verdict = "fallback"
    try:
        draft = rewrite(rendered, facts, session=session)
        if draft is not None and validate(draft, template=rendered, facts=facts, pending=pending):
            verdict = "accepted"
            logger.info("capture phrase key=%s mode=%s verdict=%s", key, mode, verdict)
            return draft
    except Exception:
        pass
    logger.info("capture phrase key=%s mode=%s verdict=%s", key, mode, verdict)
    return rendered
