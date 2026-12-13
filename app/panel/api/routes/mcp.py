"""Panel surface for MCP eligibility and connections (lumat-mcp T10, S10, S13, S14, S19).

S10's authority model has three parts and this module is two of them: the admin enables a
user, and the admin — or the user — revokes one connection. Consent stays where S9 put it,
inside the OAuth flow; nothing here grants access, and nothing here can revive a revoked
connection (`issue` supersedes a revoked row rather than restoring it).

Two boundaries are deliberate:

* **`admin` is the only role that reads across users.** `/mcp/connections` answers 403 to an
  `operador`, and `/mcp/connections/mine` answers only the caller's rows. Revoking a
  connection that is not yours answers 404, not 403, so the surface never confirms that
  another user's connection id exists.
* **The connection is not the client.** Revocation is per connection row, so one user's
  revocation cannot touch another user's connection to the same OAuth client (S10).

No response body carries a token, a hash or a credential: the serializer reads
`mcp_connections`, never `mcp_credentials` (S19).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import McpConnection, Project, User, UserRole
from app.panel.api.deps import get_current_user_json, require_admin_json
from app.panel.api.serializers import to_mcp_connection_dict
from app.panel.deps import get_db
from app.services import mcp_connections
from app.services.audit import record_audit

router = APIRouter(tags=["panel-api-mcp"])

# S13: the only role that can never be eligible, so enabling it is refused rather than stored.
INELIGIBLE_ROLE = UserRole.TECNICO


class McpEligibilityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _get_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return user


def _connections(session: Session, *, user_id: int | None = None) -> list[McpConnection]:
    """Connections newest first; `user_id=None` means every user, for an admin list."""
    statement = select(McpConnection).order_by(
        McpConnection.created_at.desc(), McpConnection.id.desc()
    )
    if user_id is not None:
        statement = statement.where(McpConnection.user_id == user_id)
    return list(session.scalars(statement).all())


def _serialize(
    session: Session, rows: list[McpConnection], *, with_owner: bool
) -> list[dict]:
    owners = (
        {
            user.id: user
            for user in session.scalars(
                select(User).where(User.id.in_({row.user_id for row in rows}))
            ).all()
        }
        if with_owner and rows
        else {}
    )
    project_ids = {row.project_id for row in rows if row.project_id is not None}
    projects = (
        {
            project.id: project
            for project in session.scalars(
                select(Project).where(Project.id.in_(project_ids))
            ).all()
        }
        if project_ids
        else {}
    )
    return [
        to_mcp_connection_dict(
            row,
            owner=owners.get(row.user_id),
            project=projects.get(row.project_id),
        )
        for row in rows
    ]


def _user_access(session: Session, user: User) -> dict:
    """One user's block: the flag, whether it would even be honoured, and its connections.

    `eligible` states what the service would decide and `denial_reason` says why when it
    refuses — `flag_disabled`, `role_not_eligible` or `user_inactive`. The reason travels so the
    surface can name the real state instead of reading the flag alone: a user whose flag is on
    but whose account is inactive is *not* "access enabled", and `tecnico` never can be (S13).
    """
    rows = _connections(session, user_id=user.id)
    denial = mcp_connections.eligibility_denial(user)
    return {
        "user_id": user.id,
        "role": user.role.value,
        "mcp_enabled": user.mcp_enabled,
        "eligible": denial is None,
        "denial_reason": denial,
        "connections": _serialize(session, rows, with_owner=False),
    }


@router.get("/users/{user_id}/mcp")
def get_user_mcp_access(
    user_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    """The per-user control an admin reads: flag, real eligibility, and its connections."""
    return _user_access(session, _get_user(session, user_id))


@router.put("/users/{user_id}/mcp")
def set_user_mcp_access(
    user_id: int,
    body: McpEligibilityBody,
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    """Enable or disable a user's MCP eligibility; idempotent and audited (S10, S13, S14).

    Disabling also revokes that user's live connections, because S14 names losing the flag
    as a revocation trigger: the admin's decision takes effect immediately instead of on the
    user's next request. Enabling changes the flag only — the user still has to consent
    inside OAuth before a connection exists.
    """
    user = _get_user(session, user_id)
    if body.enabled and user.role == INELIGIBLE_ROLE:
        raise HTTPException(
            status_code=409,
            detail="tecnico users cannot hold an MCP connection; only admin and operador can",
        )

    revoked = 0
    if user.mcp_enabled != body.enabled:
        user.mcp_enabled = body.enabled
        if not body.enabled:
            for connection in _connections(session, user_id=user.id):
                if connection.revoked_at is None:
                    mcp_connections.revoke(session, connection)
                    revoked += 1
        session.flush()
        record_audit(
            session,
            actor=current.username,
            action="user.mcp_eligibility",
            entity="user",
            entity_id=str(user.id),
            before={"mcp_enabled": not body.enabled},
            after={"mcp_enabled": body.enabled, "revoked_connections": revoked},
        )
    session.commit()
    return _user_access(session, user)


@router.get("/mcp/connections")
def list_mcp_connections(
    session: Session = Depends(get_db),
    current: User = Depends(require_admin_json),
) -> dict:
    """Every connection in the business, with its owner; admin only (S10)."""
    rows = _connections(session)
    return {"connections": _serialize(session, rows, with_owner=True)}


@router.get("/mcp/connections/mine")
def list_own_mcp_connections(
    session: Session = Depends(get_db),
    current: User = Depends(get_current_user_json),
) -> dict:
    """The caller's own connections. Role does not widen this list (S10, S17).

    It carries the same eligibility trio the admin block gets, so a `tecnico` reading their own
    profile is told the rule applies to them instead of being sent to ask an admin for a flag
    that would never help (S13).
    """
    rows = _connections(session, user_id=current.id)
    denial = mcp_connections.eligibility_denial(current)
    return {
        "role": current.role.value,
        "mcp_enabled": current.mcp_enabled,
        "eligible": denial is None,
        "denial_reason": denial,
        "connections": _serialize(session, rows, with_owner=False),
    }


@router.delete("/mcp/connections/{connection_id}")
def revoke_mcp_connection(
    connection_id: int,
    session: Session = Depends(get_db),
    current: User = Depends(get_current_user_json),
) -> dict:
    """Revoke one connection: terminal, immediate, idempotent (S10, S14).

    An admin may revoke any connection; anyone else only their own, and another user's id
    answers 404 instead of confirming it exists. The second request is a no-op that keeps the
    original `revoked_at` and writes no new audit entry.
    """
    connection = session.get(McpConnection, connection_id)
    if connection is None or (
        current.role != UserRole.ADMIN and connection.user_id != current.id
    ):
        raise HTTPException(status_code=404, detail="connection not found")

    if connection.revoked_at is None:
        mcp_connections.revoke(session, connection)
        session.flush()
        record_audit(
            session,
            actor=current.username,
            action="mcp.connection_revoke",
            entity="mcp_connection",
            entity_id=str(connection.id),
            before={
                "user_id": connection.user_id,
                "client_id": connection.client_id,
                "revoked_at": None,
            },
            after={"revoked_at": connection.revoked_at.isoformat()},
        )
    session.commit()
    return {"connection": _serialize(session, [connection], with_owner=False)[0]}
