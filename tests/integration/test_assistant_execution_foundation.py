"""Integration coverage for Slice 1 approval context capture, staleness, persistence, replay."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    EXECUTION_CONTEXT_PROVIDERS,
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import AuditLog, InternalChatMessage, InternalChatThread, User
from app.services.agent_chat import approve_plan
from app.services.settings import get_setting
from app.services.users import hash_password

UPDATE_PLAN = {
    "kind": "tool",
    "tool": "settings.update",
    "arguments": {"key": "tone.style", "value": "formal"},
    "summary": "Cambiar tono",
    "requires_approval": True,
    "follow_up": False,
}


class _Completions:
    """A resumed approval never re-plans: only the responder stream is exercised."""

    def __init__(self, text="Listo."):
        self.text = text
        self.stream_calls = 0

    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        self.stream_calls += 1
        return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))])]


def _mount_client(monkeypatch):
    completions = _Completions()
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    return completions


def _owner(session):
    user = User(username=f"foundation-{uuid4().hex[:10]}", password_hash=hash_password("pass"), role="admin")
    session.add(user)
    session.flush()
    return user


def _pending_thread(session, *, user, plan, run_id):
    thread = InternalChatThread(user_id=user.id, proyecto="default")
    session.add(thread)
    session.flush()
    inputs = execution_context_inputs(
        session,
        plan["tool"],
        plan["arguments"],
        actor=user,
        actor_role="admin",
        scope={"thread_id": thread.id, "proyecto": "default"},
    )
    approval = issue_approval(plan, context=inputs)
    thread.active_run_id = run_id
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
    session.add(
        InternalChatMessage(
            thread_id=thread.id,
            author="admin",
            content="cambiá el tono",
            status="approval_pending",
            assistant_metadata={"run_id": run_id, "approval": approval},
        )
    )
    session.commit()
    return thread, approval


def _count(session, action):
    return session.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == action)) or 0


def test_approve_plan_persists_context_and_operation_id_atomically_with_consumption(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    run_id = f"foundation-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = _owner(session)
        thread, approval = _pending_thread(session, user=user, plan=UPDATE_PLAN, run_id=run_id)

        message = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()

        assert message is not None
        assert message.status == "processed"
        session.expire_all()
        stored = session.get(InternalChatThread, thread.id)
        state = stored.assistant_state
        stored_approval = state["approval"]
        assert stored_approval["status"] == "consumed"
        assert stored_approval["operation_id"] == approval["operation_id"]
        assert stored_approval["context_sha256"]
        assert stored_approval["execution_context"]["operation_id"] == approval["operation_id"]
        assert stored_approval["execution_context"]["actor"]["id"] == user.id
        assert stored_approval["execution_context"]["scope"] == {
            "thread_id": thread.id,
            "proyecto": "default",
        }
        records = state["consumed_approvals"]
        assert len(records) == 1
        assert records[0]["operation_id"] == approval["operation_id"]
        assert get_setting(session, "tone.style") == "formal"


def test_approve_plan_rejects_a_stale_approval_without_consuming_or_executing(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    live = {"tone": "cercano"}

    def provider(_session, _arguments, *, actor=None, scope=None):
        return {"preconditions": {"tone": live["tone"]}}

    monkeypatch.setitem(EXECUTION_CONTEXT_PROVIDERS, "settings.update", provider)
    run_id = f"stale-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = _owner(session)
        thread, approval = _pending_thread(session, user=user, plan=UPDATE_PLAN, run_id=run_id)

        live["tone"] = "formal"
        with pytest.raises(ApprovalStaleError, match="preconditions are no longer satisfied"):
            approve_plan(session, thread, user, run_id, approval["token"])
        session.rollback()

        stored = session.get(InternalChatThread, thread.id)
        assert stored.assistant_state["approval"]["status"] == "pending"
        pending_message = session.scalar(
            select(InternalChatMessage).where(
                InternalChatMessage.thread_id == thread.id,
                InternalChatMessage.author == "admin",
            )
        )
        assert pending_message.status == "approval_pending"
        assert get_setting(session, "tone.style") == "cercano"
        assert _count(session, "internal_chat.execution_started") == 0
        assert _count(session, "settings.change") == 0


def test_approve_plan_replay_returns_original_message_and_executes_once(migrated_db, monkeypatch):
    _mount_client(monkeypatch)
    run_id = f"replay-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = _owner(session)
        thread, approval = _pending_thread(session, user=user, plan=UPDATE_PLAN, run_id=run_id)

        first = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()
        original_id = first.id
        session.refresh(thread)

        replay = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()

        assert replay is not None
        assert replay.id == original_id
        assert get_setting(session, "tone.style") == "formal"
        assert _count(session, "settings.change") == 1
        assert _count(session, "internal_chat.execution_started") == 1
        session.expire_all()
        stored = session.get(InternalChatThread, thread.id)
        records = stored.assistant_state["consumed_approvals"]
        assert len(records) == 1
        assert records[0]["operation_id"] == approval["operation_id"]


def test_execute_tool_rejects_a_stale_approval_and_applies_no_effect(migrated_db, monkeypatch):
    live = {"tone": "cercano"}

    def provider(_session, _arguments, *, actor=None, scope=None):
        return {"preconditions": {"tone": live["tone"]}}

    monkeypatch.setitem(EXECUTION_CONTEXT_PROVIDERS, "settings.update", provider)
    with SessionLocal() as session:
        user = _owner(session)
        arguments = UPDATE_PLAN["arguments"]
        inputs = execution_context_inputs(
            session,
            "settings.update",
            arguments,
            actor=user,
            actor_role="admin",
            scope={"thread_id": 7, "proyecto": "default"},
        )
        approval = issue_approval({"tool": "settings.update", "arguments": arguments}, context=inputs)
        assert consume_approval(approval, approval["token"]) is True
        session.commit()

        live["tone"] = "formal"
        with pytest.raises(ToolValidationError, match="approval does not match exact tool arguments"):
            execute_tool(
                session,
                "settings.update",
                arguments,
                approval=approval,
                role="admin",
                owner_id=user.id,
                trusted_thread_id=7,
                proyecto="default",
            )

        assert get_setting(session, "tone.style") == "cercano"
        assert _count(session, "settings.change") == 0
        # The session remains usable: a validation failure never poisons the transaction.
        assert session.scalar(select(func.count(User.id))) == 1
