"""Discovery documents for the MCP server (RFC 9728) and for Lumat as its AS (RFC 8414).

Two documents, two sources of truth, one rule: every URL in them is derived from settings
(`app/config.py`, fields `mcp_*`), never from a literal and never from the request. A client
that reads these on a laptop and against the public host must see different absolute URLs, or
the settings are decoration.

What the installed library does and does not provide — verified in the venv, not from its docs:

* **RFC 8414 metadata: validation only.** `authlib.oauth2.rfc8414.AuthorizationServerMetadata`
  validates a document (`validate*` per key, `validate()` over all of them), and that is what
  `authorization_server_metadata()` does with ours. The JSON is ours because the library has no
  builder for it.
* **RFC 9728 protected resource metadata: absent.** Authlib **1.9.11** ships no
  `authlib.oauth2.rfc9728` module — `pkgutil.iter_modules(authlib.oauth2.__path__)` lists
  rfc6749, rfc6750, rfc7009, rfc7521, rfc7523, rfc7591, rfc7592, rfc7636, rfc7662, rfc8414,
  rfc8628, rfc8693, rfc9068, rfc9101, rfc9207, and the string `resource_metadata` appears
  nowhere in the package. So `ProtectedResourceMetadata`, `get_well_known_url()` and
  `ResourceMetadataExtension` do not exist here: both the document and the `WWW-Authenticate`
  challenge are written by hand, and the tests pin their shape instead.
* **RFC 9207 `iss`**: `authlib.oauth2.rfc9207.AuthorizationServerMetadata` is used as a
  validation extension, which is how `authorization_response_iss_parameter_supported` is
  checked against the type RFC 9207 requires.

The well-known path is the root form that RFC 9728 §3.1 mandates for the protected resource.
RFC 9728 also defines a path-suffixed variant (`/.well-known/oauth-protected-resource/mcp`
for a resource at `/mcp`) that clients may try first; serving only the root form is a decision
here, and the challenge always names the URL this module builds, so the client never has to
guess.
"""

from __future__ import annotations

from authlib.oauth2 import rfc8414, rfc9207

from app.config import Settings
from app.mcp import MCP_PATH

# The single OAuth scope of v1. S18's real boundary is not a scope (S7: an OAuth scope cannot
# enable a tool the Lumat permissions deny); it is what the client asks for and what the
# challenge names, so it stays one constant shared by both documents and the 401.
RESOURCE_SCOPE = "mcp:read"

PROTECTED_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"

# Where T3, T4 and T18 mount the endpoints. Named here because the metadata document is the
# only place a client learns them: if those tasks mount elsewhere, this constant is the single
# edit that keeps discovery honest.
AUTHORIZATION_ENDPOINT_PATH = "/oauth/authorize"
TOKEN_ENDPOINT_PATH = "/oauth/token"
REGISTRATION_ENDPOINT_PATH = "/oauth/register"


def _origin(url: str) -> str:
    """An absolute URL without a trailing slash, so joining a path never doubles the slash."""
    return url.strip().rstrip("/")


def public_base_url(settings: Settings) -> str:
    """The public URL of the MCP resource's host, from configuration."""
    return _origin(settings.mcp_public_base_url)


def authorization_server_url(settings: Settings) -> str:
    """The issuer (RFC 8414 `issuer`, RFC 9207 `iss`) — Lumat itself (S7, S9).

    Empty or unset means "the same host as the resource", which is v1: the authorization
    server lives inside Lumat at the panel's origin.
    """
    return _origin(settings.mcp_authorization_server_url or settings.mcp_public_base_url)


def resource_identifier(settings: Settings) -> str:
    """The RFC 8707 resource identifier of this server: absolute, and the token's `aud`."""
    return f"{public_base_url(settings)}{MCP_PATH}"


def protected_resource_metadata_url(settings: Settings) -> str:
    """The URL of the RFC 9728 document — the one the `WWW-Authenticate` header names."""
    return f"{public_base_url(settings)}{PROTECTED_RESOURCE_METADATA_PATH}"


def authorization_endpoint(settings: Settings) -> str:
    return f"{authorization_server_url(settings)}{AUTHORIZATION_ENDPOINT_PATH}"


def token_endpoint(settings: Settings) -> str:
    return f"{authorization_server_url(settings)}{TOKEN_ENDPOINT_PATH}"


def registration_endpoint(settings: Settings) -> str:
    """The RFC 7591 registration endpoint — advertised only while DCR is enabled (S23)."""
    return f"{authorization_server_url(settings)}{REGISTRATION_ENDPOINT_PATH}"


def protected_resource_metadata(settings: Settings) -> dict:
    """The RFC 9728 §2 document for this MCP resource, hand-written (see module docstring)."""
    return {
        # REQUIRED. The resource identifier: what the client must send as `resource` and what
        # the token's `aud` must equal.
        "resource": resource_identifier(settings),
        # OPTIONAL, and the reason the document exists: where to authorize. A list of issuer
        # identifiers, and the issuer must be the same string the AS publishes.
        "authorization_servers": [authorization_server_url(settings)],
        "scopes_supported": [RESOURCE_SCOPE],
        # Header only: a token in a query string ends up in nginx access logs and in every
        # proxy between the client and us.
        "bearer_methods_supported": ["header"],
    }


def authorization_server_metadata(settings: Settings) -> dict:
    """The RFC 8414 §2 document for Lumat as authorization server, validated by Authlib.

    `registration_endpoint` appears **only when `MCP_DCR_ENABLED` is on** (S23): the capability
    is off by default, and a document that advertised it while the route answers 404 would send
    every client down a dead end. `client_id_metadata_document_supported` stays absent because
    CIMD is not supported at all — advertising it would invite a client to try it.
    """
    issuer = authorization_server_url(settings)
    document = {
        "issuer": issuer,
        "authorization_endpoint": authorization_endpoint(settings),
        "token_endpoint": token_endpoint(settings),
        # One grant, one response type, one client kind: authorization code with PKCE.
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        # S14: short access token + rotating refresh token, so the client needs the refresh
        # grant and must know it is offered.
        "grant_types_supported": ["authorization_code", "refresh_token"],
        # S9: the pre-registered client is public (ChatGPT stores no per-client secret), so
        # `none` is the only method this token endpoint accepts. A secret-based method here
        # would describe a client we do not have.
        "token_endpoint_auth_methods_supported": ["none"],
        # S9: PKCE S256 mandatory; `plain` is not offered, so a client that cannot do S256
        # fails at discovery instead of at the token endpoint.
        "code_challenge_methods_supported": ["S256"],
        # S9/RFC 9207: `iss` on every authorization response, errors included, so the client
        # can use a stable redirect. Validated as a boolean by the rfc9207 extension below.
        "authorization_response_iss_parameter_supported": True,
        "scopes_supported": [RESOURCE_SCOPE],
    }
    if settings.mcp_dcr_enabled:
        # S23: the one key that says "this server accepts RFC 7591". Not published when off:
        # discovery and routing must never disagree about a capability.
        document["registration_endpoint"] = registration_endpoint(settings)
    # Fail closed at the edge: a document the library rejects is never served. Raises
    # ValueError naming the offending key, which is a boot-time-shaped error at request time —
    # the alternative is publishing metadata that sends every client down a broken flow.
    rfc8414.AuthorizationServerMetadata(document).validate(
        metadata_classes=[rfc9207.AuthorizationServerMetadata]
    )
    return document


def bearer_challenge(settings: Settings, *, scope: str = RESOURCE_SCOPE) -> str:
    """The `WWW-Authenticate` value for a `401` (RFC 9728 §5.1).

    `resource_metadata` is how a client that knows nothing about us finds the PRM document;
    `scope` is what it must ask the user to authorize. Written by hand because Authlib has no
    `ResourceMetadataExtension` in this version (see module docstring).
    """
    return f'Bearer resource_metadata="{protected_resource_metadata_url(settings)}", scope="{scope}"'
