"""Single-use authorization codes for the MCP OAuth flow (lumat-mcp S9, S14).

This module is the store the token endpoint (T4) consumes: `issue` is what the authorization
endpoint calls once the user approves, and `lookup` + `mark_consumed` are the two steps by which
it can be presented again. Neither function decides policy — eligibility and consent live in
`authorize.py`, and PKCE verifier comparison belongs to `tokens.py` — but the storage rules that
make a code safe are here and are enforced in one place:

* the value is opaque (Authlib generates it) and only its SHA-256 digest is stored, the
  `PanelSession` / `McpCredential` discipline this repo already follows;
* it is short-lived (`CODE_LIFETIME`), and expiry is compared on presentation, not swept by a
  background job;
* it is single-use: the lookup takes the row `FOR UPDATE` and `mark_consumed` writes the marker,
  so a second look fails closed — including from another process, because the marker is a row
  and the lock is held until the caller's commit;
* **looking up and spending are separate calls, and the verifier is compared in between.**
  Marking on lookup would let a stolen code be burned by an attacker who presents it with the
  right client and redirect URI but the wrong PKCE verifier: the legitimate client's exchange
  is then denied, and the refusal itself becomes the damage (task doc T4, log entry L22).
  `consume` remains as the one-call shorthand, and its order is the same: look up, then mark.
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


def lookup(
    session: Session,
    raw_code: str,
    *,
    client_id: str,
    redirect_uri: str,
    now: datetime | None = None,
) -> McpAuthorizationCode | None:
    """The row behind a code, **not yet consumed**, or `None`.

    Every storage-level binding is checked here: the digest must exist, the client and the
    redirect URI must be the ones the code was issued to, and the code must be neither spent nor
    expired. A code presented by another client or for another redirect URI is refused without
    being touched, so a guess from outside cannot burn the exchange the legitimate client is
    about to complete.

    The row is read `FOR UPDATE`, so the lock the caller holds from here to its commit is what
    makes the pair `lookup` + `mark_consumed` single-use across processes. The caller compares
    the PKCE verifier (and anything else it needs) in that window, then spends the code.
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
    return row


def mark_consumed(
    session: Session,
    row: McpAuthorizationCode,
    *,
    now: datetime | None = None,
) -> bool:
    """Spend a row returned by `lookup`; `False` when it was already spent.

    Called only after every comparison the exchange has to make succeeded — never before the
    PKCE verifier, because a failed comparison must leave the code redeemable. The `False`
    branch is unreachable while the caller holds the lookup's `FOR UPDATE` lock, and it exists
    so a future caller that reads without the lock still cannot spend a code twice.
    """
    if row.consumed_at is not None:
        return False
    row.consumed_at = now or _now()
    session.flush()
    return True


def consume(
    session: Session,
    raw_code: str,
    *,
    client_id: str,
    redirect_uri: str,
    now: datetime | None = None,
) -> McpAuthorizationCode | None:
    """`lookup` then `mark_consumed`, for a caller with nothing left to compare.

    Same order as the two-call form: a code that fails a binding is refused without being
    touched, and only the presentation that passes is marked, so no second call can win. The
    token endpoint uses the separated pair instead, because it must compare the PKCE verifier
    before this marker is written.
    """
    row = lookup(
        session, raw_code, client_id=client_id, redirect_uri=redirect_uri, now=now
    )
    if row is None:
        return None
    mark_consumed(session, row, now=now)
    return row
