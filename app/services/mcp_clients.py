"""Dynamically registered OAuth clients for the MCP surface (lumat-mcp S23, T17/T18).

ChatGPT has no field to load a pre-registered `client_id`, so its connector identifies itself
by dynamic client registration (RFC 7591). S23 accepts that — and narrows it: this is **not**
open registration. The policy that makes the difference lives here, in one place, so the
endpoint (`app/mcp/oauth/register.py`) has no rule of its own to drift from:

* the client is **public**. `token_endpoint_auth_method` has to be `none`; a request that
  declares `client_secret_basic` or `client_secret_post` is refused. An accepted secret that
  this server never issues would look like authentication to the client while being none;
* `redirect_uris` holds **one to five** entries, each `https://`, with no fragment, no wildcard
  host and a host in `MCP_DCR_REDIRECT_HOSTS`. A host outside the list is refused **by name**,
  which is the mechanism S23 provides for discovering the connector's real callback host
  without opening registration to any host at all;
* **ten registrations per hour per address**, through the same rolling-window mechanism the
  unauthenticated MCP requests already use (`app.mcp.limits`), in its own bucket: the policies
  are different, so sharing a bucket would let one spend the other's budget;
* every registration and every refusal is **audited with the actor `mcp:dcr`**, and the audit
  row carries the client name, the host(s) and the reason — never a credential, a token or a
  client metadata document.

Persistence is one row in `mcp_clients` (`app/models.py`, migration `080_mcp_clients.sql`), and
what is stored is the identity plus the exact redirect strings: the comparison when a client
authorizes is string equality, never normalization or a prefix match, because a laxer comparison
is how a validated redirect becomes an open one.

The caller owns the transaction: `register` adds and flushes, it never commits (`get_db` in
`app.panel.deps` does, after the handler returns).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.mcp import limits
from app.models import McpClient
from app.services.audit import record_audit

# S23: a public client, so this is the only auth method the registration endpoint accepts.
PUBLIC_CLIENT_AUTH_METHOD = "none"

# S23: between one and five redirect URIs.
MIN_REDIRECT_URIS = 1
MAX_REDIRECT_URIS = 5

# Every refusal reason this module answers with. Stable strings, because the endpoint maps them
# to RFC 7591 error codes and the tests distinguish them: one generic "invalid" would make the
# host rule indistinguishable from the scheme rule in a log or a regression.
HOST_NOT_ALLOWED = "redirect_host_not_allowed"
WILDCARD_HOST = "wildcard_redirect_host"
INSECURE_REDIRECT_URI = "insecure_redirect_uri"
MALFORMED_REDIRECT_URI = "malformed_redirect_uri"
REDIRECT_URI_COUNT = "redirect_uri_count"
SECRET_AUTH_METHOD = "client_secret_auth_method"
MALFORMED_METADATA = "malformed_client_metadata"
DCR_DISABLED = "dcr_disabled"
REGISTRATION_RATE_LIMITED = "registration_rate_limited"

# S23/S19: one audit actor for the registration endpoint. It is not a user — nobody signed in —
# and not a connection: what it records is a request against the authorization server itself.
DCR_ACTOR = "mcp:dcr"
ACTION_REGISTERED = "mcp.client.registered"
ACTION_REGISTRATION_REFUSED = "mcp.client.registration_refused"
ENTITY_CLIENT = "mcp_client"

# S23: ten registrations per hour per address. Its own bucket, because the policy is different
# from the unauthenticated request limit and sharing a bucket would let one spend the other's.
REGISTRATIONS_PER_WINDOW = 10
REGISTRATION_WINDOW = timedelta(hours=1)

# A `client_id` is the whole identity of a client that has no secret, so it is minted from the
# CSPRNG and nothing else: `token_urlsafe(32)` is 43 characters, never derived from the name or
# the redirect URIs, which would make every client guessable.
CLIENT_ID_BYTES = 32


class RegistrationRefused(ValueError):
    """A client registration refused by policy (S23).

    `reason` is the stable code, `host` the offending host when there is one, and the message is
    what the client is told: the host is named on purpose, because naming it is how an operator
    learns the connector's real callback host instead of guessing it.
    """

    def __init__(self, reason: str, message: str, *, host: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.host = host


@dataclass(frozen=True)
class RegisteredClient:
    """One accepted registration, as the caller reports it back to the client."""

    client_id: str
    client_name: str | None
    redirect_uris: tuple[str, ...]


def allowed_hosts(settings: Settings) -> tuple[str, ...]:
    """The hosts a `redirect_uri` may point at, from `MCP_DCR_REDIRECT_HOSTS`.

    A plain comma-separated list (`chatgpt.com,chatgpt.livekit.cloud`), normalized to lowercase
    and stripped of blanks, because the value is written by an operator in a compose file and
    not by a JSON parser. Empty means no host is allowed: the allowlist is a precondition, never
    a default.
    """
    raw = getattr(settings, "mcp_dcr_redirect_hosts", "") or ""
    return tuple(
        host.strip().lower() for host in raw.split(",") if host.strip()
    )


def _refuse(reason: str, message: str, *, host: str | None = None) -> RegistrationRefused:
    return RegistrationRefused(reason, message, host=host)


def _validate_one(uri: object, hosts: tuple[str, ...]) -> None:
    """Refuse one `redirect_uri` that S23 does not accept; return `None` when it is fine."""
    if not isinstance(uri, str) or not uri:
        raise _refuse(MALFORMED_REDIRECT_URI, "each redirect_uri must be a non-empty string")

    parts = urlsplit(uri)
    if not parts.scheme:
        # Not even a URI: no scheme means no rule about transports can be applied to it.
        raise _refuse(
            MALFORMED_REDIRECT_URI,
            f"redirect_uri {uri!r} is not an absolute URI; it must be https://...",
        )
    if parts.scheme.lower() != "https":
        # S23: https only. A plaintext callback would carry the code in the clear.
        raise _refuse(
            INSECURE_REDIRECT_URI,
            f"redirect_uri {uri!r} must use https; plaintext callbacks are not registered",
        )
    if parts.fragment:
        raise _refuse(
            MALFORMED_REDIRECT_URI,
            f"redirect_uri {uri!r} must not carry a fragment",
        )
    host = parts.hostname
    if not host:
        raise _refuse(
            MALFORMED_REDIRECT_URI,
            f"redirect_uri {uri!r} has no host, so no allowlist entry can match it",
        )
    if parts.username or parts.password:
        # A public client has no credential; a URI carrying one is a secret we neither issued
        # nor want stored.
        raise _refuse(
            MALFORMED_REDIRECT_URI,
            f"redirect_uri host {host!r} must not carry user information",
            host=host,
        )
    if "*" in host:
        # S23: no wildcard host. `*.example` is a promise to match, not a host.
        raise _refuse(
            WILDCARD_HOST,
            f"redirect_uri host {host!r} is a wildcard; register the exact host instead",
            host=host,
        )
    if host.lower() not in hosts:
        # S23: the refusal names the host. This is the supported way to discover the real
        # callback host, so the message is the deliverable, not a hint.
        raise _refuse(
            HOST_NOT_ALLOWED,
            f"redirect_uri host {host!r} is not in MCP_DCR_REDIRECT_HOSTS",
            host=host,
        )


def validate_redirect_uris(
    redirect_uris: object, *, hosts: tuple[str, ...]
) -> tuple[str, ...]:
    """Accept the requested redirect URIs exactly as sent, or refuse the whole request.

    All-or-nothing on purpose: registering the subset that passes would hand the client a client
    id with a different redirect set than it asked for, and the failure would surface much later,
    at the authorization redirect.
    """
    if not isinstance(redirect_uris, list):
        raise _refuse(
            REDIRECT_URI_COUNT,
            f"redirect_uris must be a list of {MIN_REDIRECT_URIS} to {MAX_REDIRECT_URIS} URIs",
        )
    if not MIN_REDIRECT_URIS <= len(redirect_uris) <= MAX_REDIRECT_URIS:
        raise _refuse(
            REDIRECT_URI_COUNT,
            f"redirect_uris must contain between {MIN_REDIRECT_URIS} and "
            f"{MAX_REDIRECT_URIS} URIs; got {len(redirect_uris)}",
        )
    # Lowercased here as well as in `allowed_hosts`: a host comparison that depends on the
    # caller having normalized the list is one refactor away from rejecting a valid uri.
    normalized = tuple(host.strip().lower() for host in hosts)
    for uri in redirect_uris:
        _validate_one(uri, normalized)
    return tuple(redirect_uris)


def require_public_client(auth_method: object) -> None:
    """Refuse anything but the public-client auth method S23 allows.

    An absent value is refused too: RFC 7591 §2 defaults `token_endpoint_auth_method` to
    `client_secret_basic`, so "not sent" is a request for a secret, not a request for `none`.
    """
    if auth_method != PUBLIC_CLIENT_AUTH_METHOD:
        raise _refuse(
            SECRET_AUTH_METHOD,
            f"token_endpoint_auth_method must be {PUBLIC_CLIENT_AUTH_METHOD!r}: this server "
            "registers public clients only and issues no client secret",
        )


# ---------------------------------------------------------------------------
# The registration budget (S23: "en el mismo mecanismo que los demás límites no autenticados")
# ---------------------------------------------------------------------------


def registration_bucket(host: str | None) -> str:
    """The bucket a registration is counted in: the caller's address, and nothing else.

    Prefixed with `dcr:` because it is a different policy from the unauthenticated request
    limit: same rolling-window mechanism, different budget, so one cannot spend the other's.
    """
    return f"dcr:ip:{host or 'unknown'}"


def allow_registration(
    session: Session, host: str | None, *, now: datetime | None = None
) -> limits.Quota:
    """Spend one of the address's ten registrations per rolling hour, or refuse (S23).

    The refused registration is counted and refused *before* the metadata is validated, so
    probing the host allowlist is bounded too — that refusal names the host, which is a useful
    answer to give an operator and a cheap one to abuse at a hundred a second.
    """
    return limits.allow(
        session,
        bucket=registration_bucket(host),
        limit=REGISTRATIONS_PER_WINDOW,
        window=REGISTRATION_WINDOW,
        now=now,
    )


# ---------------------------------------------------------------------------
# Registration and audit (S23, S19)
# ---------------------------------------------------------------------------


def new_client_id() -> str:
    """An opaque, unguessable `client_id` (S23): the identity, since there is no secret."""
    return secrets.token_urlsafe(CLIENT_ID_BYTES)


def audit_registration(
    session: Session, *, client_id: str, client_name: str | None, redirect_uris: tuple[str, ...]
) -> None:
    """Record one accepted registration (S23, S19).

    The `after` snapshot is metadata only: the display name, the hosts and the count. Never a
    redirect URI with user information (the validators refuse those anyway), never a secret —
    this endpoint issues none.
    """
    hosts = sorted({(urlsplit(uri).hostname or "").lower() for uri in redirect_uris})
    record_audit(
        session,
        actor=DCR_ACTOR,
        action=ACTION_REGISTERED,
        entity=ENTITY_CLIENT,
        entity_id=client_id,
        after={
            "client_name": client_name,
            "hosts": hosts,
            "redirect_uri_count": len(redirect_uris),
        },
    )


def audit_refusal(
    session: Session, *, reason: str, host: str | None = None
) -> None:
    """Record one refused registration, with the reason and the offending host (S23, S19).

    No `entity_id`: nothing was stored, so there is no identity to point at. The reason is the
    stable code from this module, which is what makes a refusal triageable in the audit log.
    """
    record_audit(
        session,
        actor=DCR_ACTOR,
        action=ACTION_REGISTRATION_REFUSED,
        entity=ENTITY_CLIENT,
        after={"reason": reason, "host": host},
    )


def register(
    session: Session,
    *,
    settings: Settings,
    client_name: str | None,
    token_endpoint_auth_method: object,
    redirect_uris: object,
) -> RegisteredClient:
    """Validate one RFC 7591 request and store it as a public client (S23).

    The caller owns the transaction: this flushes so the row (and its client id) exists for the
    response, and `get_db` commits after the handler returns. A refusal raises before anything
    is added, so a rejected request never leaves a row behind.
    """
    require_public_client(token_endpoint_auth_method)
    accepted = validate_redirect_uris(redirect_uris, hosts=allowed_hosts(settings))
    row = McpClient(
        client_id=new_client_id(),
        client_name=client_name,
        redirect_uris=list(accepted),
    )
    session.add(row)
    session.flush()
    audit_registration(
        session,
        client_id=row.client_id,
        client_name=client_name,
        redirect_uris=accepted,
    )
    return RegisteredClient(
        client_id=row.client_id, client_name=client_name, redirect_uris=accepted
    )


# ---------------------------------------------------------------------------
# Resolution: the configured client or a registered one (S23, S9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedClient:
    """The client a request named, however it was registered.

    `row` is the `mcp_clients` row when the client came from registration and `None` for the
    pre-registered client from configuration, which is the only difference `authorize`/`token`
    are allowed to act on (a registered client's use time is recorded; a configured one has no
    row to record it in).
    """

    client_id: str
    client_name: str | None
    redirect_uris: tuple[str, ...]
    row: McpClient | None = None


def configured_client(settings: Settings) -> ResolvedClient | None:
    """The pre-registered client from configuration, or `None` when it is not configured.

    Fail closed: with no client id or redirect URI there is no trusted callback, and inventing
    one is the failure mode the authorization endpoint exists to avoid.
    """
    if not settings.mcp_client_id or not settings.mcp_client_redirect_uri:
        return None
    return ResolvedClient(
        client_id=settings.mcp_client_id,
        client_name=settings.mcp_client_name,
        redirect_uris=(settings.mcp_client_redirect_uri,),
    )


def find_active(session: Session, client_id: str) -> McpClient | None:
    """The registered client with this id, unless it was revoked (S23, S14).

    A revoked row resolves to nothing: the client then cannot authorize and cannot exchange,
    which is what makes `revoked_at` a switch rather than a note.
    """
    if not client_id:
        return None
    return session.scalar(
        select(McpClient).where(
            McpClient.client_id == client_id,
            McpClient.revoked_at.is_(None),
        )
    )


def resolve(session: Session, settings: Settings, client_id: object) -> ResolvedClient | None:
    """Resolve the client a request named, from configuration **or** from `mcp_clients`.

    Configuration is checked first (the pre-registered client predates DCR). A registered client
    resolves even when `MCP_DCR_ENABLED` is off: that switch governs **registration** — S23's
    "Apagado" clause is about the advertisement and the endpoint — and revocation is the
    mechanism that stops a client that already exists (`revoked_at`). Flipping the switch must
    not break a user who authorized yesterday.
    """
    if not isinstance(client_id, str) or not client_id:
        return None
    configured = configured_client(settings)
    if configured is not None and client_id == configured.client_id:
        return configured
    row = find_active(session, client_id)
    if row is None:
        return None
    return ResolvedClient(
        client_id=row.client_id,
        client_name=row.client_name,
        redirect_uris=tuple(row.redirect_uris or ()),
        row=row,
    )


def mark_used(row: McpClient, *, now: datetime | None = None) -> None:
    """Record that a registered client completed a token exchange (S23 `last_used_at`).

    Staged, not committed: `get_db` commits after the handler returns, so a refusal that rolls
    the session back cannot leave a use time behind for an exchange that never happened.
    """
    row.last_used_at = now or datetime.now(timezone.utc)
