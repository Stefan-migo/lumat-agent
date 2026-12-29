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
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, load_only

from app.config import get_settings
from app.models import (
    Appointment,
    AppointmentStatus,
    AssistantArtifact,
    AssistantAttachment,
    Case,
    Conversation,
    InternalChatThread,
    Memory,
    Message,
    NotificationOperation,
    PanelNotification,
    PanelSecret,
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
from app.services.assistant_artifacts import remove_files_after_commit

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


class UserDeleteBlocked(Exception):
    """A user cannot be hard-deleted until the named obstacle is resolved."""


def delete_user(session: Session, user: User) -> None:
    """Hard-delete a user: dereference what survives, remove what is theirs.

    A user with `booked` appointments blocks the delete (those business records need a technician,
    so reassign them first). Otherwise every nullable "who did it" reference is nulled so the record
    survives without the author, the user's own rows are deleted, and the user row goes last. The
    assistant threads cascade to their messages/attachments/artifacts; the blobs those rows point to
    are removed first so the cascade never strands a file.
    """
    booked = session.scalar(
        select(func.count()).select_from(Appointment).where(
            Appointment.technician_id == user.id,
            Appointment.status == AppointmentStatus.BOOKED,
        )
    ) or 0
    if booked:
        raise UserDeleteBlocked("reassign the user's appointments before deleting")

    # 1. Dereference the nullable attribution columns; the records survive.
    for model, column in (
        (Project, Project.owner_id),
        (ProjectAlias, ProjectAlias.owner_id),
        (Conversation, Conversation.responsible_id),
        (Message, Message.author_id),
        (Case, Case.responsible_id),
        (Memory, Memory.owner_id),
        (Settings, Settings.updated_by),
        (PanelSecret, PanelSecret.updated_by),
        (NotificationOperation, NotificationOperation.user_id),
        (Appointment, Appointment.technician_id),
        (ProjectFile, ProjectFile.owner_id),
    ):
        session.execute(update(model).where(column == user.id).values(**{column.key: None}))

    # 2. Remove the user's own rows; stage their blobs for removal only after the commit.
    thread_ids = session.scalars(
        select(InternalChatThread.id).where(InternalChatThread.user_id == user.id)
    ).all()
    blob_paths: list[str] = []
    if thread_ids:
        blob_paths += session.scalars(
            select(AssistantArtifact.stored_path).where(AssistantArtifact.thread_id.in_(thread_ids))
        ).all()
        blob_paths += session.scalars(
            select(AssistantAttachment.stored_path).where(AssistantAttachment.thread_id.in_(thread_ids))
        ).all()

    session.execute(delete(TechnicianAvailability).where(TechnicianAvailability.technician_id == user.id))
    session.execute(delete(TechnicianWeeklySchedule).where(TechnicianWeeklySchedule.technician_id == user.id))
    session.execute(delete(PanelNotification).where(PanelNotification.user_id == user.id))
    session.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id))
    session.execute(delete(InternalChatThread).where(InternalChatThread.user_id == user.id))

    if blob_paths:
        remove_files_after_commit(session, blob_paths)

    session.delete(user)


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


def set_user_active(session: Session, user: User, active: bool) -> User:
    """Set a user's active state; callers commit the session."""
    user.active = active
    return user


def reset_password(session: Session, user: User, password: str) -> User:
    """Replace a user's password with a bcrypt hash; callers commit."""
    user.password_hash = hash_password(password)
    return user
