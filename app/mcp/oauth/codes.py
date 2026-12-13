"""Single-use authorization codes for the MCP OAuth flow (lumat-mcp S9, S14).

This module is the store the token endpoint (T4) consumes: `issue` is what the authorization
endpoint calls once the user approves, and `consume` is the only way a code can be presented
again. Neither function decides policy — eligibility and consent live in `authorize.py`, and
PKCE verifier comparison belongs to T4 — but the storage rules that make a code safe are here
and are enforced in one place:

* the value is opaque (Authlib generates it) and only its SHA-256 digest is stored, the
  `PanelSession` / `McpCredential` discipline this repo already follows;
* it is short-lived (`CODE_LIFETIME`), and expiry is compared on presentation, not swept by a
  background job;
* it is single-use: the presentation that passes the bindings marks `consumed_at`, so a second
  look fails closed — including from another process, because the marker is a row and the read
  takes `FOR UPDATE`;
* it is bound to the client, the exact redirect URI, the consenting user, the PKCE challenge
  and the resource (`aud`), so the token exchange never has to re-derive any of them.

The caller owns the transaction: these helpers add and flush, they never commit.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import McpAuthorizationCode

# RFC 6749 §4.1.2 recommends a maximum of 10 minutes; the exchange follows the redirect
# immediately, so five is generous and keeps a leaked code's window small.
CODE_LIFETIME = timedelta(minutes=5)

# The only PKCE method v1 offers (S9). Pinned in the schema too, so a row can never describe a
# weaker method than the one the endpoint accepted.
CODE_CHALLENGE_METHOD = "S256"


def hash_code(raw_code: str) -> str:
    """The stored form of a code: a SHA-256 digest, never the value itself."""
    return hashlib.sha256(raw_code.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def issue(
    session: Session,
    *,
    code: str,
    user_id: int,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    resource: str,
    scope: str | None = None,
    now: datetime | None = None,
) -> McpAuthorizationCode:
    """Store a freshly generated code with every binding the exchange must verify."""
    moment = now or _now()
    row = McpAuthorizationCode(
        code_hash=hash_code(code),
        client_id=client_id,
        redirect_uri=redirect_uri,
        user_id=user_id,
        code_challenge=code_challenge,
        code_challenge_method=CODE_CHALLENGE_METHOD,
        resource=resource,
        scope=scope,
        created_at=moment,
        expires_at=moment + CODE_LIFETIME,
    )
    session.add(row)
    session.flush()
    return row


def consume(
    session: Session,
    raw_code: str,
    *,
    client_id: str,
    redirect_uri: str,
    now: datetime | None = None,
) -> McpAuthorizationCode | None:
    """The row behind a code, consumed by this call, or `None`.

    A code presented by another client or for another redirect URI is refused **without**
    being consumed: a guess from outside must not be able to burn the code the legitimate
    client is about to exchange. Every other refusal (unknown, expired, already consumed)
    returns `None` too, and the one that succeeds is marked, so no second call can win.
    """
    if not raw_code:
        return None
    moment = now or _now()
    row = session.scalar(
        select(McpAuthorizationCode)
        .where(McpAuthorizationCode.code_hash == hash_code(raw_code))
        .with_for_update()
    )
    if row is None:
        return None
    if row.client_id != client_id or row.redirect_uri != redirect_uri:
        return None
    if row.consumed_at is not None or row.expires_at <= moment:
        return None
    row.consumed_at = moment
    session.flush()
    return row
