"""Runtime coverage for project and automation write preconditions (T3, S0/S3/S4)."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant.approval import (
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import (
    AuditLog,
    AutomationInstallation,
    AutomationRule,
    InternalChatMessage,
    InternalChatThread,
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
from app.services import automation_installations, projects
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"
RULE_ARGS = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin") -> User:
    user = User(
        username=f"project-automation-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _seed_project(session, owner, *, slug, name=None, purpose=None, status=ProjectStatus.ACTIVE):
    project = Project(
        owner_id=owner.id,
        slug=slug,
        name=name or slug.title(),
        purpose=purpose or f"purpose for {slug} {uuid4().hex[:6]}",
        purpose_embedding=[0.0] * 384,
        status=status,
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
    plan = {"tool": tool, "arguments": arguments}
    if tool == "project.create":
        plan["project_payload"] = {
            "operation": "create",
            "arguments": arguments,
            "decision": {"create_distinct": True},
        }
    approval = issue_approval(plan, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor) -> dict:
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=actor.role.value,
        owner_id=actor.id,
        trusted_thread_id=SCOPE["thread_id"],
        proyecto=SCOPE["proyecto"],
    )


def _project_audits(session, action: str, project_id: int | None = None):
    statement = select(ProjectAudit).where(ProjectAudit.action == action)
    if project_id is not None:
        statement = statement.where(ProjectAudit.project_id == project_id)
    return list(session.scalars(statement.order_by(ProjectAudit.id)).all())


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


# ---------------------------------------------------------------------------
# S0/S3/S4 — providers capture deterministic snapshots and effects
# ---------------------------------------------------------------------------


def test_project_automation_providers_capture_snapshots_deterministically(migrated_db):
    with SessionLocal() as session:
        create_owner = _user(session)
        rename_owner = _user(session)
        archive_owner = _user(session)
        merge_owner = _user(session)
        actor = _user(session)
        rename_project = _seed_project(session, rename_owner, slug="rename-target", name="Rename Target")
        archive_project = _seed_project(session, archive_owner, slug="archive-target", name="Archive Target")
        source = _seed_project(session, merge_owner, slug="merge-source", name="Merge Source")
        target = _seed_project(session, merge_owner, slug="merge-target", name="Merge Target")
        session.commit()

        create_snapshot = {
            "slug": "new-project",
            "name": "New Project",
            "purpose": "brand new purpose",
            "slug_conflict": None,
            "purpose_conflict": None,
            "semantic_candidates": [],
        }
        cases = [
            (
                "project.create",
                create_owner,
                {"slug": "  New  Project ", "name": "  New Project  ", "purpose": " Brand  New Purpose "},
                create_snapshot,
                {"entity": "project", "operation": "create", "slug": "new-project"},
            ),
            (
                "project.rename",
                rename_owner,
                {"project": "rename-target", "name": "  Rename   Service "},
                {
                    "project": {
                        "id": rename_project.id,
                        "slug": "rename-target",
                        "name": "Rename Target",
                        "status": "active",
                    },
                    "target_alias": "rename service",
                    "project_conflict": None,
                    "alias_conflict": None,
                },
                {
                    "entity": "project",
                    "operation": "rename",
                    "slug": "rename-target",
                    "target_alias": "rename service",
                },
            ),
            (
                "project.archive",
                archive_owner,
                {"project": "archive-target"},
                {
                    "project": {
                        "id": archive_project.id,
                        "slug": "archive-target",
                        "name": "Archive Target",
                        "status": "active",
                    },
                },
                {"entity": "project", "operation": "archive", "slug": "archive-target"},
            ),
            (
                "project.merge",
                merge_owner,
                {"source": "merge-source", "target": "merge-target"},
                {
                    "source": {
                        "id": source.id,
                        "slug": "merge-source",
                        "name": "Merge Source",
                        "status": "active",
                    },
                    "target": {
                        "id": target.id,
                        "slug": "merge-target",
                        "name": "Merge Target",
                        "status": "active",
                    },
                    "aliases": {"source": [], "target": []},
                    "alias_conflict": None,
                    "memory_conflicts": [],
                    "memory_collisions": [],
                    "resolution": {
                        "source_slug": "merge-source",
                        "target_slug": "merge-target",
                        "source_status": "archived",
                        "target_alias": "merge-source",
                    },
                },
                {
                    "entity": "project",
                    "operation": "merge",
                    "source": "merge-source",
                    "target": "merge-target",
                },
            ),
            (
                "automation.create_rule",
                actor,
                RULE_ARGS,
                {
                    "recipe_id": "appointment_confirmation",
                    "parameters": {"channel": "whatsapp"},
                    "active_installation_id": None,
                    "latest_installation_id": None,
                },
                {
                    "entity": "automation_installation",
                    "operation": "create_rule",
                    "recipe_id": "appointment_confirmation",
                },
            ),
        ]
        for tool, owner, arguments, expected_preconditions, expected_effects in cases:
            first = execution_context_inputs(
                session,
                tool,
                arguments,
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )
            second = execution_context_inputs(
                session,
                tool,
                arguments,
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )
            assert first["preconditions"] == expected_preconditions, tool
            assert first["preconditions"] == second["preconditions"], tool
            assert first["effects"] == second["effects"], tool
            for key, value in expected_effects.items():
                assert first["effects"][key] == value, (tool, key)
            assert first["recipient"] is None, tool


def test_project_merge_provider_snapshots_aliases_and_memory_collisions(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        source = _seed_project(session, owner, slug="snap-source", name="Snap Source")
        target = _seed_project(session, owner, slug="snap-target", name="Snap Target")
        session.add(ProjectAlias(project_id=source.id, owner_id=owner.id, alias="source alias"))
        session.add(ProjectAlias(project_id=target.id, owner_id=owner.id, alias="target alias"))
        for proyecto, content in (("snap-source", "same bytes"), ("snap-target", "same bytes")):
            session.add(Memory(
                proyecto=proyecto,
                owner_id=owner.id,
                scope="panel",
                entity_id="thread:1",
                topic_key="shared",
                tipo=MemoryType.DECISION,
                titulo="Shared",
                contenido=content,
                embedding=[0.0] * 384,
                status=MemoryStatus.ACTIVE,
            ))
        session.commit()

        captured = execution_context_inputs(
            session,
            "project.merge",
            {"source": "snap-source", "target": "snap-target"},
            actor=owner,
            actor_role="admin",
            scope=SCOPE,
        )
        assert captured["preconditions"]["aliases"] == {
            "source": ["source alias"],
            "target": ["target alias"],
        }
        assert len(captured["preconditions"]["memory_collisions"]) == 1
        assert captured["preconditions"]["memory_conflicts"] == []

        conflict = SessionLocal()
        try:
            row = conflict.get(Memory, session.scalar(
                select(Memory.id).where(Memory.proyecto == "snap-target")
            ))
            row.contenido = "different bytes"
            conflict.commit()
        finally:
            conflict.close()
        with pytest.raises(ToolValidationError, match="merge conflict"):
            execution_context_inputs(
                session,
                "project.merge",
                {"source": "snap-source", "target": "snap-target"},
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )


# ---------------------------------------------------------------------------
# S0/S3/S4 — stale context refused at approval with no consumption
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool", ["project.create", "project.rename", "project.archive", "project.merge", "automation.create_rule"]
)
def test_approve_plan_rejects_stale_project_automation_approval_without_consuming(
    migrated_db, tool
):
    run_id = f"t3-stale-{tool.replace('.', '-')}-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        admin = _user(session)
        source = target = project = None
        if tool == "project.rename":
            project = _seed_project(session, admin, slug=f"rename-{uuid4().hex[:6]}", name="Rename")
            arguments = {"project": project.slug, "name": "Renamed Service"}
        elif tool == "project.archive":
            project = _seed_project(session, admin, slug=f"archive-{uuid4().hex[:6]}", name="Archive")
            arguments = {"project": project.slug}
        elif tool == "project.merge":
            source = _seed_project(session, admin, slug=f"source-{uuid4().hex[:6]}", name="Source")
            target = _seed_project(session, admin, slug=f"target-{uuid4().hex[:6]}", name="Target")
            arguments = {"source": source.slug, "target": target.slug}
        elif tool == "project.create":
            arguments = {
                "slug": f"create-{uuid4().hex[:6]}",
                "name": "Create",
                "purpose": f"unique purpose {uuid4().hex[:8]}",
            }
        else:
            arguments = dict(RULE_ARGS)
        session.commit()

        plan = {
            "kind": "tool",
            "tool": tool,
            "arguments": arguments,
            "summary": "approved write",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(user_id=admin.id, proyecto="default", active_run_id=run_id)
        session.add(thread)
        session.flush()
        inputs = execution_context_inputs(
            session,
            tool,
            arguments,
            actor=admin,
            actor_role="admin",
            scope={"thread_id": thread.id, "proyecto": "default"},
        )
        approval = issue_approval(plan, context=inputs)
        thread.current_plan = plan
        thread.assistant_state = {
            "stage": "approval_pending",
            "execution_status": "pending",
            "approval": approval,
            "actor_role": "admin",
            "tool_results": [],
            "tool_steps": 0,
            "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
        }
        session.add(InternalChatMessage(
            thread_id=thread.id,
            author="admin",
            content="hacelo",
            status="approval_pending",
            assistant_metadata={"run_id": run_id, "approval": approval},
        ))
        session.commit()

        with SessionLocal() as concurrent:
            if tool == "project.create":
                concurrent.add(Project(
                    owner_id=admin.id,
                    slug=arguments["slug"],
                    name="Conflict",
                    purpose="conflicting purpose",
                    purpose_embedding=[0.0] * 384,
                ))
            elif tool == "project.rename":
                concurrent.get(Project, project.id).name = "Concurrent Name"
            elif tool == "project.archive":
                concurrent.get(Project, project.id).status = ProjectStatus.ARCHIVED
            elif tool == "project.merge":
                concurrent.get(Project, source.id).status = ProjectStatus.ARCHIVED
            else:
                automation_installations.install(
                    concurrent, arguments["recipe_id"], arguments["parameters"], actor="concurrent-operator"
                )
            concurrent.commit()
        session.expire_all()

        with pytest.raises(ApprovalStaleError):
            approve_plan(
                session,
                thread,
                admin,
                run_id,
                approval["token"],
                decision={"create_distinct": True} if tool == "project.create" else None,
            )
        session.rollback()

        stored = session.get(InternalChatThread, thread.id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(
            select(func.count(InternalChatMessage.id)).where(InternalChatMessage.thread_id == thread.id)
        ) == 1
        assert _audits(session, "internal_chat.execution_started") == []


# ---------------------------------------------------------------------------
# S3 — handlers revalidate approved snapshots under lock
# ---------------------------------------------------------------------------


def test_project_create_rejects_conflict_appearing_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        arguments = {
            "slug": f"new-{uuid4().hex[:6]}",
            "name": "New Project",
            "purpose": f"purpose {uuid4().hex[:8]}",
        }
        approval = _approve(session, "project.create", arguments, actor=owner)
        owner_id = owner.id
        session.commit()
        with SessionLocal() as concurrent:
            concurrent.add(Project(
                owner_id=owner_id,
                slug=projects.normalize_slug(arguments["slug"]),
                name="Race",
                purpose="other",
                purpose_embedding=[0.0] * 384,
            ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_create(
                session,
                registry.ProjectCreateArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        rows = list(reader.scalars(select(Project).where(Project.owner_id == owner_id)).all())
        assert [row.slug for row in rows] == [projects.normalize_slug(arguments["slug"])]
        assert rows[0].name == "Race"


def test_project_create_rejects_purpose_conflict_appearing_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        purpose = f"  Shared   Purpose {uuid4().hex[:6]} "
        arguments = {"slug": f"new-{uuid4().hex[:6]}", "name": "New Project", "purpose": purpose}
        approval = _approve(session, "project.create", arguments, actor=owner)
        owner_id = owner.id
        session.commit()
        with SessionLocal() as concurrent:
            concurrent.add(Project(
                owner_id=owner_id,
                slug=f"race-{uuid4().hex[:6]}",
                name="Race",
                purpose=purpose.strip(),
                purpose_embedding=[0.0] * 384,
            ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_create(
                session,
                registry.ProjectCreateArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(
            select(func.count(Project.id)).where(Project.owner_id == owner_id)
        ) == 1
        assert reader.scalar(
            select(Project.slug).where(Project.owner_id == owner_id)
        ).startswith("race-")


def test_project_rename_rejects_alias_taken_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(session, owner, slug=f"rename-{uuid4().hex[:6]}", name="Rename")
        other = _seed_project(session, owner, slug=f"other-{uuid4().hex[:6]}", name="Other")
        session.commit()
        owner_id, project_id, other_id = owner.id, project.id, other.id
        arguments = {"project": project.slug, "name": "Shared Alias"}
        approval = _approve(session, "project.rename", arguments, actor=owner)
        with SessionLocal() as concurrent:
            concurrent.add(ProjectAlias(
                project_id=other_id, owner_id=owner_id, alias="shared alias"
            ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_rename(
                session,
                registry.ProjectRenameArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).name == "Rename"
        assert reader.scalar(
            select(func.count(ProjectAlias.id)).where(ProjectAlias.project_id == project_id)
        ) == 0
        assert _project_audits(reader, "rename", project_id) == []


@pytest.mark.parametrize("mutation", ["archive", "rename"])
def test_project_rename_rejects_concurrent_project_change_under_lock_without_effecting(
    migrated_db, mutation
):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(session, owner, slug=f"rename-{uuid4().hex[:6]}", name="Rename")
        session.commit()
        owner_id, project_id = owner.id, project.id
        arguments = {"project": project.slug, "name": "Renamed"}
        approval = _approve(session, "project.rename", arguments, actor=owner)
        with SessionLocal() as concurrent:
            row = concurrent.get(Project, project_id)
            if mutation == "archive":
                row.status = ProjectStatus.ARCHIVED
            else:
                row.name = "Other Name"
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_rename(
                session,
                registry.ProjectRenameArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert _project_audits(reader, "rename", project_id) == []
        assert reader.scalar(
            select(func.count(ProjectAlias.id)).where(ProjectAlias.project_id == project_id)
        ) == 0


def test_project_archive_rejects_concurrent_archive_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(session, owner, slug=f"archive-{uuid4().hex[:6]}", name="Archive")
        session.commit()
        owner_id, project_id = owner.id, project.id
        arguments = {"project": project.slug}
        approval = _approve(session, "project.archive", arguments, actor=owner)
        with SessionLocal() as concurrent:
            concurrent.get(Project, project_id).status = ProjectStatus.ARCHIVED
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_archive(
                session,
                registry.ProjectArchiveArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).status == "archived"
        assert _project_audits(reader, "archive", project_id) == []


def test_project_archive_rejects_reactivated_snapshot_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(
            session, owner, slug=f"archived-{uuid4().hex[:6]}", name="Archived",
            status=ProjectStatus.ARCHIVED,
        )
        session.commit()
        owner_id, project_id = owner.id, project.id
        arguments = {"project": project.slug}
        approval = _approve(session, "project.archive", arguments, actor=owner)
        with SessionLocal() as concurrent:
            concurrent.get(Project, project_id).status = ProjectStatus.ACTIVE
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_archive(
                session,
                registry.ProjectArchiveArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).status == "active"
        assert _project_audits(reader, "archive", project_id) == []


def test_project_archive_keeps_default_project_refusal_as_validation_error(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        default = _seed_project(session, owner, slug="default", name="Default")
        session.commit()
        with pytest.raises(ToolValidationError, match="default project cannot be archived"):
            execution_context_inputs(
                session,
                "project.archive",
                {"project": "default"},
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )
        with pytest.raises(ToolValidationError, match="default project cannot be archived"):
            registry._project_archive(
                session,
                registry.ProjectArchiveArgs.model_validate({"project": "default"}),
                owner_id=owner.id,
                actor=owner,
                execution_context={"preconditions": {
                    "project": {"id": default.id, "slug": "default", "name": "Default", "status": "active"}
                }},
            )


def test_project_merge_rejects_status_change_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        source = _seed_project(session, owner, slug=f"source-{uuid4().hex[:6]}", name="Source")
        target = _seed_project(session, owner, slug=f"target-{uuid4().hex[:6]}", name="Target")
        session.commit()
        owner_id, source_id, target_id = owner.id, source.id, target.id
        source_slug = source.slug
        arguments = {"source": source_slug, "target": target.slug}
        approval = _approve(session, "project.merge", arguments, actor=owner)
        with SessionLocal() as concurrent:
            concurrent.get(Project, source_id).status = ProjectStatus.ARCHIVED
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_merge(
                session,
                registry.ProjectMergeArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, source_id).status == "archived"
        assert reader.get(Project, target_id).status == "active"
        assert reader.scalar(
            select(func.count(ProjectAlias.id)).where(ProjectAlias.alias == source_slug)
        ) == 0
        assert _project_audits(reader, "merge", target_id) == []


def test_project_merge_rejects_memory_collision_appearing_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        source = _seed_project(session, owner, slug=f"source-{uuid4().hex[:6]}", name="Source")
        target = _seed_project(session, owner, slug=f"target-{uuid4().hex[:6]}", name="Target")
        session.commit()
        owner_id, source_id, target_id = owner.id, source.id, target.id
        source_slug, target_slug = source.slug, target.slug
        arguments = {"source": source_slug, "target": target_slug}
        approval = _approve(session, "project.merge", arguments, actor=owner)
        with SessionLocal() as concurrent:
            for proyecto, content in ((source_slug, "source bytes"), (target_slug, "target bytes")):
                concurrent.add(Memory(
                    proyecto=proyecto,
                    owner_id=owner_id,
                    scope="panel",
                    entity_id="thread:1",
                    topic_key="same",
                    tipo=MemoryType.DECISION,
                    titulo="Same",
                    contenido=content,
                    embedding=[0.0] * 384,
                    status=MemoryStatus.ACTIVE,
                ))
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._project_merge(
                session,
                registry.ProjectMergeArgs.model_validate(arguments),
                owner_id=owner_id,
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.get(Project, source_id).status == "active"
        assert reader.get(Project, target_id).status == "active"
        assert _project_audits(reader, "merge", target_id) == []
        assert reader.scalar(
            select(func.count(Memory.id)).where(Memory.proyecto == source_slug)
        ) == 1


def test_project_merge_refuses_cross_owner_without_leaking_snapshot(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        other = _user(session)
        source = _seed_project(session, owner, slug=f"source-{uuid4().hex[:6]}", name="Source")
        foreign = _seed_project(session, other, slug=f"foreign-{uuid4().hex[:6]}", name="Foreign")
        session.commit()
        with pytest.raises(ToolValidationError, match="not found"):
            execution_context_inputs(
                session,
                "project.merge",
                {"source": source.slug, "target": foreign.slug},
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )
        with pytest.raises(ToolValidationError, match="cannot merge a project into itself"):
            execution_context_inputs(
                session,
                "project.merge",
                {"source": source.slug, "target": source.slug},
                actor=owner,
                actor_role="admin",
                scope=SCOPE,
            )


def test_automation_create_rule_rejects_concurrent_install_under_lock_without_effecting(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        approval = _approve(session, "automation.create_rule", RULE_ARGS, actor=owner)
        with SessionLocal() as concurrent:
            automation_installations.install(
                concurrent,
                RULE_ARGS["recipe_id"],
                RULE_ARGS["parameters"],
                actor="concurrent-operator",
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._create_rule(
                session,
                registry.RecipeArgs.model_validate(RULE_ARGS),
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        installations = list(reader.scalars(select(AutomationInstallation)).all())
        assert len(installations) == 1
        assert reader.scalar(select(func.count(AutomationRule.id))) == 1
        audits = _audits(reader, "automation.installation.create")
        assert [audit.actor for audit in audits] == ["concurrent-operator"]


def test_automation_create_rule_rejects_removed_and_reinstalled_recipe_under_lock(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        approval = _approve(session, "automation.create_rule", RULE_ARGS, actor=owner)
        with SessionLocal() as concurrent:
            installed = automation_installations.install(
                concurrent,
                RULE_ARGS["recipe_id"],
                RULE_ARGS["parameters"],
                actor="concurrent-operator",
            )
            automation_installations.uninstall(concurrent, installed, actor="concurrent-operator")
            automation_installations.install(
                concurrent,
                RULE_ARGS["recipe_id"],
                RULE_ARGS["parameters"],
                actor="concurrent-operator-2",
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._create_rule(
                session,
                registry.RecipeArgs.model_validate(RULE_ARGS),
                actor=owner,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(
            select(func.count(AutomationInstallation.id)).where(
                AutomationInstallation.removed_at.is_(None)
            )
        ) == 1
        assert _audits(reader, "automation.installation.create")[-1].actor == "concurrent-operator-2"


# ---------------------------------------------------------------------------
# S3 — happy paths through execute_tool with captured context
# ---------------------------------------------------------------------------


def test_project_and_automation_writes_execute_with_captured_context_via_execute_tool(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(session, owner, slug=f"rename-{uuid4().hex[:6]}", name="Rename")
        archive_project = _seed_project(session, owner, slug=f"archive-{uuid4().hex[:6]}", name="Archive")
        source = _seed_project(session, owner, slug=f"source-{uuid4().hex[:6]}", name="Source")
        target = _seed_project(session, owner, slug=f"target-{uuid4().hex[:6]}", name="Target")
        session.commit()

        create_args = {
            "slug": f"create-{uuid4().hex[:6]}",
            "name": "Create",
            "purpose": f"purpose {uuid4().hex[:8]}",
        }
        rename_args = {"project": project.slug, "name": "Renamed"}
        archive_args = {"project": archive_project.slug}
        merge_args = {"source": source.slug, "target": target.slug}

        for tool, arguments in (
            ("project.create", create_args),
            ("project.rename", rename_args),
            ("project.archive", archive_args),
            ("project.merge", merge_args),
            ("automation.create_rule", RULE_ARGS),
        ):
            approval = _approve(session, tool, arguments, actor=owner)
            result = _run(session, tool, arguments, approval, actor=owner)
            assert result["status"] == "completed", tool
            session.commit()

        assert session.scalar(
            select(Project).where(Project.owner_id == owner.id, Project.slug == create_args["slug"])
        ) is not None
        assert session.get(Project, project.id).name == "Renamed"
        assert session.get(Project, archive_project.id).status == "archived"
        assert session.get(Project, source.id).status == "archived"
        assert session.scalar(
            select(ProjectAlias).where(ProjectAlias.alias == source.slug, ProjectAlias.owner_id == owner.id)
        ) is not None
        assert session.scalar(
            select(func.count(AutomationInstallation.id)).where(
                AutomationInstallation.recipe_id == RULE_ARGS["recipe_id"],
                AutomationInstallation.removed_at.is_(None),
            )
        ) == 1


def test_projects_create_uses_precomputed_embedding_without_embedding(migrated_db, monkeypatch):
    def fail(_texts):
        pytest.fail("projects.create must not embed when purpose_embedding is supplied")

    monkeypatch.setattr(projects.kb, "embed_texts", fail)
    with SessionLocal() as session:
        owner = User(
            username=f"precomputed-{uuid4().hex[:8]}",
            password_hash="unused",
            role=UserRole.ADMIN,
        )
        session.add(owner)
        session.flush()
        created = projects.create(
            session, f"precomputed-{uuid4().hex[:8]}", "Precomputed",
            "purpose without embedding", owner_id=owner.id,
            purpose_embedding=[0.5] + [0.0] * 383,
        )
        session.flush()
        assert created.purpose_embedding is not None
