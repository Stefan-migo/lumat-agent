"""T5 — persistence for MCP connections and the per-user eligibility flag.

S7, S10, S13, S14 and S18 are pinned here, at the storage layer only: T3/T4 own the
authorization and token endpoints, so nothing in this file speaks HTTP.

The connection is data, not policy. It records who connected, from which client, and to
which project, plus hashed credentials and lifecycle timestamps. It stores no role, no
whitelist, no tool ceiling and no cost permission (S7): those resolve per call from
current server state, and `test_connection_tables_store_no_permissions` fails loudly the
day one is denormalized in.

Credentials follow `PanelSession`: only a SHA-256 hash reaches the database, the access
credential lives minutes, and the refresh credential is single-use. Presenting an
already-rotated refresh is reuse, and reuse revokes the whole connection (S14).

`project_id` is nullable because the legacy `default` business namespace has no project
row, and its FK is ON DELETE CASCADE: a deleted project must not leave a connection
alive pointing at a row that no longer exists, nor silently turn it into `default`
(S18 fails closed). `Project` declares no ORM relationship, so the cascade has to live on
the foreign key itself.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.db import SessionLocal
from app.models import McpConnection, McpCredential, Project, User, UserRole
from app.services import mcp_connections
from app.services.users import hash_password


def _user(
    username: str,
    role: str = "operador",
    *,
    mcp_enabled: bool | None = True,
    active: bool = True,
) -> int:
    """Create a user; `mcp_enabled=None` omits the flag so the schema default decides."""
    with SessionLocal() as session:
        user = User(
            username=username,
            password_hash=hash_password("pass"),
            role=UserRole(role),
            active=active,
        )
        if mcp_enabled is not None:
            user.mcp_enabled = mcp_enabled
        session.add(user)
        session.commit()
        return user.id


def _project(owner_id: int, slug: str = "mcp-project") -> int:
    with SessionLocal() as session:
        project = Project(
            owner_id=owner_id,
            slug=slug,
            name=slug.title(),
            purpose="MCP connection scope",
            purpose_embedding=[0.0] * 384,
        )
        session.add(project)
        session.commit()
        return project.id


def _issue(user_id: int, *, client_id: str = "chatgpt", project_id: int | None = None):
    with SessionLocal() as session:
        issued = mcp_connections.issue(
            session,
            session.get(User, user_id),
            client_id=client_id,
            client_name="ChatGPT",
            project_id=project_id,
        )
        session.commit()
        return issued.connection.id, issued.access_token, issued.refresh_token


def _table_text(session, table: str) -> str:
    """Every stored value of a table, flattened, to search for a plaintext credential."""
    rows = session.execute(text(f"SELECT * FROM {table}")).all()
    return " ".join(str(value) for row in rows for value in row)


def test_connection_round_trips_and_credentials_are_hashed_at_rest():
    user_id = _user("mcp-roundtrip", "admin")
    project_id = _project(user_id)
    connection_id, access, refresh = _issue(user_id, project_id=project_id)

    with SessionLocal() as session:
        connection = session.get(McpConnection, connection_id)
        assert connection.user_id == user_id
        assert connection.client_id == "chatgpt"
        assert connection.client_name == "ChatGPT"
        assert connection.project_id == project_id
        assert connection.revoked_at is None
        assert connection.created_at is not None
        assert connection.last_used_at >= connection.created_at
        assert connection.expires_at > connection.created_at

        credentials = session.scalars(
            select(McpCredential).where(McpCredential.connection_id == connection_id)
        ).all()
        by_kind = {row.kind: row for row in credentials}
        assert set(by_kind) == {"access", "refresh"}
        assert by_kind["access"].token_hash == mcp_connections.hash_credential(access)
        assert by_kind["refresh"].token_hash == mcp_connections.hash_credential(refresh)
        # Exact lifetimes: access is minutes, the connection and its refresh are 30 days.
        assert by_kind["access"].expires_at == connection.created_at + timedelta(minutes=15)
        assert connection.expires_at == connection.created_at + timedelta(days=30)
        assert by_kind["refresh"].expires_at == connection.expires_at

        stored = _table_text(session, "mcp_credentials") + _table_text(session, "mcp_connections")
        assert access not in stored
        assert refresh not in stored
        assert mcp_connections.hash_credential(access) in stored
        assert mcp_connections.hash_credential(refresh) in stored


def test_last_used_at_advances_on_use_and_not_on_a_rejected_credential():
    user_id = _user("mcp-last-used")
    connection_id, access, _ = _issue(user_id)
    backdated = datetime.now(timezone.utc) - timedelta(hours=2)

    with SessionLocal() as session:
        session.get(McpConnection, connection_id).last_used_at = backdated
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, "not-a-real-token") is None
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).last_used_at == backdated

    with SessionLocal() as session:
        resolved = mcp_connections.resolve_access(session, access)
        assert resolved is not None
        assert resolved.id == connection_id
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).last_used_at > backdated


def test_rejections_leave_connection_and_credential_last_used_at_untouched():
    stale = datetime.now(timezone.utc) - timedelta(hours=2)

    def stale_connection(username: str) -> tuple[int, int, str, int]:
        user_id = _user(username)
        connection_id, access, _ = _issue(user_id)
        with SessionLocal() as session:
            credential = session.scalar(
                select(McpCredential).where(
                    McpCredential.token_hash == mcp_connections.hash_credential(access)
                )
            )
            session.get(McpConnection, connection_id).last_used_at = stale
            credential.last_used_at = stale
            session.commit()
            return user_id, connection_id, access, credential.id

    def assert_untouched(connection_id: int, credential_id: int) -> None:
        with SessionLocal() as session:
            assert session.get(McpConnection, connection_id).last_used_at == stale
            assert session.get(McpCredential, credential_id).last_used_at == stale

    # An expired access credential.
    _, connection_id, access, credential_id = stale_connection("mcp-stale-expired")
    with SessionLocal() as session:
        session.get(McpCredential, credential_id).expires_at = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        )
        session.commit()
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        session.commit()
    assert_untouched(connection_id, credential_id)

    # A revoked access credential.
    _, connection_id, access, credential_id = stale_connection("mcp-stale-revoked")
    with SessionLocal() as session:
        session.get(McpCredential, credential_id).revoked_at = datetime.now(timezone.utc)
        session.commit()
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        session.commit()
    assert_untouched(connection_id, credential_id)

    # A user who lost eligibility: the call is refused and the connection is revoked, but
    # the usage timestamps of the connection and the credential must not move.
    user_id, connection_id, access, credential_id = stale_connection("mcp-stale-ineligible")
    with SessionLocal() as session:
        session.get(User, user_id).mcp_enabled = False
        session.commit()
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        session.commit()
    assert_untouched(connection_id, credential_id)


def test_rotation_makes_the_old_refresh_dead_and_reuse_revokes_the_connection():
    user_id = _user("mcp-rotation")
    connection_id, old_access, old_refresh = _issue(user_id)

    with SessionLocal() as session:
        connection = session.get(McpConnection, connection_id)
        created_at, expires_at = connection.created_at, connection.expires_at

    with SessionLocal() as session:
        rotated = mcp_connections.rotate_refresh(session, old_refresh)
        assert rotated is not None
        assert rotated.connection.id == connection_id
        assert rotated.refresh_token != old_refresh
        session.commit()
        new_access, new_refresh = rotated.access_token, rotated.refresh_token

    with SessionLocal() as session:
        # Rotation does not extend the connection nor the live refresh credential.
        connection = session.get(McpConnection, connection_id)
        assert connection.created_at == created_at
        assert connection.expires_at == expires_at
        live_refresh = session.scalar(
            select(McpCredential).where(
                McpCredential.connection_id == connection_id,
                McpCredential.kind == "refresh",
                McpCredential.revoked_at.is_(None),
            )
        )
        assert live_refresh is not None
        assert live_refresh.token_hash == mcp_connections.hash_credential(new_refresh)
        assert live_refresh.expires_at == expires_at

    with SessionLocal() as session:
        # Rotation replaces the refresh credential; it does not cut a live access token short.
        assert mcp_connections.resolve_access(session, old_access) is not None
        assert mcp_connections.resolve_access(session, new_access) is not None
        session.commit()

    # Presenting the rotated-away refresh is reuse: the whole connection dies.
    with SessionLocal() as session:
        assert mcp_connections.rotate_refresh(session, old_refresh) is None
        # autoflush is off; the service flushes the reuse revocation before returning.
        session.expire_all()
        assert session.get(McpConnection, connection_id).revoked_at is not None
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at is not None
        assert mcp_connections.resolve_access(session, new_access) is None
        assert mcp_connections.rotate_refresh(session, new_refresh) is None


def test_revocation_is_immediate_terminal_and_cannot_be_flipped_back():
    user_id = _user("mcp-revoked", "admin")
    connection_id, access, refresh = _issue(user_id)

    with SessionLocal() as session:
        mcp_connections.revoke(session, session.get(McpConnection, connection_id))
        session.commit()
        revoked_at = session.get(McpConnection, connection_id).revoked_at
        assert revoked_at is not None

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        assert mcp_connections.rotate_refresh(session, refresh) is None
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at == revoked_at
        credentials = session.scalars(
            select(McpCredential).where(McpCredential.connection_id == connection_id)
        ).all()
        assert credentials
        assert all(row.revoked_at is not None for row in credentials)

    # A later authorization opens a NEW connection; the revoked row is never revived.
    with SessionLocal() as session:
        replacement = mcp_connections.issue(
            session, session.get(User, user_id), client_id="chatgpt"
        )
        session.commit()
        assert replacement.connection.id != connection_id

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at == revoked_at


def test_eligibility_needs_the_admin_flag_and_never_covers_tecnico():
    # S10: the flag is off by default, so a row created without it is not eligible.
    default_id = _user("mcp-default", "admin", mcp_enabled=None)
    with SessionLocal() as session:
        default_user = session.get(User, default_id)
        assert default_user.mcp_enabled is False
        assert mcp_connections.eligibility_denial(default_user) == mcp_connections.FLAG_DISABLED

    fresh_id = _user("mcp-fresh", "operador", mcp_enabled=False)
    with SessionLocal() as session:
        fresh = session.get(User, fresh_id)
        assert fresh.mcp_enabled is False
        assert mcp_connections.eligibility_denial(fresh) == mcp_connections.FLAG_DISABLED
        assert mcp_connections.is_eligible(fresh) is False
        fresh.mcp_enabled = True
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.eligibility_denial(session.get(User, fresh_id)) is None
        assert mcp_connections.is_eligible(session.get(User, fresh_id)) is True

    technician_id = _user("mcp-technician", "tecnico", mcp_enabled=True)
    with SessionLocal() as session:
        technician = session.get(User, technician_id)
        assert technician.mcp_enabled is True
        assert (
            mcp_connections.eligibility_denial(technician)
            == mcp_connections.ROLE_NOT_ELIGIBLE
        )
        assert mcp_connections.is_eligible(technician) is False

    admin_id = _user("mcp-admin", "admin", mcp_enabled=True)
    inactive_id = _user("mcp-inactive", "operador", mcp_enabled=True, active=False)
    with SessionLocal() as session:
        assert mcp_connections.is_eligible(session.get(User, admin_id)) is True
        assert (
            mcp_connections.eligibility_denial(session.get(User, inactive_id))
            == mcp_connections.USER_INACTIVE
        )


def test_authorization_predicate_refuses_when_the_flag_is_off():
    user_id = _user("mcp-not-enabled", "operador", mcp_enabled=False)
    with SessionLocal() as session:
        user = session.get(User, user_id)
        assert mcp_connections.eligibility_denial(user) == mcp_connections.FLAG_DISABLED
        with pytest.raises(mcp_connections.McpNotEligible) as excinfo:
            mcp_connections.issue(session, user, client_id="chatgpt")
        assert excinfo.value.reason == mcp_connections.FLAG_DISABLED
        # Asserted before any rollback: a refusal must not stage a connection, so a later
        # rollback cannot be what makes this pass.
        assert not any(isinstance(obj, McpConnection) for obj in session.new)
        assert list(session.dirty) == []


def test_losing_eligibility_revokes_the_connection_and_fails_the_next_call():
    user_id = _user("mcp-loses-flag", "operador")
    connection_id, access, refresh = _issue(user_id)

    with SessionLocal() as session:
        session.get(User, user_id).mcp_enabled = False
        session.commit()

    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, access) is None
        session.commit()

    with SessionLocal() as session:
        assert session.get(McpConnection, connection_id).revoked_at is not None
        assert mcp_connections.rotate_refresh(session, refresh) is None


def test_deleting_the_project_deletes_the_connection_instead_of_orphaning_it():
    user_id = _user("mcp-project-delete")
    project_id = _project(user_id, slug="mcp-deleted")
    connection_id, access, refresh = _issue(user_id, project_id=project_id)

    with SessionLocal() as session:
        session.delete(session.get(Project, project_id))
        session.commit()

    with SessionLocal() as session:
        assert session.get(Project, project_id) is None
        assert session.get(User, user_id) is not None
        # ON DELETE CASCADE: no orphan, and no silent fall back to the `default` namespace.
        assert session.get(McpConnection, connection_id) is None
        assert (
            session.scalar(
                select(func.count())
                .select_from(McpConnection)
                .where(McpConnection.user_id == user_id)
            )
            == 0
        ), "a deleted project must not leave a connection pointing at it, nor a detached one"
        assert mcp_connections.resolve_access(session, access) is None
        assert mcp_connections.rotate_refresh(session, refresh) is None


# A connection is data, never a permission set. Two layers, because a permission can hide
# behind a neutral name: the exact column set forces a deliberate review of every new
# column (`attrs jsonb` or `caps` would fail here), and the name check catches the obvious.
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
PERMISSION_COLUMN = re.compile(
    r"role|whitelist|allowlist|permission|scope|tier|ceiling|techo|cost|tool",
    re.IGNORECASE,
)


def test_issuing_in_a_project_the_user_does_not_own_is_refused_and_stores_nothing():
    """S18: a foreign project fails closed, exactly like a missing one.

    The refusal happens at issuance, so no connection row is ever written for a project the user
    cannot read — and the answer cannot be used to learn that the project exists, because the
    missing-project case below produces the same one.
    """
    owner_id = _user("mcp-project-owner")
    other_id = _user("mcp-project-other")
    foreign_project = _project(owner_id, slug="mcp-foreign")

    with SessionLocal() as session:
        with pytest.raises(mcp_connections.McpProjectRefused) as refusal:
            mcp_connections.issue(
                session,
                session.get(User, other_id),
                client_id="chatgpt",
                project_id=foreign_project,
            )
        session.rollback()

    assert refusal.value.reason == mcp_connections.PROJECT_NOT_OWNED
    with SessionLocal() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(McpConnection)
                .where(McpConnection.user_id == other_id)
            )
            == 0
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(McpCredential)
                .where(
                    McpCredential.connection_id.in_(
                        select(McpConnection.id).where(McpConnection.user_id == other_id)
                    )
                )
            )
            == 0
        )


def test_issuing_in_a_project_that_does_not_exist_is_the_same_refusal():
    user_id = _user("mcp-project-missing")

    with SessionLocal() as session:
        with pytest.raises(mcp_connections.McpProjectRefused) as refusal:
            mcp_connections.issue(
                session, session.get(User, user_id), client_id="chatgpt", project_id=999_999
            )
        session.rollback()

    # Same reason as a foreign project: the answer never confirms which of the two it was.
    assert refusal.value.reason == mcp_connections.PROJECT_NOT_OWNED


def test_a_racing_insert_supersedes_the_row_it_did_not_see(monkeypatch):
    """The unique index on a live identity is a race, not an error the user should see.

    Two authorizations in flight both read "no open connection" and both insert; the second one
    hits `uq_mcp_connections_live_identity`. The winner is exactly the row this call was about to
    supersede, so it gets revoked and the insert retried — one live row, no IntegrityError, and
    the loser's credentials never coexist with the winner's.
    """
    user_id = _user("mcp-race")
    winner_id, winner_access, winner_refresh = _issue(user_id)

    # The window: this request read before the other one committed. One call blind, then normal.
    real_open = mcp_connections._open_connection
    seen = {"calls": 0}

    def blind_once(*args, **kwargs):
        seen["calls"] += 1
        return None if seen["calls"] == 1 else real_open(*args, **kwargs)

    monkeypatch.setattr(mcp_connections, "_open_connection", blind_once)

    with SessionLocal() as session:
        issued = mcp_connections.issue(session, session.get(User, user_id), client_id="chatgpt")
        session.commit()

    # The race really happened: one blind read, then the retry's read found the winner.
    assert seen["calls"] == 2, "the insert never collided, so nothing raced here"

    with SessionLocal() as session:
        rows = session.scalars(
            select(McpConnection).where(McpConnection.user_id == user_id)
        ).all()
        live = [row for row in rows if row.revoked_at is None]
        assert len(rows) == 2, "the superseded row is kept, never deleted"
        assert len(live) == 1
        assert live[0].id == issued.connection.id
        assert session.get(McpConnection, winner_id).revoked_at is not None

    # The winning pair died with its connection; the racing pair is the one that works.
    with SessionLocal() as session:
        assert mcp_connections.resolve_access(session, winner_access) is None
        assert mcp_connections.rotate_refresh(session, winner_refresh) is None
        assert mcp_connections.resolve_access(session, issued.access_token) is not None
        session.commit()


def test_connection_tables_store_no_permissions():
    with SessionLocal() as session:
        rows = session.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_name IN ('mcp_connections', 'mcp_credentials')"
            )
        ).all()
        assert rows, "mcp_connections and mcp_credentials must exist"
        actual: dict[str, set[str]] = {}
        for table, column in rows:
            actual.setdefault(table, set()).add(column)
        assert actual == {
            "mcp_connections": EXPECTED_CONNECTION_COLUMNS,
            "mcp_credentials": EXPECTED_CREDENTIAL_COLUMNS,
        }, (
            "S7: an exact column set, so any new column (even a neutrally named one such "
            f"as attrs or caps) is a deliberate review. Found {actual}"
        )
        offending = sorted(
            f"{table}.{column}" for table, column in rows if PERMISSION_COLUMN.search(column)
        )
        assert offending == [], (
            "S7 forbids denormalizing permissions onto the connection: role, whitelist, "
            f"tool ceiling and cost flags resolve per call from server state. Found {offending}"
        )
