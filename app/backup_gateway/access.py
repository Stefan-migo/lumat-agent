"""Gateway verification of the current panel owner authorization (S17).

The gateway keeps its own passphrase/session state, but every protected action
also asks the main API's token-protected internal endpoint whether the browser
presenting the panel cookies still represents the active backup owner. Any
network/configuration/response failure denies access (fail closed).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping

import httpx

PANEL_SESSION_COOKIE = "session"
PANEL_REMEMBER_COOKIE = "lumat_remember"
ACCESS_TOKEN_HEADER = "X-Lumat-Audit-Token"


class PanelAccessError(Exception):
    """Base class for panel authorization verification failures."""


class PanelAccessDenied(PanelAccessError):
    def __init__(self, reason: str = "panel_denied") -> None:
        super().__init__(reason)
        self.reason = reason


class PanelAccessUnavailable(PanelAccessError):
    def __init__(self, reason: str = "unavailable") -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PanelIdentity:
    username: str
    user_id: int


def panel_session_cookie_hash(cookies: Mapping[str, str]) -> str:
    """Stable hash binding gateway sessions/tickets to the signed panel cookie."""
    value = cookies.get(PANEL_SESSION_COOKIE)
    if not isinstance(value, str):
        value = ""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _panel_cookie_header(cookies: Mapping[str, str]) -> str | None:
    parts: list[str] = []
    for name in (PANEL_SESSION_COOKIE, PANEL_REMEMBER_COOKIE):
        value = cookies.get(name)
        if isinstance(value, str) and value:
            parts.append(f"{name}={value}")
    if not parts:
        return None
    return "; ".join(parts)


class PanelAccessVerifier:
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

    async def verify(
        self,
        cookies: Mapping[str, str],
        *,
        expected_username: str,
    ) -> PanelIdentity:
        if not self._url or not self._token:
            raise PanelAccessUnavailable("not_configured")
        cookie_header = _panel_cookie_header(cookies)
        if cookie_header is None or not cookies.get(PANEL_SESSION_COOKIE):
            raise PanelAccessDenied("missing_panel_session")
        headers = {ACCESS_TOKEN_HEADER: self._token, "Cookie": cookie_header}
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=self._timeout
            ) as client:
                response = await client.get(self._url, headers=headers)
        except Exception as exc:
            raise PanelAccessUnavailable("unreachable") from exc
        if response.status_code in (401, 403):
            raise PanelAccessDenied("panel_denied")
        if response.status_code < 200 or response.status_code >= 300:
            raise PanelAccessUnavailable(f"status_{response.status_code}")
        try:
            payload = response.json()
        except Exception as exc:
            raise PanelAccessUnavailable("malformed") from exc
        if not isinstance(payload, dict):
            raise PanelAccessUnavailable("malformed")
        username = payload.get("username")
        user_id = payload.get("user_id")
        if (
            not isinstance(username, str)
            or not username
            or not isinstance(user_id, int)
            or isinstance(user_id, bool)
            or user_id <= 0
        ):
            raise PanelAccessUnavailable("malformed")
        if username != expected_username:
            raise PanelAccessDenied("owner_mismatch")
        return PanelIdentity(username=username, user_id=user_id)
