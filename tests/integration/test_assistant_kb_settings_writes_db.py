"""Runtime coverage for KB and settings write preconditions (T2, S0/S2/S4)."""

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
    DocumentFormat,
    InternalChatMessage,
    InternalChatThread,
    KbDocument,
    KbVisibility,
    Settings,
    User,
    UserRole,
)
from app.services import kb
from app.services import settings as settings_service
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

SCOPE = {"thread_id": 1, "proyecto": "default"}
STALE = "^preconditions are no longer satisfied$"
KB_ARGS = {
    "title": "Horarios de atención",
    "content": "Abrimos de lunes a viernes de 9 a 18.",
    "visibility": "customer",
}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="admin", username=None) -> User:
    user = User(
        username=username or f"kb-settings-writer-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
    )
    session.add(user)
    session.flush()
    return user


def _approve(session, tool, arguments, *, actor=None, scope=None) -> dict:
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=(actor.role.value if actor is not None else "admin"),
        scope=scope if scope is not None else SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor=None, scope=None) -> dict:
    scope = scope if scope is not None else SCOPE
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=(actor.role.value if actor is not None else "admin"),
        owner_id=(actor.id if actor is not None else None),
        trusted_thread_id=scope.get("thread_id"),
        proyecto=scope.get("proyecto", "default"),
    )


def _audits(session, action: str, entity_id: str | None = None):
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _before(session, key):
    row = session.get(Settings, key)
    return {
        "present": row is not None,
        "value": settings_service.effective_assistant_setting(session, key),
        "stored": row.value if row is not None else None,
    }


# ---------------------------------------------------------------------------
# S0/S2/S4 — providers capture deterministic snapshots and effects
# ---------------------------------------------------------------------------


def test_kb_settings_execution_context_providers_capture_snapshots_deterministically(migrated_db):
    with SessionLocal() as session:
        admin = _user(session)
        settings_service.set_setting(session, "tone.style", "formal", actor="test")
        settings_service.set_setting(session, "tone.style", "directo", actor="test")
        kb.ingest_document(
            session,
            title="Otro documento",
            fmt=DocumentFormat.MD,
            content=b"",
            content_text="contenido",
            actor="test",
            visibility=KbVisibility.INTERNAL,
        )
        session.commit()

        cases = [
            (
                "kb.propose_document",
                KB_ARGS,
                {
                    "title_key": "horarios de atención",
                    "existing_document_id": None,
                },
                {"entity": "kb_document", "operation": "propose_document"},
            ),
            (
                "settings.update",
                {"key": "tone.style", "value": "cercano"},
                {"key": "tone.style", "before": _before(session, "tone.style")},
                {"entity": "settings", "operation": "update", "key": "tone.style"},
            ),
            (
                "settings.revert",
                {"key": "tone.style", "version": 1},
                {
                    "key": "tone.style",
                    "version": 1,
                    "target": "formal",
                    "before": _before(session, "tone.style"),
                },
                {
                    "entity": "settings",
                    "operation": "revert",
                    "key": "tone.style",
                    "version": 1,
                },
            ),
        ]
        for tool, arguments, expected_preconditions, expected_effects in cases:
            first = execution_context_inputs(
                session, tool, arguments, actor=admin,
                actor_role="admin", scope=SCOPE,
            )
            second = execution_context_inputs(
                session, tool, arguments, actor=admin,
                actor_role="admin", scope=SCOPE,
            )
            assert first["preconditions"] == expected_preconditions, tool
            for key, value in expected_effects.items():
                assert first["effects"][key] == value, (tool, key)
            assert first["recipient"] is None, tool
            assert first["preconditions"] == second["preconditions"], tool
            assert first["effects"] == second["effects"], tool

        with pytest.raises(ToolValidationError, match="already exists"):
            execution_context_inputs(
                session,
                "kb.propose_document",
                {**KB_ARGS, "title": "  otro   DOCUMENTO "},
                actor=admin,
                actor_role="admin",
                scope=SCOPE,
            )
        with pytest.raises(ToolValidationError, match="was not recorded"):
            execution_context_inputs(
                session,
                "settings.revert",
                {"key": "tone.style", "version": 99},
                actor=admin,
                actor_role="admin",
                scope=SCOPE,
            )


def test_settings_update_provider_distinguishes_absent_from_stored_default(migrated_db):
    with SessionLocal() as session:
        session.query(Settings).filter(Settings.key == "tone.style").delete()
        session.commit()
        absent = execution_context_inputs(
            session, "settings.update", {"key": "tone.style", "value": "formal"},
        )
        assert absent["preconditions"]["before"] == {
            "present": False,
            "value": "cercano",
            "stored": None,
        }

        settings_service.set_setting(session, "tone.style", "cercano", actor="test")
        session.commit()
        present = execution_context_inputs(
            session, "settings.update", {"key": "tone.style", "value": "formal"},
        )
        assert present["preconditions"]["before"] == {
            "present": True,
            "value": "cercano",
            "stored": "cercano",
        }
        assert present["preconditions"] != absent["preconditions"]


# ---------------------------------------------------------------------------
# S0/S2/S4 — stale context refused at approval with no consumption
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["kb.propose_document", "settings.update", "settings.revert"])
def test_approve_plan_rejects_stale_kb_settings_approval_without_consuming(
    migrated_db, fake_embedder, tool
):
    run_id = f"t2-stale-{tool.replace('.', '-')}-{uuid4().hex[:8]}"
    arguments = {
        "kb.propose_document": KB_ARGS,
        "settings.update": {"key": "tone.style", "value": "formal"},
        "settings.revert": {"key": "tone.style", "version": 1},
    }[tool]
    with SessionLocal() as session:
        admin = _user(session)
        if tool == "settings.revert":
            settings_service.set_setting(session, "tone.style", "formal", actor="test")
            settings_service.set_setting(session, "tone.style", "directo", actor="test")
            session.commit()
        plan = {
            "kind": "tool",
            "tool": tool,
            "arguments": arguments,
            "summary": "cambiá algo",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(user_id=admin.id, proyecto="default", active_run_id=run_id)
        session.add(thread)
        session.flush()
        inputs = execution_context_inputs(
            session, tool, arguments, actor=admin,
            actor_role="admin", scope={"thread_id": thread.id, "proyecto": "default"},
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
            thread_id=thread.id, author="admin", content="hacelo",
            status="approval_pending", assistant_metadata={"run_id": run_id, "approval": approval},
        ))
        session.commit()

        with SessionLocal() as concurrent:
            if tool == "kb.propose_document":
                kb.ingest_document(
                    concurrent,
                    title=KB_ARGS["title"].upper(),
                    fmt=DocumentFormat.MD,
                    content=b"",
                    content_text="otro texto",
                    actor="concurrent-operator",
                    visibility=KbVisibility.CUSTOMER,
                )
            elif tool == "settings.update":
                settings_service.set_setting(concurrent, "tone.style", "directo", actor="concurrent-operator")
            else:
                settings_service.set_setting(concurrent, "tone.style", "cercano", actor="concurrent-operator")
            concurrent.commit()
        session.expire_all()

        with pytest.raises(ApprovalStaleError):
            approve_plan(session, thread, admin, run_id, approval["token"])
        session.rollback()

        stored = session.get(InternalChatThread, thread.id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(
            select(func.count(InternalChatMessage.id)).where(InternalChatMessage.thread_id == thread.id)
        ) == 1
        if tool in {"settings.update", "settings.revert"}:
            assert _audits(session, "settings.change", "tone.style")[-1].actor == "concurrent-operator"
        if tool == "kb.propose_document":
            assert _audits(session, "kb.document_ingest")[-1].actor == "concurrent-operator"
        assert _audits(session, "internal_chat.execution_started") == []


# ---------------------------------------------------------------------------
# S2 — handler revalidates the approved snapshot under lock
# ---------------------------------------------------------------------------


def test_kb_propose_document_rejects_duplicate_title_under_lock_without_effect(fake_embedder):
    with SessionLocal() as session:
        admin = _user(session)
        arguments = dict(KB_ARGS)
        approval = _approve(session, "kb.propose_document", arguments, actor=admin)

        with SessionLocal() as concurrent:
            kb.ingest_document(
                concurrent,
                title="  horarios   de ATENCIÓN ",
                fmt=DocumentFormat.MD,
                content=b"",
                content_text="duplicado concurrente",
                actor="concurrent-operator",
                visibility=KbVisibility.INTERNAL,
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._propose_kb_document(
                session,
                registry.KbProposeDocumentArgs.model_validate(arguments),
                actor=admin,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(KbDocument.id))) == 1
        audits = _audits(reader, "kb.document_ingest")
        assert [audit.actor for audit in audits] == ["concurrent-operator"]


def test_kb_propose_document_rejects_mismatched_title_snapshot_without_effect(fake_embedder):
    with SessionLocal() as session:
        admin = _user(session)
        approval = _approve(session, "kb.propose_document", KB_ARGS, actor=admin)
        other = {**KB_ARGS, "title": "Otro título distinto"}
        with pytest.raises(ToolValidationError, match=STALE):
            registry._propose_kb_document(
                session,
                registry.KbProposeDocumentArgs.model_validate(other),
                actor=admin,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert reader.scalar(select(func.count(KbDocument.id))) == 0
        assert _audits(reader, "kb.document_ingest") == []


@pytest.mark.parametrize("mutation", ["change", "delete", "insert_default_equivalent"])
def test_settings_update_rejects_changed_current_value_under_lock_without_effect(
    migrated_db, mutation
):
    with SessionLocal() as session:
        admin = _user(session)
        if mutation != "insert_default_equivalent":
            settings_service.set_setting(session, "tone.style", "formal", actor="test")
            session.commit()
        arguments = {"key": "tone.style", "value": "directo"}
        approval = _approve(session, "settings.update", arguments, actor=admin)

        with SessionLocal() as concurrent:
            if mutation == "change":
                settings_service.set_setting(concurrent, "tone.style", "cercano", actor="concurrent-operator")
            elif mutation == "delete":
                settings_service.delete_setting(concurrent, "tone.style", actor="concurrent-operator")
            else:
                # Effective value stays the default, but an absent row became present.
                settings_service.set_setting(concurrent, "tone.style", "cercano", actor="concurrent-operator")
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._update_setting(
                session,
                registry.SettingsUpdateArgs.model_validate(arguments),
                actor=admin,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert settings_service.get_setting(reader, "tone.style") != "directo"
        assert all(
            audit.actor != "assistant"
            for audit in _audits(reader, "settings.change", "tone.style")
            + _audits(reader, "settings.reset", "tone.style")
        )


def test_settings_revert_rejects_changed_current_value_under_lock_without_effect(migrated_db):
    with SessionLocal() as session:
        admin = _user(session)
        settings_service.set_setting(session, "tone.style", "formal", actor="test")
        settings_service.set_setting(session, "tone.style", "directo", actor="test")
        session.commit()
        arguments = {"key": "tone.style", "version": 1}
        approval = _approve(session, "settings.revert", arguments, actor=admin)

        with SessionLocal() as concurrent:
            settings_service.set_setting(concurrent, "tone.style", "cercano", actor="concurrent-operator")
            concurrent.commit()

        with pytest.raises(ToolValidationError, match=STALE):
            registry._revert_setting(
                session,
                registry.SettingsRevertArgs.model_validate(arguments),
                actor=admin,
                execution_context=approval["execution_context"],
            )
        session.rollback()

    with SessionLocal() as reader:
        assert settings_service.get_setting(reader, "tone.style") == "cercano"
        audits = _audits(reader, "settings.change", "tone.style")
        assert [audit.actor for audit in audits] == ["test", "test", "concurrent-operator"]
        assert _audits(reader, "settings.reset", "tone.style") == []


def test_settings_revert_nonexistent_version_remains_a_validation_error(migrated_db):
    with SessionLocal() as session:
        admin = _user(session)
        settings_service.set_setting(session, "tone.style", "formal", actor="test")
        session.commit()
        before = settings_service.get_setting(session, "tone.style")
        arguments = {"key": "tone.style", "version": 99}
        with pytest.raises(ToolValidationError, match="was not recorded"):
            execution_context_inputs(
                session, "settings.revert", arguments, actor=admin,
                actor_role="admin", scope=SCOPE,
            )
        with pytest.raises(ToolValidationError, match="was not recorded"):
            _run(
                session, "settings.revert", arguments,
                _approve_unchecked("settings.revert", arguments),
                actor=admin,
            )
        assert settings_service.get_setting(session, "tone.style") == before


def _approve_unchecked(tool, arguments):
    approval = issue_approval({"tool": tool, "arguments": arguments})
    assert consume_approval(approval, approval["token"]) is True
    return approval


def test_kb_settings_writes_execute_with_captured_context_via_execute_tool(
    migrated_db, fake_embedder
):
    with SessionLocal() as session:
        admin = _user(session)
        kb_arguments = dict(KB_ARGS)
        kb_approval = _approve(session, "kb.propose_document", kb_arguments, actor=admin)
        kb_result = _run(session, "kb.propose_document", kb_arguments, kb_approval, actor=admin)
        assert kb_result["status"] == "completed"
        assert kb_result["result"]["title"] == "Horarios de atención"

        update_arguments = {"key": "tone.style", "value": "formal"}
        update_approval = _approve(session, "settings.update", update_arguments, actor=admin)
        update_result = _run(session, "settings.update", update_arguments, update_approval, actor=admin)
        assert update_result["result"] == {"key": "tone.style", "value": "formal", "updated": True}
        session.commit()

        revert_arguments = {"key": "tone.style", "version": 1}
        revert_approval = _approve(session, "settings.revert", revert_arguments, actor=admin)
        revert_result = _run(session, "settings.revert", revert_arguments, revert_approval, actor=admin)
        session.commit()
        assert revert_result["result"] == {
            "key": "tone.style", "version": 1, "value": "formal", "reverted": True,
        }
        assert settings_service.get_setting(session, "tone.style") == "formal"
