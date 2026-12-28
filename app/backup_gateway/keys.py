"""Age recipient validation and public-key fingerprints using the maintained age binding."""

from __future__ import annotations

import hashlib
import re

from pyrage import x25519

_RECIPIENT_SHAPE = re.compile(r"^age1[0-9a-z]+$")


def validate_age_recipient(value: object) -> str:
    """Accept only canonical lower-case age1 recipients with a valid bech32 checksum."""
    if not isinstance(value, str) or not value or value != value.lower():
        raise ValueError("invalid age recipient")
    if not _RECIPIENT_SHAPE.fullmatch(value) or len(value) > 128:
        raise ValueError("invalid age recipient")
    try:
        x25519.Recipient.from_str(value)
    except Exception as exc:
        raise ValueError("invalid age recipient") from exc
    return value


def fingerprint_for(recipient: str) -> str:
    """SHA-256 fingerprint of the canonical age recipient string."""
    return hashlib.sha256(recipient.encode("utf-8")).hexdigest()
