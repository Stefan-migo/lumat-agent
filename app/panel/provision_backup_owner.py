"""Controlled provisioning of the backup owner capability (F2 S5).

There is no HTTP endpoint to grant, revoke or transfer this capability: the
owner account is provisioned out-of-band from the server CLI, so no common admin
can self-grant it or tamper with the owner account through the panel API.

Usage:
    python -m app.panel.provision_backup_owner <username>

Provisioning: the target must be an existing, active admin (any other account
fails cleanly and leaves every row untouched).
Transfer: running the same command with a different active admin username
atomically clears the previous owner and sets the new one in a single
transaction, so the partial unique index in 089 never sees two owners.
Recovery: if the owner account is lost, provision another existing active admin;
the capability cannot be reclaimed from the panel itself.
Audit: every successful run records `owner.provisioned` with actor `system`.
"""

from __future__ import annotations

import sys

from sqlalchemy import select

from app.db import session_scope
from app.models import User, UserRole
from app.services.audit import record_audit
from app.services.users import get_user_by_username


class ProvisioningError(ValueError):
    """The requested account cannot be provisioned as backup owner."""


def provision_backup_owner(username: str) -> User:
    """Make `username` the only backup owner; raises ProvisioningError on refusal."""
    username = username.strip()
    if not username:
        raise ProvisioningError("username must not be blank")

    with session_scope() as session:
        user = get_user_by_username(session, username)
        if user is None:
            raise ProvisioningError(f"user {username!r} not found")
        if user.role != UserRole.ADMIN:
            raise ProvisioningError(f"user {username!r} is not an admin")
        if not user.active:
            raise ProvisioningError(f"user {username!r} is inactive")

        previous_owners = sorted(
            session.scalars(select(User).where(User.backup_owner.is_(True))).all(),
            key=lambda row: row.username,
        )
        previous_usernames = [row.username for row in previous_owners]
        previous_owner = previous_usernames[0] if previous_usernames else None
        for other in previous_owners:
            if other.id != user.id:
                other.backup_owner = False
        # The partial unique index is not deferrable: clear the old owner(s) and
        # flush before setting the new flag so the update order cannot collide.
        session.flush()
        user.backup_owner = True
        session.flush()
        record_audit(
            session,
            actor="system",
            action="owner.provisioned",
            entity="user",
            entity_id=str(user.id),
            before={"previous_owner": previous_owner},
            after={"new_owner": user.username},
        )
        session.flush()
        return user


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m app.panel.provision_backup_owner <username>", file=sys.stderr)
        return 2
    try:
        user = provision_backup_owner(args[0])
    except ProvisioningError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"provisioned backup owner {user.username!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
