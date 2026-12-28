"""F3 U1 — canonical vocabulary and money-contract validators (P-13, P-07).

`app/services/cases.py` is the single source of truth for the case write
contract: status and priority vocabulary, the monetary bounds and the service
text rules. The panel, the assistant tools and the classifier delegate here
instead of keeping a second catalog.

Normalization is **syntactic only** (trim + lowercase) and runs before the
vocabulary check: `" ABIERTO "` becomes `"abierto"` and is accepted;
`"Normal"` becomes `"normal"` and is **rejected** (it is not an official
priority and is never aliased to `media`).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.errors import ErrorCode
from app.services import cases


# ---------------------------------------------------------------------------
# status — P-13
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", sorted(cases.CASE_STATUS_VALUES))
def test_validate_case_status_accepts_the_canonical_vocabulary(value):
    assert cases.validate_case_status(value) == value


@pytest.mark.parametrize(
    "raw, expected",
    [
        (" ABIERTO ", "abierto"),
        ("Escalado", "escalado"),
        ("\tcerrado\n", "cerrado"),
        ("CANCELADO", "cancelado"),
        ("  en_evaluacion", "en_evaluacion"),
    ],
)
def test_validate_case_status_normalizes_trim_and_lowercase(raw, expected):
    assert cases.validate_case_status(raw) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        [],
        "",
        "   ",
        " \t\n ",
        "en_atencion",
        " EN_ATENCION ",
        "estado_falso",
        "abierto.",
        "normal",
    ],
)
def test_validate_case_status_rejects_anything_outside_the_canonical_vocabulary(value):
    with pytest.raises(cases.CaseValidationError, match="status") as excinfo:
        cases.validate_case_status(value)
    assert excinfo.value.code is ErrorCode.INVALID_CASE_STATUS


def test_en_atencion_is_not_a_writable_status_and_has_no_alias():
    assert "en_atencion" not in cases.CASE_STATUS_VALUES
    assert "en_atencion" not in cases.CLOSING_CASE_STATUSES


# ---------------------------------------------------------------------------
# priority — P-13
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", sorted(cases.CASE_PRIORITY_VALUES))
def test_validate_case_priority_accepts_the_canonical_vocabulary(value):
    assert cases.validate_case_priority(value) == value


@pytest.mark.parametrize(
    "raw, expected",
    [
        (" MEDIA ", "media"),
        ("Alta", "alta"),
        ("urgente ", "urgente"),
        ("\tBaja\n", "baja"),
    ],
)
def test_validate_case_priority_normalizes_trim_and_lowercase(raw, expected):
    assert cases.validate_case_priority(raw) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        [],
        "",
        "   ",
        "normal",
        "Normal",
        "NORMAL",
        " Normal ",
        "critica",
        "high",
        "medium",
    ],
)
def test_validate_case_priority_rejects_normal_and_any_alias_or_unknown_value(value):
    with pytest.raises(cases.CaseValidationError, match="priority") as excinfo:
        cases.validate_case_priority(value)
    assert excinfo.value.code is ErrorCode.INVALID_CASE_PRIORITY


def test_normal_priority_is_not_aliased_to_media():
    assert "normal" not in cases.CASE_PRIORITY_VALUES
    with pytest.raises(cases.CaseValidationError):
        cases.validate_case_priority("normal")


# ---------------------------------------------------------------------------
# amount — P-07
# ---------------------------------------------------------------------------


def test_validate_case_amount_keeps_unknown_null_and_explicit_zero_apart():
    assert cases.validate_case_amount(None) is None
    assert cases.validate_case_amount(0) == 0


@pytest.mark.parametrize("value", [1, 1500, 125000, cases.MAX_CLP_AMOUNT])
def test_validate_case_amount_accepts_positive_integers_up_to_the_bound(value):
    assert cases.validate_case_amount(value) == value


@pytest.mark.parametrize(
    "value",
    [
        -1,
        -1500,
        1500.5,
        1.0,
        0.0,
        True,
        False,
        "1500",
        Decimal("1.5"),
        Decimal("10"),
        float("inf"),
        float("nan"),
        cases.MAX_CLP_AMOUNT + 1,
    ],
)
def test_validate_case_amount_rejects_negative_fractional_boolean_and_overflow(value):
    with pytest.raises(cases.CaseValidationError, match="amount") as excinfo:
        cases.validate_case_amount(value)
    assert excinfo.value.code is ErrorCode.INVALID_AMOUNT


def test_the_exact_ieee_754_bound_is_the_technical_maximum():
    assert cases.MAX_CLP_AMOUNT == 2**53 - 1


# ---------------------------------------------------------------------------
# service — U1 contract (free text, 1..100 after trim, no catalog)
# ---------------------------------------------------------------------------


def test_validate_case_service_accepts_text_up_to_the_column_limit_and_trims():
    assert cases.validate_case_service("calefont") == "calefont"
    assert cases.validate_case_service("  calefont  ") == "calefont"
    assert cases.validate_case_service("a" * 100) == "a" * 100
    assert cases.validate_case_service("ñ" * 100) == "ñ" * 100


def test_validate_case_service_does_not_truncate_an_overlong_value():
    raw = "a" * 101
    with pytest.raises(cases.CaseValidationError, match="service") as excinfo:
        cases.validate_case_service(raw)
    assert excinfo.value.code is ErrorCode.INVALID_SERVICE
    assert raw not in str(excinfo.value)


@pytest.mark.parametrize("value", [None, 1, [], "", "   ", " \t\n "])
def test_validate_case_service_rejects_empty_blank_and_non_string_values(value):
    with pytest.raises(cases.CaseValidationError, match="service") as excinfo:
        cases.validate_case_service(value)
    assert excinfo.value.code is ErrorCode.INVALID_SERVICE


# ---------------------------------------------------------------------------
# code surface for the adapters
# ---------------------------------------------------------------------------


def test_validation_error_defaults_to_the_generic_payload_code():
    assert cases.CaseValidationError("boom").code is ErrorCode.INVALID_PAYLOAD


def test_new_error_codes_are_declared_with_http_422_and_static_messages():
    from app.errors import ERROR_SPECS

    for code in (
        ErrorCode.INVALID_CASE_STATUS,
        ErrorCode.INVALID_CASE_PRIORITY,
        ErrorCode.INVALID_AMOUNT,
        ErrorCode.INVALID_SERVICE,
    ):
        spec = ERROR_SPECS[code]
        assert spec.http_status == 422
        assert spec.default_message
