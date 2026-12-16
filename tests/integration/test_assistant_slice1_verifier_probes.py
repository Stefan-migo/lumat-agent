"""Independent verifier probes for ODD Slice 1 (S1/S2/S3)."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    ApprovalStaleError, consume_approval, execution_context_digest,
    execution_context_inputs, issue_approval, validate_approval, validate_execution,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import (
    TOOL_REGISTRY, ToolDefinition, ToolValidationError, execute_tool,
)
from app.db import SessionLocal
from app.models import AuditLog, InternalChatMessage, InternalChatThread, User
from app.services import projects
from app.services.agent_chat import approve_plan
from app.services.settings import get_setting
from app.services.users import hash_password

UPDATE_PLAN = {
    "kind": "tool", "tool": "settings.update",
    "arguments": {"key": "tone.style", "value": "formal"},
    "summary": "Cambiar tono", "requires_approval": True, "follow_up": False,
}

class _Completions:
    def __init__(self, text="Listo."):
        self.text = text
    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("resumed approval must not re-plan")
        return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))])]

def _mount_client(monkeypatch):
    monkeypatch.setattr(assistant_nodes, "_assistant_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=_Completions())))

def _owner(session, role="admin"):
    user = User(username=f"probe-{uuid4().hex[:10]}", password_hash=hash_password("pass"), role=role)
    session.add(user); session.flush(); return user

def _seed(session, *, user, plan, approval, run_id, proyecto="default"):
    thread = InternalChatThread(user_id=user.id, proyecto=proyecto, active_run_id=run_id, current_plan=plan)
    session.add(thread); session.flush()
    thread.assistant_state = {
        "stage": "approval_pending", "execution_status": "pending", "approval": approval,
        "actor_role": "admin", "tool_results": [], "tool_steps": 0,
        "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"},
    }
    session.add(InternalChatMessage(thread_id=thread.id, author="admin", content="cambiá el tono",
        status="approval_pending", assistant_metadata={"run_id": run_id, "approval": approval}))
    session.commit(); return thread

def _inputs(user, thread_id, proyecto="default"):
    return execution_context_inputs(None, "settings.update", UPDATE_PLAN["arguments"],
        actor=user, actor_role="admin", scope={"thread_id": thread_id, "proyecto": proyecto})

def _count(session, action):
    return session.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == action)) or 0

def test_probe_legacy_approval_without_context_still_consumes_and_executes(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    run_id = f"probe-legacy-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        user = _owner(session)
        approval = issue_approval(UPDATE_PLAN)
        for key in ("execution_context", "context_sha256", "operation_id"):
            approval.pop(key, None)
        thread = _seed(session, user=user, plan=UPDATE_PLAN, approval=approval, run_id=run_id)
        message = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()
        assert message is not None and message.status == "processed"
        session.expire_all()
        stored_approval = session.get(InternalChatThread, thread.id).assistant_state["approval"]
        assert stored_approval["status"] == "consumed"
        assert stored_approval["execution_context"]["actor"]["id"] == user.id
        assert stored_approval["operation_id"].startswith("legacy-")
        assert stored_approval["context_sha256"] == execution_context_digest(stored_approval["execution_context"])
        assert get_setting(session, "tone.style") == "formal"
        assert _count(session, "settings.change") == 1

def test_probe_stale_actor_and_scope_at_approve_plan_are_rejected(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    with SessionLocal() as session:
        owner = _owner(session); other = _owner(session)
        run_id = f"probe-actor-{uuid4().hex[:8]}"
        approval = issue_approval(UPDATE_PLAN, context=_inputs(owner, 9001))
        thread = _seed(session, user=owner, plan=UPDATE_PLAN, approval=approval, run_id=run_id)
        with pytest.raises(ApprovalStaleError, match="actor differs"):
            approve_plan(session, thread, other, run_id, approval["token"])
        session.rollback()
        assert session.get(InternalChatThread, thread.id).assistant_state["approval"]["status"] == "pending"
        assert get_setting(session, "tone.style") != "formal"

        run_id2 = f"probe-scope-{uuid4().hex[:8]}"
        other_thread = _seed(session, user=owner, plan=UPDATE_PLAN,
            approval=issue_approval(UPDATE_PLAN, context=_inputs(owner, 9001)), run_id=run_id2)
        with pytest.raises(ApprovalStaleError, match="scope thread_id differs"):
            approve_plan(session, other_thread, owner, run_id2,
                         other_thread.assistant_state["approval"]["token"])
        session.rollback()
        assert _count(session, "settings.change") == 0
        assert _count(session, "internal_chat.execution_started") == 0

def test_probe_recomputed_digest_tamper_still_fails_validate_execution(migrated_db):
    with SessionLocal() as session:
        user = _owner(session); session.commit()
        inputs = _inputs(user, 55)
        approval = issue_approval(UPDATE_PLAN, context=inputs)
        tampered_digest = deepcopy(approval)
        tampered_digest["execution_context"]["actor"] = {"id": 999, "username": "mallory", "role": "admin"}
        assert validate_approval(UPDATE_PLAN, tampered_digest, approval["token"]) is False
        assert consume_approval(approval, approval["token"]) is True
        current = {"tool": "settings.update", "arguments": approval["arguments"], **inputs}
        assert validate_execution(UPDATE_PLAN, approval, current_context=current) is True
        broken = deepcopy(approval)
        broken["execution_context"]["actor"] = {"id": 999, "username": "mallory", "role": "admin"}
        broken["context_sha256"] = execution_context_digest(broken["execution_context"])
        assert validate_execution(UPDATE_PLAN, broken, current_context=current) is False
        stripped = deepcopy(approval)
        stripped.pop("execution_context"); stripped.pop("context_sha256")
        assert validate_execution(UPDATE_PLAN, stripped) is False

def test_probe_dispatch_operation_id_as_request_id_and_no_collision(migrated_db, monkeypatch):
    import inspect
    for name, definition in TOOL_REGISTRY.items():
        # Slice 1 S1 delivers server-resolved actor/operation_id/request_id only to handlers
        # that declare them; no args model may accept identity or execution context.
        tokens = set(inspect.signature(definition.handler).parameters) & {
            "expected_version", "preconditions"}
        assert tokens == set(), (name, tokens)
        for forbidden in ("actor", "role", "owner_id", "request_id", "operation_id",
                          "expected_version", "preconditions"):
            assert forbidden not in definition.args_model.model_fields, (name, forbidden)
    with SessionLocal() as session:
        owner = _owner(session); session.commit()
    class _NoArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
    seen = {}
    def handler(_session, _args, *, actor=None, request_id=None, operation_id=None):
        seen.update({"actor": actor, "request_id": request_id, "operation_id": operation_id})
        return {"ok": True}
    definition = ToolDefinition("probe.write", _NoArgs, False, handler, "probe",
                                tier="default", justification="probe")
    monkeypatch.setitem(TOOL_REGISTRY, "probe.write", definition)
    monkeypatch.setattr(registry, "is_tool_allowed_for_role", lambda _n, _r: True)
    approval = issue_approval({"tool": "probe.write", "arguments": {}},
        context=execution_context_inputs(None, "probe.write", {}, actor=owner,
            actor_role="admin", scope={"thread_id": 77, "proyecto": "default"}))
    assert consume_approval(approval, approval["token"]) is True
    with SessionLocal() as session:
        result = execute_tool(session, "probe.write", {}, approval=approval, role="admin",
            owner_id=owner.id, trusted_thread_id=77, proyecto="default")
    assert result["status"] == "completed" and seen["actor"].id == owner.id
    assert seen["operation_id"] == approval["operation_id"] == seen["request_id"]
    with pytest.raises(ToolValidationError, match="invalid arguments for probe.write"):
        execute_tool(SessionLocal(), "probe.write", {"actor": "admin"}, role="admin", owner_id=owner.id)

def test_probe_project_bound_thread_scope_matches(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    monkeypatch.setattr(projects.kb, "embed_texts",
                        lambda texts: ([[1.0] + [0.0] * 383 for _ in texts], 0))
    run_id = f"probe-proj-{uuid4().hex[:8]}"
    with SessionLocal() as session:
        user = _owner(session)
        slug = f"ops-{uuid4().hex[:6]}"
        projects.create(session, slug, "Ops", "purpose for probe", owner_id=user.id)
        session.commit()
        authorization = projects.agent_context(session, slug, owner_id=user.id)
        thread = InternalChatThread(user_id=user.id, proyecto=slug, active_run_id=run_id,
                                    current_plan=UPDATE_PLAN)
        session.add(thread); session.flush()
        inputs = execution_context_inputs(session, "settings.update", UPDATE_PLAN["arguments"],
            actor=user, actor_role="admin", scope={"thread_id": thread.id, "proyecto": authorization.slug})
        approval = issue_approval(UPDATE_PLAN, context=inputs)
        thread.assistant_state = {"stage": "approval_pending", "execution_status": "pending",
            "approval": approval, "actor_role": "admin", "tool_results": [], "tool_steps": 0,
            "live": {"run_id": run_id, "stage": "approval_pending", "status": "approval_pending"}}
        session.add(InternalChatMessage(thread_id=thread.id, author="admin", content="cambiá el tono",
            status="approval_pending", assistant_metadata={"run_id": run_id, "approval": approval}))
        session.commit()
        message = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()
        assert message is not None and message.status == "processed"
        session.expire_all()
        stored = session.get(InternalChatThread, thread.id)
        assert stored.assistant_state["approval"]["execution_context"]["scope"]["proyecto"] == slug
        assert get_setting(session, "tone.style") == "formal"

def test_probe_stale_recipient_and_preconditions_at_approve_plan(migrated_db, monkeypatch):
    from app.chat.assistant.approval import EXECUTION_CONTEXT_PROVIDERS
    _mount_client(monkeypatch)
    live = {"phone": "+56911111111", "tone": "cercano"}
    def provider(_session, _arguments, *, actor=None, scope=None):
        return {"preconditions": {"tone": live["tone"]}, "recipient": {"phone": live["phone"]}}
    monkeypatch.setitem(EXECUTION_CONTEXT_PROVIDERS, "settings.update", provider)
    with SessionLocal() as session:
        user = _owner(session)
        run_id = f"probe-rec-{uuid4().hex[:8]}"
        thread = _seed(session, user=user, plan=UPDATE_PLAN, approval={"status": "pending"}, run_id=run_id)
        inputs = execution_context_inputs(session, "settings.update", UPDATE_PLAN["arguments"],
            actor=user, actor_role="admin", scope={"thread_id": thread.id, "proyecto": "default"})
        approval = issue_approval(UPDATE_PLAN, context=inputs)
        thread.assistant_state = {**thread.assistant_state, "approval": approval}
        session.commit()
        live["phone"] = "+56922222222"
        with pytest.raises(ApprovalStaleError, match="recipient differs"):
            approve_plan(session, thread, user, run_id, approval["token"])
        session.rollback()
        live["phone"] = "+56911111111"; live["tone"] = "formal"
        with pytest.raises(ApprovalStaleError, match="preconditions are no longer satisfied"):
            approve_plan(session, thread, user, run_id, approval["token"])
        session.rollback()
        assert _count(session, "settings.change") == 0
