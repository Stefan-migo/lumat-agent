"""T7 — the MCP server over its real HTTP surface (S1, S2, S3, S11, S12, S14, S17, S18).

The transport is Streamable HTTP with JSON-RPC bodies at `/mcp`, and every request is
authorized on its own: a bearer credential is resolved with
`mcp_connections.resolve_access` before anything is listed or executed, so a revocation or a
loss of eligibility takes effect on the next request. There is no protocol session to hold an
authorization that the credential no longer has (S14).

What these tests pin, in the order the spec states it:

* unauthenticated → the RFC 9728 `401` challenge, not a tool list;
* a valid connection → the twenty-one read-only tools, each with `readOnlyHint: true`;
* `tecnico` never obtains a credential, and a forged one is refused with no catalog;
* `server/discover` answers the supported revision, and a request that asks for another one
  is refused with `-32022` instead of being served under a silent fallback;
* a revoked connection (administratively revoked, or revoked by losing eligibility) fails the
  **next** request, and that refusal is committed — a refusal is not a read-only outcome;
* an out-of-catalog tool is refused by name and writes nothing;
* a tool failure is a tool result with `isError: true`, never a stack trace;
* two users of the same role see the same business data and their own personal memory only.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
from app.models import (
    McpConnection,
    McpCredential,
    Memory,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    Project,
    User,
    UserRole,
)
from app.services import mcp_connections, tukulpan
from app.services.mcp_connections import McpNotEligible

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"
PRM_URL = f"{PUBLIC_BASE_URL}/.well-known/oauth-protected-resource"
SCOPE = "mcp:read"

# The revision this server speaks. One value on purpose: no dual-version fallback (S3).
PROTOCOL = "2026-07-28"

CHALLENGE = f'Bearer resource_metadata="{PRM_URL}", scope="{SCOPE}"'

CATALOG = (
    "assistant.capabilities",
    "customers.search",
    "customers.list",
    "customers.operational_history",
    "conversations.search",
    "conversations.list",
    "conversations.get",
    "conversations.failed_messages",
    "conversations.transcript",
    "appointments.upcoming",
    "cases.list",
    "cases.get",
    "kb.retrieve",
    "dashboard.summary",
    "analytics.chatbot_metrics",
    "analytics.chatbot_conversations",
    "memory.read",
    "memory.search",
    "project.list",
    "project.find",
    "users.assignable",
)


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _client(monkeypatch) -> TestClient:
    """The app pointed at non-default MCP URLs, so the challenge is testable by value."""
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.setenv("MCP_CLIENT_ID", CLIENT_ID)
    get_settings.cache_clear()
    # No `with`: the lifespan sweeps are not this surface's concern.
    return TestClient(create_app())


def _user(
    *, role: str = "operador", mcp_enabled: bool = True, active: bool = True
) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"mcp-server-{uuid.uuid4().hex[:12]}",
            password_hash="test-hash",
            role=UserRole(role),
            active=active,
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _access_token(user_id: int, *, project_id: int | None = None) -> str:
    """A real credential, issued the way the token endpoint issues one."""
    with SessionLocal() as session:
        user = session.get(User, user_id)
        issued = mcp_connections.issue(
            session, user, client_id=CLIENT_ID, client_name="ChatGPT", project_id=project_id
        )
        session.commit()
        return issued.access_token


def _forge_access(user_id: int) -> tuple[str, int]:
    """A connection and access credential written straight into the database.

    This is the "forged token" shape: a credential that exists but whose user was never
    eligible. The service refuses to issue one; the server must still refuse to honour it.
    """
    raw = f"forged-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        connection = McpConnection(
            user_id=user_id,
            client_id=f"{CLIENT_ID}-forged",
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=1),
        )
        session.add(connection)
        session.flush()
        session.add(
            McpCredential(
                connection_id=connection.id,
                kind="access",
                token_hash=mcp_connections.hash_credential(raw),
                created_at=now,
                last_used_at=now,
                expires_at=now + timedelta(minutes=15),
            )
        )
        session.commit()
        return raw, connection.id


def _forge_project_access(user_id: int, project_id: int) -> str:
    """A connection pinned to `project_id`, written straight into the database.

    The shape `issue` no longer produces: since T15 the service refuses a project the user does
    not own, so a foreign-project connection can only arrive by another write path. The server
    still has to refuse it at call time, which is what this fixture exists to prove.
    """
    raw = f"forged-project-{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        connection = McpConnection(
            user_id=user_id,
            client_id=f"{CLIENT_ID}-forged",
            project_id=project_id,
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=1),
        )
        session.add(connection)
        session.flush()
        session.add(
            McpCredential(
                connection_id=connection.id,
                kind="access",
                token_hash=mcp_connections.hash_credential(raw),
                created_at=now,
                last_used_at=now,
                expires_at=now + timedelta(minutes=15),
            )
        )
        session.commit()
        return raw


def _rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict | None = None,
    *,
    protocol: str | None = PROTOCOL,
    rpc_id: int = 1,
):
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if protocol is not None:
        headers["MCP-Protocol-Version"] = protocol

    body_params = dict(params or {})
    if protocol is not None:
        # S3: each request carries its own version and client metadata, because there is
        # no handshake and no protocol session to remember them. An explicit `_meta`
        # version in the test wins over this default.
        meta = body_params.setdefault("_meta", {})
        meta.setdefault("io.modelcontextprotocol/protocolVersion", protocol)
        meta.setdefault("io.modelcontextprotocol/clientCapabilities", {})
        meta.setdefault(
            "io.modelcontextprotocol/clientInfo", {"name": "test-client", "version": "1"}
        )
    payload = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if body_params:
        payload["params"] = body_params
    return client.post("/mcp", json=payload, headers=headers)


def _result(response) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body
    return body["result"]


def _rpc_error(response, *, status: int = 200) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert "result" not in body, body
    return body["error"]


def _tools_call(client: TestClient, token: str, name: str, arguments: dict):
    response = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _capability_names(capabilities_text: str) -> list[str]:
    """The tool names listed by `assistant.capabilities`."""
    lines = capabilities_text.splitlines()
    if lines and lines[0].startswith("Available in this turn's scope:"):
        lines = lines[1:]
    return [line.split(" — ", 1)[0] for line in lines if line]


def _personal_memory(user_id: int, content: str) -> int:
    with SessionLocal() as session:
        row = tukulpan.upsert(
            session,
            scope="user",
            entity_id=f"user:{user_id}",
            owner_id=user_id,
            proyecto="default",
            topic_key="personal-preference",
            tipo=MemoryType.PREFERENCE,
            titulo="Personal preference",
            contenido=content,
            visibility=MemoryVisibility.GLOBAL,
            producer=MemoryProducer.SYSTEM,
        )
        session.commit()
        return row.id


def _connection(user_id: int, client_id: str = CLIENT_ID) -> McpConnection:
    with SessionLocal() as session:
        row = session.scalar(
            select(McpConnection)
            .where(McpConnection.user_id == user_id, McpConnection.client_id == client_id)
            .order_by(McpConnection.id.desc())
        )
        assert row is not None
        session.expunge(row)
        return row


# ---------------------------------------------------------------------------
# Authentication and the public catalog
# ---------------------------------------------------------------------------


def test_an_unauthenticated_request_gets_the_rfc9728_challenge(monkeypatch):
    client = _client(monkeypatch)
    response = _rpc(client, None, "tools/list")

    assert response.status_code == 401, response.text
    assert response.headers["WWW-Authenticate"] == CHALLENGE
    body = response.text
    assert "resource_metadata=" in response.headers["WWW-Authenticate"]
    # No catalog and no credential material for a caller we did not authenticate.
    assert "tools" not in response.json()
    assert "access_token" not in body
    assert "Traceback" not in body


def test_a_valid_connection_lists_exactly_the_twenty_one_read_only_tools(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    tools = _result(_rpc(client, token, "tools/list"))["tools"]

    assert len(tools) == 21
    assert {tool["name"] for tool in tools} == set(CATALOG)
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True, tool["name"]
        assert tool["annotations"]["title"], tool["name"]
        assert tool["description"], tool["name"]
        assert isinstance(tool["inputSchema"], dict), tool["name"]
        # 2026-07-28: the tool input schema is an object schema at the root.
        assert tool["inputSchema"]["type"] == "object", tool["name"]


def test_a_tecnico_cannot_obtain_a_token_and_a_forged_one_is_refused(monkeypatch):
    client = _client(monkeypatch)
    tecnico_id = _user(role="tecnico")

    with SessionLocal() as session:
        user = session.get(User, tecnico_id)
        with pytest.raises(McpNotEligible):
            mcp_connections.issue(session, user, client_id=CLIENT_ID)
        session.rollback()

    raw, connection_id = _forge_access(tecnico_id)
    response = _rpc(client, raw, "tools/list")

    assert response.status_code == 401, response.text
    assert response.headers["WWW-Authenticate"] == CHALLENGE
    assert "tools" not in response.json()
    # Losing eligibility revokes the connection, and a refusal must persist that change (S14):
    # read it from a new session, so only a committed revocation is visible.
    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at is not None


# ---------------------------------------------------------------------------
# Discovery and per-request protocol version (2026-07-28, stateless)
# ---------------------------------------------------------------------------


def test_server_discover_answers_the_supported_version_and_capabilities(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    result = _result(_rpc(client, token, "server/discover"))

    # The 2026-07-28 DiscoverResult: required cache/result fields, the version list, and the
    # server identity in `_meta` (`io.modelcontextprotocol/serverInfo`).
    assert result["supportedVersions"] == [PROTOCOL]
    assert result["cacheScope"] == "private"
    assert result["resultType"] == "complete"
    assert result["ttlMs"] == 0
    assert isinstance(result["capabilities"], dict)
    assert result["capabilities"]["tools"]["listChanged"] is False
    server_info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
    assert server_info["name"]
    assert server_info["version"]


def test_an_unsupported_protocol_version_is_refused_with_32022(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    error = _rpc_error(
        _rpc(client, token, "tools/list", protocol="1999-01-01"), status=400
    )

    assert error["code"] == -32022
    assert error["data"]["requested"] == "1999-01-01"
    assert error["data"]["supported"] == [PROTOCOL]
    # Fail closed: no fallback to an older revision, and no catalog served either.
    assert "tools" not in error


def test_a_version_mismatch_between_header_and_params_is_refused(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    params = {
        "name": "customers.list",
        "arguments": {"limit": 10},
        "_meta": {"io.modelcontextprotocol/protocolVersion": "2025-11-25"},
    }
    error = _rpc_error(_rpc(client, token, "tools/call", params), status=400)

    assert error["code"] == -32020


def test_a_request_without_the_per_request_envelope_is_refused(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    error = _rpc_error(_rpc(client, token, "tools/list", protocol=None), status=400)

    assert error["code"] == -32602
    assert "_meta" in error["message"]


# ---------------------------------------------------------------------------
# Authorization is per request, never a protocol session
# ---------------------------------------------------------------------------


def test_a_foreign_project_context_fails_the_connection_closed(monkeypatch):
    """S18: a project that is not the connection owner's is not a partial view, it is a refusal."""
    client = _client(monkeypatch)
    owner = _user()
    other = _user()
    with SessionLocal() as session:
        foreign = Project(
            owner_id=other,
            slug=f"mcp-foreign-{uuid.uuid4().hex[:8]}",
            name="Foreign",
            purpose="Not the connection owner's project",
            purpose_embedding=[0.0] * 384,
        )
        session.add(foreign)
        session.commit()
        foreign_id = foreign.id

    # `issue` refuses this project (T15, S18) so the row is forged directly: the point of the
    # test is that the server fails closed on a connection that already exists, whatever wrote it.
    token = _forge_project_access(owner, foreign_id)
    error = _rpc_error(_rpc(client, token, "tools/list"))

    assert error["code"] == -32603
    assert "project" in error["message"].lower()
    assert "tools" not in error


def test_a_revoked_connection_is_refused_on_the_next_request(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    assert _result(_rpc(client, token, "tools/list"))["tools"]

    with SessionLocal() as session:
        connection = session.get(McpConnection, _connection(user_id).id)
        mcp_connections.revoke(session, connection)
        session.commit()

    response = _rpc(client, token, "tools/list")
    assert response.status_code == 401, response.text
    assert "tools" not in response.json()


def test_losing_eligibility_revokes_the_connection_and_the_refusal_commits(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection_id = _connection(user_id).id
    assert _result(_rpc(client, token, "tools/list"))["tools"]

    with SessionLocal() as session:
        user = session.get(User, user_id)
        user.mcp_enabled = False
        session.commit()

    response = _rpc(client, token, "tools/list")
    assert response.status_code == 401, response.text

    # The refusal is what revokes, and it must be durable even though the answer is `401`
    # (S14, L20): a new session sees the committed revocation, not a staged one.
    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at is not None


# ---------------------------------------------------------------------------
# tools/call: closed catalog, tool errors, and isolation over the same server
# ---------------------------------------------------------------------------


def test_an_out_of_catalog_tool_is_refused_by_name_and_writes_nothing(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    result = _tools_call(
        client,
        token,
        "memory.write",
        {
            "titulo": "MCP server door",
            "contenido": "This row must never be written by an out-of-catalog call.",
            "topic_key": "agent:mcp-server-door",
            "tipo": "discovery",
            "visibility": "global",
        },
    )

    assert result["isError"] is True
    assert "memory.write" in result["content"][0]["text"]
    assert "Traceback" not in json.dumps(result)

    with SessionLocal() as session:
        assert session.scalar(
            select(func.count())
            .select_from(Memory)
            .where(Memory.topic_key == "agent:mcp-server-door")
        ) == 0


def test_capabilities_over_mcp_lists_exactly_the_tools_this_connection_advertises(monkeypatch):
    from app.services.prompts import load_assistant_config

    client = _client(monkeypatch)
    token = _access_token(_user(role="admin"))
    advertised = [tool["name"] for tool in _result(_rpc(client, token, "tools/list"))["tools"]]

    # The catalog stays closed at the twenty-one reviewed read-only tools; settings.read is not part of it.
    assert len(advertised) == 21
    assert set(advertised) == set(CATALOG)

    result = _tools_call(client, token, "assistant.capabilities", {})
    assert result["isError"] is False
    capabilities = json.loads(result["content"][0]["text"])["result"]
    names = _capability_names(capabilities["capabilities"])

    assert capabilities["tool_count"] == len(advertised)
    assert set(names) == set(advertised)
    assert len(names) == len(advertised)
    # The global role whitelist is much larger; the MCP answer must never report it.
    global_whitelist = load_assistant_config(role="admin").tools_whitelist
    assert len(global_whitelist) > len(advertised)
    assert capabilities["tool_count"] != len(global_whitelist)


def test_capabilities_over_mcp_follows_a_narrowed_connection_catalog(monkeypatch):
    import app.mcp.catalog as catalog
    import app.mcp.server as server

    client = _client(monkeypatch)
    token = _access_token(_user(role="admin"))
    narrowed = ("assistant.capabilities", "memory.read", "memory.search")
    monkeypatch.setattr(server, "tool_names_for", lambda *args, **kwargs: narrowed)
    monkeypatch.setattr(catalog, "tool_names_for", lambda *args, **kwargs: narrowed)

    advertised = [tool["name"] for tool in _result(_rpc(client, token, "tools/list"))["tools"]]
    assert set(advertised) == set(narrowed)

    result = _tools_call(client, token, "assistant.capabilities", {})
    assert result["isError"] is False
    capabilities = json.loads(result["content"][0]["text"])["result"]
    names = _capability_names(capabilities["capabilities"])

    assert capabilities["tool_count"] == len(narrowed)
    assert set(names) == set(advertised)
    assert len(names) < 21

    # A catalog tool outside the narrowed connection catalog stays refused.
    refused = _tools_call(client, token, "customers.list", {"limit": 10})
    assert refused["isError"] is True
    assert "customers.list" in refused["content"][0]["text"]


def test_a_tool_failure_is_is_error_and_not_a_stack_trace(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    result = _tools_call(client, token, "conversations.transcript", {"conversation_id": 999_999})

    assert result["isError"] is True
    text = result["content"][0]["text"]
    assert "conversation not found" in text
    assert "Traceback" not in text
    assert "File \"" not in text


def test_invalid_tool_arguments_are_is_error_and_not_a_protocol_error(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    response = _rpc(
        client,
        token,
        "tools/call",
        {"name": "memory.read", "arguments": {"scope": "personal", "limit": 999}},
    )
    body = response.json()

    assert "error" not in body, body
    result = body["result"]
    assert result["isError"] is True
    assert "invalid arguments for memory.read" in result["content"][0]["text"]


def test_settings_read_is_not_part_of_the_mcp_catalog(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user(role="admin"))
    advertised = {tool["name"] for tool in _result(_rpc(client, token, "tools/list"))["tools"]}

    assert "settings.read" not in advertised
    refused = _tools_call(client, token, "settings.read", {})
    assert refused["isError"] is True
    assert "settings.read" in refused["content"][0]["text"]


def test_two_users_of_the_same_role_get_their_own_personal_memory_through_the_server(monkeypatch):
    client = _client(monkeypatch)
    user_a = _user()
    user_b = _user()
    private_a = _personal_memory(user_a, "A prefiere resúmenes breves.")
    private_b = _personal_memory(user_b, "B prefiere tablas extensas.")
    token_a = _access_token(user_a)
    token_b = _access_token(user_b)

    for token, own, other in ((token_a, private_a, private_b), (token_b, private_b, private_a)):
        result = _tools_call(client, token, "memory.read", {"scope": "personal", "limit": 20})
        assert result["isError"] is False
        payload = json.loads(result["content"][0]["text"])
        ids = {row["id"] for row in payload["result"]}
        assert own in ids
        assert other not in ids


# ---------------------------------------------------------------------------
# The per-user catalog is filtered by role and by the project ceiling (S11, S12)
# ---------------------------------------------------------------------------


def test_the_per_user_catalog_never_advertises_a_tool_the_role_cannot_execute():
    from app.chat.assistant.tools.registry import is_tool_allowed_for_role
    from app.mcp.catalog import list_tools_for

    with SessionLocal() as session:
        names = {entry["name"] for entry in list_tools_for(session, role="tecnico")}

    assert names < set(CATALOG)
    assert "customers.list" not in names
    assert "memory.read" in names
    assert "assistant.capabilities" in names
    for name in names:
        assert is_tool_allowed_for_role(name, "tecnico"), name

    # The closed catalog wins even for a role that may execute the tool: `memory.write` is
    # authorized for an admin in the shared layer, and still not part of this surface.
    with SessionLocal() as session:
        admin_names = {entry["name"] for entry in list_tools_for(session, role="admin")}
    assert "memory.write" not in admin_names


def test_the_per_user_catalog_reads_the_project_ceiling_structurally():
    from app.mcp.catalog import list_tools_for
    from app.services.project_config import ToolCeilingUnreadable

    with SessionLocal() as session:
        user = User(
            username=f"mcp-ceiling-{uuid.uuid4().hex[:12]}",
            password_hash="test-hash",
            role=UserRole.OPERADOR,
        )
        session.add(user)
        session.flush()
        project = Project(
            owner_id=user.id,
            slug=f"mcp-ceiling-{uuid.uuid4().hex[:8]}",
            name="Ceiling",
            purpose="The project ceiling is read, not guessed",
            purpose_embedding=[0.0] * 384,
            config={"tool_policy": {"opt_in_enabled": []}},
        )
        session.add(project)
        session.flush()

        # Every v1 tool is tier "default", so an empty opt-in ceiling removes nothing (S12).
        assert {entry["name"] for entry in list_tools_for(session, role="operador", project=project)} == set(CATALOG)

        project.config = {"tool_policy": {"opt_in_enabled": "not-a-list"}}
        with pytest.raises(ToolCeilingUnreadable):
            list_tools_for(session, role="operador", project=project)
