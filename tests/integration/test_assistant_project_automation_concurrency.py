"""Lock ordering and embedding placement for approved project writes (R3-001, R4-001)."""

from uuid import uuid4

import pytest
from sqlalchemy import event

from app.chat.assistant.approval import consume_approval, execution_context_inputs, issue_approval
from app.chat.assistant.tools.registry import execute_tool
from app.db import SessionLocal
from app.models import Project, User, UserRole
from app.services import projects
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
PROJECTS_LOCK = "LOCK TABLE PROJECTS IN SHARE ROW EXCLUSIVE MODE"
ALIASES_LOCK = "LOCK TABLE PROJECT_ALIASES IN SHARE ROW EXCLUSIVE MODE"
EMBEDDING = [1.0] + [0.0] * 383

def _project(session, owner, slug):
    row = Project(slug=slug, name=slug, purpose=f"purpose {slug}",
                  purpose_embedding=[0.0] * 384, owner_id=owner.id)
    session.add(row)
    session.flush()
    return row

def _approve(session, tool, arguments, *, actor):
    plan = {"tool": tool, "arguments": arguments}
    if tool == "project.create":
        plan["project_payload"] = {
            "operation": "create", "arguments": arguments,
            "decision": {"create_distinct": True},
        }
    context = execution_context_inputs(
        session, tool, arguments, actor=actor, actor_role="admin", scope=SCOPE
    )
    approval = issue_approval(plan, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval

def _run(session, tool, arguments, approval, *, actor):
    return execute_tool(
        session, tool, arguments, approval=approval,
        whitelist=set(load_assistant_config().tools_whitelist),
        role="admin", owner_id=actor.id,
        trusted_thread_id=SCOPE["thread_id"], proyecto=SCOPE["proyecto"],
    )

def _record(session):
    statements = []
    def listener(_conn, _cursor, statement, _params, _context, _many):
        statements.append(" ".join(statement.upper().split()))
    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", listener)
    return statements, lambda: event.remove(bind, "before_cursor_execute", listener)

@pytest.mark.parametrize("operation", ["create", "rename", "merge"])
def test_project_writes_lock_namespace_tables_in_one_order_before_row_locks(
    migrated_db, monkeypatch, operation
):
    monkeypatch.setattr(projects.kb, "embed_texts", lambda _texts: ([EMBEDDING], 0))
    suffix = uuid4().hex[:8]
    with SessionLocal() as session:
        actor = User(username=f"lock-order-{suffix}", password_hash="unused", role=UserRole.ADMIN)
        session.add(actor)
        session.flush()
        if operation == "create":
            tool, arguments = "project.create", {
                "slug": f"lock-order-{suffix}", "name": "Lock Order",
                "purpose": f"purpose {suffix}",
            }
        elif operation == "rename":
            row = _project(session, actor, f"rename-src-{suffix}")
            tool, arguments = "project.rename", {"project": row.slug, "name": f"Renamed {suffix}"}
        else:
            source = _project(session, actor, f"merge-src-{suffix}")
            target = _project(session, actor, f"merge-dst-{suffix}")
            tool, arguments = "project.merge", {"source": source.slug, "target": target.slug}
        approval = _approve(session, tool, arguments, actor=actor)
        statements, stop = _record(session)
        try:
            result = _run(session, tool, arguments, approval, actor=actor)
        finally:
            stop()
        assert result["status"] == "completed", result
    projects_locks = [i for i, s in enumerate(statements) if s == PROJECTS_LOCK]
    alias_locks = [i for i, s in enumerate(statements) if s == ALIASES_LOCK]
    assert projects_locks and alias_locks, statements
    assert projects_locks[0] < alias_locks[0]
    row_locks = [i for i, s in enumerate(statements) if "FOR UPDATE" in s]
    if operation != "create":
        assert row_locks and alias_locks[0] < row_locks[0]

def test_project_create_embeds_before_any_namespace_table_lock(migrated_db, monkeypatch):
    monkeypatch.setattr(projects.kb, "embed_texts", lambda _texts: ([EMBEDDING], 0))
    suffix = uuid4().hex[:8]
    with SessionLocal() as session:
        actor = User(username=f"embed-order-{suffix}", password_hash="unused", role=UserRole.ADMIN)
        session.add(actor)
        session.flush()
        arguments = {"slug": f"embed-order-{suffix}", "name": "Embed Order", "purpose": f"purpose {suffix}"}
        approval = _approve(session, "project.create", arguments, actor=actor)
        statements, stop = _record(session)
        locks_at_embed = []

        def recording_embed(_texts):
            locks_at_embed.append([s for s in statements if s.startswith("LOCK TABLE ")])
            return [EMBEDDING], 0

        monkeypatch.setattr(projects.kb, "embed_texts", recording_embed)
        try:
            result = _run(session, "project.create", arguments, approval, actor=actor)
        finally:
            stop()
        assert result["status"] == "completed", result
    assert locks_at_embed
    assert all(not locks for locks in locks_at_embed), locks_at_embed
