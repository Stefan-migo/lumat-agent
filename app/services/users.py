"""Panel user auth helpers (T5.1; AP-1, AP-2).

Minimal surface for the login flow and the seed script: bcrypt hash/verify,
username lookup, and the failed-login / lockout bookkeeping on `users`
(`failed_logins`/`locked_until` — 5 fails -> 15-minute lock, AP-1). Kept thin
on purpose: no CRUD, no roles beyond the model enum — the panel routes and
deps own the HTTP concerns.

All functions take an explicit session; the caller commits (matches
app/services/customers.py / audit.py style).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session, load_only

from app.config import get_settings
from app.models import (
    Appointment,
    AppointmentStatus,
    AssistantArtifact,
    AssistantAttachment,
    Case,
    Conversation,
    ConversationState,
    InternalChatThread,
    McpAuthorizationCode,
    McpConnection,
    Memory,
    Message,
    NotificationOperation,
    NotificationPreference,
    PanelNotification,
    PanelSecret,
    PanelSession,
    Project,
    ProjectAlias,
    ProjectFile,
    PushSubscription,
    Settings,
    TechnicianAvailability,
    TechnicianWeeklySchedule,
    User,
    UserRole,
)
from app.services import panel_sessions
from app.services.assistant_artifacts import remove_files_after_commit


_ACTOR_AUTHORIZATION_LOCK_NAMESPACE = 1280654657  # int4 namespace for actor-authorization locks


def lock_actor_authorization(session: Session, user_id) -> None:
    """Serialize a user's revocation with transactions acting on their behalf.

    R4-001: the documented row-lock order is Customer -> Case -> User -> Appointment,
    so locking the actor's User row before a handler that locks a Case/Conversation
    inverts it and can deadlock with assignment paths. A transaction-scoped PostgreSQL
    advisory lock keyed on the user id serializes ``set_user_active``/``delete_user``
    with assistant effects (``revalidate_actor_authorization(for_update=True)``) without
    taking any row lock; it is released automatically at commit or rollback.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return
    if not isinstance(session, Session):
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :actor)"),
        {"namespace": _ACTOR_AUTHORIZATION_LOCK_NAMESPACE, "actor": user_id},
    )

# AP-1: lock after this many consecutive failures, for this long.
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15


def hash_password(password: str) -> str:
    """bcrypt hash for a plaintext panel password (seed script + tests).

    The work factor comes from `settings.panel_bcrypt_rounds`; `verify_password`
    needs no matching change because bcrypt stores the cost inside the hash.
    """
    rounds = get_settings().panel_bcrypt_rounds
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=rounds)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time bcrypt check of a plaintext password against a hash."""
    try:
        return bcrypt.checkpw(
            password.encode("utf-8"), password_hash.encode("utf-8")
        )
    except ValueError:
        # Malformed/legacy hash — treat as mismatch, never crash the login.
        return False


def technician_display_name(session: Session, technician_id: int | None) -> str:
    """The technician's loaded name, or "" when nobody is named on the visit.

    One definition for the three places that put a technician in front of a
    customer: the booking confirmation, the answer about a held visit, and the
    case context the reply prompt reads. `""` is the unassigned shape; each caller
    decides its own wording for it, because "nuestro equipo técnico" (a promise
    about who will attend) and "por asignar" (a fact about the appointment) are
    different statements.
    """
    if technician_id is None:
        return ""
    technician = session.get(User, technician_id)
    return technician.name.strip() if technician and technician.name else ""


def get_user_by_username(session: Session, username: str) -> User | None:
    """One user by exact username (usernames are unique)."""
    return session.scalar(select(User).where(User.username == username))


def is_locked(user: User, now: datetime | None = None) -> bool:
    """True while the account is inside its lock window (AP-1)."""
    if user.locked_until is None:
        return False
    return user.locked_until > (now or datetime.now(timezone.utc))


def record_failed_login(session: Session, user: User) -> bool:
    """Register one failed attempt; lock the account at the 5th (AP-1).

    Returns True when this failure TRIGGERED the lock. The counter resets to
    0 at the lock so the 15-minute ban is a clean window: when it expires the
    user gets a fresh set of attempts. The caller commits and audits.
    """
    user.failed_logins += 1
    if user.failed_logins >= MAX_FAILED_LOGINS:
        user.failed_logins = 0
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOCK_MINUTES)
        return True
    return False


def reset_login_state(session: Session, user: User) -> None:
    """Clear the failed-login counter and any lock on success (AP-1)."""
    user.failed_logins = 0
    user.locked_until = None


def list_users(session: Session) -> list[User]:
    """Return panel users in the stable administrative order."""
    return list(session.scalars(select(User).order_by(User.username.asc(), User.id.asc())))


ASSIGNABLE_ROLES_BY_DOMAIN = {
    "conversations": frozenset({UserRole.ADMIN, UserRole.OPERADOR}),
    "cases": frozenset({UserRole.ADMIN, UserRole.OPERADOR, UserRole.TECNICO}),
    "technicians": frozenset({UserRole.TECNICO}),
}


def list_assignable_users(
    session: Session,
    *,
    domain: str,
    actor: User | None,
    query: str | None = None,
    limit: int | None = 20,
) -> list[User]:
    """Active users eligible to be responsible for `domain`, respecting the actor.

    `conversations` admits active admins and operators; an admin sees every eligible
    user while a non-admin actor can only see themself, and a missing actor fails closed.
    `cases` is open to active admins, operators and technicians.
    Only identity/display columns are loaded, never emails, phones, positions or
    credential hashes.
    """
    roles = ASSIGNABLE_ROLES_BY_DOMAIN[domain]
    statement = (
        select(User)
        .options(load_only(User.id, User.username, User.name, User.role, User.active))
        .where(User.active.is_(True), User.role.in_(roles))
    )
    if domain == "conversations":
        if actor is None:
            return []
        if actor.role != UserRole.ADMIN:
            statement = statement.where(User.id == actor.id)
    if query:
        escaped = (
            query.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        statement = statement.where(
            or_(
                User.username.ilike(pattern, escape="\\"),
                User.name.ilike(pattern, escape="\\"),
            )
        )
    statement = statement.order_by(User.username.asc(), User.id.asc())
    if limit is not None:
        statement = statement.limit(limit)
    return list(session.scalars(statement).all())


def eligible_responsible_user(
    session: Session,
    *,
    domain: str,
    user_id: int,
    actor: User | None = None,
    for_update: bool = False,
) -> User | None:
    """Return the active, domain-eligible responsible user, or None when ineligible.

    Reuses the same role and actor rules as `list_assignable_users`: `conversations`
    admits active admins and operators, requires an actor, and a non-admin actor may
    only reach themself; `cases` accepts any active admin, operator or technician.
    `for_update=True` locks and refreshes the target User row (`FOR UPDATE`) so a
    concurrent deactivation or role change cannot interleave with the assignment.
    """
    roles = ASSIGNABLE_ROLES_BY_DOMAIN.get(domain)
    if roles is None:
        raise ValueError(f"unknown assignable domain: {domain}")
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    if domain == "conversations":
        if actor is None:
            return None
        if actor.role != UserRole.ADMIN and actor.id != user_id:
            return None
    if for_update:
        user = session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    else:
        user = session.get(User, user_id)
    if user is None or user.active is not True:
        return None
    if user.role not in roles:
        return None
    return user


def active_admin_count(session: Session) -> int:
    """Count active administrators for last-admin deletion guards."""
    return session.scalar(
        select(func.count()).select_from(User).where(
            User.role == UserRole.ADMIN, User.active.is_(True)
        )
    ) or 0


class LastActiveAdminProtected(Exception):
    """The last active administrator cannot be deleted or deactivated (S6, U6)."""


def _format_delete_references(references: list[dict]) -> str:
    parts: list[str] = []
    for entry in references:
        label = str(entry.get("reference"))
        if entry.get("open"):
            label += f" ({entry['open']} open, {entry['count']} total)"
        elif entry.get("active"):
            label += f" ({entry['active']} active, {entry['count']} total)"
        elif entry.get("pending"):
            label += f" ({entry['pending']} pending, {entry['count']} total)"
        else:
            label += f" ({entry['count']})"
        parts.append(label)
    if not parts:
        return "user has blocking references"
    return "user has blocking references: " + "; ".join(parts)


class UserDeleteBlocked(Exception):
    """A user cannot be hard-deleted until the named obstacles are resolved.

    Carries the structured reference list (``reference``, ``kind``, ``count`` and
    the operational detail count when applicable). Historical attribution is never
    nulled to force the delete: a remaining reference blocks it instead.
    """

    def __init__(self, references: list[dict] | str | None = None, *, message: str | None = None) -> None:
        if isinstance(references, str):
            message = references
            references = []
        self.references = list(references or ())
        self.message = message or _format_delete_references(self.references)
        super().__init__(self.message)


def _count_reference(session: Session, model, *criteria) -> int:
    return int(session.scalar(select(func.count()).select_from(model).where(*criteria)) or 0)


def _collect_user_delete_references(session: Session, user_id: int) -> list[dict]:
    """Build the explicit reference catalog that blocks a hard delete.

    Operational references are the live commitments (open cases, appointments,
    non-closed conversations, pending notification operations, authored messages).
    Historical references keep their attribution and therefore also block: the
    schema has NO ACTION foreign keys and nulling them is prohibited, so the user
    row cannot be removed without destroying that attribution.
    """
    from app.services import impact
    from app.services.cases import case_is_open_expr

    references: list[dict] = []

    total_cases = _count_reference(session, Case, Case.responsible_id == user_id)
    if total_cases:
        open_cases = _count_reference(
            session, Case, Case.responsible_id == user_id, case_is_open_expr()
        )
        references.append({
            "reference": "cases",
            "kind": "operational" if open_cases else "historical",
            "count": total_cases,
            "open": open_cases,
        })

    total_appointments = _count_reference(
        session, Appointment, Appointment.technician_id == user_id
    )
    if total_appointments:
        booked = _count_reference(
            session,
            Appointment,
            Appointment.technician_id == user_id,
            Appointment.status == AppointmentStatus.BOOKED,
        )
        references.append({
            "reference": "appointments",
            "kind": "operational",
            "count": total_appointments,
            "booked": booked,
        })

    total_conversations = _count_reference(
        session, Conversation, Conversation.responsible_id == user_id
    )
    if total_conversations:
        active_conversations = _count_reference(
            session,
            Conversation,
            Conversation.responsible_id == user_id,
            Conversation.state != ConversationState.CLOSED,
        )
        references.append({
            "reference": "conversations",
            "kind": "operational" if active_conversations else "historical",
            "count": total_conversations,
            "active": active_conversations,
        })

    total_messages = _count_reference(session, Message, Message.author_id == user_id)
    if total_messages:
        references.append({
            "reference": "messages",
            "kind": "operational",
            "count": total_messages,
        })

    total_notifications = _count_reference(
        session, NotificationOperation, NotificationOperation.user_id == user_id
    )
    if total_notifications:
        pending_notifications = _count_reference(
            session,
            NotificationOperation,
            NotificationOperation.user_id == user_id,
            NotificationOperation.status.in_(impact.PENDING_NOTIFICATION_STATUSES),
        )
        references.append({
            "reference": "notification_operations",
            "kind": "operational" if pending_notifications else "historical",
            "count": total_notifications,
            "pending": pending_notifications,
        })

    for name, model, column in (
        ("projects", Project, Project.owner_id),
        ("project_aliases", ProjectAlias, ProjectAlias.owner_id),
        ("memories", Memory, Memory.owner_id),
        ("settings", Settings, Settings.updated_by),
        ("panel_secrets", PanelSecret, PanelSecret.updated_by),
        ("project_files", ProjectFile, ProjectFile.owner_id),
    ):
        total = _count_reference(session, model, column == user_id)
        if total:
            references.append({"reference": name, "kind": "historical", "count": total})
    return references


def _lock_lifecycle_target(session: Session, user_id: int) -> User | None:
    """Lock the lifecycle target under a documented, deadlock-free lock order.

    User lifecycle mutations lock active administrators first (ascending User id),
    then the target User row (if it is not one of those active admins). Every lock
    is a User-row lock; the operation never locks Customer, Case or Appointment,
    so it cannot form a cycle with the global Customer -> Case -> User ->
    Appointment order used by case/conversation assignment and scheduling. The
    row lock is held until the caller commits, serializing a concurrent
    deactivation, role change or assignment against the mutation.
    """
    active_admins = list(
        session.scalars(
            select(User)
            .where(User.role == UserRole.ADMIN, User.active.is_(True))
            .order_by(User.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for admin in active_admins:
        if admin.id == user_id:
            return admin
    return session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def delete_user(session: Session, user: User) -> None:
    """Hard-delete a user only when no reference blocks it; keep attribution intact.

    Locks the target (and active admins for the last-admin guard), collects the
    explicit reference catalog and refuses with ``UserDeleteBlocked`` when any
    operational or historical reference exists. Nothing is nulled and no bulk
    correction is written. Only when there is no reference are the user's
    auxiliary rows removed (panel sessions, MCP connections/tokens, notification
    preferences, push subscriptions, own notifications, own assistant threads and
    technician schedule/availability), with assistant blobs staged for removal
    only after the commit. The user row goes last.
    """
    lock_actor_authorization(session, getattr(user, "id", None))
    locked = _lock_lifecycle_target(session, user.id)
    if locked is None:
        raise LookupError("user not found")
    if locked.role == UserRole.ADMIN and locked.active and active_admin_count(session) <= 1:
        raise LastActiveAdminProtected("cannot delete the last active admin")
    references = _collect_user_delete_references(session, locked.id)
    if references:
        raise UserDeleteBlocked(references)

    # Remove the user's own auxiliary rows; stage blobs for removal only after commit.
    thread_ids = session.scalars(
        select(InternalChatThread.id).where(InternalChatThread.user_id == locked.id)
    ).all()
    blob_paths: list[str] = []
    if thread_ids:
        blob_paths += session.scalars(
            select(AssistantArtifact.stored_path).where(AssistantArtifact.thread_id.in_(thread_ids))
        ).all()
        blob_paths += session.scalars(
            select(AssistantAttachment.stored_path).where(AssistantAttachment.thread_id.in_(thread_ids))
        ).all()

    session.execute(delete(TechnicianAvailability).where(TechnicianAvailability.technician_id == locked.id))
    session.execute(delete(TechnicianWeeklySchedule).where(TechnicianWeeklySchedule.technician_id == locked.id))
    session.execute(delete(PanelNotification).where(PanelNotification.user_id == locked.id))
    session.execute(delete(PushSubscription).where(PushSubscription.user_id == locked.id))
    session.execute(delete(NotificationPreference).where(NotificationPreference.user_id == locked.id))
    session.execute(delete(PanelSession).where(PanelSession.user_id == locked.id))
    session.execute(delete(McpAuthorizationCode).where(McpAuthorizationCode.user_id == locked.id))
    session.execute(delete(McpConnection).where(McpConnection.user_id == locked.id))
    session.execute(delete(InternalChatThread).where(InternalChatThread.user_id == locked.id))

    if blob_paths:
        remove_files_after_commit(session, blob_paths)

    session.delete(locked)


def create_user(session: Session, username: str, password: str, role: str) -> User:
    """Create a panel user; callers validate input and commit the session."""
    if session.scalar(select(User).where(User.username == username)) is not None:
        raise ValueError("username already exists")
    user = User(
        username=username,
        password_hash=hash_password(password),
        role=UserRole(role),
        active=True,
    )
    session.add(user)
    session.flush()
    return user


def set_user_active(session: Session, user: User, active: bool | None) -> User:
    """Set a user's active state (or flip it when ``active is None``).

    Re-reads and locks the target under the lifecycle lock order, protects the
    last active administrator in the domain, and revokes every panel session when
    the resulting state is inactive. MCP access is enforced on the next request by
    ``mcp_connections.resolve_access`` (no catalog or write change). Callers commit
    and own the ``user.toggle_active`` audit row.
    """
    lock_actor_authorization(session, getattr(user, "id", None))
    locked = _lock_lifecycle_target(session, user.id)
    if locked is None:
        raise LookupError("user not found")
    target_active = (not locked.active) if active is None else bool(active)
    if (
        target_active is False
        and locked.active
        and locked.role == UserRole.ADMIN
        and active_admin_count(session) <= 1
    ):
        raise LastActiveAdminProtected("cannot deactivate the last active admin")
    locked.active = target_active
    if not target_active:
        panel_sessions.revoke_all(session, locked.id)
    return locked


def reset_password(session: Session, user: User, password: str) -> User:
    """Replace a user's password with a bcrypt hash; callers commit."""
    user.password_hash = hash_password(password)
    return user
