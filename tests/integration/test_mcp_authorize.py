"""T3 — the MCP authorization endpoint (`/oauth/authorize`) and its consent step (S9, S10, S13).

What is pinned here is the authorization-code *request* half of the flow: which requests are
refused, who is allowed to see a consent screen at all, what that screen says the user is
granting (S18), and what an approval and a denial put on the wire. The token half —
`/oauth/token`, PKCE verifier comparison and token issuance — is T4 and is not exercised here;
the store contract it will consume (single-use, short-lived code) is pinned at the store layer,
which is the only interface T4 gets.

Three properties carry the weight:

1. **Eligibility is decided before consent exists** (S10). A flag-off user, a `tecnico` and an
   inactive user never reach the consent screen. The refusal is a local page for the signed-in
   user, not a redirect to the client: nothing about the flag or the role reaches ChatGPT.
2. **Nothing is redirected to an unvalidated URI.** A `redirect_uri` that is not the configured
   client's exact value produces a local error page with no `Location` header — the whole point
   of validating first (RFC 6749 §4.1.2.1).
3. **The code is a server-side, single-use, hashed, fully bound artifact** — client, redirect
   URI, user, PKCE challenge and resource/audience — and the resource parameter is echoed
   (RFC 8707), not silently dropped.

Every URL in an assertion comes from settings set by the test, never from a literal default:
the production failure worth catching is a document or endpoint built from a constant while the
setting is ignored (the same discipline as `test_mcp_oauth.py`).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.models import User, UserRole
from app.services.users import hash_password

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"
REDIRECT_URI = "https://chatgpt.test/connector/oauth/callback"
RESOURCE = f"{PUBLIC_BASE_URL}/mcp"
SCOPE = "mcp:read"

AUTHORIZE_PATH = "/oauth/authorize"
METADATA_PATH = "/.well-known/oauth-authorization-server"

PASSWORD = "secreto-de-prueba"

# RFC 7636 appendix B: the verifier and the S256 challenge it hashes to. Real pair, so a
# change to the digest logic would break the fixture instead of silently accepting anything.
# The verifier itself is T4's input; here only the challenge has to be well-formed.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def _code_model():
    """The authorization-code model, imported inside the helper (see L16 of the task doc).

    T1 established the shape: `app.mcp.*` imports live inside helpers so that a unit that has
    not landed yet fails per test instead of breaking collection for the whole tier.
    """
    from app.models import McpAuthorizationCode

    return McpAuthorizationCode


def _codes_module():
    from app.mcp.oauth import codes

    return codes


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    """`get_settings` is `lru_cache`d; a test that points it somewhere must clear it back."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(monkeypatch) -> TestClient:
    """The app configured as the MCP authorization server, with no lifespan sweeps."""
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.setenv("MCP_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("MCP_CLIENT_REDIRECT_URI", REDIRECT_URI)
    # bcrypt's work factor is a cost, not a format; the suite does not pay for it.
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    return TestClient(create_app())


def _user(
    *,
    role: str = "operador",
    mcp_enabled: bool = True,
    active: bool = True,
) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"oauth-{uuid.uuid4().hex[:12]}",
            password_hash=hash_password(PASSWORD),
            role=UserRole(role),
            active=active,
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _set_active(user_id: int, active: bool) -> None:
    with SessionLocal() as session:
        session.get(User, user_id).active = active
        session.commit()


def _sign_in(client: TestClient, user_id: int) -> None:
    """Sign in through the panel's own login endpoint — the identity OAuth reuses (S10)."""
    with SessionLocal() as session:
        username = session.get(User, user_id).username
    response = client.post(
        "/panel/api/login",
        json={"username": username, "password": PASSWORD, "remember": True},
    )
    assert response.status_code == 200, response.text


def _params(**overrides: str | None) -> dict[str, str]:
    """A complete, valid authorization request; `None` drops a parameter."""
    params: dict[str, str | None] = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": "st-abc-123",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "scope": SCOPE,
    }
    params.update(overrides)
    return {key: value for key, value in params.items() if value is not None}


def _approve_form(**overrides: str | None) -> dict[str, str]:
    """The consent form body: every OAuth parameter echoed back plus the decision."""
    return {**_params(**overrides), "decision": "approve"}


def _consent_ready_client(monkeypatch, **user_kwargs) -> tuple[TestClient, int]:
    client = _client(monkeypatch)
    user_id = _user(**user_kwargs)
    _sign_in(client, user_id)
    return client, user_id


def _present(
    session,
    raw_code: str,
    *,
    client_id: str = CLIENT_ID,
    redirect_uri: str = REDIRECT_URI,
    now: "datetime | None" = None,
):
    """Present a code the way the token endpoint does: look it up, then spend it.

    Two calls on purpose (T14). The PKCE comparison that `tokens.py` runs between them is what
    keeps a badly-presented code redeemable, so the tests spell the order instead of hiding it
    behind a shorthand that would spend the code before comparing anything.
    """
    codes = _codes_module()
    row = codes.lookup(
        session, raw_code, client_id=client_id, redirect_uri=redirect_uri, now=now
    )
    if row is None:
        return None
    codes.mark_consumed(session, row, now=now)
    return row


def _stored_codes(user_id: int) -> list:
    code_model = _code_model()
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(code_model).where(code_model.user_id == user_id)
            ).all()
        )


def _code_count() -> int:
    code_model = _code_model()
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(code_model))


def _query(response) -> dict[str, list[str]]:
    return parse_qs(urlsplit(response.headers["location"]).query)


def _assert_consent_page(response) -> str:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html"), response.headers
    body = response.text
    # The approve/deny decision is a real form; nothing else is the consent screen.
    assert 'name="decision" value="approve"' in body
    assert 'name="decision" value="deny"' in body
    return body


def _assert_local_refusal(response, *, status: int, phrase: str) -> str:
    """A refusal rendered to the signed-in user: no redirect, so the client learns nothing."""
    assert response.status_code == status, response.text
    assert "location" not in {key.lower() for key in response.headers}
    body = response.text
    assert phrase in body, body
    # No consent screen was rendered.
    assert 'name="decision" value="approve"' not in body
    return body


# --- consent screen -------------------------------------------------------


def test_consent_screen_names_the_real_scope_and_granted_nothing_yet(monkeypatch):
    """S18/S10: the user approves the real scope, not a generic 'access to Lumat'."""
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    body = _assert_consent_page(response)
    # The three things the user actually grants (S18 + the S16 personal-memory decision).
    assert "Datos de negocio según tu rol" in body
    assert "Tus memorias personales" in body
    assert "Tus propios proyectos" in body
    # And the limits, so the screen cannot be read as more than it grants.
    assert "No se concede escritura" in body
    assert "operador" in body
    # Rendering the screen stores nothing: the code exists only after an approval.
    assert _stored_codes(user_id) == []


def test_matching_resource_is_echoed_on_the_consent_screen_and_in_the_redirect(monkeypatch):
    """RFC 8707: the bound resource is visible to the user and echoed to the client."""
    client, _ = _consent_ready_client(monkeypatch)

    consent = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)
    assert RESOURCE in _assert_consent_page(consent)

    approved = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)
    assert approved.status_code == 302, approved.text
    assert _query(approved)["resource"] == [RESOURCE]


# --- approval -------------------------------------------------------------


def test_approving_consent_redirects_with_a_bound_single_use_code(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)

    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith(REDIRECT_URI + "?"), location
    query = _query(response)
    assert query["state"] == ["st-abc-123"]
    # RFC 9207: `iss` on the successful response too, so the client can pin the issuer.
    assert query["iss"] == [ISSUER]
    assert query["resource"] == [RESOURCE]
    code = query["code"][0]
    # Unguessable, and not one of the parameters the client already knows.
    assert len(code) >= 43
    assert code not in {CLIENT_ID, CHALLENGE, RESOURCE, REDIRECT_URI}

    codes = _stored_codes(user_id)
    assert len(codes) == 1
    stored = codes[0]
    assert stored.client_id == CLIENT_ID
    assert stored.redirect_uri == REDIRECT_URI
    assert stored.code_challenge == CHALLENGE
    assert stored.code_challenge_method == "S256"
    assert stored.resource == RESOURCE
    assert stored.scope == SCOPE
    assert stored.consumed_at is None
    # The plaintext code is never stored, only its digest.
    assert stored.code_hash == _codes_module().hash_code(code)
    assert stored.code_hash != code
    with SessionLocal() as session:
        row = session.get(_code_model(), stored.id)
        assert code not in str(row.code_hash)


def test_authorization_code_is_single_use_and_expires(monkeypatch):
    """The store contract T4 consumes: one presentation, and a short lifetime."""
    codes = _codes_module()
    user_id = _user()

    with SessionLocal() as session:
        codes.issue(
            session,
            code="one-shot-code",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE,
            resource=RESOURCE,
            scope=SCOPE,
        )
        session.commit()

    with SessionLocal() as session:
        first = _present(
            session, "one-shot-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
        )
        assert first is not None
        assert first.resource == RESOURCE
        assert first.code_challenge == CHALLENGE
        session.commit()

    # A second presentation of the same code fails, and it fails after a commit — a
    # single-use guarantee that only holds inside one session is not one.
    with SessionLocal() as session:
        assert (
            _present(
                session, "one-shot-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
            )
            is None
        )
        session.commit()

    with SessionLocal() as session:
        codes.issue(
            session,
            code="expired-code",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE,
            resource=RESOURCE,
            scope=SCOPE,
            now=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.commit()

    with SessionLocal() as session:
        assert (
            _present(
                session, "expired-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
            )
            is None
        )
        session.commit()


def test_code_is_bound_to_its_client_and_redirect_uri(monkeypatch):
    """A code presented by another client, or for another redirect, is refused."""
    codes = _codes_module()
    user_id = _user()

    with SessionLocal() as session:
        codes.issue(
            session,
            code="bound-code",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE,
            resource=RESOURCE,
            scope=SCOPE,
        )
        session.commit()

    with SessionLocal() as session:
        assert (
            _present(
                session, "bound-code", client_id="another-client", redirect_uri=REDIRECT_URI
            )
            is None
        )
        assert (
            _present(
                session,
                "bound-code",
                client_id=CLIENT_ID,
                redirect_uri="https://chatgpt.test/other/callback",
            )
            is None
        )
        session.commit()

    # Neither refusal burned the code for the client it was issued to.
    with SessionLocal() as session:
        assert (
            _present(
                session, "bound-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
            )
            is not None
        )
        session.commit()


# --- denial ---------------------------------------------------------------


def test_denying_consent_redirects_with_access_denied_and_stores_no_code(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.post(
        AUTHORIZE_PATH, data={**_params(), "decision": "deny"}, follow_redirects=False
    )

    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(REDIRECT_URI + "?"), response.headers
    query = _query(response)
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["st-abc-123"]
    assert query["iss"] == [ISSUER]
    assert "code" not in query
    assert _stored_codes(user_id) == []


# --- eligibility before consent (S10, S13) --------------------------------


def test_refuses_before_consent_when_the_admin_flag_is_off(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch, mcp_enabled=False)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    _assert_local_refusal(
        response, status=403, phrase="El acceso MCP no está habilitado para tu usuario"
    )
    assert _stored_codes(user_id) == []


def test_refuses_before_consent_for_a_tecnico(monkeypatch):
    """S13: `tecnico` never authorizes MCP, not even with the flag on."""
    client, user_id = _consent_ready_client(monkeypatch, role="tecnico", mcp_enabled=True)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    _assert_local_refusal(
        response, status=403, phrase="Tu rol no puede autorizar el acceso MCP"
    )
    assert _stored_codes(user_id) == []


def test_a_user_deactivated_mid_flow_is_refused_and_mints_no_code(monkeypatch):
    """An already-signed-in session that loses eligibility gets no code (S10, S13, S14).

    The control is the point: the same request rendered a consent screen one line above, so the
    refusal below is caused by the deactivation and not by a request this endpoint always
    rejects. Two layers hold (the panel session stops resolving an inactive user, and the
    eligibility predicate refuses it) and neither of them — nor a future one — may mint a code.
    """
    client, user_id = _consent_ready_client(monkeypatch)
    _assert_consent_page(client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False))

    _set_active(user_id, False)

    response = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)

    assert response.status_code in {303, 403}, response.text
    location = response.headers.get("location")
    if location is not None:
        # The login hop is the only redirect allowed: never the client's callback.
        assert location.startswith("/panel/login"), location
    assert 'name="decision" value="approve"' not in response.text
    assert _stored_codes(user_id) == []


def test_the_flag_is_rechecked_when_the_consent_form_arrives(monkeypatch):
    """An admin turning the flag off between screen and form wins: no code is issued."""
    client, user_id = _consent_ready_client(monkeypatch)
    _assert_consent_page(client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False))

    with SessionLocal() as session:
        session.get(User, user_id).mcp_enabled = False
        session.commit()

    response = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)

    _assert_local_refusal(
        response, status=403, phrase="El acceso MCP no está habilitado para tu usuario"
    )
    assert _stored_codes(user_id) == []


# --- authentication reuses the panel login --------------------------------


def test_the_consent_form_may_redirect_to_the_clients_origin(monkeypatch):
    """Chrome applies `form-action` to the *redirects* of a form submission.

    With `form-action 'self'` the approval POST arrived here and the browser then refused to
    follow our `302` to the client's callback: the page stayed, nothing loaded, and the client
    never received a code. The screen therefore allows the exact client origin it will redirect
    to — and only that one.
    """
    client, _ = _consent_ready_client(monkeypatch)

    consent = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    csp = consent.headers["content-security-policy"]
    assert "form-action 'self' https://chatgpt.test" in csp, csp
    assert "default-src 'none'" in csp


def test_without_a_panel_session_it_sends_the_user_to_the_panel_login(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert response.status_code == 303, response.text
    location = urlsplit(response.headers["location"])
    assert location.path == "/panel/login"
    next_path = parse_qs(location.query)["next"][0]
    # Exact, not "starts with": `next` must be the request itself, or the panel gate resumes an
    # authorize URL that lost a parameter and the connector flow breaks on the way back.
    assert next_path == f"{AUTHORIZE_PATH}?{urlencode(_params())}"
    assert 'name="decision" value="approve"' not in response.text
    assert _stored_codes(user_id) == []


def test_without_a_panel_session_a_consent_post_resumes_with_its_parameters(monkeypatch):
    """The consent form carries the OAuth parameters in its body, not in the query string.

    `next` used to be rebuilt from `request.url.query`, which the POST does not have: the login
    hop then resumed a bare `/oauth/authorize` and the flow the user was approving ended in a
    400. The parameters come from the request items, so both verbs round-trip the same way.
    """
    client = _client(monkeypatch)
    user_id = _user()

    response = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)

    assert response.status_code == 303, response.text
    location = urlsplit(response.headers["location"])
    assert location.path == "/panel/login"
    resumed = urlsplit(parse_qs(location.query)["next"][0])
    assert resumed.path == AUTHORIZE_PATH
    # Every parameter survives the login hop, and the decision does not: after signing in the
    # user sees the screen again and decides then.
    assert parse_qs(resumed.query) == {key: [value] for key, value in _params().items()}
    assert _stored_codes(user_id) == []


# --- rejected requests ----------------------------------------------------


def test_a_redirect_uri_that_is_not_the_configured_one_is_refused_locally(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch)
    attacker = "https://attacker.test/collect"

    response = client.get(
        AUTHORIZE_PATH, params=_params(redirect_uri=attacker), follow_redirects=False
    )

    assert response.status_code == 400, response.text
    # The refusal is ours, not a redirect: an unvalidated URI never becomes a Location.
    assert "location" not in {key.lower() for key in response.headers}
    assert 'name="decision" value="approve"' not in response.text
    assert _stored_codes(user_id) == []


def test_an_unknown_client_id_is_refused_locally(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(
        AUTHORIZE_PATH, params=_params(client_id="not-our-client"), follow_redirects=False
    )

    assert response.status_code == 400, response.text
    assert "location" not in {key.lower() for key in response.headers}
    assert _stored_codes(user_id) == []


def test_code_challenge_method_plain_is_refused(monkeypatch):
    """S9: S256 only. `plain` is an RFC 7636 method we do not offer."""
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(
        AUTHORIZE_PATH,
        params=_params(code_challenge_method="plain"),
        follow_redirects=False,
    )

    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(REDIRECT_URI + "?"), response.headers
    query = _query(response)
    assert query["error"] == ["invalid_request"]
    assert query["state"] == ["st-abc-123"]
    assert query["iss"] == [ISSUER]
    assert "code" not in query
    assert _stored_codes(user_id) == []


def test_missing_pkce_is_refused(monkeypatch):
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(
        AUTHORIZE_PATH,
        params=_params(code_challenge=None, code_challenge_method=None),
        follow_redirects=False,
    )

    assert response.status_code == 302, response.text
    query = _query(response)
    assert query["error"] == ["invalid_request"]
    assert query["state"] == ["st-abc-123"]
    # RFC 9207: `iss` on error responses too, not only on the success one.
    assert query["iss"] == [ISSUER]
    assert "code" not in query
    assert _stored_codes(user_id) == []


def test_a_tampered_consent_form_is_revalidated_before_it_can_issue_a_code(monkeypatch):
    """The form is a request, not an approval token: the redirect URI is checked again."""
    client, user_id = _consent_ready_client(monkeypatch)
    _assert_consent_page(client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False))

    response = client.post(
        AUTHORIZE_PATH,
        data=_approve_form(redirect_uri="https://attacker.test/collect"),
        follow_redirects=False,
    )

    assert response.status_code == 400, response.text
    assert "location" not in {key.lower() for key in response.headers}
    assert _stored_codes(user_id) == []


def test_a_resource_that_is_not_this_server_is_refused(monkeypatch):
    """RFC 8707: a token must never be minted for someone else's resource."""
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(
        AUTHORIZE_PATH,
        params=_params(resource="https://other-resource.test/mcp"),
        follow_redirects=False,
    )

    assert response.status_code == 302, response.text
    query = _query(response)
    assert query["error"] == ["invalid_target"]
    assert query["state"] == ["st-abc-123"]
    assert query["iss"] == [ISSUER]
    assert "code" not in query
    assert _stored_codes(user_id) == []


def test_absent_resource_defaults_to_this_server(monkeypatch):
    """A client that predates RFC 8707 still gets a token bound to this resource."""
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.post(
        AUTHORIZE_PATH, data=_approve_form(resource=None), follow_redirects=False
    )

    assert response.status_code == 302, response.text
    codes = _stored_codes(user_id)
    assert len(codes) == 1
    assert codes[0].resource == RESOURCE


def test_an_unconfigured_client_fails_closed(monkeypatch):
    """Without a registered client there is nothing to authorize; the answer is local."""
    monkeypatch.delenv("MCP_CLIENT_ID", raising=False)
    monkeypatch.delenv("MCP_CLIENT_REDIRECT_URI", raising=False)
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    client = TestClient(create_app())
    user_id = _user()
    _sign_in(client, user_id)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert response.status_code == 503, response.text
    assert "location" not in {key.lower() for key in response.headers}
    assert _stored_codes(user_id) == []


# --- discovery and endpoint agree -----------------------------------------


def test_metadata_advertises_the_endpoint_that_actually_answers(monkeypatch):
    """No constant drift: the URL the AS publishes is the URL that routes."""
    client = _client(monkeypatch)

    document = client.get(METADATA_PATH).json()

    assert document["authorization_endpoint"] == f"{ISSUER}{AUTHORIZE_PATH}"
    path = urlsplit(document["authorization_endpoint"]).path
    response = client.get(path, params=_params(), follow_redirects=False)
    # The route exists and answers with the login hop (nobody is signed in here).
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/panel/login")
