"""T10 — the panel surface for MCP eligibility and connections (S10, S13, S14, S19).

S10 decides the authority model: the admin enables a user, the user consents inside OAuth,
and the admin revokes. This file is that model's panel half:

* the flag is per user and off by default, `admin` only, idempotent and audited;
* `tecnico` never becomes eligible, and the refusal leaves the flag untouched (S13);
* an admin reads every connection with its owner, client, project and timestamps; an
  `operador` reads only its own and revoking another user's answers not-found (S10, S17);
* revoking is terminal and immediate — the credentials die with the connection — and
  revoking one user's connection never touches another user's connection to the same
  client (S10, S14);
* no response body carries a token, a hash or any credential material (S19).
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import AuditLog, McpConnection, McpCredential, User
from app.services import mcp_connections

PASSWORD = "mcp-admin-pass"
CLIENT_ID = "chatgpt"
ADMIN = "mcp-admin"
OWNER_A = "mcp-owner-a"
OWNER_B = "mcp-owner-b"

# Key fragments that would mean credential material reached a response body (S19).
FORBIDDEN_KEY_PARTS = ("token", "hash", "secret", "credential", "password")


def _login(client, username: str, password: str = PASSWORD) -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200


def _logout(client) -> None:
    assert client.post("/panel/api/logout").status_code == 200


def _user(make_user, username: str, role: str = "operador", *, mcp_enabled: bool = False) -> int:
    """Create a panel user; the eligibility flag is opt-in, as the schema default is."""
    user_id = make_user(username, PASSWORD, role=role)
    if mcp_enabled:
        with SessionLocal() as session:
            session.get(User, user_id).mcp_enabled = True
            session.commit()
    return user_id


def _connect(
    user_id: int,
    *,
    client_id: str = CLIENT_ID,
    client_name: str = "ChatGPT",
    project_id: int | None = None,
) -> tuple[int, str, str]:
    """Open a connection through the service, so the row is one a real flow would make."""
    with SessionLocal() as session:
        issued = mcp_connections.issue(
            session,
            session.get(User, user_id),
            client_id=client_id,
            client_name=client_name,
            project_id=project_id,
        )
        session.commit()
        return issued.connection.id, issued.access_token, issued.refresh_token


def _stored(connection_id: int) -> McpConnection:
    with SessionLocal() as session:
        return session.get(McpConnection, connection_id)


def _flag(user_id: int) -> bool:
    with SessionLocal() as session:
        return session.get(User, user_id).mcp_enabled


def _claims(payload) -> list[str]:
    """Every key reachable in a JSON payload, whatever its depth."""
    if isinstance(payload, dict):
        found = []
        for key, value in payload.items():
            found.append(key)
            found.extend(_claims(value))
        return found
    if isinstance(payload, list):
        found = []
        for value in payload:
            found.extend(_claims(value))
        return found
    return []


def _assert_no_credentials(response, secrets: tuple[str, ...] = ()) -> None:
    """A response body is data about a connection, never the means to use it (S19)."""
    leaked = [key for key in _claims(response.json()) if any(part in key.lower() for part in FORBIDDEN_KEY_PARTS)]
    assert leaked == [], f"credential-shaped keys in the response: {leaked}"
    for secret in secrets:
        assert secret not in response.text
        assert hashlib.sha256(secret.encode()).hexdigest() not in response.text


# The two actions this surface writes; `auth.login` and friends belong to other routes.
MCP_ACTIONS = ("user.mcp_eligibility", "mcp.connection_revoke")


def _audit_actions() -> list[str]:
    """The MCP audit trail in order, so an unrelated `auth.login` cannot mask a gap."""
    with SessionLocal() as session:
        return [
            entry.action
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action.in_(MCP_ACTIONS)).order_by(AuditLog.id)
            ).all()
        ]


def _admin(client, make_user) -> int:
    user_id = _user(make_user, ADMIN, role="admin", mcp_enabled=True)
    _login(client, ADMIN)
    return user_id


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("get", "/panel/api/mcp/connections", {}),
        ("get", "/panel/api/mcp/connections/mine", {}),
        ("delete", "/panel/api/mcp/connections/1", {}),
        ("get", "/panel/api/users/1/mcp", {}),
        ("put", "/panel/api/users/1/mcp", {"json": {"enabled": True}}),
    ],
)
def test_mcp_endpoints_answer_json_auth_errors_without_a_redirect(client, method, path, kwargs):
    response = getattr(client, method)(path, follow_redirects=False, **kwargs)

    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}
    assert response.headers["content-type"].startswith("application/json")
    assert "location" not in response.headers


def test_admin_enables_a_user_idempotently_and_audits_the_change(client, make_user):
    _admin(client, make_user)
    user_id = _user(make_user, OWNER_A)

    first = client.put(f"/panel/api/users/{user_id}/mcp", json={"enabled": True})
    assert first.status_code == 200, first.text
    assert first.json()["mcp_enabled"] is True
    assert first.json()["eligible"] is True
    assert _flag(user_id) is True

    again = client.put(f"/panel/api/users/{user_id}/mcp", json={"enabled": True})
    assert again.status_code == 200
    assert _flag(user_id) is True
    # Idempotent: an unchanged flag is not a second audit entry.
    assert _audit_actions() == ["user.mcp_eligibility"]

    disabled = client.put(f"/panel/api/users/{user_id}/mcp", json={"enabled": False})
    assert disabled.status_code == 200
    assert disabled.json()["mcp_enabled"] is False
    assert _flag(user_id) is False

    with SessionLocal() as session:
        entries = session.scalars(select(AuditLog).where(AuditLog.action == "user.mcp_eligibility").order_by(AuditLog.id)).all()
    assert [entry.actor for entry in entries] == [ADMIN, ADMIN]
    assert [entry.entity for entry in entries] == ["user", "user"]
    assert [entry.entity_id for entry in entries] == [str(user_id), str(user_id)]
    assert entries[0].before == {"mcp_enabled": False}
    assert entries[0].after == {"mcp_enabled": True, "revoked_connections": 0}
    assert entries[1].before == {"mcp_enabled": True}
    assert entries[1].after == {"mcp_enabled": False, "revoked_connections": 0}


def test_enabling_a_tecnico_is_refused_and_changes_nothing(client, make_user):
    _admin(client, make_user)
    technician_id = _user(make_user, "mcp-technician", role="tecnico")

    refused = client.put(f"/panel/api/users/{technician_id}/mcp", json={"enabled": True})

    assert refused.status_code == 409
    assert "tecnico" in refused.json()["detail"]
    assert _flag(technician_id) is False
    assert _audit_actions() == []

    # Disabling is always allowed, so the control is not a trap for a technician.
    allowed = client.put(f"/panel/api/users/{technician_id}/mcp", json={"enabled": False})
    assert allowed.status_code == 200
    assert allowed.json()["role"] == "tecnico"
    assert allowed.json()["eligible"] is False
    assert _flag(technician_id) is False


def test_the_own_block_carries_the_same_verdict_so_a_tecnico_is_told_the_rule(client, make_user):
    """S13 in the self view: a `tecnico` is not sent to ask for a flag that cannot help."""
    _user(make_user, "mcp-self-technician", role="tecnico")
    _login(client, "mcp-self-technician")

    mine = client.get("/panel/api/mcp/connections/mine").json()

    assert mine["role"] == "tecnico"
    assert mine["eligible"] is False
    assert mine["denial_reason"] == "role_not_eligible"
    assert mine["connections"] == []


def test_the_block_reports_why_access_is_denied_and_not_only_the_flag(client, make_user):
    """The flag is not the state: an inactive account with the flag on is not 'enabled'.

    `eligible` alone cannot be acted on — the surface has to know whether the refusal is the
    admin's decision (reversible here) or a rule (not reversible here), so the reason travels.
    """
    _admin(client, make_user)
    inactive_id = _user(make_user, "mcp-inactive", mcp_enabled=True)
    with SessionLocal() as session:
        session.get(User, inactive_id).active = False
        session.commit()

    inactive = client.get(f"/panel/api/users/{inactive_id}/mcp").json()
    assert inactive["mcp_enabled"] is True
    assert inactive["eligible"] is False
    assert inactive["denial_reason"] == "user_inactive"

    technician_id = _user(make_user, "mcp-technician-reason", role="tecnico")
    technician = client.get(f"/panel/api/users/{technician_id}/mcp").json()
    assert technician["denial_reason"] == "role_not_eligible"

    flag_off_id = _user(make_user, "mcp-flag-off")
    flag_off = client.get(f"/panel/api/users/{flag_off_id}/mcp").json()
    assert (flag_off["eligible"], flag_off["denial_reason"]) == (False, "flag_disabled")

    eligible_id = _user(make_user, "mcp-eligible", mcp_enabled=True)
    eligible = client.get(f"/panel/api/users/{eligible_id}/mcp").json()
    assert (eligible["eligible"], eligible["denial_reason"]) == (True, None)


def test_only_an_admin_reaches_the_eligibility_control(client, make_user):
    user_a = _user(make_user, OWNER_A)
    _login(client, OWNER_A)

    response = client.put(f"/panel/api/users/{user_a}/mcp", json={"enabled": True})
    assert response.status_code == 403
    assert client.get(f"/panel/api/users/{user_a}/mcp").status_code == 403
    assert _flag(user_a) is False


def test_disabling_eligibility_revokes_the_live_connection(client, make_user):
    _admin(client, make_user)
    user_id = _user(make_user, OWNER_A, mcp_enabled=True)
    connection_id, access, refresh = _connect(user_id)

    response = client.put(f"/panel/api/users/{user_id}/mcp", json={"enabled": False})

    assert response.status_code == 200
    assert response.json()["connections"][0]["state"] == "revoked"
    assert _stored(connection_id).revoked_at is not None
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        assert mcp_connections.rotate_refresh(session, refresh) is None
        entry = session.scalars(select(AuditLog).where(AuditLog.action == "user.mcp_eligibility")).one()
    assert entry.after == {"mcp_enabled": False, "revoked_connections": 1}


def test_admin_sees_every_connection_and_an_operador_only_its_own(client, make_user):
    _admin(client, make_user)
    user_a = _user(make_user, OWNER_A, mcp_enabled=True)
    user_b = _user(make_user, OWNER_B, mcp_enabled=True)
    connection_a, access_a, _ = _connect(user_a, client_name="ChatGPT A")
    connection_b, _, _ = _connect(user_b, client_name="ChatGPT B")

    own_block = client.get(f"/panel/api/users/{user_a}/mcp")
    assert own_block.status_code == 200
    assert own_block.json()["user_id"] == user_a
    assert own_block.json()["role"] == "operador"
    assert own_block.json()["mcp_enabled"] is True
    _assert_no_credentials(own_block, (access_a,))

    every = client.get("/panel/api/mcp/connections")
    assert every.status_code == 200
    _assert_no_credentials(every, (access_a,))
    connections = {item["id"]: item for item in every.json()["connections"]}
    assert set(connections) == {connection_a, connection_b}
    # The admin reads the owner of each connection, not only the connection data.
    assert connections[connection_a]["owner"]["username"] == OWNER_A
    assert connections[connection_b]["owner"]["username"] == OWNER_B
    assert connections[connection_a]["client_name"] == "ChatGPT A"
    for item in connections.values():
        assert set(item) == {
            "id",
            "client_id",
            "client_name",
            "project",
            "owner",
            "created_at",
            "last_used_at",
            "revoked_at",
            "state",
        }
        assert item["state"] == "live"
        assert item["revoked_at"] is None

    _logout(client)
    _login(client, OWNER_A)
    denied = client.get("/panel/api/mcp/connections")
    assert denied.status_code == 403
    assert denied.json() == {"detail": "admin role required"}

    mine = client.get("/panel/api/mcp/connections/mine")
    assert mine.status_code == 200
    _assert_no_credentials(mine, (access_a,))
    assert [item["id"] for item in mine.json()["connections"]] == [connection_a]
    assert mine.json()["mcp_enabled"] is True

    _logout(client)
    _login(client, OWNER_B)
    assert [item["id"] for item in client.get("/panel/api/mcp/connections/mine").json()["connections"]] == [connection_b]


def test_revocation_is_terminal_immediate_and_idempotent(client, make_user):
    _admin(client, make_user)
    user_id = _user(make_user, OWNER_A, mcp_enabled=True)
    connection_id, access, refresh = _connect(user_id)

    first = client.delete(f"/panel/api/mcp/connections/{connection_id}")
    assert first.status_code == 200, first.text
    body = first.json()["connection"]
    assert body["id"] == connection_id
    assert body["state"] == "revoked"
    assert body["revoked_at"] is not None
    _assert_no_credentials(first, (access, refresh))

    revoked_at = _stored(connection_id).revoked_at
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        assert mcp_connections.rotate_refresh(session, refresh) is None
        credentials = session.scalars(select(McpCredential).where(McpCredential.connection_id == connection_id)).all()
        assert credentials
        assert all(credential.revoked_at is not None for credential in credentials)

    again = client.delete(f"/panel/api/mcp/connections/{connection_id}")
    assert again.status_code == 200
    assert again.json()["connection"]["revoked_at"] == body["revoked_at"]
    assert _stored(connection_id).revoked_at == revoked_at
    # One audit entry for the transition, not one per repeated request.
    assert _audit_actions().count("mcp.connection_revoke") == 1

    missing = client.delete("/panel/api/mcp/connections/999999")
    assert missing.status_code == 404


def test_revoking_one_connection_leaves_another_users_connection_to_the_same_client_alive(client, make_user):
    """S10: the OAuth client is not the connection — one revocation is one connection."""
    _admin(client, make_user)
    user_a = _user(make_user, OWNER_A, mcp_enabled=True)
    user_b = _user(make_user, OWNER_B, mcp_enabled=True)
    connection_a, _, _ = _connect(user_a)
    connection_b, access_b, refresh_b = _connect(user_b)

    _logout(client)
    _login(client, OWNER_A)
    assert client.delete(f"/panel/api/mcp/connections/{connection_a}").status_code == 200

    _logout(client)
    _login(client, OWNER_B)
    mine = client.get("/panel/api/mcp/connections/mine")
    assert [item["state"] for item in mine.json()["connections"]] == ["live"]
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access_b) is not None
        assert mcp_connections.rotate_refresh(session, refresh_b) is not None
    assert _stored(connection_a).revoked_at is not None
    assert _stored(connection_b).revoked_at is None


def test_an_operador_cannot_revoke_another_users_connection(client, make_user):
    user_a = _user(make_user, OWNER_A, mcp_enabled=True)
    user_b = _user(make_user, OWNER_B, mcp_enabled=True)
    connection_b, access_b, _ = _connect(user_b)

    _login(client, OWNER_A)
    refused = client.delete(f"/panel/api/mcp/connections/{connection_b}")

    assert refused.status_code == 404
    assert _stored(connection_b).revoked_at is None
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access_b) is not None
    assert "mcp.connection_revoke" not in _audit_actions()


def test_recorded_audit_identifies_the_actor_and_the_connection_without_secrets(client, make_user):
    _admin(client, make_user)
    user_id = _user(make_user, OWNER_A, mcp_enabled=True)
    connection_id, access, _ = _connect(user_id)

    client.delete(f"/panel/api/mcp/connections/{connection_id}")

    with SessionLocal() as session:
        entry = session.scalars(select(AuditLog).where(AuditLog.action == "mcp.connection_revoke")).one()
    assert entry.actor == ADMIN
    assert entry.entity == "mcp_connection"
    assert entry.entity_id == str(connection_id)
    assert access not in repr(entry.before)
    assert access not in repr(entry.after)
