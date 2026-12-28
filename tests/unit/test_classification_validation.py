"""F3 U2 — per-field classification contract (P-08).

The classifier's output is validated field by field against the U1 domain
contract. The policy keeps five categories apart:

1. **absent** — the key is not in the model payload: no write, nothing discarded;
2. **null** — the key is present with `null`: never clears a stored value;
3. **empty** — blank text: discarded;
4. **invalid** — outside the vocabulary (or too long): discarded;
5. **valid** — written, normalized by the domain validator.

A discard is audited as `case.classification_discarded` with field, reason and
length — never the raw model text.
"""

from __future__ import annotations

import pytest

from app.chat.nodes.classify_intent import (
    _classify_field,
    _parse_classification,
)
from app.services import cases
from app.services.prompts import FALLBACKS

PERSONA = "agent/personas/classify.md"


# ---------------------------------------------------------------------------
# absent vs null in the parser
# ---------------------------------------------------------------------------


def test_parser_does_not_invent_case_fields_the_model_omitted():
    result = _parse_classification({"intent": "consulta"})
    assert "status" not in result
    assert "priority" not in result
    assert "service" not in result


def test_parser_keeps_an_explicit_null_distinct_from_an_absent_key():
    result = _parse_classification({"intent": "consulta", "status": None})
    assert "status" in result and result["status"] is None
    assert "priority" not in result and "service" not in result


def test_parser_keeps_the_legacy_payload_shape_when_all_keys_are_present():
    payload = {
        "intent": "consulta",
        "service": "calefont",
        "priority": "media",
        "status": "abierto",
        "injection": False,
        "template_id": None,
        "fields": {"comuna": "Ñuñoa"},
    }
    result = _parse_classification(payload)
    assert {k: v for k, v in result.items() if k != "intents"} == payload


# ---------------------------------------------------------------------------
# field decisions
# ---------------------------------------------------------------------------

STATUS_KW = {"validate": cases.validate_case_status, "not_allowed": cases.CLOSING_CASE_STATUSES}
PRIORITY_KW = {"validate": cases.validate_case_priority}
SERVICE_KW = {"validate": cases.validate_case_service, "max_length": cases.CASE_SERVICE_MAX_LENGTH}


@pytest.mark.parametrize(
    "raw, expected",
    [("abierto", "abierto"), (" ABIERTO ", "abierto"), ("pendiente", "pendiente"),
     ("en_evaluacion", "en_evaluacion"), ("Escalado", "escalado")],
)
def test_valid_status_is_normalized_by_the_domain_validator(raw, expected):
    assert _classify_field(raw, **STATUS_KW) == (expected, None)


@pytest.mark.parametrize("raw", ["en_atencion", " EN_ATENCION ", "estado_falso", "normal"])
def test_non_canonical_status_is_discarded_as_not_canonical(raw):
    assert _classify_field(raw, **STATUS_KW) == (None, "not_canonical")


@pytest.mark.parametrize("raw", ["cerrado", " CERRADO ", "closed", "finalizado", "cancelado"])
def test_closing_status_is_discarded_as_not_allowed(raw):
    """Closing a case is a business transition the classifier may not execute."""
    assert _classify_field(raw, **STATUS_KW) == (None, "not_allowed")


@pytest.mark.parametrize(
    "raw, expected",
    [("baja", "baja"), (" MEDIA ", "media"), ("Alta", "alta"), ("urgente", "urgente")],
)
def test_valid_priority_is_normalized_by_the_domain_validator(raw, expected):
    assert _classify_field(raw, **PRIORITY_KW) == (expected, None)


@pytest.mark.parametrize("raw", ["normal", "Normal", "critica", "high"])
def test_normal_and_unknown_priorities_are_discarded_as_not_canonical(raw):
    assert _classify_field(raw, **PRIORITY_KW) == (None, "not_canonical")


def test_valid_service_is_trimmed_and_empty_or_overlong_is_discarded_with_its_reason():
    assert _classify_field("  calefont  ", **SERVICE_KW) == ("calefont", None)
    assert _classify_field("a" * 100, **SERVICE_KW) == ("a" * 100, None)
    assert _classify_field("", **SERVICE_KW) == (None, "empty")
    assert _classify_field("   ", **SERVICE_KW) == (None, "empty")
    assert _classify_field("a" * 101, **SERVICE_KW) == (None, "too_long")


@pytest.mark.parametrize("raw", [5, [], {}, True, 1.5])
def test_non_string_field_values_are_discarded_as_invalid_type(raw):
    assert _classify_field(raw, **STATUS_KW) == (None, "invalid_type")
    assert _classify_field(raw, **PRIORITY_KW) == (None, "invalid_type")
    assert _classify_field(raw, **SERVICE_KW) == (None, "invalid_type")


def test_null_field_value_is_left_to_the_caller_so_null_and_absent_stay_apart():
    assert _classify_field(None, **STATUS_KW) == (None, None)


# ---------------------------------------------------------------------------
# classification capability and prompt alignment
# ---------------------------------------------------------------------------


def test_the_classifier_statuses_are_the_non_closing_canonical_ones():
    assert cases.NON_CLOSING_CASE_STATUSES == frozenset(
        {"abierto", "pendiente", "en_evaluacion", "escalado"}
    )
    assert cases.NON_CLOSING_CASE_STATUSES.isdisjoint(cases.CLOSING_CASE_STATUSES)
    assert cases.NON_CLOSING_CASE_STATUSES | cases.CLOSING_CASE_STATUSES == cases.CASE_STATUS_VALUES


def test_the_classify_prompt_advertises_the_real_domain_vocabulary(repo_root):
    persona = (repo_root / PERSONA).read_text(encoding="utf-8")
    assert "priority (baja|media|alta|urgente)" in persona
    assert "status (abierto|pendiente|en_evaluacion|escalado)" in persona
    for forbidden in ("alta|media|baja)", "abierto|en_evaluacion|escalado)", "en_atencion"):
        assert forbidden not in persona
    assert "urgente" in FALLBACKS["personas/classify.md"]
    assert "pendiente" in FALLBACKS["personas/classify.md"]
