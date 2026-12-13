"""T2 — the MCP server's OAuth *resource server* surface (S6, S7, S8, S9).

Three things are pinned here, and each is a contract with a client we do not control:

1. **Discovery.** A remote MCP client finds the authorization server from the protected
   resource metadata (RFC 9728) served by the resource, and finds that server's endpoints
   from its own metadata (RFC 8414). The two documents must agree on the issuer, because a
   client that reads `authorization_servers` from one and validates `iss` (RFC 9207) against
   the other is doing exactly what the specs tell it to.
2. **The challenge.** No token means `401` with `WWW-Authenticate: Bearer
   resource_metadata="…", scope="…"` (RFC 9728 §5.1) — that header is how the client learns
   where discovery even lives.
3. **The binding.** The `resource` parameter and the token's `aud` are the same string, or
   the request is refused. Authlib 1.9.11 ships no RFC 9728 module and no RFC 8707 `resource`
   support (`authlib.oauth2` exposes rfc6749/6750/7009/7521/7523/7591/7592/7636/7662/8414/
   8628/8693/9068/9101/9207 only), so both documents and the wire format of the challenge are
   written here; `AuthorizationServerMetadata.validate()` is used as the library's validation.

Every assertion that names a URL goes through `MCP_PUBLIC_BASE_URL` /
`MCP_AUTHORIZATION_SERVER_URL` values set by the test, never through the settings default:
the failure that matters in production is a document built from a literal while the setting
is ignored, and only a test that moves the setting can see it.

Token *validation* is T4/T9 and is not wired here: `policy.py` is a pure decision function with
no caller on the request path yet, and the protected path answers `401` unconditionally.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app

# The public URL of the MCP resource, the URL of Lumat as authorization server, and the
# pre-registered ChatGPT client id. Two distinct hosts on purpose: S7 separates "resource
# server" from "authorization server", and a document that mixed them up would still pass
# a single-host test.
PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"

RESOURCE = f"{PUBLIC_BASE_URL}/mcp"
PRM_URL = f"{PUBLIC_BASE_URL}/.well-known/oauth-protected-resource"
SCOPE = "mcp:read"

CHALLENGE = f'Bearer resource_metadata="{PRM_URL}", scope="{SCOPE}"'

PROTECTED_PATH = "/mcp"


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    """`get_settings` is `lru_cache`d; a test that points it somewhere must clear it back."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(monkeypatch, **env: str) -> TestClient:
    """An app built from `env`, with the settings cache cleared so the env is the truth."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    # No `with`: the lifespan sweeps are not part of this surface and would reach the
    # database for a document that is pure configuration.
    return TestClient(create_app())


def configured_client(monkeypatch) -> TestClient:
    """The app with all three MCP OAuth settings set to non-default values."""
    return _client(
        monkeypatch,
        MCP_PUBLIC_BASE_URL=PUBLIC_BASE_URL,
        MCP_AUTHORIZATION_SERVER_URL=ISSUER,
        MCP_CLIENT_ID=CLIENT_ID,
    )


def _json(response) -> dict:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json"), (
        response.headers["content-type"]
    )
    return response.json()


# ---------------------------------------------------------------------------
# RFC 9728 — protected resource metadata
# ---------------------------------------------------------------------------


def test_protected_resource_metadata_is_the_rfc9728_document(monkeypatch):
    document = _json(configured_client(monkeypatch).get("/.well-known/oauth-protected-resource"))

    # RFC 9728 §2: `resource` is REQUIRED and is the RFC 8707 resource identifier of this
    # server — an absolute URL with no fragment.
    assert document["resource"] == RESOURCE
    # §2: `authorization_servers` is OPTIONAL but is the whole point for a client that has
    # to discover where to authorize; its entries are issuer identifiers.
    assert document["authorization_servers"] == [ISSUER]
    # §2: `scopes_supported` is what the client asks for; we accept exactly one scope in v1.
    assert document["scopes_supported"] == [SCOPE]
    # §2: `bearer_methods_supported` — the token travels in the Authorization header only;
    # a query-string token would land in nginx logs.
    assert document["bearer_methods_supported"] == ["header"]


def test_prm_document_carries_no_registration_or_cimd_keys(monkeypatch):
    document = _json(configured_client(monkeypatch).get("/.well-known/oauth-protected-resource"))

    # S9/S22: no dynamic client registration and no Client ID Metadata Documents by
    # decision, so advertising either would invite a client to attempt it.
    assert "registration_endpoint" not in document
    assert "client_id_metadata_document_supported" not in document


# ---------------------------------------------------------------------------
# RFC 8414 — authorization server metadata (our JSON, the library's validation)
# ---------------------------------------------------------------------------


def test_authorization_server_metadata_is_the_rfc8414_document(monkeypatch):
    document = _json(configured_client(monkeypatch).get("/.well-known/oauth-authorization-server"))

    assert document["issuer"] == ISSUER
    assert document["authorization_endpoint"] == f"{ISSUER}/oauth/authorize"
    assert document["token_endpoint"] == f"{ISSUER}/oauth/token"
    # S9: PKCE S256 is mandatory; `plain` is not offered, so a client that cannot do S256
    # must fail at discovery rather than at the token endpoint.
    assert document["code_challenge_methods_supported"] == ["S256"]
    # S9/RFC 9207: `iss` is present on every authorization response, including errors.
    assert document["authorization_response_iss_parameter_supported"] is True
    # S9: one pre-registered public client, no per-client secret (ChatGPT stores none), so
    # the only token-endpoint auth method this server accepts is `none`.
    assert document["token_endpoint_auth_methods_supported"] == ["none"]
    assert document["response_types_supported"] == ["code"]
    assert document["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert document["scopes_supported"] == [SCOPE]


def test_authorization_server_metadata_carries_no_registration_or_cimd_keys(monkeypatch):
    document = _json(configured_client(monkeypatch).get("/.well-known/oauth-authorization-server"))

    # S9 axis 2: no DCR (Authlib would provide it, we decline it) and no CIMD.
    assert "registration_endpoint" not in document
    assert "client_id_metadata_document_supported" not in document


def test_authorization_server_metadata_passes_the_library_validation(monkeypatch):
    """RFC 8414 is validation-only in Authlib; this proves our JSON is the document it accepts."""
    from authlib.oauth2 import rfc8414, rfc9207

    document = _json(configured_client(monkeypatch).get("/.well-known/oauth-authorization-server"))

    # Raises ValueError naming the offending key when the document is not RFC 8414 shaped;
    # the rfc9207 extension is what validates `authorization_response_iss_parameter_supported`.
    rfc8414.AuthorizationServerMetadata(document).validate(
        metadata_classes=[rfc9207.AuthorizationServerMetadata]
    )


def test_discovery_documents_agree_on_the_issuer(monkeypatch):
    client = configured_client(monkeypatch)
    prm = _json(client.get("/.well-known/oauth-protected-resource"))
    asm = _json(client.get("/.well-known/oauth-authorization-server"))

    # A client validates `iss` against the server it discovered. Two documents that
    # disagree is a login that fails only in the client's logs.
    assert prm["authorization_servers"] == [asm["issuer"]]
    # And the resource is this server, not the authorization server.
    assert prm["resource"] != asm["issuer"]


# ---------------------------------------------------------------------------
# The challenge
# ---------------------------------------------------------------------------


def test_protected_path_without_a_token_returns_the_bearer_challenge(monkeypatch):
    response = configured_client(monkeypatch).post(PROTECTED_PATH, json={"jsonrpc": "2.0"})

    assert response.status_code == 401
    # RFC 9728 §5.1: `resource_metadata` points at the PRM document, and `scope` names what
    # the client must ask for. Both are absolute/quoted exactly as a client parses them.
    assert response.headers["www-authenticate"] == CHALLENGE


def test_challenge_names_the_protected_resource_metadata_url(monkeypatch):
    client = configured_client(monkeypatch)
    challenge = client.post(PROTECTED_PATH, json={}).headers["www-authenticate"]

    # The URL in the challenge resolves to the document the tests above read, so the header
    # is not a separate source of truth.
    assert PRM_URL in challenge
    probe = client.get(PRM_URL)
    assert probe.status_code == 200
    assert probe.json()["resource"] == RESOURCE


# ---------------------------------------------------------------------------
# The settings are the source, not the defaults
# ---------------------------------------------------------------------------


def test_documents_and_challenge_track_the_settings_not_the_default(monkeypatch):
    """Move all three settings to other values: every surface must move with them.

    The settings defaults are loopback values that are correct for a laptop and wrong in
    production. A test that only exercised the defaults would pass while a hard-coded
    literal shipped.
    """
    base = "https://other.example.test"
    issuer = "https://as.other.example.test"
    client = _client(
        monkeypatch,
        MCP_PUBLIC_BASE_URL=base,
        MCP_AUTHORIZATION_SERVER_URL=issuer,
        MCP_CLIENT_ID="another-client",
    )

    prm = _json(client.get("/.well-known/oauth-protected-resource"))
    asm = _json(client.get("/.well-known/oauth-authorization-server"))
    challenge = client.post(PROTECTED_PATH, json={}).headers["www-authenticate"]

    assert prm["resource"] == f"{base}/mcp"
    assert prm["authorization_servers"] == [issuer]
    assert asm["issuer"] == issuer
    assert asm["authorization_endpoint"] == f"{issuer}/oauth/authorize"
    assert asm["token_endpoint"] == f"{issuer}/oauth/token"
    assert challenge == (
        f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource", '
        f'scope="{SCOPE}"'
    )
    for surface in (str(prm), str(asm), challenge):
        assert "localhost" not in surface


def test_issuer_falls_back_to_the_public_base_url(monkeypatch):
    """One host is the v1 deployment: the AS lives inside Lumat itself (S9)."""
    base = "https://single.example.test"
    client = _client(monkeypatch, MCP_PUBLIC_BASE_URL=base, MCP_AUTHORIZATION_SERVER_URL="")

    prm = _json(client.get("/.well-known/oauth-protected-resource"))
    asm = _json(client.get("/.well-known/oauth-authorization-server"))

    assert asm["issuer"] == base
    assert prm["authorization_servers"] == [base]
    assert asm["token_endpoint"] == f"{base}/oauth/token"


# ---------------------------------------------------------------------------
# No leak on the unauthenticated path
# ---------------------------------------------------------------------------


def test_unauthenticated_caller_gets_no_user_data_and_no_stack_trace(monkeypatch):
    client = configured_client(monkeypatch)

    response = client.post(
        PROTECTED_PATH,
        json={"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "customers.list"}},
        headers={"X-Forwarded-User": "someone", "Cookie": "session=forged"},
    )

    assert response.status_code == 401
    body = response.text
    # The refusal says what is missing and nothing about us: a stack trace, a driver name
    # or a filesystem path in a public body is reconnaissance.
    for leak in ("Traceback", 'File "', "/home/", "psycopg", "sqlalchemy", "SELECT", "line "):
        assert leak not in body, (leak, body)
    # A client-supplied identity header is not an identity, and the tools themselves never
    # ran: no rows, no tool result envelope.
    assert "result" not in response.json()
    assert response.json()["error"] == "unauthorized"


# ---------------------------------------------------------------------------
# PRESERVE — the app factory this unit edits still serves what it served before
# ---------------------------------------------------------------------------


def test_health_endpoint_still_answers(monkeypatch):
    response = configured_client(monkeypatch).get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Resource / audience policy (pure; not wired to a request yet — that is T4/T9)
# ---------------------------------------------------------------------------


def test_audience_policy_accepts_a_token_bound_to_this_resource():
    from app.mcp.oauth.policy import require_resource_audience

    # RFC 8707/9068: `aud` may be the single resource identifier…
    require_resource_audience(RESOURCE, RESOURCE)
    # …or a list that contains it.
    require_resource_audience(RESOURCE, [RESOURCE])
    require_resource_audience(RESOURCE, ["https://elsewhere.test/mcp", RESOURCE])


@pytest.mark.parametrize(
    ("audience", "reason"),
    [
        # Another resource on another host — the token was minted for someone else.
        pytest.param("https://elsewhere.test/mcp", "audience_mismatch", id="other-host"),
        # Same host, different path: a token for `/mcp/v2` must not open `/mcp`.
        pytest.param("https://mcp.lumat.test/mcp/v2", "audience_mismatch", id="other-path"),
        # The authorization server itself is not the resource.
        pytest.param(ISSUER, "audience_mismatch", id="the-issuer"),
        # Missing audience is a rejection, never "unbound, therefore allowed".
        pytest.param(None, "missing_audience", id="absent"),
        pytest.param("", "missing_audience", id="empty-string"),
        pytest.param([], "missing_audience", id="empty-list"),
        pytest.param([""], "missing_audience", id="list-of-blank"),
        # A non-string in the list cannot be the resource either.
        pytest.param([123], "audience_mismatch", id="non-string-entry"),
    ],
)
def test_audience_policy_rejects_everything_not_bound_to_this_resource(audience, reason):
    from app.mcp.oauth.policy import ResourceMismatch, require_resource_audience

    with pytest.raises(ResourceMismatch) as raised:
        require_resource_audience(RESOURCE, audience)

    assert raised.value.reason == reason


def test_resource_request_is_echoed_only_when_it_matches():
    """The `resource` parameter of authorize/token: absent means this resource, another means no."""
    from app.mcp.oauth.policy import ResourceMismatch, resolve_requested_resource

    # Absent: the client asked for nothing, it gets this resource back (the echo).
    assert resolve_requested_resource(None, RESOURCE) == RESOURCE
    assert resolve_requested_resource("", RESOURCE) == RESOURCE
    # Requested and equal: echoed unchanged.
    assert resolve_requested_resource(RESOURCE, RESOURCE) == RESOURCE
    # Requested and bound to another resource: refused here, before any code is issued,
    # instead of minting a token the resource server will then reject.
    for other in ("https://elsewhere.test/mcp", f"{RESOURCE}/v2", ISSUER):
        with pytest.raises(ResourceMismatch) as raised:
            resolve_requested_resource(other, RESOURCE)
        assert raised.value.reason == "requested_other_resource"


def test_resource_comparison_ignores_only_a_trailing_slash():
    """The comparison is a string match with one normalization, documented and symmetric."""
    from app.mcp.oauth.policy import ResourceMismatch, require_resource_audience

    require_resource_audience(f"{RESOURCE}/", RESOURCE)
    require_resource_audience(RESOURCE, f"{RESOURCE}/")

    # Everything else stays exact: no case folding of the path, no scheme upgrade.
    for other in (
        RESOURCE.upper(),
        RESOURCE.replace("https://", "http://"),
        RESOURCE.replace("/mcp", "/mcp/other"),
    ):
        with pytest.raises(ResourceMismatch):
            require_resource_audience(RESOURCE, other)
