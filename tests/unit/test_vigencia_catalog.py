"""Unit tests — canonical contextual vigencia catalog (F1-E1 S1 / D7-3).

The catalog is the single source of truth: ids, responsibility, default,
unit, bounds, anchor and admin metadata. `SETTINGS_DEFAULTS` derives its
`vigencias.*` keys from here instead of duplicating the defaults.
"""

from __future__ import annotations

import pytest

from app.services import settings as settings_service
from app.services import vigencia_catalog
from app.services.vigencia_catalog import (
    CATALOG,
    CATALOG_REVISION,
    SETTINGS_KEY_PREFIX,
    get_spec,
    settings_key_for,
    validate_vigencia_value,
)


def test_catalog_has_the_eight_approved_vigencias_with_initial_defaults():
    expected = {
        "appointment_reminder": (2, "hours", 1, 24, "ends_at", None),
        "appointment_confirmation": (24, "hours", 1, 72, "acceptance", "starts_at"),
        "appointment_cancellation": (48, "hours", 1, 168, "acceptance", None),
        "appointment_review_request": (7, "days", 1, 30, "acceptance", None),
        "customer_maintenance": (30, "days", 1, 90, "acceptance", None),
        "appointment_reconfirmation": (24, "hours", 1, 72, "acceptance", "starts_at"),
        "en_route": (3, "hours", 1, 12, "transition", None),
        "arrived": (1, "hours", 1, 6, "transition", None),
    }
    assert set(CATALOG) == set(expected)
    for vigencia_id, (default, unit, minimum, maximum, anchor, cap) in expected.items():
        spec = CATALOG[vigencia_id]
        assert spec.default == default
        assert spec.unit == unit
        assert spec.min_value == minimum
        assert spec.max_value == maximum
        assert spec.anchor == anchor
        assert spec.cap == cap
        assert spec.responsibility
        assert spec.label
        assert spec.description
        assert spec.affected_communications
    assert CATALOG_REVISION


def test_settings_defaults_are_derived_from_the_catalog_without_a_second_copy():
    for spec in CATALOG.values():
        key = settings_key_for(spec.id)
        assert key == f"{SETTINGS_KEY_PREFIX}{spec.id}"
        assert settings_service.SETTINGS_DEFAULTS[key] == spec.default
    # No stray manual vigencia defaults outside the catalog ids.
    vigencia_keys = {
        key
        for key in settings_service.SETTINGS_DEFAULTS
        if key.startswith(SETTINGS_KEY_PREFIX)
    }
    assert vigencia_keys == {settings_key_for(spec.id) for spec in CATALOG.values()}


def test_each_definitions_autorized_range_contains_its_default():
    for spec in CATALOG.values():
        assert spec.min_value <= spec.default <= spec.max_value


@pytest.mark.parametrize(
    ("vigencia_id", "value"),
    [
        ("appointment_reminder", 1),
        ("appointment_reminder", 24),
        ("appointment_review_request", 30),
        ("customer_maintenance", 90),
        ("en_route", 12),
        ("arrived", 6),
    ],
)
def test_validate_accepts_integers_inside_the_bounds(vigencia_id, value):
    spec = get_spec(vigencia_id)
    assert validate_vigencia_value(spec, value) == value


@pytest.mark.parametrize(
    ("vigencia_id", "value", "fragment"),
    [
        ("appointment_reminder", 0, "between 1 and 24"),
        ("appointment_reminder", 25, "between 1 and 24"),
        ("appointment_reminder", True, "integer"),
        ("appointment_reminder", 2.0, "integer"),
        ("appointment_reminder", "2", "integer"),
        ("appointment_reminder", None, "integer"),
        ("appointment_review_request", 31, "between 1 and 30 days"),
    ],
)
def test_validate_rejects_out_of_range_and_non_integer_values(vigencia_id, value, fragment):
    spec = get_spec(vigencia_id)
    with pytest.raises(ValueError) as excinfo:
        validate_vigencia_value(spec, value)
    message = str(excinfo.value)
    assert vigencia_id in message
    assert fragment in message


def test_unknown_ids_are_rejected_as_unknown_definitions():
    assert get_spec("does_not_exist") is None
    with pytest.raises(ValueError):
        vigencia_catalog.validate_vigencia_value(None, 1)
