"""S15: proposing a project skill is no longer a user capability.

The assistant may not grow its own skill catalogue, so `skill.propose` is retired
from the catalog, from the write allowlists and from the agent registry. This is
pinned at behaviour level: a plan that still names it is refused as an unknown
tool and nothing is stored — no project-skill write, no audit entry, and no tool
in the resolved configuration of a thread.
"""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import AuditLog, InternalChatThread, Project, User, UserRole
from app.services.project_config import resolve_effective_config
from app.services.prompts import load_assistant_config


def _user(session) -> User:
    user = User(
        username=f"retired-skill-{uuid4().hex[:10]}",
        password_hash="test",
        role=UserRole.ADMIN,
    )
    session.add(user)
    session.flush()
    return user


def _project(session, user) -> Project:
    project = Project(
        owner_id=user.id,
        slug=f"retired-skill-{uuid4().hex[:8]}",
        name="Retired skill project",
        purpose="S15 retirement coverage",
        purpose_embedding=[0.0] * 384,
        config={"skills": [{"name": "kept", "description": "Kept", "body": "Kept body"}]},
    )
    session.add(project)
    session.flush()
    return project


def test_retired_skill_propose_is_unknown_and_stores_nothing():
    with SessionLocal() as session:
        user = _user(session)
        project = _project(session, user)
        before = dict(project.config)

        with pytest.raises(ToolValidationError, match="unknown assistant tool"):
            execute_tool(
                session,
                "skill.propose",
                {"name": "capture", "description": "Description", "body": "Body"},
                owner_id=user.id,
                proyecto=project.slug,
                project_id=project.id,
                role="admin",
            )

        audits = session.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action.like("skill.propose%"))
        )

    assert project.config == before
    assert audits == 0


def test_retired_skill_propose_is_absent_from_the_registry_and_the_resolved_catalog():
    assert "skill.propose" not in load_assistant_config().tools_whitelist

    with SessionLocal() as session:
        user = _user(session)
        project = _project(session, user)
        thread = InternalChatThread(user_id=user.id, proyecto=project.slug)
        session.add(thread)
        session.flush()

        effective = resolve_effective_config(session, thread, UserRole.ADMIN)

    assert "skill.propose" not in effective.tools_whitelist
    assert "kb.retrieve" in effective.tools_whitelist
