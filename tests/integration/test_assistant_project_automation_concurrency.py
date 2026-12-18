"""Two-session PostgreSQL concurrency coverage for project/automation writes (T3/S3/S4)."""

import threading
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError
from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationInstallation,
    AutomationRule,
    Memory,
    MemoryStatus,
    MemoryType,
    Project,
    ProjectAlias,
    ProjectAudit,
    ProjectStatus,
    User,
    UserRole,
)

from sqlalchemy import event
from app.chat.assistant.approval import consume_approval, execution_context_inputs, issue_approval
from app.chat.assistant.tools.registry import execute_tool
from app.models import Memory, MemoryType, Project, ProjectAlias, ProjectAudit, User, UserRole
from app.services import projects
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"
RULE_ARGS = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}


def _user(session) -> User:
    user = User(
        username=f"project-concurrency-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole.ADMIN,
    )
    session.add(user)
    session.flush()
    return user


def _seed_project(session, owner_id, *, slug, name, purpose=None):
    project = Project(
        owner_id=owner_id,
        slug=slug,
        name=name,
        purpose=purpose or f"purpose for {slug} {uuid4().hex[:6]}",
        purpose_embedding=[0.0] * 384,
    )
    session.add(project)
    session.flush()
    return project


def _approve(session, tool, arguments, *, actor) -> dict:
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=actor.role.value,
        scope=SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run_handlers(calls):
    barrier = threading.Barrier(len(calls))
    outcomes = [None] * len(calls)

    def worker(index, handler, args_model, arguments, owner_id, approval):
        with SessionLocal() as session:
            try:
                barrier.wait(timeout=10)
                handler(
                    session,
                    args_model.model_validate(arguments),
                    owner_id=owner_id,
                    actor={"id": owner_id, "username": f"owner-{owner_id}", "role": "admin"},
                    execution_context=approval["execution_context"],
                )
                session.commit()
                outcomes[index] = ("completed", None)
            except ToolValidationError as exc:
                session.rollback()
                outcomes[index] = ("stale", str(exc))
            except Exception as exc:  # pragma: no cover - surfaced by assertion below
                session.rollback()
                outcomes[index] = ("error", repr(exc))

    threads = [
        threading.Thread(
            target=worker,
            args=(index, *call),
            daemon=True,
        )
        for index, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert all(not thread.is_alive() for thread in threads)
    return outcomes


def _assert_one_completed_one_stale(outcomes):
    assert sorted(status for status, _ in outcomes) == ["completed", "stale"], outcomes
    stale_message = next(message for status, message in outcomes if status == "stale")
    assert stale_message == "preconditions are no longer satisfied"


def _project_audits(session, action):
    return list(session.scalars(
        select(ProjectAudit).where(ProjectAudit.action == action).order_by(ProjectAudit.id)
    ).all())


def test_project_create_concurrent_conflicting_projects_only_one_is_created(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        arguments = {
            "slug": f"race-create-{uuid4().hex[:6]}",
            "name": "Race Create",
            "purpose": f"race purpose {uuid4().hex[:8]}",
        }
        approvals = [
            _approve(session, "project.create", arguments, actor=owner),
            _approve(session, "project.create", arguments, actor=owner),
        ]
        session.commit()

    outcomes = _run_handlers([
        (
            registry._project_create,
            registry.ProjectCreateArgs,
            arguments,
            owner_id,
            approval,
        )
        for approval in approvals
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        rows = list(reader.scalars(
            select(Project).where(Project.owner_id == owner_id, Project.slug == arguments["slug"])
        ).all())
        assert len(rows) == 1
        assert rows[0].name == "Race Create"


def test_project_rename_concurrent_same_alias_only_one_alias_is_created(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        first = _seed_project(
            session, owner_id, slug=f"rename-a-{uuid4().hex[:5]}", name="Rename A"
        )
        second = _seed_project(
            session, owner_id, slug=f"rename-b-{uuid4().hex[:5]}", name="Rename B"
        )
        first_args = {"project": first.slug, "name": "Shared Alias"}
        second_args = {"project": second.slug, "name": "Shared Alias"}
        approvals = [
            _approve(session, "project.rename", first_args, actor=owner),
            _approve(session, "project.rename", second_args, actor=owner),
        ]
        session.commit()

    outcomes = _run_handlers([
        (
            registry._project_rename,
            registry.ProjectRenameArgs,
            first_args,
            owner_id,
            approvals[0],
        ),
        (
            registry._project_rename,
            registry.ProjectRenameArgs,
            second_args,
            owner_id,
            approvals[1],
        ),
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        aliases = list(reader.scalars(
            select(ProjectAlias).where(
                ProjectAlias.owner_id == owner_id, ProjectAlias.alias == "shared alias"
            )
        ).all())
        assert len(aliases) == 1
        assert len(_project_audits(reader, "rename")) == 1


def test_project_rename_and_archive_race_on_same_project(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        project = _seed_project(
            session, owner_id, slug=f"race-rename-{uuid4().hex[:6]}", name="Original"
        )
        rename_args = {"project": project.slug, "name": "Renamed"}
        archive_args = {"project": project.slug}
        approvals = [
            _approve(session, "project.rename", rename_args, actor=owner),
            _approve(session, "project.archive", archive_args, actor=owner),
        ]
        session.commit()
        project_id = project.id

    outcomes = _run_handlers([
        (
            registry._project_rename,
            registry.ProjectRenameArgs,
            rename_args,
            owner_id,
            approvals[0],
        ),
        (
            registry._project_archive,
            registry.ProjectArchiveArgs,
            archive_args,
            owner_id,
            approvals[1],
        ),
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        row = reader.get(Project, project_id)
        assert len(_project_audits(reader, "rename")) + len(_project_audits(reader, "archive")) == 1
        if _project_audits(reader, "rename"):
            assert (row.name, row.status) == ("Renamed", "active")
        else:
            assert row.name == "Original"
            assert row.status == "archived"


def test_project_archive_concurrent_archives_only_one_audit(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        project = _seed_project(
            session, owner_id, slug=f"race-archive-{uuid4().hex[:6]}", name="Archive Race"
        )
        arguments = {"project": project.slug}
        approvals = [
            _approve(session, "project.archive", arguments, actor=owner),
            _approve(session, "project.archive", arguments, actor=owner),
        ]
        session.commit()
        project_id = project.id

    outcomes = _run_handlers([
        (
            registry._project_archive,
            registry.ProjectArchiveArgs,
            arguments,
            owner_id,
            approval,
        )
        for approval in approvals
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).status == "archived"
        assert len(_project_audits(reader, "archive")) == 1


def test_project_merge_concurrent_different_targets_only_one_merge_applies(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        source = _seed_project(
            session, owner_id, slug=f"merge-source-{uuid4().hex[:5]}", name="Source"
        )
        target_a = _seed_project(
            session, owner_id, slug=f"merge-target-a-{uuid4().hex[:5]}", name="Target A"
        )
        target_b = _seed_project(
            session, owner_id, slug=f"merge-target-b-{uuid4().hex[:5]}", name="Target B"
        )
        args_a = {"source": source.slug, "target": target_a.slug}
        args_b = {"source": source.slug, "target": target_b.slug}
        approvals = [
            _approve(session, "project.merge", args_a, actor=owner),
            _approve(session, "project.merge", args_b, actor=owner),
        ]
        session.commit()
        source_id, target_a_id, target_b_id = source.id, target_a.id, target_b.id
        source_slug = source.slug

    outcomes = _run_handlers([
        (
            registry._project_merge,
            registry.ProjectMergeArgs,
            args_a,
            owner_id,
            approvals[0],
        ),
        (
            registry._project_merge,
            registry.ProjectMergeArgs,
            args_b,
            owner_id,
            approvals[1],
        ),
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        assert reader.get(Project, source_id).status == "archived"
        aliases = list(reader.scalars(
            select(ProjectAlias).where(
                ProjectAlias.owner_id == owner_id, ProjectAlias.alias == source_slug
            )
        ).all())
        assert len(aliases) == 1
        assert aliases[0].project_id in {target_a_id, target_b_id}
        assert len(_project_audits(reader, "merge")) == 1


def test_project_merge_rejects_collision_added_by_second_session(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        source = _seed_project(
            session, owner_id, slug=f"coll-source-{uuid4().hex[:5]}", name="Source"
        )
        target = _seed_project(
            session, owner_id, slug=f"coll-target-{uuid4().hex[:5]}", name="Target"
        )
        arguments = {"source": source.slug, "target": target.slug}
        approval = _approve(session, "project.merge", arguments, actor=owner)
        session.commit()
        source_id, target_id = source.id, target.id

    with SessionLocal() as concurrent:
        for proyecto, content in ((arguments["source"], "A"), (arguments["target"], "B")):
            concurrent.add(Memory(
                proyecto=proyecto,
                owner_id=owner_id,
                scope="panel",
                entity_id="thread:1",
                topic_key="shared",
                tipo=MemoryType.DECISION,
                titulo="Shared",
                contenido=content,
                embedding=[0.0] * 384,
                status=MemoryStatus.ACTIVE,
            ))
        concurrent.commit()

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_merge(
                session,
                registry.ProjectMergeArgs.model_validate(arguments),
                owner_id=owner_id,
                actor={"id": owner_id, "username": "admin", "role": "admin"},
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, source_id).status == "active"
        assert reader.get(Project, target_id).status == "active"
        assert _project_audits(reader, "merge") == []


def test_automation_create_rule_concurrent_install_creates_one_installation(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        owner_id = owner.id
        approvals = [
            _approve(session, "automation.create_rule", RULE_ARGS, actor=owner),
            _approve(session, "automation.create_rule", RULE_ARGS, actor=owner),
        ]
        session.commit()

    outcomes = _run_handlers([
        (
            registry._create_rule,
            registry.RecipeArgs,
            RULE_ARGS,
            owner_id,
            approval,
        )
        for approval in approvals
    ])
    _assert_one_completed_one_stale(outcomes)

    with SessionLocal() as reader:
        installations = list(reader.scalars(select(AutomationInstallation)).all())
        assert len(installations) == 1
        assert reader.scalar(select(func.count(AutomationRule.id))) == 1
        audits = list(reader.scalars(
            select(AuditLog).where(AuditLog.action == "automation.installation.create")
        ).all())
        assert [audit.actor for audit in audits] == ["assistant"]


PROJECTS_LOCK = "LOCK TABLE PROJECTS IN SHARE ROW EXCLUSIVE MODE"
ALIASES_LOCK = "LOCK TABLE PROJECT_ALIASES IN SHARE ROW EXCLUSIVE MODE"
EMBEDDING = [1.0] + [0.0] * 383

def _corr_project(session, owner, slug):
    row = Project(slug=slug, name=slug, purpose=f"purpose {slug}",
                  purpose_embedding=[0.0] * 384, owner_id=owner.id)
    session.add(row)
    session.flush()
    return row

def _corr_approve(session, tool, arguments, *, actor):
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

def _corr_run(session, tool, arguments, approval, *, actor):
    return execute_tool(
        session, tool, arguments, approval=approval,
        whitelist=set(load_assistant_config().tools_whitelist),
        role="admin", owner_id=actor.id,
        trusted_thread_id=SCOPE["thread_id"], proyecto=SCOPE["proyecto"],
    )

def _corr_record(session):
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
            row = _corr_project(session, actor, f"rename-src-{suffix}")
            tool, arguments = "project.rename", {"project": row.slug, "name": f"Renamed {suffix}"}
        else:
            source = _corr_project(session, actor, f"merge-src-{suffix}")
            target = _corr_project(session, actor, f"merge-dst-{suffix}")
            tool, arguments = "project.merge", {"source": source.slug, "target": target.slug}
        approval = _corr_approve(session, tool, arguments, actor=actor)
        statements, stop = _corr_record(session)
        try:
            result = _corr_run(session, tool, arguments, approval, actor=actor)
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

def test_project_merge_revalidation_refuses_concurrent_memory_update_after_preload(migrated_db):
    suffix = uuid4().hex[:8]
    with SessionLocal() as session:
        actor = User(username=f"merge-memory-{suffix}", password_hash="unused", role=UserRole.ADMIN)
        session.add(actor)
        session.flush()
        source = _corr_project(session, actor, f"merge-mem-src-{suffix}")
        target = _corr_project(session, actor, f"merge-mem-dst-{suffix}")
        common = dict(
            owner_id=actor.id,
            scope="project",
            entity_id=f"entity-{suffix}",
            topic_key="shared",
            tipo=MemoryType.DECISION,
            titulo="Shared memory",
            contenido="approved content",
            embedding=[0.0] * 384,
        )
        source_memory = Memory(proyecto=source.slug, **common)
        target_memory = Memory(proyecto=target.slug, **common)
        session.add_all([source_memory, target_memory])
        session.commit()
        actor_id, source_id, target_id = actor.id, source.id, target.id
        source_memory_id, target_memory_id = source_memory.id, target_memory.id
        arguments = {"source": source.slug, "target": target.slug}
        approval = _corr_approve(session, "project.merge", arguments, actor=actor)
        assert approval["execution_context"]["preconditions"]["memory_conflicts"] == []
        # Preload the Memory ORM rows into this Session's identity map.
        assert session.get(Memory, source_memory_id).contenido == "approved content"
        assert session.get(Memory, target_memory_id).contenido == "approved content"

        with SessionLocal() as concurrent:
            concurrent.get(Memory, target_memory_id).contenido = "concurrent content"
            concurrent.commit()

        statements, stop = _corr_record(session)
        try:
            with pytest.raises(
                ToolValidationError, match="^preconditions are no longer satisfied$"
            ):
                registry._project_merge(
                    session,
                    registry.ProjectMergeArgs.model_validate(arguments),
                    owner_id=actor_id,
                    execution_context=approval["execution_context"],
                )
        finally:
            stop()
        session.rollback()

    memory_locks = [
        index for index, statement in enumerate(statements)
        if "FROM MEMORIES" in statement and "FOR UPDATE" in statement
    ]
    assert memory_locks, statements
    assert all(
        "ORDER BY MEMORIES.ID" in statements[index] for index in memory_locks
    )
    namespace_lock = statements.index(PROJECTS_LOCK)
    assert namespace_lock < memory_locks[0]
    project_row_locks = [
        index for index, statement in enumerate(statements)
        if "FROM PROJECTS" in statement and "FOR UPDATE" in statement
    ]
    assert project_row_locks and project_row_locks[0] < memory_locks[0]

    with SessionLocal() as reader:
        assert reader.get(Memory, source_memory_id).proyecto == f"merge-mem-src-{suffix}"
        assert reader.get(Memory, source_memory_id).contenido == "approved content"
        assert reader.get(Memory, target_memory_id).proyecto == f"merge-mem-dst-{suffix}"
        assert reader.get(Memory, target_memory_id).contenido == "concurrent content"
        assert reader.get(Project, source_id).status == "active"
        assert reader.scalar(
            select(func.count(ProjectAlias.id)).where(
                ProjectAlias.alias == f"merge-mem-src-{suffix}"
            )
        ) == 0
        assert reader.scalar(
            select(func.count(ProjectAudit.id)).where(
                ProjectAudit.project_id == target_id, ProjectAudit.action == "merge"
            )
        ) == 0


def test_project_create_embeds_before_any_namespace_table_lock(migrated_db, monkeypatch):
    monkeypatch.setattr(projects.kb, "embed_texts", lambda _texts: ([EMBEDDING], 0))
    suffix = uuid4().hex[:8]
    with SessionLocal() as session:
        actor = User(username=f"embed-order-{suffix}", password_hash="unused", role=UserRole.ADMIN)
        session.add(actor)
        session.flush()
        arguments = {"slug": f"embed-order-{suffix}", "name": "Embed Order", "purpose": f"purpose {suffix}"}
        approval = _corr_approve(session, "project.create", arguments, actor=actor)
        statements, stop = _corr_record(session)
        locks_at_embed = []

        def recording_embed(_texts):
            locks_at_embed.append([s for s in statements if s.startswith("LOCK TABLE ")])
            return [EMBEDDING], 0

        monkeypatch.setattr(projects.kb, "embed_texts", recording_embed)
        try:
            result = _corr_run(session, "project.create", arguments, approval, actor=actor)
        finally:
            stop()
        assert result["status"] == "completed", result
    assert locks_at_embed
    assert all(not locks for locks in locks_at_embed), locks_at_embed
