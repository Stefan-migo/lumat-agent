"""Contract of the customer-name fallback used by WhatsApp template params."""

from types import SimpleNamespace

import pytest

from app.services import notify


@pytest.mark.parametrize(
    "raw_name, expected",
    [
        (None, "sin nombre"),
        ("", "sin nombre"),
        ("   ", "sin nombre"),
        (" Ana ", "Ana"),
        ("María José", "María José"),
    ],
)
def test_customer_display_name_falls_back_for_missing_or_blank_names(raw_name, expected):
    """Meta template params are text: null, empty and blank all fall back."""
    assert notify.customer_display_name(SimpleNamespace(name=raw_name)) == expected
