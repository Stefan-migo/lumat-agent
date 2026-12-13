"""Closure seams for the MCP surface — the joins no single unit owned.

Every per-unit suite pins its own half of the feature. What none of them can pin is the join:
discovery leads to the challenge, the challenge leads to consent, consent leads to a code,
the code leads to credentials, and a panel revoke ends all of it — plus the two deployment
obligations that only exist where the halves meet. This file is that seam list, one test per
seam, each naming the specs it covers:

1. **End to end** (S7, S9, S10, S14, S18): PRM and AS metadata → `401` challenge → consent
   `200` → approve `302` with `iss`/`state`/`code` → token `200` with `expires_in` 900 →
   `tools/list` with 17 `readOnlyHint` tools → a `tools/call` that succeeds → panel revoke →
   the next call `401`, the refresh `invalid_grant`, and `revoked_at` set with zero live
   credentials.
2. **Unconfigured client fails closed** (S9): no pre-registered client means `/oauth/authorize`
   answers `503` with no `Location` and the token endpoint answers `invalid_client`. The
   deployment must not degrade into "any client".
3. **The default `MCP_PUBLIC_BASE_URL` publishes a loopback resource** (S7, S9): the documents
   name `http://localhost:8000/mcp`, so the flow refuses a real client's `resource` with
   `invalid_target`. This is the deployment obligation stated as a test instead of a note.
4. **The adapter refuses identity-shaped arguments** (S14, S16), over HTTP and directly: a
   refusal that only exists in one of the two doors is not a refusal.
5. **Personal memory belongs to the caller and the `customer` scope is untouched** (S16, S17):
   the regression pin for the additive third scope.
6. **A personal-memory search cannot reach another user's rows** (S16, S17): the query is the
   other user's content, word for word, and the row still does not come back.
7. **A refusal commits what it staged** (S14, L20): on a connection whose quota is already
   saturated, losing eligibility still reaches the database as a revocation. Authorization is
   decided before the quota, so the answer is the `401` — a saturated connection can never mask
   a revocation behind a `429`.
8. **Rotated refresh reuse revokes durably** (S14): the reuse refusal is read back from a new
   session, so a revocation that was only staged would show up as `revoked_at IS NULL`.
9. **Migration shape and grants** (S20, S14): every MCP model column exists in
   `information_schema` with the same nullability, `users.mcp_enabled` is `NOT NULL DEFAULT
   false`, and the `app` role's grant sets are exactly the ones the migrations declare.
10. **A scope outside v1 is refused, not narrowed** (S9): `mcp:read plus-something` is an
    `invalid_scope` redirect, never a silently narrowed grant.
11. **`resource` at the exchange** (S9, RFC 8707): the parameter is *optional* — the authorize
    endpoint already accepts its absence, and RFC 8707 lets a client name it again only if it
    asked for one — so an absent `resource` uses the binding stored on the code, while a
    mismatching one stays `invalid_grant`. Neither branch defaults to a wildcard.

Assertions read state back from a new session wherever the point is durability, and every URL
comes from settings the test sets, never from a literal default.
"""

from __future__ import annotations

import json
import uuid
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from _testdb import admin_database_url
from app.chat.assistant.tools.registry import ToolValidationError
from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.mcp import MCP_PATH, limits
from app.mcp.adapter import call_tool
from app.mcp.oauth.metadata import (
    AUTHORIZATION_ENDPOINT_PATH,
    AUTHORIZATION_SERVER_METADATA_PATH,
    PROTECTED_RESOURCE_METADATA_PATH,
    TOKEN_ENDPOINT_PATH,
)
from app.models import (
    McpAuthorizationCode,
    McpConnection,
    McpCredential,
    McpRateEvent,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    User,
    UserRole,
)
from app.services import mcp_connections, tukulpan
from app.services.users import hash_password

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"
REDIRECT_URI = "https://chatgpt.test/connector/oauth/callback"
RESOURCE = f"{PUBLIC_BASE_URL}/mcp"
PRM_URL = f"{PUBLIC_BASE_URL}{PROTECTED_RESOURCE_METADATA_PATH}"
SCOPE = "mcp:read"
STATE = "st-seam-123"

PROTOCOL = "2026-07-28"
CHALLENGE = f'Bearer resource_metadata="{PRM_URL}", scope="{SCOPE}"'

AUTHORIZE_PATH = AUTHORIZATION_ENDPOINT_PATH

# RFC 7636 appendix B: a real verifier and the S256 challenge it hashes to.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE_CODE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

CATALOG_SIZE = 17

PASSWORD = "secreto-de-prueba"

# The loopback default the settings ship with (`app/config.py`), pinned as a literal: it is the
# documented "obviously wrong until an operator sets it" value, and seam 3 exists because of it.
DEFAULT_PUBLIC_BASE_URL = "http://localhost:8000"

IDENTITY_ARGUMENTS = ("owner_id", "user_id", "owner", "role", "project_id")


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    """`get_settings` is `lru_cache`d; a test that points it somewhere must clear it back."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _client(monkeypatch, **overrides: str | None) -> TestClient:
    """The app configured as the MCP authorization server, with no lifespan sweeps."""
    env = {
        "MCP_PUBLIC_BASE_URL": PUBLIC_BASE_URL,
        "MCP_AUTHORIZATION_SERVER_URL": ISSUER,
        "MCP_CLIENT_ID": CLIENT_ID,
        "MCP_CLIENT_REDIRECT_URI": REDIRECT_URI,
    }
    env.update(overrides)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    # bcrypt's work factor is a cost, not a format; the suite does not pay for it.
    monkeypatch.setenv("PANEL_BCRYPT_ROUNDS", "4")
    get_settings.cache_clear()
    return TestClient(create_app())


def _user(*, role: str = "operador", mcp_enabled: bool = True) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"mcp-seam-{uuid.uuid4().hex[:12]}",
            password_hash=hash_password(PASSWORD),
            role=UserRole(role),
            active=True,
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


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
        "state": STATE,
        "code_challenge": CHALLENGE_CODE,
        "code_challenge_method": "S256",
        "resource": RESOURCE,
        "scope": SCOPE,
    }
    params.update(overrides)
    return {key: value for key, value in params.items() if value is not None}


def _approve_form(**overrides: str | None) -> dict[str, str]:
    return {**_params(**overrides), "decision": "approve"}


def _query(response) -> dict[str, list[str]]:
    return parse_qs(urlsplit(response.headers["location"]).query)


def _rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict | None = None,
    *,
    rpc_id: int = 1,
):
    headers: dict[str, str] = {"MCP-Protocol-Version": PROTOCOL}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body_params = dict(params or {})
    meta = body_params.setdefault("_meta", {})
    meta.setdefault("io.modelcontextprotocol/protocolVersion", PROTOCOL)
    meta.setdefault("io.modelcontextprotocol/clientCapabilities", {})
    meta.setdefault(
        "io.modelcontextprotocol/clientInfo", {"name": "seam-client", "version": "1"}
    )
    payload = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if body_params:
        payload["params"] = body_params
    return client.post(MCP_PATH, json=payload, headers=headers)


def _result(response) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body
    return body["result"]


def _tools_call(client: TestClient, token: str, name: str, arguments: dict) -> dict:
    return _result(_rpc(client, token, "tools/call", {"name": name, "arguments": arguments}))


def _tool_payload(result: dict) -> dict:
    """The tool's own payload: `tools/call` renders it as JSON text inside `content`."""
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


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
        TOKEN_ENDPOINT_PATH,
        data={key: value for key, value in data.items() if value is not None},
    )


def _refresh(client: TestClient, refresh_token: str):
    return client.post(
        TOKEN_ENDPOINT_PATH,
        data={
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": refresh_token,
        },
    )


def _assert_error(response, error: str, *, status: int = 400) -> None:
    """The RFC 6749 §5.2 shape, with the no-store headers and no token material in it."""
    assert response.status_code == status, response.text
    body = response.json()
    assert body["error"] == error, body
    assert set(body) <= {"error", "error_description"}, body
    assert "access_token" not in body
    assert "refresh_token" not in body
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


def _issue_code(
    user_id: int,
    *,
    code: str | None = None,
    resource: str = RESOURCE,
    scope: str | None = SCOPE,
) -> str:
    """Store a code exactly as `/oauth/authorize` does when the user approves."""
    from app.mcp.oauth import codes

    raw = code or f"seam-code-{uuid.uuid4().hex}"
    with SessionLocal() as session:
        codes.issue(
            session,
            code=raw,
            user_id=user_id,
            client_id=CLIENT_ID,
            redirect_uri=REDIRECT_URI,
            code_challenge=CHALLENGE_CODE,
            resource=resource,
            scope=scope,
        )
        session.commit()
    return raw


def _stored_code(raw_code: str) -> McpAuthorizationCode:
    from app.mcp.oauth import codes

    with SessionLocal() as session:
        row = session.scalar(
            select(McpAuthorizationCode).where(
                McpAuthorizationCode.code_hash == codes.hash_code(raw_code)
            )
        )
        assert row is not None, "the fixture code should exist"
        session.expunge(row)
        return row


def _code_count() -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(McpAuthorizationCode))


def _access_token(user_id: int) -> str:
    """A real credential, issued the way the token endpoint issues one."""
    with SessionLocal() as session:
        issued = mcp_connections.issue(
            session,
            session.get(User, user_id),
            client_id=CLIENT_ID,
            client_name="ChatGPT",
        )
        session.commit()
        return issued.access_token


def _connection_for(user_id: int, *, live: bool = True) -> McpConnection:
    """The connection of `user_id` with this client; `live=False` also returns a revoked one."""
    conditions = [
        McpConnection.user_id == user_id,
        McpConnection.client_id == CLIENT_ID,
    ]
    if live:
        conditions.append(McpConnection.revoked_at.is_(None))
    with SessionLocal() as session:
        row = session.scalar(
            select(McpConnection).where(*conditions).order_by(McpConnection.id.desc())
        )
        assert row is not None, "the connection this test needs was never opened"
        session.expunge(row)
        return row


def _consent_ready_client(monkeypatch, **user_kwargs) -> tuple[TestClient, int]:
    client = _client(monkeypatch)
    user_id = _user(**user_kwargs)
    _sign_in(client, user_id)
    return client, user_id


def _approve_and_exchange(client: TestClient) -> dict:
    """Consent → code → credentials, the two halves joined the way a client joins them."""
    approved = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)
    assert approved.status_code == 302, approved.text
    code = _query(approved)["code"][0]
    exchange = _exchange(client, code=code)
    assert exchange.status_code == 200, exchange.text
    return exchange.json()


# ---------------------------------------------------------------------------
# 1 — end to end: discovery, challenge, consent, code, credentials, revoke
# ---------------------------------------------------------------------------


def test_the_whole_flow_ends_with_a_revoked_connection_and_no_live_credentials(monkeypatch):
    """S7/S9/S10/S14/S18: every join between the units, in the order a client walks them."""
    client, user_id = _consent_ready_client(monkeypatch)

    # Discovery: the two documents agree on the issuer, and each names its endpoints.
    prm = client.get(PROTECTED_RESOURCE_METADATA_PATH)
    assert prm.status_code == 200, prm.text
    assert prm.json()["resource"] == RESOURCE
    assert prm.json()["authorization_servers"] == [ISSUER]
    assert prm.json()["scopes_supported"] == [SCOPE]
    asm = client.get(AUTHORIZATION_SERVER_METADATA_PATH)
    assert asm.status_code == 200, asm.text
    assert asm.json()["issuer"] == ISSUER
    assert asm.json()["authorization_endpoint"] == f"{ISSUER}{AUTHORIZATION_ENDPOINT_PATH}"
    assert asm.json()["token_endpoint"] == f"{ISSUER}{TOKEN_ENDPOINT_PATH}"

    # The challenge names the document that was just read, so a client never guesses.
    challenge = client.post(MCP_PATH, json={"jsonrpc": "2.0"})
    assert challenge.status_code == 401, challenge.text
    assert challenge.headers["www-authenticate"] == CHALLENGE

    # Consent: the screen the user actually approves.
    consent = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)
    assert consent.status_code == 200, consent.text
    assert 'name="decision" value="approve"' in consent.text
    assert RESOURCE in consent.text

    approved = client.post(AUTHORIZE_PATH, data=_approve_form(), follow_redirects=False)
    assert approved.status_code == 302, approved.text
    query = _query(approved)
    assert query["iss"] == [ISSUER]
    assert query["state"] == [STATE]
    assert query["resource"] == [RESOURCE]
    code = query["code"][0]

    exchanged = _exchange(client, code=code)
    assert exchanged.status_code == 200, exchanged.text
    credentials = exchanged.json()
    assert credentials["expires_in"] == 900
    assert credentials["resource"] == RESOURCE

    listed = _result(_rpc(client, credentials["access_token"], "tools/list"))["tools"]
    assert len(listed) == CATALOG_SIZE
    assert all(tool["annotations"]["readOnlyHint"] is True for tool in listed)

    called = _tool_payload(
        _tools_call(client, credentials["access_token"], "project.list", {})
    )
    assert called["status"] == "completed", called

    connection = _connection_for(user_id)

    # The panel's own revoke endpoint — the same one an operator clicks.
    revoked = client.delete(f"/panel/api/mcp/connections/{connection.id}")
    assert revoked.status_code == 200, revoked.text

    after = _rpc(
        client, credentials["access_token"], "tools/call",
        {"name": "project.list", "arguments": {}},
    )
    assert after.status_code == 401, after.text
    assert after.headers["www-authenticate"] == CHALLENGE
    assert "result" not in after.json()
    _assert_error(_refresh(client, credentials["refresh_token"]), "invalid_grant")

    # Durability: read from a new session, so only committed state is visible.
    with SessionLocal() as session:
        assert session.get(McpConnection, connection.id).revoked_at is not None
        live = session.scalar(
            select(func.count())
            .select_from(McpCredential)
            .where(
                McpCredential.connection_id == connection.id,
                McpCredential.revoked_at.is_(None),
            )
        )
    assert live == 0


# ---------------------------------------------------------------------------
# 2 — a deployment with no registered client fails closed
# ---------------------------------------------------------------------------


def test_without_a_registered_client_the_authorize_endpoint_answers_503_and_never_redirects(
    monkeypatch,
):
    """S9: no client id / redirect URI means no trusted callback, so nothing is redirected."""
    client = _client(monkeypatch, MCP_CLIENT_ID=None, MCP_CLIENT_REDIRECT_URI=None)
    user_id = _user()
    _sign_in(client, user_id)

    response = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert response.status_code == 503, response.text
    assert "location" not in {key.lower() for key in response.headers}
    # No consent screen and no code: there is nothing to authorize against.
    assert 'name="decision" value="approve"' not in response.text
    assert _code_count() == 0

    refusal = _exchange(client, code=_issue_code(user_id))
    _assert_error(refusal, "invalid_client")


# ---------------------------------------------------------------------------
# 3 — the default public base URL publishes a loopback resource
# ---------------------------------------------------------------------------


def test_the_default_public_base_url_publishes_loopback_and_the_flow_refuses_a_real_resource(
    monkeypatch,
):
    """S7/S9: the shipped default is valid per RFC 8414 and unusable from the internet.

    That is deliberate — the documents look obviously wrong instead of plausibly wrong — and it
    is a deployment obligation, not a bug: an operator who forgets `MCP_PUBLIC_BASE_URL` gets a
    server whose resource identifier no real client can hold.
    """
    client = _client(
        monkeypatch, MCP_PUBLIC_BASE_URL=None, MCP_AUTHORIZATION_SERVER_URL=None
    )
    published = client.get(PROTECTED_RESOURCE_METADATA_PATH).json()
    assert published["resource"] == f"{DEFAULT_PUBLIC_BASE_URL}{MCP_PATH}"
    # The issuer falls back to the resource's origin when it is unset (S7: one host in v1).
    assert published["authorization_servers"] == [DEFAULT_PUBLIC_BASE_URL]

    user_id = _user()
    _sign_in(client, user_id)

    # A client that asks for the real, public resource is refused by name — never silently
    # re-bound to the loopback one.
    refused = client.get(AUTHORIZE_PATH, params=_params(), follow_redirects=False)

    assert refused.status_code == 302, refused.text
    query = _query(refused)
    assert query["error"] == ["invalid_target"]
    assert query["iss"] == [DEFAULT_PUBLIC_BASE_URL]
    assert query["state"] == [STATE]
    assert "code" not in query
    assert _code_count() == 0


# ---------------------------------------------------------------------------
# 4 — the adapter refuses identity-shaped arguments through both doors
# ---------------------------------------------------------------------------


def _identity_value(argument: str, other_user_id: int) -> object:
    return {
        "owner_id": other_user_id,
        "user_id": other_user_id,
        "owner": f"user:{other_user_id}",
        "role": "admin",
        "project_id": 1,
    }[argument]


@pytest.mark.parametrize("argument", IDENTITY_ARGUMENTS)
def test_the_adapter_refuses_every_identity_argument_over_http(monkeypatch, argument):
    """S14: no argument a client sends can overwrite the connection's identity."""
    client = _client(monkeypatch)
    token = _access_token(_user())
    other = _user()

    result = _tools_call(
        client,
        token,
        "memory.read",
        {"scope": "personal", "limit": 20, argument: _identity_value(argument, other)},
    )

    assert result["isError"] is True, result
    # The refusal names the argument it refused: a message that could just as well be a schema
    # typo is not proof that caller-supplied identity was refused.
    assert argument in result["content"][0]["text"]


@pytest.mark.parametrize("argument", IDENTITY_ARGUMENTS)
def test_the_adapter_refuses_every_identity_argument_directly(argument):
    """The same gate, reached without HTTP: one implementation, two doors."""
    owner = _user()
    other = _user()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError) as refused:
            call_tool(
                session,
                "memory.read",
                {"scope": "personal", "limit": 20, argument: _identity_value(argument, other)},
                owner_id=owner,
                role="operador",
            )
    assert argument in str(refused.value)


def test_the_personal_scope_refuses_entity_id_through_both_doors(monkeypatch):
    """S16: the entity of the personal scope is derived from the connection, never accepted."""
    client = _client(monkeypatch)
    owner = _user()
    token = _access_token(owner)
    other_entity = f"user:{_user()}"

    over_http = _tools_call(
        client, token, "memory.read",
        {"scope": "personal", "entity_id": other_entity, "limit": 20},
    )
    assert over_http["isError"] is True, over_http
    assert "entity_id" in over_http["content"][0]["text"]

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError) as refused:
            call_tool(
                session,
                "memory.search",
                {"scope": "personal", "entity_id": other_entity, "query": "algo"},
                owner_id=owner,
                role="operador",
            )
    assert "entity_id" in str(refused.value)


# ---------------------------------------------------------------------------
# 5 and 6 — personal memory is the caller's; the `customer` scope is unchanged
# ---------------------------------------------------------------------------


@pytest.fixture
def memory_axes():
    """Two personal memories, one business row, and one customer row that has an owner."""
    owner_a = _user()
    owner_b = _user()
    contents = {
        owner_a: "A prefiere resúmenes breves.",
        owner_b: "B prefiere tablas extensas.",
    }
    with SessionLocal() as session:
        personal = {
            owner_id: tukulpan.upsert(
                session,
                scope="user",
                entity_id=f"user:{owner_id}",
                owner_id=owner_id,
                proyecto="default",
                topic_key="personal-preference",
                tipo=MemoryType.PREFERENCE,
                titulo="Personal preference",
                contenido=content,
                visibility=MemoryVisibility.GLOBAL,
                producer=MemoryProducer.SYSTEM,
            ).id
            for owner_id, content in contents.items()
        }
        business = tukulpan.upsert(
            session,
            scope="customer",
            entity_id="customer:9",
            owner_id=None,
            proyecto="default",
            topic_key="customer-profile",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="Cliente 9",
            contenido="El cliente 9 paga en efectivo.",
            visibility=MemoryVisibility.THREAD,
            producer=MemoryProducer.SYSTEM,
        ).id
        owned_customer = tukulpan.upsert(
            session,
            scope="customer",
            entity_id="customer:9",
            owner_id=owner_a,
            proyecto="default",
            topic_key="customer-profile-owned",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="Fila con dueño",
            contenido="Fila de entidad que pertenece a A.",
            visibility=MemoryVisibility.THREAD,
            producer=MemoryProducer.SYSTEM,
        ).id
        session.commit()
    return {
        "owner_a": owner_a,
        "owner_b": owner_b,
        "personal_a": personal[owner_a],
        "personal_b": personal[owner_b],
        "content_a": contents[owner_a],
        "content_b": contents[owner_b],
        "business": business,
        "owned_customer": owned_customer,
    }


def test_personal_memory_is_the_callers_and_the_customer_scope_is_unchanged(
    monkeypatch, memory_axes
):
    """S16/S17: the additive `personal` scope, and the regression pin for `customer`."""
    client = _client(monkeypatch)
    token_a = _access_token(memory_axes["owner_a"])
    token_b = _access_token(memory_axes["owner_b"])

    personal_a = _tool_payload(
        _tools_call(client, token_a, "memory.read", {"scope": "personal", "limit": 20})
    )
    ids_a = {row["id"] for row in personal_a["result"]}
    assert memory_axes["personal_a"] in ids_a
    assert memory_axes["personal_b"] not in ids_a
    # The business row is not part of the personal axis either.
    assert memory_axes["business"] not in ids_a

    # The `customer` scope keeps its current semantics: entity rows read the business namespace,
    # identical for both users, and a row that has an owner does not appear there.
    customer_a = _tool_payload(
        _tools_call(
            client, token_a, "memory.read",
            {"scope": "customer", "entity_id": "customer:9", "limit": 20},
        )
    )
    customer_b = _tool_payload(
        _tools_call(
            client, token_b, "memory.read",
            {"scope": "customer", "entity_id": "customer:9", "limit": 20},
        )
    )
    assert customer_a["result"] == customer_b["result"]
    customer_ids = {row["id"] for row in customer_a["result"]}
    assert memory_axes["business"] in customer_ids
    assert memory_axes["owned_customer"] not in customer_ids
    assert memory_axes["personal_a"] not in customer_ids
    assert memory_axes["personal_b"] not in customer_ids


def test_personal_memory_search_never_reaches_another_users_rows(monkeypatch, memory_axes):
    """S17: recall is bounded by the connection's owner, not by how well the text matches."""
    client = _client(monkeypatch)
    token_a = _access_token(memory_axes["owner_a"])

    own = _tool_payload(
        _tools_call(
            client, token_a, "memory.search",
            {"scope": "personal", "query": memory_axes["content_a"], "limit": 20},
        )
    )
    assert memory_axes["personal_a"] in {row["id"] for row in own["result"]}

    foreign = _tool_payload(
        _tools_call(
            client, token_a, "memory.search",
            {"scope": "personal", "query": memory_axes["content_b"], "limit": 20},
        )
    )
    assert memory_axes["personal_b"] not in {row["id"] for row in foreign["result"]}


# ---------------------------------------------------------------------------
# 7 — a saturated connection cannot mask the revocation it refuses with
# ---------------------------------------------------------------------------


def test_a_saturated_connection_still_commits_the_revocation_it_refuses_with(monkeypatch):
    """S14/L20: authorization is decided before the quota, and a refusal is never read-only.

    The connection is saturated *and* has lost eligibility. The answer is the `401` — never the
    `429` — which is exactly the property that keeps a lost eligibility from being absorbed by
    the quota path; and the revocation it staged has to be committed by the time the response
    returns, which is what the new session below proves.
    """
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection_for(user_id)

    with SessionLocal() as session:
        live = session.get(McpConnection, connection.id)
        for _ in range(limits.TOOL_CALLS_PER_WINDOW):
            assert limits.allow_tool_call(session, live).allowed is True
        session.get(User, user_id).mcp_enabled = False
        session.commit()

    response = _rpc(
        client, token, "tools/call", {"name": "project.list", "arguments": {}}
    )

    assert response.status_code == 401, response.text
    assert response.headers["www-authenticate"] == CHALLENGE
    with SessionLocal() as session:
        assert session.get(McpConnection, connection.id).revoked_at is not None


# ---------------------------------------------------------------------------
# 8 — rotated refresh reuse revokes the connection durably
# ---------------------------------------------------------------------------


def test_reuse_of_a_rotated_refresh_token_revokes_the_connection_durably(monkeypatch):
    """S14: reuse is a signal, not a no-op, and a staged revocation would not survive."""
    client, user_id = _consent_ready_client(monkeypatch)
    first = _approve_and_exchange(client)

    rotated = _refresh(client, first["refresh_token"])
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()

    reuse = _refresh(client, first["refresh_token"])
    _assert_error(reuse, "invalid_grant")

    connection = _connection_for(user_id, live=False)
    with SessionLocal() as session:
        assert session.get(McpConnection, connection.id).revoked_at is not None

    # The pair issued by the rotation is dead too: revoking the connection is terminal (S14).
    assert _rpc(client, second["access_token"], "tools/list").status_code == 401
    _assert_error(_refresh(client, second["refresh_token"]), "invalid_grant")


# ---------------------------------------------------------------------------
# 9 — migration shape and grants
# ---------------------------------------------------------------------------


MCP_TABLES = {
    "mcp_connections": McpConnection,
    "mcp_credentials": McpCredential,
    "mcp_authorization_codes": McpAuthorizationCode,
    "mcp_rate_events": McpRateEvent,
}

# What each migration grants to the `app` role. `mcp_rate_events` is the one table the request
# path only inserts and deletes from, so it has no UPDATE: a quota row that could be edited
# would let a caller rewrite its own window.
EXPECTED_GRANTS = {
    "mcp_connections": ["DELETE", "INSERT", "SELECT", "UPDATE"],
    "mcp_credentials": ["DELETE", "INSERT", "SELECT", "UPDATE"],
    "mcp_authorization_codes": ["DELETE", "INSERT", "SELECT", "UPDATE"],
    "mcp_rate_events": ["DELETE", "INSERT", "SELECT"],
}


@pytest.fixture()
def admin_conn():
    with psycopg.connect(admin_database_url(), autocommit=True) as connection:
        yield connection


@pytest.mark.parametrize("table", sorted(MCP_TABLES))
def test_each_mcp_table_has_exactly_the_columns_its_model_declares(
    migrated_db, admin_conn, table
):
    """The model and the migration are one shape: a column on only one side is a runtime 500."""
    rows = admin_conn.execute(
        "SELECT column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s",
        (table,),
    ).fetchall()
    assert rows, f"{table} is missing from the migrated schema"

    model = MCP_TABLES[table]
    assert {name for name, _ in rows} == {column.name for column in model.__table__.columns}
    nullability = dict(rows)
    for column in model.__table__.columns:
        assert (nullability[column.name] == "YES") is bool(column.nullable), column.name


def test_users_mcp_enabled_is_not_null_and_defaults_to_false(migrated_db, admin_conn):
    """S10: eligibility is opt-in per user, so the column cannot be nullable or default true."""
    row = admin_conn.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'mcp_enabled'"
    ).fetchone()
    assert row == ("boolean", "NO", "false")


@pytest.mark.parametrize("table", sorted(EXPECTED_GRANTS))
def test_the_app_role_has_exactly_the_declared_grants(migrated_db, admin_conn, table):
    rows = admin_conn.execute(
        "SELECT privilege_type FROM information_schema.role_table_grants "
        "WHERE grantee = 'app' AND table_name = %s ORDER BY privilege_type",
        (table,),
    ).fetchall()
    assert [privilege for (privilege,) in rows] == EXPECTED_GRANTS[table]


# ---------------------------------------------------------------------------
# 10 — a scope outside v1 is refused, not narrowed
# ---------------------------------------------------------------------------


def test_a_scope_outside_v1_is_refused_instead_of_silently_narrowed(monkeypatch):
    """S9: one scope exists; asking for more is an error the client sees, not a quiet subset."""
    client, _user_id = _consent_ready_client(monkeypatch)

    refused = client.get(
        AUTHORIZE_PATH, params=_params(scope="mcp:read mcp:write"), follow_redirects=False
    )

    assert refused.status_code == 302, refused.text
    query = _query(refused)
    assert query["error"] == ["invalid_scope"]
    # RFC 9207: `iss` is on error responses too.
    assert query["iss"] == [ISSUER]
    assert query["state"] == [STATE]
    assert "code" not in query
    assert _code_count() == 0

# ---------------------------------------------------------------------------
# 11 — `resource` at the token exchange is optional and never a wildcard
# ---------------------------------------------------------------------------


def test_an_exchange_without_resource_uses_the_binding_stored_on_the_code(monkeypatch):
    """RFC 8707: a client that omits `resource` at the exchange still gets the bound resource.

    `/oauth/authorize` accepts its absence (`resolve_requested_resource(None, …)` binds the
    server's own identifier), so requiring it here made the two endpoints disagree: the same
    client could consent and then be refused `invalid_request` for a parameter RFC 8707 makes
    optional. The binding is not skipped — it is read from the code.
    """
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code, resource=None)

    assert response.status_code == 200, response.text
    body = response.json()
    # The code's binding, echoed: not an empty value and not a wildcard.
    assert body["resource"] == RESOURCE
    listed = _result(_rpc(client, body["access_token"], "tools/list"))["tools"]
    assert len(listed) == CATALOG_SIZE
    assert _stored_code(code).consumed_at is not None


def test_an_exchange_with_a_mismatching_resource_is_still_refused(monkeypatch):
    """RFC 8707: the other branch. A present `resource` must equal the code's binding."""
    client = _client(monkeypatch)
    user_id = _user()
    code = _issue_code(user_id)

    response = _exchange(client, code=code, resource="https://other-resource.test/mcp")

    _assert_error(response, "invalid_grant")
    assert _stored_code(code).consumed_at is None
    with SessionLocal() as session:
        opened = session.scalar(
            select(func.count())
            .select_from(McpConnection)
            .where(McpConnection.user_id == user_id)
        )
    assert opened == 0
