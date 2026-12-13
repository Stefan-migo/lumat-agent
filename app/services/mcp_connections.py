"""Persistent OAuth connections for the MCP surface and their eligibility gate.

lumat-mcp S7, S10, S13, S14 and S18 live here. The connection row is data: it never holds a
role, a whitelist, a tool ceiling or a cost permission, because permissions resolve per call
from current server state. Two things do live here, and both are meant to be hard to forget:

* `eligibility_denial` is the single gate. The authorization endpoint, the token endpoint
  and per-call resolution all call it, so a flag, role or active-state change fails closed
  on the next request instead of depending on a check someone remembered to duplicate.
  `admin` and `operador` are the only eligible roles; `tecnico` never becomes eligible (S13).
* Credentials are opaque and stored only as SHA-256 hashes, the `PanelSession` discipline.
  The access credential lives minutes; the refresh credential is single-use, and presenting
  a rotated one is reuse that revokes the whole connection (S14). A revoked connection can
  never be revived by a refresh credential.

The caller owns the transaction: these helpers stage work and flush, they never commit.

**Hard contract — a caller must commit even when the answer is a refusal.** The reuse path
and the eligibility-loss path change security state (they revoke the connection); the
helpers flush that change so it is visible inside the calling session, but only the caller's
commit makes it durable. Returning a refusal and skipping the commit would silently discard
the revocation, so a refusal is never a read-only outcome.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import McpConnection, McpCredential, Project, User, UserRole

# S13: only the two business roles are ever eligible. `tecnico` keeps the assistant only.
ELIGIBLE_ROLES = frozenset({UserRole.ADMIN, UserRole.OPERADOR})

# S14: access tokens are minutes, not hours. The connection's absolute lifetime is the
# refresh lifetime, and rotation does not extend it.
ACCESS_LIFETIME = timedelta(minutes=15)
REFRESH_LIFETIME = timedelta(days=30)

# The reasons `eligibility_denial` answers with; each maps to one refusal the endpoints
# report, so a caller never has to re-derive why access was denied.
NO_USER = "no_user"
USER_INACTIVE = "user_inactive"
ROLE_NOT_ELIGIBLE = "role_not_eligible"
FLAG_DISABLED = "flag_disabled"
# S18: a missing project and someone else's project are the same refusal, so the answer never
# confirms that an id exists.
PROJECT_NOT_OWNED = "project_not_owned"


class McpNotEligible(ValueError):
    """The user may not hold an MCP connection (S10, S13, S14)."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"MCP connection refused: {reason}")
        self.reason = reason


class McpProjectRefused(ValueError):
    """The project the connection would work in is missing or not the user's (S18)."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"MCP connection refused: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class IssuedCredentials:
    """A plaintext credential pair, returned exactly once; only the hashes are persisted."""

    connection: McpConnection
    access_token: str
    refresh_token: str


def hash_credential(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


def _role_value(user: User) -> UserRole | None:
    try:
        return UserRole(user.role)
    except ValueError:
        return None


def eligibility_denial(user: User | None) -> str | None:
    """`None` means eligible; otherwise the reason the attempt fails closed.

    The one predicate every caller evaluates (S10, S13, S14): authorization, token
    exchange and each call. An unknown role fails closed rather than falling through.
    """
    if user is None:
        return NO_USER
    if not user.active:
        return USER_INACTIVE
    if _role_value(user) not in ELIGIBLE_ROLES:
        return ROLE_NOT_ELIGIBLE
    if not user.mcp_enabled:
        return FLAG_DISABLED
    return None


def is_eligible(user: User | None) -> bool:
    return eligibility_denial(user) is None


def require_eligible(user: User | None) -> None:
    reason = eligibility_denial(user)
    if reason is not None:
        raise McpNotEligible(reason)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _matching_credential(
    session: Session, raw_token: str, kind: str, *, for_update: bool = False
) -> McpCredential | None:
    digest = hash_credential(raw_token)
    statement = select(McpCredential).where(
        McpCredential.kind == kind,
        McpCredential.token_hash == digest,
    )
    if for_update:
        # Rotation serializes on the credential row: two simultaneous refreshes cannot
        # both win the single-use exchange.
        statement = statement.with_for_update()
    row = session.scalar(statement)
    if row is None or not secrets.compare_digest(row.token_hash, digest):
        return None
    return row


def _open_connection(session: Session, user_id: int, client_id: str) -> McpConnection | None:
    """The one non-revoked connection for (user, client), expired or not.

    Expiry is filtered by the resolvers, not here: the partial unique index is on
    `revoked_at IS NULL`, so an expired row must still be revoked before its replacement
    is inserted.
    """
    return session.scalar(
        select(McpConnection)
        .where(
            McpConnection.user_id == user_id,
            McpConnection.client_id == client_id,
            McpConnection.revoked_at.is_(None),
        )
        .order_by(McpConnection.id.desc())
    )


def _revoke_credentials(session: Session, connection_id: int, *, now: datetime) -> None:
    session.execute(
        update(McpCredential)
        .where(
            McpCredential.connection_id == connection_id,
            McpCredential.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )


def _new_credential(
    session: Session,
    connection_id: int,
    kind: str,
    *,
    now: datetime,
    expires_at: datetime,
) -> str:
    token = secrets.token_urlsafe(32)
    session.add(
        McpCredential(
            connection_id=connection_id,
            kind=kind,
            token_hash=hash_credential(token),
            created_at=now,
            last_used_at=now,
            expires_at=expires_at,
        )
    )
    return token


def revoke(
    session: Session, connection: McpConnection, *, now: datetime | None = None
) -> None:
    """Invalidate the connection and both credentials at once; idempotent and terminal."""
    moment = now or _now()
    if connection.revoked_at is None:
        connection.revoked_at = moment
    _revoke_credentials(session, connection.id, now=moment)


def _require_owned_project(session: Session, user: User, project_id: int) -> None:
    """S18: the connection works in a project the user owns, or not at all.

    A missing project and someone else's project answer the same refusal, and neither falls back
    to the business `default` space: a fallback would widen the scope silently. Checked here, at
    issuance, so a bad id never becomes a stored connection; the per-call resolution checks it
    again, because a project can be deleted afterwards.
    """
    owner_id = session.scalar(select(Project.owner_id).where(Project.id == project_id))
    if owner_id != user.id:
        raise McpProjectRefused(PROJECT_NOT_OWNED)


def _new_connection(
    user: User,
    *,
    client_id: str,
    client_name: str | None,
    project_id: int | None,
    now: datetime,
) -> McpConnection:
    return McpConnection(
        user_id=user.id,
        client_id=client_id,
        client_name=client_name,
        project_id=project_id,
        created_at=now,
        last_used_at=now,
        expires_at=now + REFRESH_LIFETIME,
    )


def _staged_connection(
    session: Session,
    user: User,
    *,
    client_id: str,
    client_name: str | None,
    project_id: int | None,
    now: datetime,
) -> McpConnection:
    """Insert the live row, superseding a row this request did not see.

    Two authorizations for the same (user, client) can both read "no open connection" and both
    insert; the partial unique index on `revoked_at IS NULL` refuses the second one. That is not
    a server fault — the row that won is exactly the row this call was about to supersede — so it
    is revoked and the insert retried once. The first attempt runs inside a savepoint, so the
    failed flush does not poison the caller's transaction, and the caller still owns the commit.
    """
    connection = _new_connection(
        user, client_id=client_id, client_name=client_name, project_id=project_id, now=now
    )
    try:
        with session.begin_nested():
            session.add(connection)
            session.flush()
    except IntegrityError:
        winner = _open_connection(session, user.id, client_id)
        if winner is None:
            # Not the race this handles: let the real constraint violation surface.
            raise
        revoke(session, winner, now=now)
        session.flush()
        connection = _new_connection(
            user, client_id=client_id, client_name=client_name, project_id=project_id, now=now
        )
        session.add(connection)
        session.flush()
    return connection


def issue(
    session: Session,
    user: User,
    *,
    client_id: str,
    client_name: str | None = None,
    project_id: int | None = None,
) -> IssuedCredentials:
    """Open a connection for (user, client) and return its one-time plaintext pair.

    Refused unless the single eligibility predicate allows it, and refused when `project_id` is
    not the user's (S18). An existing connection for the same (user, client) is revoked first:
    the identity stays one live row per pair, and a re-authorization never revives a revoked one
    — it supersedes it. Two simultaneous authorizations race on that unique index; the race is
    resolved in `_staged_connection`, not surfaced as a failure.
    """
    require_eligible(user)
    if project_id is not None:
        _require_owned_project(session, user, project_id)
    now = _now()
    previous = _open_connection(session, user.id, client_id)
    if previous is not None:
        revoke(session, previous, now=now)
        session.flush()
    connection = _staged_connection(
        session,
        user,
        client_id=client_id,
        client_name=client_name,
        project_id=project_id,
        now=now,
    )
    access_token = _new_credential(
        session, connection.id, "access", now=now, expires_at=now + ACCESS_LIFETIME
    )
    refresh_token = _new_credential(
        session, connection.id, "refresh", now=now, expires_at=connection.expires_at
    )
    session.flush()
    return IssuedCredentials(
        connection=connection, access_token=access_token, refresh_token=refresh_token
    )


def _usable_connection(
    session: Session, credential: McpCredential, *, now: datetime
) -> McpConnection | None:
    connection = session.get(McpConnection, credential.connection_id)
    if connection is None:
        return None
    if connection.revoked_at is not None or connection.expires_at <= now:
        return None
    user = session.get(User, connection.user_id)
    if eligibility_denial(user) is not None:
        # S14: the connection is revoked when eligibility is lost, not just the call.
        # Flush so the caller's refusal carries the revocation it must commit.
        revoke(session, connection, now=now)
        session.flush()
        return None
    return connection


def resolve_access(session: Session, raw_access: str) -> McpConnection | None:
    """The connection behind a live access credential, or `None`.

    `last_used_at` advances only after every check passed, so a rejected credential leaves
    the connection's usage untouched.
    """
    now = _now()
    credential = _matching_credential(session, raw_access, "access")
    if credential is None:
        return None
    if credential.revoked_at is not None or credential.expires_at <= now:
        return None
    connection = _usable_connection(session, credential, now=now)
    if connection is None:
        return None
    credential.last_used_at = now
    connection.last_used_at = now
    return connection


def rotate_refresh(session: Session, raw_refresh: str) -> IssuedCredentials | None:
    """Exchange a single-use refresh credential for a fresh pair, or refuse.

    Presenting a credential that is already revoked is reuse — a rotated predecessor, or a
    refresh belonging to a revoked connection — and revokes the whole connection (S14).
    """
    now = _now()
    credential = _matching_credential(session, raw_refresh, "refresh", for_update=True)
    if credential is None:
        return None
    if credential.revoked_at is not None:
        connection = session.get(McpConnection, credential.connection_id)
        if connection is not None and connection.revoked_at is None:
            revoke(session, connection, now=now)
            # Flush so the caller's refusal carries the revocation it must commit.
            session.flush()
        return None
    if credential.expires_at <= now:
        return None
    connection = _usable_connection(session, credential, now=now)
    if connection is None:
        return None
    credential.revoked_at = now
    credential.last_used_at = now
    access_token = _new_credential(
        session, connection.id, "access", now=now, expires_at=now + ACCESS_LIFETIME
    )
    refresh_token = _new_credential(
        session, connection.id, "refresh", now=now, expires_at=connection.expires_at
    )
    credential.replaced_by_hash = hash_credential(refresh_token)
    connection.last_used_at = now
    session.flush()
    return IssuedCredentials(
        connection=connection, access_token=access_token, refresh_token=refresh_token
    )
