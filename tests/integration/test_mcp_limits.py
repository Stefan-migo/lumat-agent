"""T9 — audit identity, quotas and size caps on the MCP surface (S19, S20).

Two things the spec makes observable, and this file observes them through the public
surface (`POST /mcp`) rather than through the helpers that implement them:

* **Who did it.** A connection is audited as `mcp:user:{user_id}:conn:{connection_id}` — the
  stable internal connection id, never the client's display name — and anything without a
  valid credential is audited as `mcp:unauthenticated`, never attributed to a user. `after`
  carries the tool, the outcome, the reason, the `project_id` and the client name; never a
  credential, a code, an authorization header or a tool result.
* **How much may be done.** 60 tool calls per rolling minute per connection, counted in the
  database so it holds across workers and restarts; the 61st answers `429` with
  `Retry-After` and executes nothing. Requests without a credential are bounded by their own
  IP bucket. Results are capped by a per-tool `limit` ceiling and a byte budget that
  advertises itself as truncation, and the request body has its own bound.

Every refusal here also pins S14/L20: a refusal is not a read-only outcome. Whatever
`resolve_access` staged (a revocation, `last_used_at`) must reach the database even when the
answer is `401` or `429`, so the assertions read it back from a *new* session.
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
from app.models import AuditLog, Customer, McpConnection, McpRateEvent, User, UserRole
from app.mcp import MCP_PATH, catalog, limits
from app.mcp.limits import cap_payload
from app.mcp.oauth import router as oauth_router
from app.mcp.server import router as server_router
from app.services import mcp_connections

PUBLIC_BASE_URL = "https://mcp.lumat.test"
ISSUER = "https://panel.lumat.test"
CLIENT_ID = "chatgpt-pre-registered"
PRM_URL = f"{PUBLIC_BASE_URL}/.well-known/oauth-protected-resource"
SCOPE = "mcp:read"
PROTOCOL = "2026-07-28"
CHALLENGE = f'Bearer resource_metadata="{PRM_URL}", scope="{SCOPE}"'

# S20 verbatim, pinned as literals: the spec fixes the number and the window, so a change
# to the constant has to be argued here rather than absorbed silently.
TOOL_CALLS_PER_MINUTE = 60
RESULT_LIMIT_CEILING = 20
RESULT_BYTE_CAP = 32 * 1024


@pytest.fixture(autouse=True)
def _settings_do_not_leak_between_tests():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Helpers: a real app, a real credential, the wire shapes the client sends
# ---------------------------------------------------------------------------


def _client(monkeypatch) -> TestClient:
    monkeypatch.setenv("MCP_PUBLIC_BASE_URL", PUBLIC_BASE_URL)
    monkeypatch.setenv("MCP_AUTHORIZATION_SERVER_URL", ISSUER)
    monkeypatch.setenv("MCP_CLIENT_ID", CLIENT_ID)
    get_settings.cache_clear()
    return TestClient(create_app())


def _user(*, role: str = "operador", mcp_enabled: bool = True) -> int:
    with SessionLocal() as session:
        user = User(
            username=f"mcp-limits-{uuid.uuid4().hex[:12]}",
            password_hash="test-hash",
            role=UserRole(role),
        )
        user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _issue(user_id: int) -> mcp_connections.IssuedCredentials:
    """The real issuance path, so the credential the tests carry is a real one."""
    with SessionLocal() as session:
        issued = mcp_connections.issue(
            session,
            session.get(User, user_id),
            client_id=CLIENT_ID,
            client_name="ChatGPT",
        )
        session.commit()
        return issued


def _access_token(user_id: int) -> str:
    return _issue(user_id).access_token


def _connection(user_id: int) -> McpConnection:
    with SessionLocal() as session:
        row = session.scalar(
            select(McpConnection)
            .where(McpConnection.user_id == user_id, McpConnection.client_id == CLIENT_ID)
            .order_by(McpConnection.id.desc())
        )
        assert row is not None, "the connection this test needs was never opened"
        session.expunge(row)
        return row


def _headers(token: str | None, *, protocol: str | None = PROTOCOL) -> dict[str, str]:
    headers: dict[str, str] = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if protocol is not None:
        headers["MCP-Protocol-Version"] = protocol
    return headers


def _envelope(params: dict | None, *, protocol: str | None = PROTOCOL) -> dict:
    body = dict(params or {})
    if protocol is not None:
        meta = body.setdefault("_meta", {})
        meta.setdefault("io.modelcontextprotocol/protocolVersion", protocol)
        meta.setdefault("io.modelcontextprotocol/clientCapabilities", {})
        meta.setdefault(
            "io.modelcontextprotocol/clientInfo", {"name": "test-client", "version": "1"}
        )
    return body


def _rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict | None = None,
    *,
    protocol: str | None = PROTOCOL,
    rpc_id: int = 1,
):
    payload = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    body = _envelope(params, protocol=protocol)
    if body:
        payload["params"] = body
    return client.post("/mcp", json=payload, headers=_headers(token, protocol=protocol))


def _tools_call(client: TestClient, token: str, name: str, arguments: dict) -> dict:
    response = _rpc(client, token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" not in body, body
    return body["result"]


def _audit_rows() -> list[AuditLog]:
    with SessionLocal() as session:
        rows = list(session.scalars(select(AuditLog).order_by(AuditLog.id)))
        for row in rows:
            session.expunge(row)
        return rows


def _rate_rows(bucket: str | None = None) -> int:
    with SessionLocal() as session:
        statement = select(func.count()).select_from(McpRateEvent)
        if bucket is not None:
            statement = statement.where(McpRateEvent.bucket == bucket)
        return session.scalar(statement)


def _fake_tool(monkeypatch, payload: dict | None = None) -> list[str]:
    """Replace the adapter with a recorder: executions become observable, not inferred."""
    executed: list[str] = []

    def fake_call(session, name, arguments, **kwargs):
        executed.append(name)
        return payload if payload is not None else {"status": "completed", "tool": name, "result": []}

    monkeypatch.setattr("app.mcp.server.call_tool", fake_call)
    return executed


# ---------------------------------------------------------------------------
# One owner for `/mcp`
# ---------------------------------------------------------------------------


def test_the_protected_path_has_exactly_one_owner():
    """The T2 `401` placeholder is gone: the transport owns `/mcp`, and only it (T9 debt)."""
    assert [route.path for route in server_router.routes] == [MCP_PATH]
    assert MCP_PATH not in [getattr(route, "path", None) for route in oauth_router.routes]


# ---------------------------------------------------------------------------
# S20 — the per-connection quota
# ---------------------------------------------------------------------------


def test_the_quota_allows_exactly_sixty_tool_calls_and_refuses_the_sixty_first(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)
    executed = _fake_tool(monkeypatch)

    for index in range(TOOL_CALLS_PER_MINUTE):
        result = _tools_call(client, token, "customers.list", {"limit": 5})
        assert result["isError"] is False, index

    refused = _rpc(client, token, "tools/call", {"name": "customers.list", "arguments": {"limit": 5}})

    assert refused.status_code == 429, refused.text
    assert int(refused.headers["Retry-After"]) >= 1
    assert refused.json()["limit"] == TOOL_CALLS_PER_MINUTE
    assert refused.json()["window_seconds"] == 60
    # No execution and no extra row in the window: the refusal is not a 61st call.
    assert len(executed) == TOOL_CALLS_PER_MINUTE
    assert _rate_rows(f"connection:{connection.id}") == TOOL_CALLS_PER_MINUTE

    # ... and it is audited as a rejection, by the connection, with the reason.
    denials = [row for row in _audit_rows() if (row.after or {}).get("outcome") == "denied"]
    assert len(denials) == 1
    denial = denials[0]
    assert denial.actor == f"mcp:user:{user_id}:conn:{connection.id}"
    assert denial.action == "mcp.tool.call"
    assert denial.entity_id == "customers.list"
    assert denial.after["reason"] == "rate_limited"
    assert denial.after["quota_limit"] == TOOL_CALLS_PER_MINUTE
    assert denial.after["quota_window_seconds"] == 60


def test_the_counter_lives_in_the_database_so_two_workers_share_it():
    """Two independent sessions are two workers: a quota kept in memory would not transfer."""
    user_id = _user()
    _access_token(user_id)
    connection_id = _connection(user_id).id

    with SessionLocal() as worker_a:
        connection = worker_a.get(McpConnection, connection_id)
        for _ in range(TOOL_CALLS_PER_MINUTE):
            assert limits.allow_tool_call(worker_a, connection).allowed is True
            worker_a.commit()

    with SessionLocal() as worker_b:
        connection = worker_b.get(McpConnection, connection_id)
        decision = limits.allow_tool_call(worker_b, connection)
        assert decision.allowed is False
        assert decision.used == TOOL_CALLS_PER_MINUTE
        assert decision.retry_after >= 1
        worker_b.rollback()

    # A third, fresh session agrees: the count is data, not process state.
    assert _rate_rows(f"connection:{connection_id}") == TOOL_CALLS_PER_MINUTE


def test_a_quota_refusal_still_commits_what_resolve_access_wrote(monkeypatch):
    """S14/L20: a `429` is a refusal, and a refusal is not a read-only outcome."""
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)
    _fake_tool(monkeypatch)

    stale = datetime.now(timezone.utc) - timedelta(days=1)
    with SessionLocal() as session:
        live = session.get(McpConnection, connection.id)
        live.last_used_at = stale
        for _ in range(TOOL_CALLS_PER_MINUTE):
            limits.allow_tool_call(session, live)
        session.commit()

    response = _rpc(client, token, "tools/call", {"name": "project.list", "arguments": {}})
    assert response.status_code == 429, response.text

    with SessionLocal() as session:
        # Only a committed `last_used_at` from `resolve_access` is visible here.
        assert session.get(McpConnection, connection.id).last_used_at > stale


def test_the_tool_quota_does_not_count_listing_or_discovery(monkeypatch):
    """S20 counts *tool calls*: discovery and listing are not tool executions."""
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)
    executed = _fake_tool(monkeypatch)

    with SessionLocal() as session:
        live = session.get(McpConnection, connection.id)
        for _ in range(TOOL_CALLS_PER_MINUTE):
            limits.allow_tool_call(session, live)
        session.commit()

    assert _rpc(client, token, "tools/list").status_code == 200
    assert _rpc(client, token, "server/discover").status_code == 200
    # The quota is still exactly saturated by the tool calls: listing did not refill it.
    assert _rate_rows(f"connection:{connection.id}") == TOOL_CALLS_PER_MINUTE
    assert _rpc(client, token, "tools/call", {"name": "project.list", "arguments": {}}).status_code == 429
    assert executed == []


# ---------------------------------------------------------------------------
# S19/S20 — requests without a credential
# ---------------------------------------------------------------------------


def test_an_unauthenticated_flood_is_bounded_by_ip_and_audited_as_unauthenticated(monkeypatch):
    client = _client(monkeypatch)

    for index in range(TOOL_CALLS_PER_MINUTE):
        response = _rpc(client, None, "tools/list")
        assert response.status_code == 401, index
        # The previous behaviour of this path still holds: the RFC 9728 challenge.
        assert response.headers["WWW-Authenticate"] == CHALLENGE

    flood = _rpc(client, None, "tools/list")
    assert flood.status_code == 429, flood.text
    assert int(flood.headers["Retry-After"]) >= 1

    rows = _audit_rows()
    assert len(rows) == TOOL_CALLS_PER_MINUTE
    assert {row.actor for row in rows} == {limits.UNAUTHENTICATED_ACTOR}
    assert all("mcp:user:" not in row.actor for row in rows)
    assert all((row.after or {})["outcome"] == "denied" for row in rows)
    assert all((row.after or {})["reason"] == limits.MISSING_CREDENTIAL for row in rows)
    # The bucket refusal does not add a row of its own: a refusing bucket must not amplify
    # writes for a caller that has no credential at all.
    assert _rate_rows() == TOOL_CALLS_PER_MINUTE


def test_an_invalid_credential_is_audited_as_unauthenticated_never_as_a_user(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)

    response = _rpc(client, f"forged-{token}", "tools/list")

    assert response.status_code == 401, response.text
    rows = _audit_rows()
    assert [row.actor for row in rows] == [limits.UNAUTHENTICATED_ACTOR]
    assert rows[0].after["reason"] == limits.INVALID_CREDENTIAL


# ---------------------------------------------------------------------------
# S19 — the actor, and what the audit row may contain
# ---------------------------------------------------------------------------


def test_a_valid_call_is_audited_as_the_connection_not_the_client_display_name(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)

    _tools_call(client, token, "project.list", {})

    rows = _audit_rows()
    assert len(rows) == 1
    row = rows[0]
    # S19 verbatim: the stable internal connection id, never the display name.
    assert row.actor == f"mcp:user:{user_id}:conn:{connection.id}"
    assert "ChatGPT" not in row.actor
    assert row.action == "mcp.tool.call"
    assert row.entity == "mcp_tool"
    assert row.entity_id == "project.list"
    assert row.after["tool"] == "project.list"
    assert row.after["outcome"] == "ok"
    assert row.after["reason"] is None
    assert row.after["project_id"] is None
    assert row.after["client_name"] == "ChatGPT"
    assert row.after["truncated"] is False
    assert row.after["bytes"] > 0


def test_a_rejection_is_audited_with_the_same_actor_and_its_reason(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)

    result = _tools_call(client, token, "memory.write", {"titulo": "nope"})

    assert result["isError"] is True
    assert "memory.write" in result["content"][0]["text"]
    row = _audit_rows()[0]
    assert row.actor == f"mcp:user:{user_id}:conn:{connection.id}"
    assert row.after["outcome"] == "denied"
    assert "memory.write" in row.after["reason"]


def test_a_tool_error_is_audited_as_error_with_its_reason(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)

    result = _tools_call(client, token, "conversations.transcript", {"conversation_id": 987654})

    assert result["isError"] is True
    row = _audit_rows()[0]
    assert row.actor == f"mcp:user:{user_id}:conn:{connection.id}"
    assert row.after["outcome"] == "error"
    assert "conversation not found" in row.after["reason"]
    # An error result has no size to report: sizes describe what was returned, not refused.
    assert "bytes" not in row.after


def test_no_credential_material_reaches_any_audit_row(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    issued = _issue(user_id)

    _tools_call(client, issued.access_token, "project.list", {})
    _rpc(client, f"forged-{issued.access_token}", "tools/list")
    _rpc(client, None, "tools/list")

    rows = _audit_rows()
    assert len(rows) >= 3
    dumped = json.dumps(
        [
            {
                "actor": row.actor,
                "action": row.action,
                "entity": row.entity,
                "entity_id": row.entity_id,
                "before": row.before,
                "after": row.after,
            }
            for row in rows
        ],
        default=str,
    )
    assert issued.access_token not in dumped
    assert issued.refresh_token not in dumped
    assert "bearer" not in dumped.lower()
    forbidden = {"authorization", "token", "access_token", "refresh_token", "code", "verifier", "secret"}
    for row in rows:
        assert not forbidden & set(row.after or {})
        assert not forbidden & set(row.before or {})


# ---------------------------------------------------------------------------
# S14/L20 — a revocation staged by `resolve_access` survives the refusal
# ---------------------------------------------------------------------------


def test_losing_eligibility_still_commits_the_revocation_on_a_saturated_connection(monkeypatch):
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    connection = _connection(user_id)
    executed = _fake_tool(monkeypatch)

    with SessionLocal() as session:
        live = session.get(McpConnection, connection.id)
        for _ in range(TOOL_CALLS_PER_MINUTE):
            limits.allow_tool_call(session, live)
        session.get(User, user_id).mcp_enabled = False
        session.commit()

    # Authorization decides before the quota does: a lost eligibility is never a 429, and
    # the revocation it stages must reach the database even though the answer is a refusal.
    response = _rpc(client, token, "tools/call", {"name": "project.list", "arguments": {}})

    assert response.status_code == 401, response.text
    assert executed == []
    with SessionLocal() as session:
        assert session.get(McpConnection, connection.id).revoked_at is not None


# ---------------------------------------------------------------------------
# S20 — size limits: the `limit` ceiling, the byte cap, the request body
# ---------------------------------------------------------------------------


def test_a_limit_above_the_ceiling_is_refused_and_the_ceiling_is_named(monkeypatch):
    """Pinned choice: the `limit` ceiling is refused, never silently clamped (S20)."""
    client = _client(monkeypatch)
    user_id = _user()
    token = _access_token(user_id)
    with SessionLocal() as session:
        for index in range(30):
            session.add(Customer(phone_e164=f"+56988{index:06d}", name=f"Cliente {index}"))
        session.commit()

    refused = _tools_call(client, token, "customers.list", {"limit": 9999})

    assert refused["isError"] is True
    message = refused["content"][0]["text"]
    # The refusal names both numbers, so a client learns the ceiling instead of a schema bound.
    assert "9999" in message
    assert str(RESULT_LIMIT_CEILING) in message
    denial = _audit_rows()[0]
    assert denial.after["outcome"] == "denied"
    assert denial.after["limit"] == RESULT_LIMIT_CEILING
    assert "9999" in denial.after["reason"]

    # Inside the ceiling the same tool still serves a full page.
    served = _tools_call(client, token, "customers.list", {"limit": RESULT_LIMIT_CEILING})
    assert served["isError"] is False
    payload = json.loads(served["content"][0]["text"])
    assert payload["status"] == "completed"
    assert len(payload["result"]) == RESULT_LIMIT_CEILING


def test_a_result_over_the_byte_cap_is_truncated_and_says_so_in_the_payload(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    rows = [{"id": index, "name": "x" * 400} for index in range(200)]
    _fake_tool(monkeypatch, {"status": "completed", "result": rows})

    result = _tools_call(client, token, "customers.list", {"limit": 5})

    text = result["content"][0]["text"]
    assert len(text.encode()) <= RESULT_BYTE_CAP
    payload = json.loads(text)
    # The caller must be able to tell a partial page from a complete one.
    assert payload["truncated"] is True
    assert payload["byte_limit"] == RESULT_BYTE_CAP
    assert payload["available"] == len(rows)
    assert 0 < payload["returned"] < len(rows)
    assert len(payload["result"]) == payload["returned"]
    assert payload["original_bytes"] > RESULT_BYTE_CAP

    row = _audit_rows()[0]
    assert row.after["truncated"] is True
    assert row.after["bytes"] <= RESULT_BYTE_CAP
    # Sizes and counts only: the row never carries the result it describes.
    assert "result" not in row.after
    assert "x" * 400 not in json.dumps(row.after)


def test_cap_payload_trims_oversized_failed_messages_dict_and_keeps_context_metadata():
    fields = ["id", "text"]
    rows = [[index, f"T{index}" + "x" * 400] for index in range(200)]
    payload = {
        "tool": "conversations.failed_messages",
        "status": "completed",
        "read_only": True,
        "result": {
            "timezone": "America/Santiago",
            "fields": fields,
            "rows": rows,
            "has_more": False,
        },
    }
    original_bytes = limits.payload_bytes(payload)
    assert original_bytes > RESULT_BYTE_CAP

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["truncated"] is True
    assert capped["byte_limit"] == RESULT_BYTE_CAP
    assert capped["original_bytes"] == original_bytes
    assert capped["tool"] == "conversations.failed_messages"
    result = capped["result"]
    assert isinstance(result, dict)
    assert set(result) == {"timezone", "fields", "rows", "has_more"}
    assert result["timezone"] == "America/Santiago"
    assert result["fields"] == fields
    assert 0 < len(result["rows"]) < len(rows)
    assert result["rows"] == rows[: len(result["rows"])]
    assert result["has_more"] is True
    assert capped["returned"] == len(result["rows"])
    assert capped["available"] == len(rows)

    payload_with_more = {**payload, "result": {**payload["result"], "has_more": True}}
    capped_more, truncated_more = cap_payload(payload_with_more)
    assert truncated_more is True
    assert capped_more["result"]["has_more"] is True


def test_cap_payload_zero_rows_fit_keeps_empty_rows_and_distinguishes_truncation():
    fields = ["id", "text"]
    rows = [[index, "x" * (RESULT_BYTE_CAP + 100)] for index in range(3)]
    payload = {
        "status": "completed",
        "result": {
            "timezone": "America/Santiago",
            "fields": fields,
            "rows": rows,
            "has_more": False,
        },
    }

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["truncated"] is True
    assert capped["returned"] == 0
    assert capped["available"] == 3
    assert capped["result"] == {
        "timezone": "America/Santiago",
        "fields": fields,
        "rows": [],
        "has_more": True,
    }
    assert "note" not in capped


def test_cap_payload_leaves_empty_rows_dict_untouched_without_truncation_marker():
    payload = {
        "status": "completed",
        "result": {
            "timezone": "America/Santiago",
            "fields": ["id", "text"],
            "rows": [],
            "has_more": False,
        },
    }
    before = json.dumps(payload, default=str)

    capped, truncated = cap_payload(payload)

    assert truncated is False
    assert capped == payload
    assert "truncated" not in capped
    assert "truncated" not in capped["result"]
    assert json.dumps(capped, default=str) == before


def test_cap_payload_trims_oversized_operational_history_and_keeps_section_has_more_truthful():
    cases = [{"id": index, "summary": f"case-{index}-" + "x" * 2000} for index in range(5)]
    appointments = [
        {"id": index, "service": f"appt-{index}-" + "y" * 2000} for index in range(20)
    ]
    payload = {
        "status": "completed",
        "result": {
            "cases": cases,
            "appointments": appointments,
            "has_more": {"cases": False, "appointments": False},
        },
    }
    original_bytes = limits.payload_bytes(payload)
    assert original_bytes > RESULT_BYTE_CAP

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["truncated"] is True
    assert capped["byte_limit"] == RESULT_BYTE_CAP
    assert capped["original_bytes"] == original_bytes
    result = capped["result"]
    assert isinstance(result, dict)
    assert set(result) == {"cases", "appointments", "has_more"}
    # Documented deterministic order: appointments are trimmed from the end first.
    assert result["cases"] == cases
    assert 0 < len(result["appointments"]) < len(appointments)
    assert result["appointments"] == appointments[: len(result["appointments"])]
    assert result["has_more"] == {"cases": False, "appointments": True}
    assert capped["returned"] == len(result["cases"]) + len(result["appointments"])
    assert capped["available"] == len(cases) + len(appointments)


def test_cap_payload_operational_history_zero_rows_fit_and_preserves_true_has_more():
    payload = {
        "status": "completed",
        "result": {
            "cases": [{"id": 1, "summary": "x" * (RESULT_BYTE_CAP + 100)}],
            "appointments": [{"id": 2, "service": "y" * (RESULT_BYTE_CAP + 100)}],
            "has_more": {"cases": False, "appointments": True},
        },
    }

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["truncated"] is True
    assert capped["returned"] == 0
    assert capped["available"] == 2
    assert capped["result"] == {
        "cases": [],
        "appointments": [],
        "has_more": {"cases": True, "appointments": True},
    }


def test_cap_payload_known_rows_dict_falls_back_when_marker_cannot_fit():
    payload = {
        "status": "completed",
        "result": {
            "fields": ["x" * (RESULT_BYTE_CAP + 100)],
            "rows": [],
            "has_more": False,
        },
    }
    original_bytes = limits.payload_bytes(payload)

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["result"] is None
    assert capped["returned"] == 0
    assert capped["truncated"] is True
    assert capped["byte_limit"] == RESULT_BYTE_CAP
    assert capped["original_bytes"] == original_bytes
    assert capped["note"] == (
        "The complete result exceeds the MCP response budget, and no part of it fits."
    )


def test_cap_payload_oversized_unknown_dict_result_keeps_truncation_only_fallback():
    payload = {
        "status": "completed",
        "result": {"id": 1, "summary": "s" * (RESULT_BYTE_CAP + 1000)},
    }
    original_bytes = limits.payload_bytes(payload)

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["result"] is None
    assert capped["returned"] == 0
    assert capped["truncated"] is True
    assert capped["byte_limit"] == RESULT_BYTE_CAP
    assert capped["original_bytes"] == original_bytes
    assert capped["note"] == (
        "The complete result exceeds the MCP response budget, and no part of it fits."
    )


def test_cap_payload_oversized_nonconforming_rows_dict_keeps_truncation_only_fallback():
    payload = {
        "status": "completed",
        "result": {
            "fields": "not-a-list",
            "rows": [[1, "x" * (RESULT_BYTE_CAP + 100)]],
            "has_more": False,
        },
    }

    capped, truncated = cap_payload(payload)

    assert truncated is True
    assert limits.payload_bytes(capped) <= RESULT_BYTE_CAP
    assert capped["result"] is None
    assert capped["returned"] == 0
    assert capped["truncated"] is True
    assert capped["note"] == (
        "The complete result exceeds the MCP response budget, and no part of it fits."
    )


def test_a_request_body_above_the_cap_is_refused_without_execution(monkeypatch):
    client = _client(monkeypatch)
    token = _access_token(_user())
    executed = _fake_tool(monkeypatch)

    response = _rpc(
        client,
        token,
        "tools/call",
        {"name": "customers.search", "arguments": {"query": "x" * (70 * 1024)}},
    )

    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == -32600
    assert executed == []
    assert _audit_rows() == []


# ---------------------------------------------------------------------------
# S19 — paid provider tools stay unreachable
# ---------------------------------------------------------------------------


def test_the_paid_tools_are_never_executable_from_the_mcp_surface(monkeypatch):
    """A future catalog change must not be able to enable a billed call quietly."""
    client = _client(monkeypatch)
    token = _access_token(_user())
    executed = _fake_tool(monkeypatch)

    paid = ("chatbot.simulate", "chatbot.eval_regression", "web.search", "web.fetch")
    for name in paid:
        assert limits.cost_allowed_for(name) is False, name
        assert name not in catalog.CATALOG_NAMES, name
        result = _tools_call(client, token, name, {})
        assert result["isError"] is True, name
        assert "cost" in result["content"][0]["text"].lower(), name

    assert executed == []
    # `kb.retrieve` parses a local ONNX embedding (registry.py:1401), so it bills nothing and
    # stays allowed; every catalog tool must stay cost-allowed too.
    assert limits.cost_allowed_for("kb.retrieve") is True
    for name in catalog.CATALOG_NAMES:
        assert limits.cost_allowed_for(name) is True, name

    denials = [row for row in _audit_rows() if row.after["outcome"] == "denied"]
    assert len(denials) == len(paid)


def test_the_quota_lock_is_bounded_and_the_database_reclaims_a_stranded_session():
    """A held quota lock must not take the whole API down (incident 2026-12-14).

    A session abandoned mid-transaction kept `pg_advisory_xact_lock` for minutes, later requests
    stacked behind it, the thread pool drained and the panel answered 504. Two layers stop that:
    the caller's wait is bounded, and Postgres ends a transaction that sits idle too long.
    """
    import time

    from sqlalchemy import event, text

    from app.db import SessionLocal

    seen: list[str] = []

    with SessionLocal() as session:
        connection = session.connection()

        def capture(_conn, _cursor, statement, _params, _ctx, _many):
            seen.append(" ".join(statement.split()))

        event.listen(connection, "before_cursor_execute", capture)
        try:
            from app.mcp import limits as limits_module

            limits_module.allow(session, bucket=f"probe:{int(time.time())}", limit=5)
        finally:
            event.remove(connection, "before_cursor_execute", capture)
        session.rollback()

    lock_index = next(
        index for index, statement in enumerate(seen) if "pg_advisory_xact_lock" in statement
    )
    assert "lock_timeout" in seen[lock_index - 1], seen
    assert "3s" in seen[lock_index - 1], seen

    # The role carries the idle-transaction ceiling the migration sets.
    with SessionLocal() as session:
        config = session.scalar(text("select rolconfig from pg_roles where rolname = 'lumat'"))
    assert config is not None
    assert "idle_in_transaction_session_timeout=30s" in config, config

