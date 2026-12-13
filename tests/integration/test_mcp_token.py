"""T4 — the MCP token endpoint (`/oauth/token`): code exchange and refresh rotation (S6, S7, S14).

The authorization half of the flow is `test_mcp_authorize.py`; this file is the half that turns
a code into credentials. Three properties carry the weight, and each has a test that would fail
if its code were deleted:

1. **The PKCE verifier is compared before the code is spent.** A code stolen and presented with
   the right client and the right redirect URI but the wrong verifier must not be able to burn
   the legitimate client's exchange — denial of service against the user who is mid-flow is the
   whole reason the order is pinned here (task doc T4; L22 records the finding that the original
   shorthand marked first, and T14 removed that shortcut entirely).
2. **Every binding on the code is re-checked at the exchange**: client, exact redirect URI, the
   RFC 8707 resource, expiry and single use. Eligibility is re-checked too (S14): losing the
   admin flag, the role or the account between consent and exchange yields no credentials.
3. **A refusal that revokes is committed** (S14, L20). Reuse of a rotated refresh token revokes
   the whole connection; the session factory runs with `autoflush=False`, so the assertion is
   made from a *new* session after the request returned — a refusal whose revocation was only
   staged would read as `revoked_at IS NULL` there.

Nothing here asserts a token's role, scope list or permissions (S7, S12): a credential that
declared permissions would be a second ceiling. `scope` is the single OAuth scope of v1.
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.models import McpConnection, McpCredential, User, UserRole
from app.services import mcp_connections
from app.services.users import hash_password

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"
REDIRECT_URI = "https://chatgpt.test/connector/oauth/callback"
RESOURCE = f"{PUBLIC_BASE_URL}/mcp"
SCOPE = "mcp:read"

TOKEN_PATH = "/oauth/token"

PASSWORD = "secreto-de-prueba"

# RFC 7636 appendix B: a real verifier and the S256 challenge it hashes to. A change to the
# digest comparison (or a `plain` comparison sneaking in) breaks the fixture, not the test.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
WRONG_VERIFIER = "a" * 43 + "-wrong"


def _codes_module():
    """The code store, imported inside the helper (L16: `app.mcp.*` imports stay per test)."""
    from app.mcp.oauth import codes

    return codes


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    """`get_settings` is `lru_cache`d; a test that points it somewhere must clear it back."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(monkeypatch) -> TestClient:
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.setenv("MCP_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("MCP_CLIENT_REDIRECT_URI", REDIRECT_URI)
    # bcrypt's work factor is a cost, not a format; the suite does not pay for it.
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    return TestClient(create_app())


def _user(*, role: str = "operador", mcp_enabled: bool = True, active: bool = True) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"token-{uuid.uuid4().hex[:12]}",
            password_hash=hash_password(PASSWORD),
            role=UserRole(role),
            active=active,
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _update_user(user_id: int, **values) -> None:
    with SessionLocal() as session:
        user = session.get(User, user_id)
        for key, value in values.items():
            setattr(user, key, value)
        session.commit()


def _issue_code(
    user_id: int,
    *,
    code: str = "code-under-test-0123456789",
    client_id: str = CLIENT_ID,
    redirect_uri: str = REDIRECT_URI,
    challenge: str = CHALLENGE,
    resource: str = RESOURCE,
    scope: str | None = SCOPE,
    now: datetime | None = None,
) -> str:
    """Store a code exactly as `/oauth/authorize` does when the user approves (T3)."""
    codes = _codes_module()
    with SessionLocal() as session:
        codes.issue(
            session,
            code=code,
            user_id=user_id,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            resource=resource,
            scope=scope,
            now=now,
        )
        session.commit()
    return code


def _stored_code(raw_code: str):
    """The code row as the database has it now — a new session, so only committed state."""
    codes = _codes_module()
    with SessionLocal() as session:
        row = session.scalar(
            select(_code_model()).where(_code_model().code_hash == codes.hash_code(raw_code))
        )
        assert row is not None, "the fixture code should exist"
        session.expunge(row)
        return row


def _code_model():
    from app.models import McpAuthorizationCode

    return McpAuthorizationCode


def _exchange(client: TestClient, **overrides):
    """POST the authorization_code grant; a `None` value drops that parameter."""
    data = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": VERIFIER,
        "resource": RESOURCE,
    }
    data.update(overrides)
    return client.post(
        TOKEN_PATH,
        data={key: value for key, value in data.items() if value is not None},
    )


def _refresh(client: TestClient, refresh_token, **overrides):
    data = {
        "grant_type": "refresh_token",
        "client_id": CLIENT_ID,
        "refresh_token": refresh_token,
    }
    data.update(overrides)
    return client.post(
        TOKEN_PATH,
        data={key: value for key, value in data.items() if value is not None},
    )


def _issue_pair(client: TestClient, user_id: int, *, code: str = "code-for-refresh-0123") -> dict:
    """A real credential pair, obtained the way a client obtains one."""
    _issue_code(user_id, code=code)
    response = _exchange(client, code=code)
    assert response.status_code == 200, response.text
    return response.json()


def _live_connections(user_id: int) -> list[McpConnection]:
    with SessionLocal() as session:
        rows = list(
            session.scalars(
                select(McpConnection).where(
                    McpConnection.user_id == user_id,
                    McpConnection.revoked_at.is_(None),
                )
            ).all()
        )
        for row in rows:
            session.expunge(row)
        return rows


def _connection_count(user_id: int) -> int:
    with SessionLocal() as session:
        return session.scalar(
            select(func.count())
            .select_from(McpConnection)
            .where(McpConnection.user_id == user_id)
        )


def _assert_error(response, error: str, *, status: int = 400) -> str:
    """The RFC 6749 §5.2 shape, with the no-store headers and no token material in it."""
    assert response.status_code == status, response.text
    body = response.json()
    assert body["error"] == error, body
    assert set(body) <= {"error", "error_description"}, body
    assert "access_token" not in body
    assert "refresh_token" not in body
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    return body.get("error_description", "")


def _assert_no_store(response) -> None:
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


# --- the exchange that works ---------------------------------------------


def test_the_code_exchange_issues_a_bearer_pair_and_spends_the_code(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code)

    assert response.status_code == 200, response.text
    _assert_no_store(response)
    body = response.json()
    # The five members RFC 6749 §5.1 requires, plus the RFC 8707 resource echo (S9).
    assert set(body) == {
        "access_token",
        "token_type",
        "expires_in",
        "refresh_token",
        "scope",
        "resource",
    }, body
    assert body["token_type"] == "Bearer"
    # S14: minutes, not hours — the exact value the service issues, not "less than an hour".
    assert body["expires_in"] == 900
    assert body["scope"] == SCOPE
    assert body["resource"] == RESOURCE
    assert body["access_token"] and body["refresh_token"]
    assert body["access_token"] != body["refresh_token"]
    assert body["access_token"] not in {code, VERIFIER}

    # The code is spent, and only after the exchange succeeded.
    stored = _stored_code(code)
    assert stored.consumed_at is not None

    # The credentials are usable by the resource server, and the connection is the legacy
    # `default` namespace (S18): no project, never an invented one.
    connections = _live_connections(user_id)
    assert len(connections) == 1
    connection = connections[0]
    assert connection.user_id == user_id
    assert connection.client_id == CLIENT_ID
    assert connection.client_name == "ChatGPT"
    assert connection.project_id is None

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, body["access_token"]) is not None
        session.commit()

    # Only digests are stored: the plaintext credentials exist in the response and nowhere else.
    with SessionLocal() as session:
        credentials = session.scalars(
            select(McpCredential).where(McpCredential.connection_id == connection.id)
        ).all()
        assert {row.kind for row in credentials} == {"access", "refresh"}
        hashes = {row.token_hash for row in credentials}
        assert body["access_token"] not in hashes
        assert body["refresh_token"] not in hashes


def test_a_wrong_verifier_is_refused_and_the_code_stays_redeemable(monkeypatch):
    """The order that matters: compare the verifier, then spend the code (T4, L22).

    If the code were marked consumed before the comparison, the attacker's failed attempt
    would deny the legitimate exchange — the refusal itself would be the damage.
    """
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    refused = _exchange(client, code=code, code_verifier=WRONG_VERIFIER)

    _assert_error(refused, "invalid_grant")
    assert _stored_code(code).consumed_at is None
    assert _connection_count(user_id) == 0

    # Still redeemable by the client that holds the verifier.
    accepted = _exchange(client, code=code)
    assert accepted.status_code == 200, accepted.text
    assert _stored_code(code).consumed_at is not None
    assert _connection_count(user_id) == 1


def test_a_used_code_cannot_be_presented_again(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)
    first = _exchange(client, code=code)
    assert first.status_code == 200, first.text

    second = _exchange(client, code=code)

    _assert_error(second, "invalid_grant")
    # The single-use guarantee did not cost the first exchange its credentials, and it created
    # no second connection (a reissue would supersede and revoke the first).
    connections = _live_connections(user_id)
    assert len(connections) == 1
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, first.json()["access_token"]) is not None
        session.commit()


def test_an_expired_code_is_refused(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id, now=datetime.now(timezone.utc) - timedelta(hours=1))

    response = _exchange(client, code=code)

    _assert_error(response, "invalid_grant")
    assert _connection_count(user_id) == 0


def test_a_code_bound_to_another_client_is_refused(monkeypatch):
    """The code is bound to its client: ours presenting someone else's code gets nothing."""
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id, client_id="a-different-registered-client")

    response = _exchange(client, code=code)

    _assert_error(response, "invalid_grant")
    # A foreign presentation never spends the code it guessed.
    assert _stored_code(code).consumed_at is None


def test_an_unregistered_client_id_is_refused(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code, client_id="not-our-client")

    _assert_error(response, "invalid_client")
    assert _stored_code(code).consumed_at is None
    assert _connection_count(user_id) == 0


def test_a_missing_client_id_is_a_malformed_request(monkeypatch):
    client = _client(monkeypatch)
    code = _issue_code(_user())

    response = _exchange(client, code=code, client_id=None)

    _assert_error(response, "invalid_request")
    assert _stored_code(code).consumed_at is None


def test_an_unconfigured_client_fails_closed(monkeypatch):
    """No registered client means nothing can be exchanged, not "any client wins"."""
    monkeypatch.delenv("MCP_CLIENT_ID", raising=False)
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    client = TestClient(create_app())
    code = _issue_code(_user())

    response = _exchange(client, code=code, client_id="anything")

    _assert_error(response, "invalid_client")
    assert _stored_code(code).consumed_at is None


def test_a_redirect_uri_with_a_trailing_slash_is_refused(monkeypatch):
    """Exact equality, not a prefix: the redirect is a binding, not a family of URLs."""
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code, redirect_uri=REDIRECT_URI + "/")

    _assert_error(response, "invalid_grant")
    assert _stored_code(code).consumed_at is None
    assert _connection_count(user_id) == 0


def test_a_resource_that_is_not_the_one_bound_to_the_code_is_refused(monkeypatch):
    """RFC 8707: a token must never be minted for a resource the code was not bound to."""
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code, resource="https://other-resource.test/mcp")

    _assert_error(response, "invalid_grant")
    assert _stored_code(code).consumed_at is None
    assert _connection_count(user_id) == 0


# `resource` is deliberately absent from this list: RFC 8707 makes it optional at the token
# endpoint and `/oauth/authorize` already accepts its absence, so an exchange without it uses
# the binding stored on the code. That branch is pinned by
# `tests/integration/test_mcp_closure_seams.py::test_an_exchange_without_resource_uses_the_binding_stored_on_the_code`,
# which substitutes for the case this parametrization used to carry; the parameter is no longer
# missing-and-refused, it is optional-and-bound.
@pytest.mark.parametrize("missing", ["code", "redirect_uri", "code_verifier"])
def test_a_missing_required_parameter_is_an_invalid_request(monkeypatch, missing):
    client = _client(monkeypatch)
    code = _issue_code(_user())
    overrides: dict[str, str | None] = {"code": code}
    overrides[missing] = None

    response = _exchange(client, **overrides)

    _assert_error(response, "invalid_request")
    assert _stored_code(code).consumed_at is None


@pytest.mark.parametrize("grant_type", ["password", "client_credentials", "implicit", "", None])
def test_an_unsupported_grant_type_is_refused(monkeypatch, grant_type):
    """RFC 6749 §5.2: a grant we do not offer is `unsupported_grant_type`, not a 500."""
    client = _client(monkeypatch)

    response = _exchange(client, code="irrelevant", grant_type=grant_type)

    _assert_error(
        response,
        "invalid_request" if not grant_type else "unsupported_grant_type",
    )


@pytest.mark.parametrize(
    "loss",
    [
        {"mcp_enabled": False},
        {"role": UserRole.TECNICO},
        {"active": False},
    ],
    ids=["flag-off", "role-not-eligible", "deactivated"],
)
def test_eligibility_is_rechecked_at_the_exchange(monkeypatch, loss):
    """S14: the consent was not a licence. Losing eligibility before the exchange wins."""
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    _update_user(user_id, **loss)

    response = _exchange(client, code=code)

    _assert_error(response, "invalid_grant")
    assert _connection_count(user_id) == 0


# --- refresh rotation (S14) ----------------------------------------------


def test_refresh_rotation_returns_a_new_pair_and_revokes_the_old_refresh(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    first = _issue_pair(client, user_id)

    response = _refresh(client, first["refresh_token"])

    assert response.status_code == 200, response.text
    _assert_no_store(response)
    second = response.json()
    assert set(second) == {
        "access_token",
        "token_type",
        "expires_in",
        "refresh_token",
        "scope",
        "resource",
    }, second
    assert second["token_type"] == "Bearer"
    assert second["expires_in"] == 900
    assert second["access_token"] != first["access_token"]
    assert second["refresh_token"] != first["refresh_token"]
    # Rotation does not extend the connection (S14: 30 days, absolute).
    assert len(_live_connections(user_id)) == 1

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, second["access_token"]) is not None
        session.commit()

    # The predecessor is revoked in the database — that is what makes presenting it reuse.
    old_hash = mcp_connections.hash_credential(first["refresh_token"])
    with SessionLocal() as session:
        old = session.scalar(
            select(McpCredential).where(McpCredential.token_hash == old_hash)
        )
        assert old is not None
        assert old.revoked_at is not None
        assert old.replaced_by_hash == mcp_connections.hash_credential(second["refresh_token"])


def test_reusing_a_rotated_refresh_revokes_the_connection_and_the_revocation_persists(monkeypatch):
    """S14 + L20: reuse revokes, and the refusal must be committed, not staged.

    The assertions read from new sessions after the request returned, so a revocation that was
    only flushed inside the request's session would show up as `revoked_at IS NULL` here.
    """
    client = _client(monkeypatch)
    user_id = _user()
    first = _issue_pair(client, user_id)
    rotated = _refresh(client, first["refresh_token"])
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()

    reuse = _refresh(client, first["refresh_token"])

    _assert_error(reuse, "invalid_grant")
    connections = _live_connections(user_id)
    assert connections == []
    with SessionLocal() as session:
        all_connections = session.scalars(
            select(McpConnection).where(McpConnection.user_id == user_id)
        ).all()
        assert len(all_connections) == 1
        assert all_connections[0].revoked_at is not None
        credentials = session.scalars(
            select(McpCredential).where(
                McpCredential.connection_id == all_connections[0].id
            )
        ).all()
        assert credentials
        assert all(row.revoked_at is not None for row in credentials)

    # Nothing issued before the revocation survives it: not the newest pair either.
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, second["access_token"]) is None
        session.commit()
    _assert_error(_refresh(client, second["refresh_token"]), "invalid_grant")


def test_reuse_of_a_rotated_refresh_revokes_without_any_access_resolution(monkeypatch):
    """S14 through the refresh path alone: nothing in this test ever resolves an access token.

    A connection whose only traffic is rotating would otherwise never pass through
    `resolve_access`, so the revocation must be caused and persisted by the rotation itself — and
    the caller's commit is what makes it durable, exactly as the module contract says.
    """
    client = _client(monkeypatch)
    user_id = _user()
    first = _issue_pair(client, user_id)

    with SessionLocal() as session:
        rotated = mcp_connections.rotate_refresh(session, first["refresh_token"])
        assert rotated is not None
        session.commit()
        successor = rotated.refresh_token

    # Reuse, at the layer that owns the rule, with no access token involved either side.
    with SessionLocal() as session:
        assert mcp_connections.rotate_refresh(session, first["refresh_token"]) is None
        session.commit()

    with SessionLocal() as session:
        connection = session.scalars(
            select(McpConnection).where(McpConnection.user_id == user_id)
        ).one()
        assert connection.revoked_at is not None
        assert (
            session.scalars(
                select(McpCredential).where(
                    McpCredential.connection_id == connection.id,
                    McpCredential.revoked_at.is_(None),
                )
            ).all()
            == []
        )

    # And the pair the rotation minted is worth nothing: revocation is terminal.
    with SessionLocal() as session:
        assert mcp_connections.rotate_refresh(session, successor) is None
        session.commit()


def test_a_revoked_connection_cannot_refresh(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    pair = _issue_pair(client, user_id)

    with SessionLocal() as session:
        connection = session.scalar(
            select(McpConnection).where(McpConnection.user_id == user_id)
        )
        mcp_connections.revoke(session, connection)
        session.commit()

    response = _refresh(client, pair["refresh_token"])

    _assert_error(response, "invalid_grant")
    assert len(_live_connections(user_id)) == 0


def test_a_missing_or_unknown_refresh_token_is_refused(monkeypatch):
    client = _client(monkeypatch)
    _user()

    _assert_error(_refresh(client, None), "invalid_request")
    _assert_error(_refresh(client, "not-a-refresh-token"), "invalid_grant")


# --- credential handling -------------------------------------------------


def test_a_client_secret_or_authorization_header_is_refused(monkeypatch):
    """S9: the client is public (`token_endpoint_auth_methods_supported: ["none"]`).

    A request that tries to authenticate with a secret, or with an `Authorization` header, is
    refused as `invalid_client`: accepting either would mean a second, unadvertised way in.
    """
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    with_secret = _exchange(client, code=code, client_secret="a-shared-secret")
    _assert_error(with_secret, "invalid_client")
    header = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": VERIFIER,
            "resource": RESOURCE,
        },
        # A synthetic Basic header, built here rather than written as a literal: the endpoint must
        # refuse client-secret authentication for a public client, and no scanner should have to
        # guess whether a hardcoded base64 blob is a real credential.
        headers={"Authorization": "Basic " + base64.b64encode(b"client:secret").decode()},
    )
    _assert_error(header, "invalid_client")
    assert _stored_code(code).consumed_at is None
    assert _connection_count(user_id) == 0


def test_repeated_parameters_are_refused(monkeypatch):
    """RFC 6749 §3.2: a parameter sent twice is malformed, never "the last one wins"."""
    client = _client(monkeypatch)
    code = _issue_code(_user())

    response = client.post(
        TOKEN_PATH,
        content=(
            "grant_type=authorization_code"
            f"&client_id={CLIENT_ID}&client_id=not-our-client"
            f"&code={code}&redirect_uri={REDIRECT_URI}"
            f"&code_verifier={VERIFIER}&resource={RESOURCE}"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    _assert_error(response, "invalid_request")
    assert _stored_code(code).consumed_at is None


def test_no_response_body_carries_the_verifier_the_code_or_a_secret(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id, code="code-that-must-not-be-echoed-0123456789")
    pair = _issue_pair(client, user_id, code="another-code-0123456789")

    responses = [
        _exchange(client, code=code, code_verifier=WRONG_VERIFIER),
        _exchange(client, code=code, redirect_uri=REDIRECT_URI + "/"),
        _exchange(client, code=code, resource="https://other-resource.test/mcp"),
        _exchange(client, code=code, client_secret="super-secret-value"),
        _refresh(client, "not-a-refresh-token"),
        _refresh(client, pair["refresh_token"], grant_type="password"),
    ]
    for response in responses:
        assert response.status_code == 400, response.text
        text = response.text
        for forbidden in (
            VERIFIER,
            WRONG_VERIFIER,
            code,
            "super-secret-value",
            pair["access_token"],
            pair["refresh_token"],
            "Traceback",
            "app/mcp",
        ):
            assert forbidden not in text, (forbidden, text)
