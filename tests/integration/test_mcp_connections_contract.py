"""T5 contract — the security-state transitions of an MCP connection.

These are the transitions T3/T4 depend on, and the ones a refusal must not lose. The session
factory has `autoflush=False`, so the service flushes the revocations it stages while
refusing: the caller still owns the commit, and the hard contract is that a caller commits
even when the answer is a refusal. Without that flush, a caller that returns a refusal
without committing would silently discard a revocation (S14).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text

from app.db import SessionLocal
from app.models import McpConnection, McpCredential, User, UserRole
from app.services import mcp_connections
from app.services.users import hash_password


def _user(username: str, role: str = "operador") -> int:
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password("pass"),
            role=UserRole(role),
            active=True,
            mcp_enabled=True,
        )
        session.add(user)
        session.commit()
        return user.id


def _issue(
    user_id: int, *, client_id: str = "chatgpt"
) -> tuple[int, str, str]:
    with SessionLocal() as session:
        issued = mcp_connections.issue(
            session,
            session.get(User, user_id),
            client_id=client_id,
            client_name="ChatGPT",
        )
        session.commit()
        return issued.connection.id, issued.access_token, issued.refresh_token


def _live_connection_count(session, user_id: int) -> int:
    return session.scalar(
        select(func.count())
        .select_from(McpConnection)
        .where(
            McpConnection.user_id == user_id,
            McpConnection.revoked_at.is_(None),
        )
    )


def test_role_loss_refuses_the_next_call_and_revokes_on_commit():
    user_id = _user("contract-role-loss", "operador")
    connection_id, access, refresh = _issue(user_id)

    # S13/S14: losing an eligible role revokes; a change between eligible roles would not.
    with SessionLocal() as session:
        session.get(User, user_id).role = UserRole.TECNICO
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        # autoflush is off, so only the service's flush makes the staged revocation
        # readable from the database before the caller commits.
        session.expire_all()
        assert session.get(McpConnection, connection_id).revoked_at is not None
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at is not None
        assert mcp_connections.rotate_refresh(session, refresh) is None


def test_reuse_after_an_admin_revoke_never_revives_the_connection():
    user_id = _user("contract-reuse-revoked")
    connection_id, _, refresh = _issue(user_id)

    with SessionLocal() as session:
        mcp_connections.revoke(session, session.get(McpConnection, connection_id))
        session.commit()

    with SessionLocal() as session:
        revoked_at = session.get(McpConnection, connection_id).revoked_at
        assert revoked_at is not None

    with SessionLocal() as session:
        assert mcp_connections.rotate_refresh(session, refresh) is None
        session.commit()

    with SessionLocal() as session:
        connection = session.get(McpConnection, connection_id)
        assert connection.revoked_at == revoked_at
        credentials = session.scalars(
            select(McpCredential).where(McpCredential.connection_id == connection_id)
        ).all()
        assert credentials
        assert all(row.revoked_at is not None for row in credentials)


def test_revoking_one_users_connection_leaves_anothers_on_the_same_client_live():
    first_user = _user("contract-client-a")
    second_user = _user("contract-client-b")
    first_connection, first_access, _ = _issue(first_user, client_id="chatgpt")
    second_connection, second_access, second_refresh = _issue(
        second_user, client_id="chatgpt"
    )
    assert first_connection != second_connection

    with SessionLocal() as session:
        mcp_connections.revoke(session, session.get(McpConnection, first_connection))
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, first_access) is None
        assert mcp_connections.resolve_access(session, second_access) is not None
        session.commit()

    with SessionLocal() as session:
        rotated = mcp_connections.rotate_refresh(session, second_refresh)
        assert rotated is not None
        assert rotated.connection.id == second_connection
        session.commit()


def test_legacy_default_namespace_connection_without_a_project_resolves_and_rotates():
    user_id = _user("contract-legacy-default")
    connection_id, access, refresh = _issue(user_id)

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).project_id is None
        assert mcp_connections.resolve_access(session, access) is not None
        session.commit()

    with SessionLocal() as session:
        rotated = mcp_connections.rotate_refresh(session, refresh)
        assert rotated is not None
        assert rotated.connection.project_id is None
        session.commit()


def test_expired_connection_refuses_access_and_refresh():
    user_id = _user("contract-expired")
    connection_id, access, refresh = _issue(user_id)

    with SessionLocal() as session:
        session.get(McpConnection, connection_id).expires_at = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        )
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        assert mcp_connections.rotate_refresh(session, refresh) is None
        session.commit()


def test_a_new_issue_supersedes_and_revokes_the_previous_connection():
    user_id = _user("contract-supersede")
    old_connection, old_access, old_refresh = _issue(user_id)
    new_connection, new_access, new_refresh = _issue(user_id)
    assert new_connection != old_connection

    with SessionLocal() as session:
        assert session.get(McpConnection, old_connection).revoked_at is not None
        assert session.get(McpConnection, new_connection).revoked_at is None
        assert mcp_connections.resolve_access(session, old_access) is None
        assert mcp_connections.resolve_access(session, new_access) is not None
        assert mcp_connections.rotate_refresh(session, old_refresh) is None
        session.commit()

    with SessionLocal() as session:
        rotated = mcp_connections.rotate_refresh(session, new_refresh)
        assert rotated is not None
        assert rotated.connection.id == new_connection
        session.commit()

    with SessionLocal() as session:
        assert _live_connection_count(session, user_id) == 1


# The exact column sets: any new column is a deliberate review, because a permission stored
# under a neutral name (`attrs`, `caps`) would pass a name-based check (S7).
EXPECTED_CONNECTION_COLUMNS = {
    "id",
    "user_id",
    "client_id",
    "client_name",
    "project_id",
    "created_at",
    "last_used_at",
    "expires_at",
    "revoked_at",
}
EXPECTED_CREDENTIAL_COLUMNS = {
    "id",
    "connection_id",
    "kind",
    "token_hash",
    "created_at",
    "last_used_at",
    "expires_at",
    "revoked_at",
    "replaced_by_hash",
}


def test_connection_table_column_sets_are_exact():
    with SessionLocal() as session:
        rows = session.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_name IN ('mcp_connections', 'mcp_credentials')"
            )
        ).all()
    actual: dict[str, set[str]] = {}
    for table, column in rows:
        actual.setdefault(table, set()).add(column)
    assert actual == {
        "mcp_connections": EXPECTED_CONNECTION_COLUMNS,
        "mcp_credentials": EXPECTED_CREDENTIAL_COLUMNS,
    }, f"S7: an exact column set, so any new column is a deliberate review. Found {actual}"
