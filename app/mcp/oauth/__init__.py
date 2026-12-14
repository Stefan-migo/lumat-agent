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
* `POST /oauth/register` — RFC 7591 dynamic client registration (`register.py`, T18), at
  `metadata.REGISTRATION_ENDPOINT_PATH` and advertised by the RFC 8414 document only while
  `MCP_DCR_ENABLED` is on.

The protected path (`app.mcp.MCP_PATH`) is **not** here. It belongs to
`app/mcp/server.py`, the Streamable HTTP transport, which answers its own RFC 9728 `401` for an
unauthenticated request and runs the quota and the audit of T9. The T2 placeholder that answered
`401` at this path used to live in this module and was only kept out of the way by mount order in
`app/main.py`: one path with two owners answers differently depending on a line in another file,
so the second owner is gone rather than shadowed.

Settings are read per request (`get_settings()`), not captured at import: the documents are
configuration, and a value that only applies after a restart is a value an operator will get
wrong once.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.config import get_settings
from app.mcp.oauth.authorize import router as authorize_router
from app.mcp.oauth.metadata import (
    AUTHORIZATION_SERVER_METADATA_PATH,
    PROTECTED_RESOURCE_METADATA_PATH,
    authorization_server_metadata,
    protected_resource_metadata,
)
from app.mcp.oauth.register import router as register_router
from app.mcp.oauth.tokens import router as tokens_router

router = APIRouter(tags=["mcp-oauth"])

# T3/T4/T18: the grant and registration endpoints, mounted at the paths the metadata document
# advertises.
router.include_router(authorize_router)
router.include_router(tokens_router)
router.include_router(register_router)


@router.get(PROTECTED_RESOURCE_METADATA_PATH)
def protected_resource_metadata_document() -> dict:
    """RFC 9728 protected resource metadata for this MCP server."""
    return protected_resource_metadata(get_settings())


@router.get(AUTHORIZATION_SERVER_METADATA_PATH)
def authorization_server_metadata_document() -> dict:
    """RFC 8414 authorization server metadata for Lumat (the library validates it)."""
    return authorization_server_metadata(get_settings())
