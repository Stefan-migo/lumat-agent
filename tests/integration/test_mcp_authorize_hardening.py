"""T3 hardening — the adversarial cases around `/oauth/authorize` (S9, S10, S13, S14).

`test_mcp_authorize.py` pins the flow. This file pins the *attacks* on it, one property at a
time, because each of these is a way the happy path stays green while the boundary rots:

1. **A redirect URI that is not the registered one never becomes a `Location`** — on both
   verbs, for every shape a near-miss takes (suffix, query, fragment, host case, userinfo,
   another scheme, absent). The refusal is ours, so the page must also not echo what it was
   sent: no attacker URI, no `state`, no challenge, no traceback.
2. **Error redirects are pinned** to the exact registered URI and carry `error`, the echoed
   `state`, the RFC 9207 `iss` and no `code` — an error is not a licence to widen the scope or
   the audience, and it is not a place to leak a code.
3. **Expiry is compared at presentation time**, on the exact boundary, not with a slack
   inequality that a twelve-hour code would also pass.
4. **A foreign presentation never burns a code** — otherwise anyone who sees a code can
   invalidate the legitimate exchange.
5. **The consent form is a request, not an approval token**: tampering with any parameter it
   carries mints zero codes.
6. **A repeated parameter is refused locally** (RFC 6749 §3.1), never redirected.
7. **A forged remember cookie is deleted, never echoed back** on the login hop.
8. **The eligibility refusal page echoes nothing** of the request it refused.

Helpers are local rather than imported from the sibling module because `tests/` is not a
package (`tests/integration/__init__.py` exists, `tests/__init__.py` does not), so a cross-test
import would depend on rootdir accident.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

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
PASSWORD = "secreto-de-prueba"

# A well-formed S256 challenge that doubles as a canary: it is long enough to satisfy the
# PKCE pattern (`^[a-zA-Z0-9\-_]{43,128}$`), so a request carrying it is otherwise valid, and
# distinctive enough that finding it in a refusal body means we echoed the request.
CHALLENGE_CANARY = "canarycanarycanarycanarycanarycanarycanary1234"
# `state` has no pattern, only meaning: finding it in a local page means we echoed the request.
STATE_CANARY = "STATE-CANARY-9f3a1c"

# Every non-registered redirect URI shape a client (or an attacker) can send. `None` is the
# absent parameter: refused too, so the code never depends on the registered-default branch
# (RFC 6749 §3.1.2 makes the parameter optional when one URI is registered; RFC 9700 §2.1
# recommends requiring it, and only then can the authorization request and the token exchange
# never disagree about which redirect URI the code is bound to).
HOSTILE_REDIRECT_URIS: list[str | None] = [
    "https://attacker.test/collect",
    REDIRECT_URI + "/",
    REDIRECT_URI + "?x=1",
    REDIRECT_URI + "#f",
    "https://ChatGPT.test/connector/oauth/callback",
    "https://user:pw@chatgpt.test/connector/oauth/callback",
    "javascript:alert(1)",
    None,
]


def _code_model():
    from app.models import McpAuthorizationCode

    return McpAuthorizationCode


def _codes_module():
    from app.mcp.oauth import codes

    return codes


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(monkeypatch) -> TestClient:
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.setenv("MCP_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("MCP_CLIENT_REDIRECT_URI", REDIRECT_URI)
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
            username=f"oauth-hard-{uuid.uuid4().hex[:12]}",
            password_hash=hash_password(PASSWORD),
            role=UserRole(role),
            active=active,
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


def _params(**overrides: str | None) -> dict[str, str]:
    params: dict[str, str | None] = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": STATE_CANARY,
        "code_challenge": CHALLENGE_CANARY,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "scope": SCOPE,
    }
    params.update(overrides)
    return {key: value for key, value in params.items() if value is not None}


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
            session.scalars(select(code_model).where(code_model.user_id == user_id)).all()
        )


def _query(response) -> dict[str, list[str]]:
    return parse_qs(urlsplit(response.headers["location"]).query)


def _has_location(response) -> bool:
    return "location" in {key.lower() for key in response.headers}


def _assert_no_echo(body: str, *needles: str | None) -> None:
    """A refusal page is ours: it must not repeat what it was sent, nor a stack trace."""
    for needle in needles:
        if not needle:
            continue
        assert needle not in body, f"{needle!r} leaked into the refusal page"
    assert "Traceback" not in body
    assert 'File "' not in body


def _assert_consent_page(response) -> str:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html"), response.headers
    body = response.text
    assert 'name="decision" value="approve"' in body
    return body


# --- 1. an unregistered redirect URI is never a Location -------------------


@pytest.mark.parametrize(
    "redirect_uri",
    HOSTILE_REDIRECT_URIS,
    ids=[
        "other-origin",
        "trailing-slash",
        "extra-query",
        "fragment",
        "host-case",
        "userinfo",
        "another-scheme",
        "absent",
    ],
)
def test_an_unregistered_redirect_uri_never_becomes_a_location(monkeypatch, redirect_uri):
    """Both verbs, both refusal kinds: no redirect, no code, and no echo of the request."""
    client, user_id = _consent_ready_client(monkeypatch)
    params = _params(redirect_uri=redirect_uri)

    get_response = client.get(AUTHORIZE_PATH, params=params, follow_redirects=False)
    post_response = client.post(
        AUTHORIZE_PATH, data={**params, "decision": "deny"}, follow_redirects=False
    )

    for response in (get_response, post_response):
        assert response.status_code in {400, 503}, (response.status_code, response.text)
        assert not _has_location(response), response.headers
        assert 'name="decision" value="approve"' not in response.text
        _assert_no_echo(
            response.text, redirect_uri, STATE_CANARY, CHALLENGE_CANARY, CLIENT_ID
        )

    assert _stored_codes(user_id) == []


# --- 2. an error redirect is pinned to the registered URI ------------------


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"scope": "evil:write"}, "invalid_scope"),
        ({"resource": "https://other.test/mcp"}, "invalid_target"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
    ],
    ids=["scope", "resource", "pkce-method"],
)
def test_an_error_redirect_is_pinned_to_the_registered_uri(
    monkeypatch, overrides, expected_error
):
    """The error goes to us-as-client, with the protocol's fields, and never a code."""
    client, user_id = _consent_ready_client(monkeypatch)

    response = client.get(AUTHORIZE_PATH, params=_params(**overrides), follow_redirects=False)

    assert response.status_code == 302, response.text
    location = response.headers["location"]
    registered = urlsplit(REDIRECT_URI)
    actual = urlsplit(location)
    assert (actual.scheme, actual.netloc, actual.path) == (
        registered.scheme,
        registered.netloc,
        registered.path,
    ), location
    assert location.startswith(REDIRECT_URI + "?"), location

    query = _query(response)
    assert query["error"] == [expected_error]
    assert query["state"] == [STATE_CANARY]
    assert query["iss"] == [ISSUER]
    assert "code" not in query
    assert _stored_codes(user_id) == []


# --- 3. expiry is compared at presentation time ---------------------------


def test_a_code_is_accepted_one_second_before_expiry_and_refused_at_it(monkeypatch):
    codes = _codes_module()
    user_id = _user()
    issued_at = datetime.now(timezone.utc) - timedelta(minutes=1)

    with SessionLocal() as session:
        row = codes.issue(
            session,
            code="accepted-before-expiry",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE_CANARY,
            resource=RESOURCE,
            scope=SCOPE,
            now=issued_at,
        )
        expires_at = row.expires_at
        session.commit()

    with SessionLocal() as session:
        accepted = _present(
            session,
            "accepted-before-expiry",
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            now=expires_at - timedelta(seconds=1),
        )
        assert accepted is not None
        session.commit()

    with SessionLocal() as session:
        codes.issue(
            session,
            code="refused-at-expiry",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE_CANARY,
            resource=RESOURCE,
            scope=SCOPE,
            now=issued_at,
        )
        session.commit()

    with SessionLocal() as session:
        assert (
            _present(
                session,
                "refused-at-expiry",
                client_id=CLIENT_ID,
                redirect_uri=REDIRECT_URI,
                now=expires_at,
            )
            is None
        )
        session.commit()

    # The refused presentation did not mark the row as consumed either: it is expired, not spent.
    with SessionLocal() as session:
        row = session.scalar(
            select(_code_model()).where(
                _code_model().code_hash == codes.hash_code("refused-at-expiry")
            )
        )
        assert row.consumed_at is None


# --- 4. a foreign presentation never burns the code ------------------------


def test_a_foreign_presentation_never_burns_the_legitimate_code(monkeypatch):
    codes = _codes_module()
    user_id = _user()

    with SessionLocal() as session:
        row = codes.issue(
            session,
            code="legitimate-code",
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE_CANARY,
            resource=RESOURCE,
            scope=SCOPE,
        )
        code_id = row.id
        session.commit()

    with SessionLocal() as session:
        assert (
            _present(
                session,
                "legitimate-code",
                client_id="another-client",
                redirect_uri=REDIRECT_URI,
            )
            is None
        )
        assert (
            _present(
                session,
                "legitimate-code",
                client_id=CLIENT_ID,
                redirect_uri=REDIRECT_URI + "/",
            )
            is None
        )
        session.commit()

    with SessionLocal() as session:
        row = session.get(_code_model(), code_id)
        session.refresh(row)
        assert row.consumed_at is None, "a foreign presentation burned the code"

    with SessionLocal() as session:
        assert (
            _present(
                session, "legitimate-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
            )
            is not None
        )
        session.commit()

    # And now it is spent: the guarantee survives the successful exchange.
    with SessionLocal() as session:
        assert (
            _present(
                session, "legitimate-code", client_id=CLIENT_ID, redirect_uri=REDIRECT_URI
            )
            is None
        )
        session.commit()


# --- 5. the consent form is a request, not an approval token --------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"redirect_uri": "https://attacker.test/collect"},
        {"client_id": "another-client"},
        {"code_challenge_method": "plain"},
        {"code_challenge": None, "code_challenge_method": None},
        {"resource": "https://other.test/mcp"},
        {"scope": "evil:write"},
        {"response_type": "token"},
    ],
    ids=[
        "redirect-uri",
        "client-id",
        "pkce-method",
        "missing-pkce",
        "foreign-resource",
        "wider-scope",
        "wrong-response-type",
    ],
)
def test_a_tampered_consent_form_mints_no_code(monkeypatch, overrides):
    """Every parameter the form carries is re-validated; a tampered one yields no code."""
    client, user_id = _consent_ready_client(monkeypatch)
    _assert_consent_page(
        client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)
    )

    tampered = {**_params(**overrides), "decision": "approve"}
    response = client.post(AUTHORIZE_PATH, data=tampered, follow_redirects=False)

    assert _stored_codes(user_id) == []
    if _has_location(response):
        query = _query(response)
        assert "error" in query, response.headers
        assert "code" not in query
        assert response.headers["location"].startswith(REDIRECT_URI + "?"), response.headers
    else:
        assert response.status_code in {400, 403}, response.text
        assert 'name="decision" value="approve"' not in response.text


# --- 6. a repeated parameter is refused locally ---------------------------


def test_a_repeated_redirect_uri_is_refused_locally(monkeypatch):
    """RFC 6749 §3.1: request parameters are not repeated, and the ambiguity is not redirected.

    Both values are the registered URI on purpose. A repeated `redirect_uri` whose every value
    is valid can only be refused by the repeat rule itself, so this case cannot pass by way of
    the exact-match check (which is how an earlier version of this test was satisfied while
    proving nothing).
    """
    client, user_id = _consent_ready_client(monkeypatch)
    items = list(_params().items()) + [("redirect_uri", REDIRECT_URI)]

    response = client.get(AUTHORIZE_PATH, params=items, follow_redirects=False)

    assert response.status_code == 400, response.text
    assert not _has_location(response), response.headers
    assert 'name="decision" value="approve"' not in response.text
    assert _stored_codes(user_id) == []


# --- 7. a forged remember cookie is deleted, never echoed -----------------


def test_a_forged_remember_cookie_is_deleted_and_never_echoed(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    forged = "forged-remember-token-that-was-never-issued"
    client.cookies.set("lumat_remember", forged)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/panel/login"), response.headers
    set_cookies = [
        value for key, value in response.headers.multi_items() if key.lower() == "set-cookie"
    ]
    remember_headers = [value for value in set_cookies if value.startswith("lumat_remember=")]
    # It was sent (otherwise the deletion would not be here) and it is cleared, not returned.
    assert remember_headers, set_cookies
    for header in remember_headers:
        assert forged not in header
        # An expired empty value is how a cookie is cleared; the quoted form is equivalent.
        assert header.split(";")[0] in {"lumat_remember=", 'lumat_remember=""'}, header
    assert 'name="decision" value="approve"' not in response.text
    assert _stored_codes(user_id) == []


# --- 8. the eligibility refusal page echoes nothing ----------------------


@pytest.mark.parametrize(
    ("user_kwargs", "phrase"),
    [
        (
            {"mcp_enabled": False},
            "El acceso MCP no está habilitado para tu usuario",
        ),
        (
            {"role": "tecnico", "mcp_enabled": True},
            "Tu rol no puede autorizar el acceso MCP",
        ),
    ],
    ids=["flag-off", "tecnico"],
)
def test_the_refusal_page_does_not_echo_the_request(monkeypatch, user_kwargs, phrase):
    client, user_id = _consent_ready_client(monkeypatch, **user_kwargs)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert response.status_code == 403, response.text
    assert not _has_location(response), response.headers
    body = response.text
    assert phrase in body
    _assert_no_echo(body, STATE_CANARY, CHALLENGE_CANARY, REDIRECT_URI, CLIENT_ID, RESOURCE)
    assert 'name="decision" value="approve"' not in body
    assert _stored_codes(user_id) == []
