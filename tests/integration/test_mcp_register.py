"""T17/T18/T19 — dynamic client registration for the MCP OAuth surface (lumat-mcp S23).

ChatGPT cannot be told a `client_id`, so it registers itself. What this file pins is how far
that is allowed to go: a public client, one to five `https://` redirect URIs whose host is in
`MCP_DCR_REDIRECT_HOSTS`, ten registrations per hour per address, an audit row for every
registration and every refusal, and a client that resolves in `authorize`/`token` exactly like
the pre-registered one — exact redirect match, PKCE still mandatory.

Four properties carry the weight:

1. **The allowlist, not the request, decides the callback host.** A host outside it is refused
   with a 400 that names the host and stores nothing; that refusal is also the supported way to
   discover the connector's real callback host (S23), which is why the assertion is on the
   message and not only on the status code.
2. **Nothing secret is ever issued.** The client is public: `client_secret_basic` and
   `client_secret_post` are refused, the response has no `client_secret`, and the stored row has
   no secret to leak. A `client_id` is opaque and unguessable, because it is the whole identity.
3. **The registration budget is a bucket, not a counter in the process** (S20's mechanism):
   more than ten registrations in an hour from one address answer 429 with `Retry-After` and
   create nothing.
4. **A registered client walks the same flow as the configured one** — authorize → consent →
   code → token with PKCE — and a revoked client walks none of it. A registered client that
   only worked for half the flow would be a connector that dies at the token exchange.

`mcp_clients` has no foreign key into the tables `tests/conftest.py` truncates, so this file
cleans it itself; leaving it dirty would make the rate-limit and "stores nothing" assertions
depend on test order.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.models import AuditLog, User, UserRole
from app.services.users import hash_password

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
RESOURCE = f"{PUBLIC_BASE_URL}/mcp"
SCOPE = "mcp:read"

REGISTER_PATH = "/oauth/register"
AUTHORIZE_PATH = "/oauth/authorize"
TOKEN_PATH = "/oauth/token"
METADATA_PATH = "/.well-known/oauth-authorization-server"

# The allowlist the operator would set in production: the connector's callback host and the
# panel's own, so a host rule that only accepted the first entry is visible.
DCR_HOSTS = "chatgpt.test,lumat.test"
REDIRECT_URI = "https://chatgpt.test/connector/oauth/callback"
SECOND_REDIRECT_URI = "https://lumat.test/connector/oauth/callback"

PASSWORD = "secreto-de-prueba"

# RFC 7636 appendix B: a real verifier and the S256 challenge it hashes to.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

# `testclient` is the address Starlette reports for every request made by `TestClient`, so all
# registrations in one test share one bucket — which is what the per-address limit is about.
DCR_ACTOR = "mcp:dcr"


def _client_model():
    """The client model, imported inside the helper (L16: per-test failure, not collection)."""
    from app.models import McpClient

    return McpClient


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    """`get_settings` is `lru_cache`d; a test that points it somewhere must clear it back."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _registered_clients_do_not_leak_between_tests():
    """`mcp_clients` is outside the harness's TRUNCATE list, so it is cleaned here."""
    client_model = _client_model()
    with SessionLocal() as session:
        session.execute(delete(client_model))
        session.commit()
    yield


def _client(monkeypatch, *, dcr_enabled: bool = True) -> TestClient:
    """The app as a DCR-enabled authorization server with no pre-registered client.

    No `MCP_CLIENT_ID`: the client under test must come from `mcp_clients`, or a resolving
    `authorize`/`token` would be indistinguishable from the configured client answering.
    """
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.delenv("MCP_CLIENT_ID", raising=False)
    monkeypatch.delenv("MCP_CLIENT_REDIRECT_URI", raising=False)
    monkeypatch.setenv("MCP_DCR_ENABLED", "true" if dcr_enabled else "false")
    monkeypatch.setenv("MCP_DCR_REDIRECT_HOSTS", DCR_HOSTS)
    # bcrypt's work factor is a cost, not a format; the suite does not pay for it.
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    return TestClient(create_app())


def _body(**overrides) -> dict:
    """A complete registration request; a `None` value drops that key."""
    payload = {
        "client_name": "ChatGPT",
        "redirect_uris": [REDIRECT_URI],
        "token_endpoint_auth_method": "none",
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not None}


def _register(client: TestClient, **overrides):
    return client.post(REGISTER_PATH, json=_body(**overrides))


def _rows() -> list:
    client_model = _client_model()
    with SessionLocal() as session:
        return list(session.scalars(select(client_model).order_by(client_model.id)).all())


def _row_count() -> int:
    client_model = _client_model()
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(client_model)) or 0


def _audit_rows(action: str | None = None) -> list:
    with SessionLocal() as session:
        query = select(AuditLog).where(AuditLog.actor == DCR_ACTOR).order_by(AuditLog.id)
        if action is not None:
            query = query.where(AuditLog.action == action)
        return list(session.scalars(query).all())


def _revoke(client_id: str) -> None:
    client_model = _client_model()
    with SessionLocal() as session:
        row = session.scalar(select(client_model).where(client_model.client_id == client_id))
        assert row is not None, "the client to revoke should exist"
        row.revoked_at = datetime.now(timezone.utc)
        session.commit()


def _user(*, role: str = "operador", mcp_enabled: bool = True) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"dcr-{uuid.uuid4().hex[:12]}",
            password_hash=hash_password(PASSWORD),
            role=UserRole(role),
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _sign_in(client: TestClient, user_id: int) -> None:
    with SessionLocal() as session:
        username = session.get(User, user_id).username
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": PASSWORD, "remember": True},
    )
    assert response.status_code == 200, response.text


def _authorize_params(client_id: str, **overrides) -> dict:
    params: dict[str, str | None] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "state": "st-dcr-1",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "scope": SCOPE,
    }
    params.update(overrides)
    return {key: value for key, value in params.items() if value is not None}


def _query(response) -> dict[str, list[str]]:
    return parse_qs(urlsplit(response.headers["location"]).query)


def _no_client_rows() -> None:
    assert _row_count() == 0, "a refused registration must store nothing"


# ---------------------------------------------------------------------------
# The happy path: 201, an opaque public client
# ---------------------------------------------------------------------------


def test_a_valid_registration_returns_an_opaque_public_client(monkeypatch):
    """S23: 201 with an opaque `client_id`, the redirect URIs, and never a secret."""
    client = _client(monkeypatch)

    response = _register(client)

    assert response.status_code == 201, response.text
    body = response.json()
    client_id = body["client_id"]
    # Opaque and unguessable: it is the whole identity of a client with no secret, so a value
    # derived from the redirect URI or the name would make every client guessable.
    assert len(client_id) >= 32
    assert client_id not in {REDIRECT_URI, "ChatGPT", "none"}
    assert body["client_name"] == "ChatGPT"
    assert body["redirect_uris"] == [REDIRECT_URI]
    assert body["token_endpoint_auth_method"] == "none"
    # S23: never a client secret. A public client that received one would have to store it.
    assert "client_secret" not in body
    assert "client_secret_expires_at" not in body

    rows = _rows()
    assert len(rows) == 1
    assert rows[0].client_id == client_id
    assert rows[0].client_name == "ChatGPT"
    assert rows[0].redirect_uris == [REDIRECT_URI]
    assert rows[0].revoked_at is None
    # Never used yet: the state exists, so it is represented, not faked with the epoch.
    assert rows[0].last_used_at is None

    # S23: each registration is audited with the actor `mcp:dcr`.
    audits = _audit_rows()
    assert len(audits) == 1
    assert audits[0].entity == "mcp_client"
    assert audits[0].entity_id == client_id
    assert audits[0].after["hosts"] == ["chatgpt.test"]
    assert "secret" not in str(audits[0].after).lower()


def test_the_registration_response_is_never_stored_by_a_cache(monkeypatch):
    """RFC 7591 §3.2.1 hands out an identity; a cached response hands out somebody else's."""
    client = _client(monkeypatch)

    response = _register(client)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"


# ---------------------------------------------------------------------------
# The allowlist refuses a host by name and stores nothing
# ---------------------------------------------------------------------------


def test_a_redirect_host_outside_the_allowlist_is_refused_by_name(monkeypatch):
    """S23: 400 naming the host — the supported way to find the real callback host."""
    client = _client(monkeypatch)

    response = _register(client, redirect_uris=["https://evil.test/collect"])

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["error"] == "invalid_redirect_uri"
    assert "evil.test" in body["error_description"]
    _no_client_rows()
    # The refusal is audited too, with the host, so an operator can see what was tried.
    audits = _audit_rows()
    assert len(audits) == 1
    assert audits[0].after["reason"] == "redirect_host_not_allowed"
    assert audits[0].after["host"] == "evil.test"


def test_a_registration_with_a_secret_auth_method_is_refused(monkeypatch):
    """S23: the client is public; a secret-based method is refused, never downgraded."""
    client = _client(monkeypatch)

    for method in ("client_secret_basic", "client_secret_post"):
        response = _register(client, token_endpoint_auth_method=method)

        assert response.status_code == 400, response.text
        assert response.json()["error"] == "invalid_client_metadata"
        _no_client_rows()


def test_a_registration_omitting_the_auth_method_is_refused(monkeypatch):
    """RFC 7591 defaults the method to `client_secret_basic`; absent is not `none`."""
    client = _client(monkeypatch)

    response = _register(client, token_endpoint_auth_method=None)

    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_client_metadata"
    _no_client_rows()


def test_a_registration_without_redirect_uris_is_refused(monkeypatch):
    client = _client(monkeypatch)

    response = _register(client, redirect_uris=None)

    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_redirect_uri"
    _no_client_rows()


# ---------------------------------------------------------------------------
# Ten per hour per address
# ---------------------------------------------------------------------------


def test_eleven_registrations_in_an_hour_from_one_address_are_rate_limited(monkeypatch):
    """S23: 10/h/IP, in the same bucket mechanism as the other unauthenticated limits."""
    client = _client(monkeypatch)

    accepted = [_register(client) for _ in range(10)]
    assert [response.status_code for response in accepted] == [201] * 10
    before = _row_count()
    assert before == 10

    refused = _register(client)

    assert refused.status_code == 429, refused.text
    # A `Retry-After: 0` would invite an immediate retry into the same refusal.
    assert int(refused.headers["retry-after"]) >= 1
    assert _row_count() == before
    assert refused.json()["error"] == "temporarily_unavailable"


def test_the_registration_bucket_is_not_the_unauthenticated_request_bucket(monkeypatch):
    """Two policies, two budgets: a probe at `/mcp` must not spend a registration slot."""
    from app.mcp import limits

    client = _client(monkeypatch)
    with SessionLocal() as session:
        for _ in range(20):
            assert limits.allow_unauthenticated_request(session, "testclient").allowed
        session.commit()

    response = _register(client)

    assert response.status_code == 201, response.text


# ---------------------------------------------------------------------------
# The metadata advertises the endpoint only when DCR is enabled
# ---------------------------------------------------------------------------


def test_the_metadata_advertises_the_registration_endpoint(monkeypatch):
    """S23: the document publishes `registration_endpoint` when DCR is enabled."""
    client = _client(monkeypatch)

    document = client.get(METADATA_PATH).json()

    assert document["registration_endpoint"] == f"{ISSUER}{REGISTER_PATH}"
    # Still the RFC 8414 document Authlib accepts, `registration_endpoint` included.
    from authlib.oauth2 import rfc8414, rfc9207

    rfc8414.AuthorizationServerMetadata(document).validate(
        metadata_classes=[rfc9207.AuthorizationServerMetadata]
    )


def test_with_dcr_disabled_the_endpoint_is_absent_and_answers_404(monkeypatch):
    """S23: off means off — no advertisement, and a client that tries anyway gets 404."""
    client = _client(monkeypatch, dcr_enabled=False)

    document = client.get(METADATA_PATH).json()
    assert "registration_endpoint" not in document

    response = _register(client)

    assert response.status_code == 404, response.text
    _no_client_rows()


# ---------------------------------------------------------------------------
# A registered client walks the whole flow; a revoked one walks none of it
# ---------------------------------------------------------------------------


def test_an_issued_client_keeps_authorizing_when_registration_is_switched_off(monkeypatch):
    """S23: the switch governs registration, not the clients it already issued.

    Revocation is the mechanism that stops a client (`revoked_at`); turning registration off
    must not break a user who authorized before, or an incident response would take the whole
    surface down to stop one caller.
    """
    client = _client(monkeypatch)
    client_id = _register(client).json()["client_id"]
    user_id = _user()
    _sign_in(client, user_id)

    monkeypatch.setenv("MCP_DCR_ENABLED", "false")
    get_settings.cache_clear()

    consent = client.get(
        AUTHORIZE_PATH, params=_authorize_params(client_id), follow_redirects=False
    )

    assert consent.status_code == 200, consent.text
    assert 'name="decision" value="approve"' in consent.text
    # And the endpoint itself is still closed.
    assert _register(client).status_code == 404


def test_a_registered_client_completes_the_flow_with_pkce_and_an_exact_redirect(monkeypatch):
    """S23: `authorize` and `token` resolve the registered client, PKCE still mandatory."""
    client = _client(monkeypatch)
    client_id = _register(client).json()["client_id"]
    user_id = _user()
    _sign_in(client, user_id)

    consent = client.get(
        AUTHORIZE_PATH, params=_authorize_params(client_id), follow_redirects=False
    )
    assert consent.status_code == 200, consent.text
    assert 'name="decision" value="approve"' in consent.text

    approved = client.post(
        AUTHORIZE_PATH,
        data={**_authorize_params(client_id), "decision": "approve"},
        follow_redirects=False,
    )
    assert approved.status_code == 302, approved.text
    assert approved.headers["location"].startswith(REDIRECT_URI + "?")
    code = _query(approved)["code"][0]

    # The redirect URI is compared exactly: an almost-right one is a different URI.
    wrong_redirect = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI + "/extra",
            "code": code,
            "code_verifier": VERIFIER,
        },
    )
    assert wrong_redirect.status_code == 400, wrong_redirect.text
    assert wrong_redirect.json()["error"] == "invalid_grant"

    issued = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code": code,
            "code_verifier": VERIFIER,
        },
    )

    assert issued.status_code == 200, issued.text
    body = issued.json()
    assert body["access_token"] and body["refresh_token"]
    assert body["token_type"] == "Bearer"
    # The credential is bound to this resource (RFC 8707), not to a wider one.
    assert body["resource"] == RESOURCE

    # The client that was used now has a use time; the identity is the same row.
    rows = _rows()
    assert [row.client_id for row in rows] == [client_id]
    assert rows[0].last_used_at is not None


def test_pkce_is_still_mandatory_for_a_registered_client(monkeypatch):
    """A registered client does not get a weaker flow than the configured one."""
    client = _client(monkeypatch)
    client_id = _register(client).json()["client_id"]
    user_id = _user()
    _sign_in(client, user_id)

    response = client.get(
        AUTHORIZE_PATH,
        params=_authorize_params(client_id, code_challenge=None, code_challenge_method=None),
        follow_redirects=False,
    )

    assert response.status_code == 302, response.text
    assert _query(response)["error"] == ["invalid_request"]


def test_a_revoked_client_cannot_authorize_or_exchange(monkeypatch):
    """S14/S23: revoking the client is a real switch — it resolves to nothing afterwards."""
    client = _client(monkeypatch)
    client_id = _register(client).json()["client_id"]
    user_id = _user()
    _sign_in(client, user_id)
    _revoke(client_id)

    authorize = client.get(
        AUTHORIZE_PATH, params=_authorize_params(client_id), follow_redirects=False
    )

    # The answer is local and anonymous: nothing is redirected to an unvalidated callback,
    # and it does not say whether the client exists or was revoked.
    assert authorize.status_code == 400, authorize.text
    assert "location" not in {key.lower() for key in authorize.headers}
    assert 'name="decision" value="approve"' not in authorize.text

    exchange = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code": "any-code",
            "code_verifier": VERIFIER,
        },
    )

    assert exchange.status_code == 400, exchange.text
    assert exchange.json()["error"] == "invalid_client"


def test_a_code_issued_for_a_registered_client_is_bound_to_it(monkeypatch):
    """The token endpoint resolves the client, so another client's code never exchanges."""
    client = _client(monkeypatch)
    client_id = _register(client).json()["client_id"]
    other_id = _register(client, redirect_uris=[SECOND_REDIRECT_URI]).json()["client_id"]
    user_id = _user()
    _sign_in(client, user_id)

    approved = client.post(
        AUTHORIZE_PATH,
        data={**_authorize_params(client_id), "decision": "approve"},
        follow_redirects=False,
    )
    assert approved.status_code == 302, approved.text
    code = _query(approved)["code"][0]

    stolen = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "client_id": other_id,
            "redirect_uri": REDIRECT_URI,
            "code": code,
            "code_verifier": VERIFIER,
        },
    )

    assert stolen.status_code == 400, stolen.text
    assert stolen.json()["error"] == "invalid_grant"
