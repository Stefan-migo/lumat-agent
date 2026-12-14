"""`POST /oauth/register` — RFC 7591 dynamic client registration (lumat-mcp S23, T18).

ChatGPT has no field to load a pre-registered `client_id`, so its connector registers itself.
This module is the HTTP half of that: it reads the request, maps a refusal to the RFC 7591
error code the client understands, and answers 201. **Every rule lives in
`app/services/mcp_clients.py`** — the public-client requirement, the `https://` host allowlist,
the one-to-five URIs and the ten-per-hour budget — so the endpoint has no policy of its own to
drift from the policy the unit tests pin.

Three things are decided here and nowhere else:

* **`MCP_DCR_ENABLED` off means 404**, before anything is counted or parsed (S23: "off means
  off"). The metadata document omits `registration_endpoint` in the same state, so a client
  that could still discover this route is a client reading a document from a stale deploy.
* **Refusals are HTTP 400 with the RFC 7591 error code** — `invalid_redirect_uri` for a URI the
  allowlist refuses, `invalid_client_metadata` for an auth method or a body this server will not
  register — and the description is the service's message, which names the offending host. That
  naming is the deliverable (S23), not a leak: the client is being told which callback host to
  ask the operator to allow.
* **The response is never cached** (`no-store`) and never carries a secret. RFC 7591 §3.2.1
  hands out an identity; a cached 201 would hand one caller somebody else's.

The caller owns the transaction (`get_db` in `app.panel.deps` commits after the handler), which
is why a refusal returns a response instead of raising: a 429 still has to persist its counted
bucket row, exactly like the unauthenticated MCP limits do.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.mcp.oauth.metadata import REGISTRATION_ENDPOINT_PATH
from app.panel.deps import get_db
from app.services import mcp_clients

router = APIRouter(tags=["mcp-oauth"])

# RFC 7591 §3.2.2 error codes, keyed by the service's stable refusal reason. Kept here rather
# than in the service so the service stays free of HTTP: it refuses with a reason, the endpoint
# decides which of the two RFC codes that reason is.
_ERROR_CODES = {
    mcp_clients.SECRET_AUTH_METHOD: "invalid_client_metadata",
    mcp_clients.MALFORMED_METADATA: "invalid_client_metadata",
    mcp_clients.HOST_NOT_ALLOWED: "invalid_redirect_uri",
    mcp_clients.WILDCARD_HOST: "invalid_redirect_uri",
    mcp_clients.INSECURE_REDIRECT_URI: "invalid_redirect_uri",
    mcp_clients.MALFORMED_REDIRECT_URI: "invalid_redirect_uri",
    mcp_clients.REDIRECT_URI_COUNT: "invalid_redirect_uri",
}

# RFC 6749 §5.1 / RFC 7591 §3.2.1: a response that hands out an identity is never stored.
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}


def _error(status: int, error: str, description: str, **headers: str) -> JSONResponse:
    """An OAuth-shaped error body: the code, a description, and nothing about the request."""
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status,
        headers={**_NO_STORE_HEADERS, **headers},
    )


def _client_host(request: Request) -> str | None:
    """The caller's address, for the registration bucket.

    Same rule as `app/mcp/server.py:_client_host`, which cannot be imported here without
    importing the transport: no `X-Forwarded-For` parsing, because the header is
    client-controlled unless a trusted proxy rewrites it, and a spoofable bucket is not a
    bucket. Behind nginx the deployment sets uvicorn's proxy headers, which is where
    `request.client` becomes the real peer.
    """
    return request.client.host if request.client is not None else None


async def _metadata(request: Request) -> dict[str, Any] | None:
    """The request body as a client metadata document, or `None` when it is not one."""
    try:
        payload = await request.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


@router.post(REGISTRATION_ENDPOINT_PATH, include_in_schema=False)
async def register(request: Request, session: Session = Depends(get_db)) -> JSONResponse:
    """Register one public client (RFC 7591), or refuse with the RFC's own error codes."""
    settings = get_settings()
    if not settings.mcp_dcr_enabled:
        # S23: with the capability off this route does not exist. Checked before the budget and
        # before the body, so a disabled deployment writes nothing at all.
        return _error(
            404,
            "not_found",
            "This authorization server does not accept dynamic client registration.",
        )

    quota = mcp_clients.allow_registration(session, _client_host(request))
    if not quota.allowed:
        # S23: the excess registration creates nothing and is told when to come back. The
        # bucket row was staged by `allow_registration`, so the refusal itself is counted.
        return _error(
            429,
            "temporarily_unavailable",
            "Too many client registrations from this address. Try again later.",
            **{"Retry-After": str(quota.retry_after)},
        )

    metadata = await _metadata(request)
    if metadata is None:
        mcp_clients.audit_refusal(session, reason=mcp_clients.MALFORMED_METADATA)
        return _error(
            400,
            _ERROR_CODES[mcp_clients.MALFORMED_METADATA],
            "The request body must be a JSON client metadata document (RFC 7591 §2).",
        )

    try:
        registered = mcp_clients.register(
            session,
            settings=settings,
            client_name=_client_name(metadata.get("client_name")),
            token_endpoint_auth_method=metadata.get("token_endpoint_auth_method"),
            redirect_uris=metadata.get("redirect_uris"),
        )
    except mcp_clients.RegistrationRefused as refused:
        # The refusal is audited with its reason and the offending host, then reported with the
        # description the service wrote — the one that names the host when there is one.
        mcp_clients.audit_refusal(session, reason=refused.reason, host=refused.host)
        return _error(
            400,
            _ERROR_CODES.get(refused.reason, "invalid_client_metadata"),
            str(refused),
        )

    # RFC 7591 §3.2.1: the identity, the name, the exact redirect URIs and the auth method.
    # No `client_secret` and no `client_secret_expires_at`: this server registers public
    # clients only, so there is no secret to hand out or to expire (S23).
    return JSONResponse(
        {
            "client_id": registered.client_id,
            "client_name": registered.client_name,
            "redirect_uris": list(registered.redirect_uris),
            "token_endpoint_auth_method": mcp_clients.PUBLIC_CLIENT_AUTH_METHOD,
        },
        status_code=201,
        headers=dict(_NO_STORE_HEADERS),
    )


def _client_name(value: object) -> str | None:
    """The display name as sent, or `None`. Metadata, never identity — it is not validated."""
    return value if isinstance(value, str) and value else None
