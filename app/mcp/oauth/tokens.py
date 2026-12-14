"""The MCP token endpoint: code exchange and refresh rotation (lumat-mcp S6, S7, S14, T4).

`POST /oauth/token` is the only place a client turns a grant into credentials. Two grants, one
public client, no client secret — `metadata.py` advertises
`token_endpoint_auth_methods_supported: ["none"]`, so `client_id` in the form body is
identification and nothing here authenticates a secret (S9).

What the library provides and what the application writes, the same split S8 draws for the
authorization endpoint:

* **Authlib compares PKCE**: `compare_s256_code_challenge` is the RFC 7636 transform, not a
  second implementation of it. `plain` is not offered (`metadata.py` says S256 only, and the
  code row's schema pins the method), so the comparison is the S256 one and nothing else.
* The application writes the plumbing the library has no model for: reading the code store,
  binding the RFC 8707 `resource` (Authlib 1.9.11 has no `resource`/`aud` support at all),
  issuing through `mcp_connections`, and the refusal taxonomy of RFC 6749 §5.2.

**Order is a security property, not a style.** The code is looked up (`codes.lookup`), the
verifier is compared, and only then is it spent (`codes.mark_consumed`). Marking first — the
shape T3's review found and T14 removed, together with the one-call shorthand that made it
possible — would let whoever steals a code deny the legitimate exchange by presenting it with
the right client and redirect URI and a wrong verifier. The lookup holds the row `FOR UPDATE`,
so the window between "found" and "spent" is single-writer.

**A refusal is not a read-only outcome.** Presenting a rotated refresh token revokes the whole
connection (S14), and `mcp_connections` flushes that change so it is visible inside this
request's session; `get_db` (`app.panel.deps`) commits after the handler returns. That is why
every refusal below *returns* a response instead of raising: an exception would roll the session
back and silently discard the revocation (S14, log entry L20).

**Namespace for v1.** The authorization code carries no project, so the connection is issued
with `project_id = None`: the legacy `default` namespace S18 declares (business-shared memory,
`proyecto="default"`, no project row). No project is invented here; the consent screen never
promised one.

**The binding of an opaque credential.** Access tokens are opaque rows (`McpCredential`), not
JWTs, so `aud` cannot travel inside them. The binding is enforced where it is observable: the
resource compared at the exchange is the one stored on the code, and a `resource` the client
repeats must equal it. v1 issues for exactly one resource (`metadata.resource_identifier`), so
every credential this endpoint mints is bound to it by construction — and the binding is never
taken from the request, which is why omitting the parameter cannot widen it.
"""

from __future__ import annotations

from authlib.oauth2.rfc7636.challenge import compare_s256_code_challenge
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.mcp.oauth import codes
from app.mcp.oauth.metadata import RESOURCE_SCOPE, TOKEN_ENDPOINT_PATH, resource_identifier
from app.mcp.oauth.policy import matches_resource
from app.models import User
from app.panel.deps import get_db
from app.services import mcp_clients, mcp_connections
from app.services.mcp_connections import McpNotEligible, eligibility_denial

router = APIRouter(tags=["mcp-oauth"])

GRANT_AUTHORIZATION_CODE = "authorization_code"
GRANT_REFRESH_TOKEN = "refresh_token"
SUPPORTED_GRANTS = (GRANT_AUTHORIZATION_CODE, GRANT_REFRESH_TOKEN)

# RFC 6749 §5.3.2 / §5.1: a token response is never stored by a cache.
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

# The required parameters per grant (RFC 6749 §4.1.3, §6). `resource` is **not** among them:
# RFC 8707 §2 makes it optional at the token endpoint (a client names it again only if it asked
# for one), and `/oauth/authorize` already accepts its absence. Requiring it here made the two
# halves of the same flow disagree. What is never optional is the *binding* — see
# `_exchange_code`, which compares the code's value when the client sends one and uses the
# code's value when it does not.
_REQUIRED_PARAMS = {
    GRANT_AUTHORIZATION_CODE: (
        "client_id",
        "code",
        "redirect_uri",
        "code_verifier",
    ),
    GRANT_REFRESH_TOKEN: ("client_id", "refresh_token"),
}

# One generic description per error code. Nothing derived from the request appears here: an
# error body never names the code, the verifier, the redirect URI or which check failed, because
# a client that can tell its guesses apart can search the space cheaper. Logs and the audit trail
# are where reasons belong (S19), not a response an attacker can read.
_ERROR_DESCRIPTIONS = {
    "invalid_request": (
        "The request is missing a required parameter, or repeats one."
    ),
    "invalid_client": "The client is not registered with this authorization server.",
    "invalid_grant": "The authorization grant is invalid, expired or already used.",
    "unsupported_grant_type": (
        "Only 'authorization_code' and 'refresh_token' are supported."
    ),
}


def _error(error: str, *, status: int = 400) -> JSONResponse:
    """The RFC 6749 §5.2 error body, with the no-store headers and no request echo."""
    return JSONResponse(
        {"error": error, "error_description": _ERROR_DESCRIPTIONS[error]},
        status_code=status,
        headers=dict(_NO_STORE_HEADERS),
    )


def _credentials_response(
    issued: mcp_connections.IssuedCredentials, *, scope: str, resource: str
) -> JSONResponse:
    """The RFC 6749 §5.1 body: the pair, the lifetime, the scope, and the RFC 8707 echo.

    `expires_in` is the service's own access lifetime, so the number a client plans with cannot
    drift from the one the credential actually has.
    """
    return JSONResponse(
        {
            "access_token": issued.access_token,
            "token_type": "Bearer",
            "expires_in": int(mcp_connections.ACCESS_LIFETIME.total_seconds()),
            "refresh_token": issued.refresh_token,
            "scope": scope,
            # S9: the resource the credential is for, echoed rather than left implicit.
            "resource": resource,
        },
        status_code=200,
        headers=dict(_NO_STORE_HEADERS),
    )


def _resolved_client(
    session: Session, settings: Settings, client_id: str | None
) -> mcp_clients.ResolvedClient | None:
    """The client this exchange names: configured **or** registered (S23).

    The rule lives in `mcp_clients.resolve`, shared with `/oauth/authorize`, so the two halves
    of the flow cannot disagree about which clients exist — and a revoked client resolves here
    to nothing, which is what makes it unable to exchange as well as unable to authorize.
    """
    return mcp_clients.resolve(session, settings, client_id)


@router.post(TOKEN_ENDPOINT_PATH, include_in_schema=False)
async def token(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    """Exchange an authorization code or a refresh token for credentials."""
    settings = get_settings()
    form = await request.form()
    items = [(key, str(value)) for key, value in form.multi_items()]

    seen: set[str] = set()
    for key, _value in items:
        if key in seen:
            # RFC 6749 §3.2: a parameter must not appear twice. Refusing the repeat keeps
            # every later comparison reading one value instead of "whichever won".
            return _error("invalid_request")
        seen.add(key)
    data = dict(items)

    # A public client has no secret (S9), so a secret or an `Authorization` header is an attempt
    # to authenticate with a method this server does not offer. Refused rather than ignored: an
    # ignored credential looks accepted to the client.
    if "client_secret" in data or request.headers.get("authorization"):
        return _error("invalid_client")

    grant_type = (data.get("grant_type") or "").strip()
    if not grant_type:
        return _error("invalid_request")
    if grant_type not in SUPPORTED_GRANTS:
        return _error("unsupported_grant_type")

    for name in _REQUIRED_PARAMS[grant_type]:
        if not data.get(name):
            return _error("invalid_request")
    # S23: the client may be the pre-registered one from configuration or one registered
    # through `/oauth/register`; a revoked registration resolves to nothing, so it is refused
    # here with the same answer as an unregistered id.
    client = _resolved_client(session, settings, data["client_id"])
    if client is None:
        return _error("invalid_client")

    if grant_type == GRANT_AUTHORIZATION_CODE:
        return _exchange_code(session, data, settings, client)
    return _rotate_refresh(session, data, settings)


def _exchange_code(
    session: Session,
    data: dict[str, str],
    settings: Settings,
    client: mcp_clients.ResolvedClient,
) -> JSONResponse:
    """Verify every binding on the code, then spend it and issue a pair."""
    raw_code = data["code"]
    row = codes.lookup(
        session,
        raw_code,
        client_id=data["client_id"],
        redirect_uri=data["redirect_uri"],
    )
    if row is None:
        # Unknown, expired, already spent, or issued to another client/redirect. One answer for
        # all of them: the client learns that this presentation failed, nothing more.
        return _error("invalid_grant")

    if row.code_challenge_method != codes.CODE_CHALLENGE_METHOD:
        # The schema pins S256; a row that disagrees is not a weaker code to honour.
        return _error("invalid_grant")

    # RFC 7636 §4.6, in the library's own implementation. This runs **before** the code is
    # marked consumed: a wrong verifier must leave the legitimate exchange redeemable.
    if not _verifier_matches(data["code_verifier"], row.code_challenge):
        return _error("invalid_grant")

    # RFC 8707: the credential is for the resource the code was approved for, compared with the
    # same normalization the resource server applies to an audience. An absent parameter is not
    # a wider binding: the code's value is what the exchange already holds, so there is nothing
    # to compare and nothing to skip. A present one must match it, or the client is asking for
    # a credential it never got consent for.
    requested_resource = data.get("resource")
    if requested_resource and not matches_resource(requested_resource, row.resource):
        return _error("invalid_grant")

    user = session.get(User, row.user_id)
    if eligibility_denial(user) is not None:
        # S14: consent is not a licence. Losing the flag, the role or the account between the
        # two halves of the flow yields no credentials.
        return _error("invalid_grant")

    codes.mark_consumed(session, row)
    issued = _issue_credentials(
        session, user, client.client_id, client.client_name or settings.mcp_client_name
    )
    if issued is None:
        return _error("invalid_grant")
    if client.row is not None:
        # S23 `last_used_at`: a registration that never completes an exchange stays null rather
        # than being stamped with the epoch, and a code exchange is the use worth recording.
        mcp_clients.mark_used(client.row)
    return _credentials_response(
        issued,
        scope=row.scope or RESOURCE_SCOPE,
        resource=row.resource,
    )


def _issue_credentials(
    session: Session, user: User, client_id: str, client_name: str
) -> mcp_connections.IssuedCredentials | None:
    """Open the connection, or `None` when eligibility was lost since the check above."""
    try:
        return mcp_connections.issue(
            session,
            user,
            client_id=client_id,
            client_name=client_name,
            # S18: the code carries no project, so this connection lives in the legacy
            # `default` namespace (`project_id = NULL`). Not an invented project.
            project_id=None,
        )
    except McpNotEligible:
        # The eligibility check above lost a race with an admin change. `issue` refuses before
        # it writes anything, so the only staged change is the spent code — committed as such
        # by `get_db`, which is right: eligibility was lost, so no credentials exist for it.
        return None


def _verifier_matches(verifier: str, challenge: str) -> bool:
    """`BASE64URL(SHA256(ASCII(verifier))) == challenge`, from the library (RFC 7636 §4.6)."""
    try:
        return compare_s256_code_challenge(verifier, challenge)
    except (UnicodeEncodeError, ValueError):
        # A verifier outside ASCII cannot hash to a challenge we issued. Refused, not raised:
        # a 500 on client input is a bug, and it tells the client it guessed a code correctly.
        return False


def _rotate_refresh(
    session: Session, data: dict[str, str], settings: Settings
) -> JSONResponse:
    """Rotate a single-use refresh credential; presenting a spent one revokes the connection.

    The client binding is by construction: `client_id` must equal the one registered client,
    and every connection is issued for that client, so an unregistered client never gets this
    far. The scope is not narrowed by request: v1 has exactly one scope, and the rotation
    answers with it rather than with something a request asked for.

    `rotate_refresh` stages (and flushes) the revocation a reuse triggers. The refusal below
    returns instead of raising precisely so that `get_db` commits it (S14).
    """
    issued = mcp_connections.rotate_refresh(session, data["refresh_token"])
    if issued is None:
        return _error("invalid_grant")
    return _credentials_response(
        issued,
        scope=RESOURCE_SCOPE,
        # The one resource this authorization server issues for (RFC 8707). Rotation cannot
        # change the resource: a connection has no way to hold another one.
        resource=resource_identifier(settings),
    )
