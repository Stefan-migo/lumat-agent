"""Durable verifier probes: real PostgreSQL lock waits and stale refusal.

The independent verifier proved on scratch that each approved-write handler
blocks on a real row or table lock, then refuses stale with untouched data and
no assistant audit rows.  This file keeps those probes in the repository, adds
the direct stale-at-consume coverage for the five remaining ``customers.*``
writes, and keeps a minimal public-definition contract smoke for all 14
feature tools.
"""

from datetime import datetime, timezone
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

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
    Case,
    Conversation,
    Customer,
    CustomerState,
    DocumentFormat,
    InternalChatMessage,
    InternalChatThread,
    KbDocument,
    KbVisibility,
    Project,
    ProjectAlias,
    ProjectAudit,
    ProjectStatus,
    User,
    UserRole,
)
from app.services import automation_installations, kb, projects
from app.services import settings as settings_service
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"
RULE_ARGS = {"recipe_id": "appointment_confirmation", "parameters": {"channel": "whatsapp"}}

FEATURE_TOOLS = (
    "customers.create",
    "customers.update",
    "customers.set_state",
    "customers.archive",
    "customers.unarchive",
    "customers.merge",
    "kb.propose_document",
    "settings.update",
    "settings.revert",
    "project.create",
    "project.rename",
    "project.archive",
    "project.merge",
    "automation.create_rule",
)

SAMPLE_ARGUMENTS = {
    "customers.create": {"phone": "+56911112222", "name": "Nueva"},
    "customers.update": {"customer_id": 1, "name": "Nueva"},
    "customers.set_state": {"customer_id": 1, "state": "contactado"},
    "customers.archive": {"customer_id": 1},
    "customers.unarchive": {"customer_id": 1},
    "customers.merge": {"customer_id": 1, "other_customer_id": 2},
    "kb.propose_document": {
        "title": "Horarios probe",
        "content": "Abrimos de lunes a viernes.",
        "visibility": "customer",
    },
    "settings.update": {"key": "tone.style", "value": "formal"},
    "settings.revert": {"key": "tone.style", "version": 0},
    "project.create": {"slug": "probe", "name": "Probe", "purpose": "probe purpose"},
    "project.rename": {"project": "probe", "name": "Probe Renamed"},
    "project.archive": {"project": "probe"},
    "project.merge": {"source": "probe-a", "target": "probe-b"},
    "automation.create_rule": dict(RULE_ARGS),
}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin") -> User:
    user = User(
        username=f"verifier-probe-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(session, *, name="Ana", archived_at=None) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}",
        name=name,
        state=CustomerState.NUEVO,
        archived_at=archived_at,
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_project(session, owner, *, slug, name) -> Project:
    project = Project(
        owner_id=owner.id,
        slug=slug,
        name=name,
        purpose=f"probe purpose {uuid4().hex[:8]}",
        purpose_embedding=[0.0] * 384,
    )
    session.add(project)
    session.flush()
    return project


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _project_audits(session, action: str):
    return list(
        session.scalars(
            select(ProjectAudit)
            .where(ProjectAudit.action == action)
            .order_by(ProjectAudit.id)
        ).all()
    )


def _approve(session, tool, arguments, *, actor=None, role=None) -> dict:
    actor_role = role if role is not None else (
        actor.role.value if actor is not None else "admin"
    )
    plan = {"tool": tool, "arguments": arguments}
    if tool == "project.create":
        plan["project_payload"] = {
            "operation": "create",
            "arguments": arguments,
            "decision": {"create_distinct": True},
        }
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=actor_role,
        scope=SCOPE,
    )
    approval = issue_approval(plan, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run_tool(session, tool, arguments, approval, *, actor) -> dict:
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


def _wait_for_lock_wait(pid: int, *, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with SessionLocal() as observer:
            kind = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar()
        if kind == "Lock":
            return True
        time.sleep(0.02)
    return False


def _run_lock_probe(holder_call, handler_call):
    """Hold the lock, prove the handler waits on it, release, expect stale."""
    holder_locked = threading.Event()
    holder_release = threading.Event()
    holder_errors: list[BaseException] = []

    def holder():
        try:
            with SessionLocal() as session:
                holder_call(session)
                session.flush()
                holder_locked.set()
                if not holder_release.wait(10):
                    raise RuntimeError("holder was not released")
                session.commit()
        except BaseException as exc:  # pragma: no cover - surfaced below
            holder_errors.append(exc)
            holder_locked.set()

    holder_thread = threading.Thread(target=holder, daemon=True)
    holder_thread.start()
    assert holder_locked.wait(5), "holder did not acquire its lock"
    assert not holder_errors, f"holder failed: {holder_errors!r}"

    result = {
        "pid": None,
        "pid_event": threading.Event(),
        "outcome": None,
    }

    def worker():
        with SessionLocal() as session:
            result["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar()
            result["pid_event"].set()
            try:
                handler_call(session)
                session.commit()
                result["outcome"] = ("completed", None)
            except ToolValidationError as exc:
                session.rollback()
                result["outcome"] = ("stale", str(exc))
            except Exception as exc:  # pragma: no cover - surfaced below
                session.rollback()
                result["outcome"] = ("error", repr(exc))

    worker_thread = threading.Thread(target=worker, daemon=True)
    worker_thread.start()
    assert result["pid_event"].wait(5), "handler session did not start"
    blocked = _wait_for_lock_wait(result["pid"])
    holder_release.set()
    worker_thread.join(timeout=15)
    holder_thread.join(timeout=10)
    assert blocked, (
        "handler did not block on a PostgreSQL lock; "
        f"outcome={result['outcome']!r}"
    )
    assert not worker_thread.is_alive(), "handler thread did not finish after release"
    assert not holder_thread.is_alive(), "holder thread did not finish after release"
    assert not holder_errors, f"holder failed: {holder_errors!r}"
    assert result["outcome"] == ("stale", "preconditions are no longer satisfied")


# ---------------------------------------------------------------------------
# T4/S4 — real PostgreSQL row/table lock waits before stale refusal
# ---------------------------------------------------------------------------


def test_settings_update_waits_on_row_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        admin = _user(session)
        settings_service.set_setting(session, "tone.style", "cercano", actor="seed")
        session.commit()
        arguments = {"key": "tone.style", "value": "formal"}
        approval = _approve(session, "settings.update", arguments, actor=admin)

    def holder(session):
        settings_service.set_setting(
            session, "tone.style", "directo", actor="concurrent-operator"
        )

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "settings.update", arguments, approval, actor=admin
        ),
    )

    with SessionLocal() as reader:
        assert settings_service.get_setting(reader, "tone.style") == "directo"
        audits = _audits(reader, "settings.change", "tone.style")
        assert [a.actor for a in audits] == ["seed", "concurrent-operator"]


def test_customers_update_waits_on_row_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "name": "Nueva"}
        approval = _approve(session, "customers.update", arguments, actor=actor)

    def holder(session):
        row = session.scalar(
            select(Customer).where(Customer.id == customer_id).with_for_update()
        )
        row.name = "Concurrente"

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "customers.update", arguments, approval, actor=actor
        ),
    )

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).name == "Concurrente"
        assert _audits(reader, "customer.profile_updated", str(customer_id)) == []


def test_customers_archive_waits_on_row_lock_and_refuses_stale(migrated_db):
    concurrent_at = datetime(2026, 3, 3, tzinfo=timezone.utc)
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id}
        approval = _approve(session, "customers.archive", arguments, actor=actor)

    def holder(session):
        row = session.scalar(
            select(Customer).where(Customer.id == customer_id).with_for_update()
        )
        row.archived_at = concurrent_at

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "customers.archive", arguments, approval, actor=actor
        ),
    )

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).archived_at == concurrent_at
        assert _audits(reader, "customer.archived", str(customer_id)) == []


def test_customers_set_state_waits_on_row_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        session.commit()
        customer_id = customer.id
        arguments = {"customer_id": customer_id, "state": "contactado"}
        approval = _approve(session, "customers.set_state", arguments, actor=actor)

    def holder(session):
        row = session.scalar(
            select(Customer).where(Customer.id == customer_id).with_for_update()
        )
        row.state = CustomerState.PENDIENTE

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "customers.set_state", arguments, approval, actor=actor
        ),
    )

    with SessionLocal() as reader:
        assert reader.get(Customer, customer_id).state is CustomerState.PENDIENTE
        assert _audits(reader, "customer.state_change", str(customer_id)) == []


def test_kb_propose_document_waits_on_table_lock_and_refuses_stale(
    migrated_db, fake_embedder
):
    arguments = {
        "title": "Horarios probe",
        "content": "Abrimos de lunes a viernes.",
        "visibility": "customer",
    }
    with SessionLocal() as session:
        admin = _user(session)
        approval = _approve(session, "kb.propose_document", arguments, actor=admin)
        session.commit()

    def holder(session):
        kb.lock_document_titles_for_write(session)
        kb.ingest_document(
            session,
            title="  HORARIOS   probe ",
            fmt=DocumentFormat.MD,
            content=b"",
            content_text="texto concurrente",
            actor="concurrent-operator",
            visibility=KbVisibility.CUSTOMER,
        )

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "kb.propose_document", arguments, approval, actor=admin
        ),
    )

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(KbDocument.id))) == 1
        audits = _audits(reader, "kb.document_ingest")
        assert [a.actor for a in audits] == ["concurrent-operator"]


def test_project_create_waits_on_table_lock_and_refuses_stale(
    migrated_db, fake_embedder
):
    arguments = {
        "slug": f"probe-create-{uuid4().hex[:6]}",
        "name": "Probe Create",
        "purpose": f"probe purpose {uuid4().hex[:8]}",
    }
    with SessionLocal() as session:
        owner = _user(session)
        approval = _approve(session, "project.create", arguments, actor=owner)
        session.commit()
        owner_id = owner.id

    def holder(session):
        projects.lock_project_namespace_for_write(session)
        session.add(
            Project(
                owner_id=owner_id,
                slug=arguments["slug"],
                name="Concurrent Project",
                purpose="other",
                purpose_embedding=[0.0] * 384,
            )
        )

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "project.create", arguments, approval, actor=owner
        ),
    )

    with SessionLocal() as reader:
        rows = list(
            reader.scalars(
                select(Project).where(Project.slug == arguments["slug"])
            ).all()
        )
        assert [row.name for row in rows] == ["Concurrent Project"]
        assert _project_audits(reader, "create") == []


def test_project_rename_waits_on_row_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(
            session, owner, slug=f"probe-rename-{uuid4().hex[:6]}", name="Probe"
        )
        session.commit()
        project_id = project.id
        arguments = {"project": project.slug, "name": "Probe Renamed"}
        approval = _approve(session, "project.rename", arguments, actor=owner)

    def holder(session):
        row = session.scalar(
            select(Project).where(Project.id == project_id).with_for_update()
        )
        row.name = "Concurrent Rename"

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "project.rename", arguments, approval, actor=owner
        ),
    )

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).name == "Concurrent Rename"
        assert _project_audits(reader, "rename") == []
        assert list(reader.scalars(select(ProjectAlias)).all()) == []


def test_project_archive_waits_on_row_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        project = _seed_project(
            session, owner, slug=f"probe-archive-{uuid4().hex[:6]}", name="Probe"
        )
        session.commit()
        project_id = project.id
        arguments = {"project": project.slug}
        approval = _approve(session, "project.archive", arguments, actor=owner)

    def holder(session):
        row = session.scalar(
            select(Project).where(Project.id == project_id).with_for_update()
        )
        row.status = ProjectStatus.ARCHIVED

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "project.archive", arguments, approval, actor=owner
        ),
    )

    with SessionLocal() as reader:
        assert reader.get(Project, project_id).status == "archived"
        assert _project_audits(reader, "archive") == []


def test_automation_create_rule_waits_on_table_lock_and_refuses_stale(migrated_db):
    with SessionLocal() as session:
        owner = _user(session)
        approval = _approve(session, "automation.create_rule", RULE_ARGS, actor=owner)
        session.commit()

    def holder(session):
        automation_installations.lock_recipe_installations_for_write(session)
        automation_installations.install(
            session,
            RULE_ARGS["recipe_id"],
            RULE_ARGS["parameters"],
            actor="concurrent-operator",
        )

    _run_lock_probe(
        holder,
        lambda session: _run_tool(
            session, "automation.create_rule", RULE_ARGS, approval, actor=owner
        ),
    )

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(AutomationInstallation.id))) == 1
        assert reader.scalar(select(func.count(AutomationRule.id))) == 1
        audits = _audits(reader, "automation.installation.create")
        assert [a.actor for a in audits] == ["concurrent-operator"]


# ---------------------------------------------------------------------------
# T4/S4 — minimal public-definition contract smoke (unit tables hold the full matrix)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", FEATURE_TOOLS)
def test_feature_tool_definition_refuses_missing_preconditions_with_exact_string(tool):
    definition = registry.get_tool(tool)
    parsed = definition.args_model.model_validate(SAMPLE_ARGUMENTS[tool])
    with pytest.raises(
        ToolValidationError, match="^approval preconditions are required$"
    ):
        definition.handler(None, parsed, actor=None, execution_context=None)


# ---------------------------------------------------------------------------
# T4/S4 — direct stale-at-consume for the five remaining customers.* writes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool",
    [
        "customers.create",
        "customers.set_state",
        "customers.archive",
        "customers.unarchive",
        "customers.merge",
    ],
)
def test_approve_plan_rejects_stale_customer_write_without_consuming(
    migrated_db, tool
):
    run_id = f"customer-stale-{tool.replace('.', '-')}-{uuid4().hex[:10]}"
    archived_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    concurrent_at = datetime(2026, 2, 2, tzinfo=timezone.utc)

    with SessionLocal() as session:
        admin = _user(session)
        customer = None
        first = second = None
        if tool == "customers.create":
            arguments = {"phone": "+56911112222", "name": "Nueva"}
        elif tool in {"customers.set_state", "customers.archive"}:
            customer = _seed_customer(session)
            arguments = (
                {"customer_id": customer.id, "state": "finalizado"}
                if tool == "customers.set_state"
                else {"customer_id": customer.id}
            )
        elif tool == "customers.unarchive":
            customer = _seed_customer(session, archived_at=archived_at)
            arguments = {"customer_id": customer.id}
        else:
            first = _seed_customer(session, name="Primera")
            second = _seed_customer(session, name="Segunda")
            for _ in range(3):
                session.add(
                    Conversation(customer_id=first.id, wa_phone=first.phone_e164)
                )
            arguments = {
                "customer_id": first.id,
                "other_customer_id": second.id,
            }
        customer_id = customer.id if customer is not None else None
        first_id = first.id if first is not None else None
        second_id = second.id if second is not None else None

        plan = {
            "kind": "tool",
            "tool": tool,
            "arguments": arguments,
            "summary": "escritura de cliente",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=admin.id, proyecto="default", active_run_id=run_id
        )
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
            "live": {
                "run_id": run_id,
                "stage": "approval_pending",
                "status": "approval_pending",
            },
        }
        session.add(
            InternalChatMessage(
                thread_id=thread.id,
                author="admin",
                content="hacelo",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()
        thread_id = thread.id

        with SessionLocal() as concurrent:
            if tool == "customers.create":
                concurrent.add(
                    Customer(
                        phone_e164=arguments["phone"],
                        name="Concurrente",
                        state=CustomerState.NUEVO,
                    )
                )
            elif tool == "customers.set_state":
                concurrent.add(
                    Case(
                        customer_id=customer_id,
                        service="reparacion",
                        status="abierto",
                    )
                )
            elif tool == "customers.archive":
                concurrent.get(Customer, customer_id).archived_at = concurrent_at
            elif tool == "customers.unarchive":
                concurrent.get(Customer, customer_id).archived_at = None
            else:
                loser = concurrent.get(Customer, second_id)
                for _ in range(5):
                    concurrent.add(
                        Conversation(
                            customer_id=second_id, wa_phone=loser.phone_e164
                        )
                    )
            concurrent.commit()
        session.expire_all()

        with pytest.raises(ApprovalStaleError):
            approve_plan(session, thread, admin, run_id, approval["token"])
        session.rollback()

        stored = session.get(InternalChatThread, thread_id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert (
            session.scalar(
                select(func.count(InternalChatMessage.id)).where(
                    InternalChatMessage.thread_id == thread_id
                )
            )
            == 1
        )
        assert _audits(session, "internal_chat.execution_started") == []

        if tool == "customers.create":
            assert (
                session.scalar(
                    select(func.count(Customer.id)).where(
                        Customer.phone_e164 == arguments["phone"]
                    )
                )
                == 1
            )
            assert (
                session.scalar(
                    select(Customer.name).where(
                        Customer.phone_e164 == arguments["phone"]
                    )
                )
                == "Concurrente"
            )
            assert _audits(session, "customer.created") == []
        elif tool == "customers.set_state":
            assert session.get(Customer, customer_id).state is CustomerState.NUEVO
            assert _audits(session, "customer.state_change", str(customer_id)) == []
        elif tool == "customers.archive":
            assert session.get(Customer, customer_id).archived_at == concurrent_at
            assert _audits(session, "customer.archived", str(customer_id)) == []
        elif tool == "customers.unarchive":
            assert session.get(Customer, customer_id).archived_at is None
            assert _audits(session, "customer.unarchived", str(customer_id)) == []
        else:
            assert session.get(Customer, first_id).merged_into_customer_id is None
            assert session.get(Customer, second_id).merged_into_customer_id is None
            assert _audits(session, "customer.merged") == []
            assert (
                session.scalar(
                    select(func.count(Conversation.id)).where(
                        Conversation.customer_id == first_id
                    )
                )
                == 3
            )
            assert (
                session.scalar(
                    select(func.count(Conversation.id)).where(
                        Conversation.customer_id == second_id
                    )
                )
                == 5
            )
