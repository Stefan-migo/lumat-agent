"""The MCP resource server's OAuth policy: which resource a token is bound to (S9).

RFC 8707 gives the client a `resource` parameter; the authorization server echoes it and the
token carries it as `aud`. The resource server then refuses a token minted for someone else.
This module is that decision and only that decision: pure functions over strings, no I/O, no
settings, no database. Token *validation* (signature/record, `iss`, expiry, scopes, connection
state) is T4/T9 and does not live here.

Why it is hand-written: Authlib 1.9.11 ships no RFC 8707 support — `authlib.oauth2` exposes
rfc6749/6750/7009/7521/7523/7591/7592/7636/7662/8414/8628/8693/9068/9101/9207 and nothing for
`resource`/`aud` binding — so the comparison is ours. It is a string comparison, not
cryptography, which is exactly the part S8 said the application writes.

Nothing calls `require_resource_audience` from a request path yet: there is no token to read
until T4 issues one and T9 wires the check. The contract is pinned now so the caller cannot
invent a laxer one later.
"""

from __future__ import annotations

from collections.abc import Sequence

# Why a request was refused. Logged and audited (S19) as a reason, never as a boolean: an
# operator reading `missing_audience` learns something different from `audience_mismatch`.
MISSING_AUDIENCE = "missing_audience"
AUDIENCE_MISMATCH = "audience_mismatch"
REQUESTED_OTHER_RESOURCE = "requested_other_resource"


class ResourceMismatch(ValueError):
    """The token — or the requested `resource` — is not bound to this resource server."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def normalize_resource(value: str) -> str:
    """The resource identifier as it is compared: exact, minus one trailing slash.

    One normalization only. A URL's authority is case-insensitive and its path is not, and
    guessing where the boundary lies is how a binding becomes a prefix match: `https://h/mcp`
    must not accept `https://h/mcp/v2`, and that is the bug this function refuses to create.
    """
    return value[:-1] if value.endswith("/") and len(value) > 1 else value


def _candidates(audience: object) -> list[str]:
    """The claim's declared values, with blank entries dropped and non-strings refused."""
    if isinstance(audience, str):
        return [audience] if audience.strip() else []
    if isinstance(audience, Sequence):
        values = list(audience)
        for value in values:
            if not isinstance(value, str):
                # A malformed claim is not a narrower claim: reject instead of skipping the
                # entry, which would silently accept a list whose only readable value matches.
                raise ResourceMismatch(AUDIENCE_MISMATCH, f"non-string audience entry: {value!r}")
        return [value for value in values if value.strip()]
    return []


def matches_resource(resource: str, audience: object) -> bool:
    """True when `audience` declares `resource`. Never raises: absence is a `False`.

    `audience` is the claim as the token carries it: a string, a list of strings, or absent.
    """
    if not resource or not resource.strip():
        return False
    try:
        candidates = _candidates(audience)
    except ResourceMismatch:
        return False
    expected = normalize_resource(resource)
    return any(normalize_resource(candidate) == expected for candidate in candidates)


def require_resource_audience(resource: str, audience: object) -> None:
    """Accept a token bound to `resource`, refuse everything else.

    A token without an audience is refused, not grandfathered: an `aud`-less token would
    otherwise be accepted by any resource server that ever sees it (RFC 9068 §4 requires the
    claim for exactly this reason).

    Raises `ResourceMismatch` with `reason` = `missing_audience` | `audience_mismatch`.
    """
    candidates = _candidates(audience)
    if not candidates:
        raise ResourceMismatch(MISSING_AUDIENCE, "the token declares no audience")
    if not matches_resource(resource, candidates):
        raise ResourceMismatch(AUDIENCE_MISMATCH, f"audience {candidates!r} is not {resource!r}")


def resolve_requested_resource(requested: str | None, configured: str) -> str:
    """Echo the client's `resource` parameter, or refuse it when it names another resource.

    Called by the authorization and token endpoints (T3/T4). Absent means "this server, if it
    is the only one" — the RFC 8707 default for a client that predates the parameter — so the
    value returned here is what the issuer must echo back and bind as `aud`.

    Raises `ResourceMismatch` with `reason` = `requested_other_resource`.
    """
    if requested is None or not requested.strip():
        return configured
    if normalize_resource(requested) != normalize_resource(configured):
        raise ResourceMismatch(
            REQUESTED_OTHER_RESOURCE,
            f"resource {requested!r} is not this server ({configured!r})",
        )
    return requested
