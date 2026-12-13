"""HTTP surface of the MCP resource server's OAuth layer (S6-S10, T2/T3).

Routes, and no more:

* `GET /.well-known/oauth-protected-resource` — RFC 9728, the document a client fetches to find
  out where to authorize.
* `GET /.well-known/oauth-authorization-server` — RFC 8414, the document Lumat publishes as the
  authorization server itself.
* `GET|POST /oauth/authorize` — the authorization endpoint and its consent step (`authorize.py`,
  T3). The path is `metadata.AUTHORIZATION_ENDPOINT_PATH`, the same constant the RFC 8414
  document advertises, so discovery and routing cannot drift apart.
* `POST /oauth/token` — the token endpoint (`tokens.py`, T4): the authorization-code exchange with
  PKCE S256 and the rotating refresh grant, at `metadata.TOKEN_ENDPOINT_PATH`.
* the protected path (`app.mcp.MCP_PATH`) — a **placeholder** that answers `401` with the
  RFC 9728 challenge. It is not the MCP transport: T7 replaces this handler with the real
  Streamable HTTP endpoint, and T9 adds the token check that decides between 401 and 200.

Settings are read per request (`get_settings()`), not captured at import: the documents are
configuration, and a value that only applies after a restart is a value an operator will get
wrong once.

Why the placeholder answers 401 unconditionally: there is no token verification yet, and a
path that answers 200 "because no check exists" is the fail-open version of this same code.
The refusal is also the safe answer for a request that carries a client-supplied identity
header or a forged cookie — nothing here reads either.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.mcp import MCP_PATH
from app.mcp.oauth.authorize import router as authorize_router
from app.mcp.oauth.metadata import (
    AUTHORIZATION_SERVER_METADATA_PATH,
    PROTECTED_RESOURCE_METADATA_PATH,
    authorization_server_metadata,
    bearer_challenge,
    protected_resource_metadata,
)
from app.mcp.oauth.tokens import router as tokens_router

router = APIRouter(tags=["mcp-oauth"])

# T3/T4: the two grant endpoints, mounted at the paths the metadata document advertises.
# Included before the `/mcp` placeholder so route order never matters between unrelated paths.
router.include_router(authorize_router)
router.include_router(tokens_router)


@router.get(PROTECTED_RESOURCE_METADATA_PATH)
def protected_resource_metadata_document() -> dict:
    """RFC 9728 protected resource metadata for this MCP server."""
    return protected_resource_metadata(get_settings())


@router.get(AUTHORIZATION_SERVER_METADATA_PATH)
def authorization_server_metadata_document() -> dict:
    """RFC 8414 authorization server metadata for Lumat (the library validates it)."""
    return authorization_server_metadata(get_settings())


@router.api_route(MCP_PATH, methods=["GET", "POST"], include_in_schema=False)
def protected_resource_challenge() -> JSONResponse:
    """Placeholder protected path (T7 owns the real transport here).

    The body names the missing credential and nothing else: no stack trace, no driver name, no
    row, no echo of the request. `scope` and `resource_metadata` are the whole message a client
    needs, and the second one is where discovery starts.
    """
    return JSONResponse(
        {
            "error": "unauthorized",
            "error_description": "A bearer access token issued for this resource is required.",
        },
        status_code=401,
        headers={"WWW-Authenticate": bearer_challenge(get_settings())},
    )
