"""Internal audit client for the backup gateway (S10).

The gateway posts append-only audit events to the main API's token-protected
internal endpoint. Payloads are sanitized locally too: passphrases, private
keys, tickets, backup content, tokens and filesystem paths never leave the
gateway. Critical pre-actions fail closed when the audit sink is unavailable.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

ABS_PATH_RE = re.compile(r"(?<!\w)/[^\s\"'<>]+")
FORBIDDEN_KEY_PARTS = (
    "pass",
    "secret",
    "private",
    "ticket",
    "token",
    "password",
    "credential",
    "content",
    "path",
)
MAX_TEXT_LENGTH = 240


class AuditUnavailable(Exception):
    """Raised when the internal audit sink cannot be reached or rejects an event."""


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = ABS_PATH_RE.sub("[path]", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TEXT_LENGTH:
        text = text[:MAX_TEXT_LENGTH]
    return text or None


def _is_forbidden_key(key: Any) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in FORBIDDEN_KEY_PARTS)


def sanitize_audit_fields(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if _is_forbidden_key(key):
                continue
            cleaned[str(key)] = sanitize_audit_fields(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_audit_fields(item) for item in value]
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, (bool, int, float)):
        return value
    return _clean_text(value)


class AuditClient:
    def __init__(
        self,
        url: str | None,
        token: str | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._url = url
        self._token = token
        self._transport = transport
        self._timeout = timeout

    async def emit(
        self,
        *,
        actor: str,
        action: str,
        entity: str = "backup",
        entity_id: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
    ) -> None:
        if not self._url or not self._token:
            raise AuditUnavailable("audit is not configured")
        payload = {
            "actor": _clean_text(actor) or "unknown",
            "action": _clean_text(action) or "unknown",
            "entity": _clean_text(entity) or "backup",
            "entity_id": _clean_text(entity_id),
            "before": sanitize_audit_fields(before),
            "after": sanitize_audit_fields(after),
        }
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                response = await client.post(
                    self._url,
                    json=payload,
                    headers={"X-Lumat-Audit-Token": self._token},
                )
        except Exception as exc:
            raise AuditUnavailable("audit unavailable") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise AuditUnavailable(
                f"audit unavailable (status {response.status_code})"
            )
