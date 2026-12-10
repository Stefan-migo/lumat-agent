"""S14: binding a thread to `default` is business-shared memory, not a folder.

Now that every user owns a General folder this guard is easy to mistake for dead
code, so it is covered here on purpose: a technician's General does not replace
the business-shared memory, and a role outside `BUSINESS_MEMORY_ROLES` still may
not bind a thread to `default`.

The refusal is behavioural: it happens before persistence, so neither a thread row
nor an audit entry survives the attempt.
"""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import AuditLog, InternalChatThread, User, UserRole
from app.services import agent_chat


def _user(session, role: str) -> User:
    user = User(
        username=f"default-guard-{uuid4().hex[:10]}",
        password_hash="test",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def test_technician_cannot_bind_a_thread_to_business_shared_memory():
    with SessionLocal() as session:
        user = _user(session, "tecnico")
        with pytest.raises(ValueError) as refusal:
            agent_chat.create_thread(session, user, proyecto="default")

        threads = session.scalar(select(func.count()).select_from(InternalChatThread))
        audits = session.scalar(select(func.count()).select_from(AuditLog))

    # The reason is part of the contract: `default` is the business-shared memory.
    assert str(refusal.value) == "role is not allowed to bind a thread to business-shared memory"
    assert (threads, audits) == (0, 0)


def test_roles_inside_business_memory_keep_binding_to_default():
    with SessionLocal() as session:
        for role in ("admin", "operador"):
            user = _user(session, role)
            thread = agent_chat.create_thread(session, user, proyecto="default")
            session.flush()
            assert thread.proyecto == "default"
            assert thread.user_id == user.id
