"""Shared contact normalization for WhatsApp numbers and email addresses.

The rules are the ones F2/S19 already validated for recipe recipients and test
sends: Chilean mobile normalization to +56 9 XXXXXXXX, general E.164-ish
`+` numbers with 8-15 digits, and strict lowercased email validation. Settings
and the global notification recipient store both use this module so accepted
values cannot drift. `app.services.recipes` keeps its own copy untouched in
this task.
"""

from __future__ import annotations

import re

_EMAIL_LOCAL_RE = re.compile(
    r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$"
)
_EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_EMAIL_TLD_RE = re.compile(r"^(?:[a-z]{2,}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)$")
_PHONE_ALLOWED_RE = re.compile(r"^\+?[0-9\s-]+$")


def is_valid_email(value: str) -> bool:
    if not value or len(value) > 254 or value.count("@") != 1:
        return False
    local, domain = value.split("@")
    if not 1 <= len(local) <= 64 or not _EMAIL_LOCAL_RE.fullmatch(local):
        return False
    if not 1 <= len(domain) <= 253:
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    if any(
        len(label) > 63 or not _EMAIL_DOMAIN_LABEL_RE.fullmatch(label)
        for label in labels
    ):
        return False
    return bool(_EMAIL_TLD_RE.fullmatch(labels[-1]))


def normalize_phone(
    value: object, *, key: str | None = None, index: int = 0
) -> str:
    """Normalize a WhatsApp phone number to its canonical +E.164-ish form."""
    if not isinstance(value, str):
        if key is not None:
            raise ValueError(f"parameter {key} must contain phone number strings")
        raise ValueError("phone number must be a string")
    raw = value.strip()
    if not raw or not _PHONE_ALLOWED_RE.fullmatch(raw):
        raise _invalid_phone(key, index)
    compact = re.sub(r"[\s-]", "", raw)
    if compact.startswith("+"):
        digits = compact[1:]
        if not digits.isdigit() or not 8 <= len(digits) <= 15:
            raise _invalid_phone(key, index)
        if digits.startswith("569") and len(digits) != 11:
            # Chilean mobiles are +56 9 XXXXXXXX; a +569 prefix with any other
            # length is a malformed Chilean number, not another country.
            raise _invalid_phone(key, index)
        return "+" + digits
    if not compact.isdigit():
        raise _invalid_phone(key, index)
    if len(compact) == 9 and compact.startswith("9"):
        return "+56" + compact
    if len(compact) == 11 and compact.startswith("569"):
        return "+" + compact
    raise _invalid_phone(key, index)


def normalize_email(
    value: object, *, key: str | None = None, index: int = 0
) -> str:
    """Normalize an email address (trimmed, lowercased) with strict validation."""
    if not isinstance(value, str):
        if key is not None:
            raise ValueError(f"parameter {key} must contain email address strings")
        raise ValueError("email address must be a string")
    normalized = value.strip().lower()
    if not is_valid_email(normalized):
        if key is not None:
            raise ValueError(f"parameter {key}[{index}] is not a valid email address")
        raise ValueError("not a valid email address")
    return normalized


def normalize_contact(channel: str, value: object) -> str:
    """Normalize a recipient value for the given channel."""
    if channel == "whatsapp":
        return normalize_phone(value)
    if channel == "email":
        return normalize_email(value)
    raise ValueError("unsupported channel")


def _invalid_phone(key: str | None, index: int) -> ValueError:
    if key is not None:
        return ValueError(f"parameter {key}[{index}] is not a valid phone number")
    return ValueError("not a valid phone number")
