"""F3 U6 (S6, S15/D-2, S4) — user lifecycle: deletion catalog, deactivation and
in-flight assistant revalidation.

Real Postgres, separate sessions/connections and ``threading.Event``
coordination. The reference catalog is explicit:

* OPERATIONAL references block deletion when incompatible (open cases,
  appointments, non-closed conversations, pending notification operations,
  messages authored by the user);
* HISTORICAL attribution is preserved (no column is nulled and no bulk
  correction is written); any remaining FK reference to the user blocks the
  hard-delete instead of being silently erased;
* AUXILIARY rows are removed only when no blocking reference exists: panel
  sessions, MCP connections/tokens/codes, notification preferences, push
  subscriptions, plus the user's own panel notifications, assistant threads
  and technician schedule/availability rows.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict
from sqlalchemy import event, func, select, text

from app.chat.assistant.approval import (
    ActorAuthorizationRevoked,
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    issue_approval,
)
from app.chat.assistant.tools import registry as tool_registry
from app.chat.assistant.tools.registry import (
    TOOL_REGISTRY,
    ApprovalClass,
    ToolDefinition,
    execute_tool,
)
from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditLog,
    Case,
    Conversation,
    ConversationState,
    Customer,
    CustomerNote,
    InternalChatMessage,
    InternalChatThread,
    McpAuthorizationCode,
    McpConnection,
    McpCredential,
    Memory,
    MemoryType,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    NotificationOperation,
    NotificationPreference,
    PanelNotification,
    PanelSecret,
    PanelSession,
    Project,
    ProjectAlias,
    ProjectFile,
    PushSubscription,
    Settings,
    TechnicianAvailability,
    TechnicianWeeklySchedule,
    User,
    UserRole,
)
from app.services import assistant_artifacts, mcp_connections, panel_sessions, users
from app.services import agent_chat
from app.services.agent_chat import (
    approve_plan,
    create_run_message,
    publish_live,
    resume_thread,
    run_agent_turn,
    stream_events,
    stream_events_async,
)
from app.services.audit import record_audit
from app.services.users import (
    LastActiveAdminProtected,
    UserDeleteBlocked,
    delete_user,
    hash_password,
    set_user_active,
)


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _user(session, username=None, *, role="operador", active=True, mcp_enabled=False) -> User:
    user = User(
        username=username or f"life-{uuid4().hex[:10]}",
        password_hash=hash_password("pass"),
        role=UserRole(role),
        active=active,
        mcp_enabled=mcp_enabled,
    )
    session.add(user)
    session.flush()
    return user


def _customer(session) -> Customer:
    customer = Customer(phone_e164=f"+569{uuid4().int % 10**8:08d}", name="Cliente Lifecycle")
    session.add(customer)
    session.flush()
    return customer


def _install_write_tool(monkeypatch, called, *, approved=False, handler=None):
    def default_handler(session, args, *, actor=None):
        called.append(getattr(actor, "username", None))
        return {"ok": True}

    definition = ToolDefinition(
        "lifecycle.write",
        _NoArgs,
        False,
        handler or default_handler,
        "U6 lifecycle test write",
        tier="default",
        approval=ApprovalClass.APPROVED_WRITE if approved else ApprovalClass.LOW_RISK_WRITE,
        justification="U6 lifecycle test write",
    )
    monkeypatch.setitem(TOOL_REGISTRY, "lifecycle.write", definition)
    monkeypatch.setattr(tool_registry, "is_tool_allowed_for_role", lambda _name, _role: True)


# ---------------------------------------------------------------------------
# Deletion catalog: operational / historical references and attribution
# ---------------------------------------------------------------------------


def test_delete_user_blocks_on_open_case_and_preserves_responsible_attribution():
    with SessionLocal() as session:
        target = _user(session, role="operador")
        customer = _customer(session)
        case = Case(customer_id=customer.id, service="reparacion", status="abierto", responsible_id=target.id)
        session.add(case)
        session.commit()
        target_id, case_id = target.id, case.id

    with SessionLocal() as session:
        with pytest.raises(UserDeleteBlocked) as raised:
            delete_user(session, session.get(User, target_id))
        session.rollback()

    references = {entry["reference"]: entry for entry in raised.value.references}
    assert "cases" in references
    assert references["cases"]["kind"] == "operational"
    assert references["cases"]["count"] == 1
    assert references["cases"]["open"] == 1
    assert "cases" in str(raised.value)

    with SessionLocal() as session:
        assert session.get(User, target_id) is not None
        assert session.get(Case, case_id).responsible_id == target_id


def _seed_reference(session, user, kind):
    if kind == "cases":
        customer = _customer(session)
        row = Case(customer_id=customer.id, service="x", status="cerrado", responsible_id=user.id)
        session.add(row); session.flush()
        return row, Case, row.id, "responsible_id"
    if kind == "appointments":
        customer = _customer(session)
        case = Case(customer_id=customer.id, service="x", status="cerrado")
        session.add(case); session.flush()
        start = datetime.now(timezone.utc) - timedelta(days=1)
        row = Appointment(
            service="x", customer_id=customer.id, case_id=case.id, technician_id=user.id,
            local_start=start.replace(tzinfo=None), timezone="UTC", starts_at=start,
            ends_at=start + timedelta(hours=1), duration_minutes=60,
            status=AppointmentStatus.COMPLETED,
        )
        session.add(row); session.flush()
        return row, Appointment, row.id, "technician_id"
    if kind == "conversations":
        customer = _customer(session)
        row = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164,
            state=ConversationState.CLOSED, responsible_id=user.id,
        )
        session.add(row); session.flush()
        return row, Conversation, row.id, "responsible_id"
    if kind == "messages":
        customer = _customer(session)
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation); session.flush()
        row = Message(
            conversation_id=conversation.id, author_id=user.id,
            direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="respuesta histórica", status=MessageStatus.PROCESSED,
        )
        session.add(row); session.flush()
        return row, Message, row.id, "author_id"
    if kind == "notification_operations":
        row = NotificationOperation(
            recipient="dest", channel="whatsapp", content="c", source_entity="case",
            source_id="1", idempotency_key=f"life-{uuid4().hex}", user_id=user.id,
            status="pending",
        )
        session.add(row); session.flush()
        return row, NotificationOperation, row.id, "user_id"
    if kind == "projects":
        row = Project(
            slug=f"life-{uuid4().hex[:8]}", name="P", purpose="P",
            purpose_embedding=[0.0] * 384, owner_id=user.id,
        )
        session.add(row); session.flush()
        return row, Project, row.id, "owner_id"
    if kind == "project_aliases":
        project = Project(
            slug=f"life-{uuid4().hex[:8]}", name="P", purpose="P",
            purpose_embedding=[0.0] * 384, owner_id=None,
        )
        session.add(project); session.flush()
        row = ProjectAlias(project_id=project.id, owner_id=user.id, alias="ali")
        session.add(row); session.flush()
        return row, ProjectAlias, row.id, "owner_id"
    if kind == "memories":
        row = Memory(
            owner_id=user.id, proyecto="default", scope="panel", entity_id="thread:1",
            tipo=MemoryType.DECISION, titulo="t", contenido="c",
            embedding=[0.0] * 384, topic_key=f"life-{uuid4().hex[:8]}",
        )
        session.add(row); session.flush()
        return row, Memory, row.id, "owner_id"
    if kind == "settings":
        row = Settings(key=f"life.{uuid4().hex[:8]}", value={}, updated_by=user.id)
        session.add(row); session.flush()
        return row, Settings, row.key, "updated_by"
    if kind == "panel_secrets":
        row = PanelSecret(key=f"life-{uuid4().hex[:8]}", ciphertext=b"x", nonce=b"y", updated_by=user.id)
        session.add(row); session.flush()
        return row, PanelSecret, row.key, "updated_by"
    if kind == "project_files":
        project = Project(
            slug=f"life-{uuid4().hex[:8]}", name="P", purpose="P",
            purpose_embedding=[0.0] * 384, owner_id=None,
        )
        session.add(project); session.flush()
        row = ProjectFile(
            project_id=project.id, owner_id=user.id, filename="f.txt",
            content_type="text/plain", size=1, sha256="a" * 64, stored_path="/tmp/none",
        )
        session.add(row); session.flush()
        return row, ProjectFile, row.id, "owner_id"
    raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    [
        "cases", "appointments", "conversations", "messages", "notification_operations",
        "projects", "project_aliases", "memories", "settings", "panel_secrets", "project_files",
    ],
)
def test_delete_user_blocks_any_remaining_reference_and_never_nulls_attribution(kind):
    with SessionLocal() as session:
        target = _user(session, role="operador")
        row, model, row_id, column = _seed_reference(session, target, kind)
        session.commit()
        target_id, row_pk = target.id, row_id

    with SessionLocal() as session:
        with pytest.raises(UserDeleteBlocked) as raised:
            delete_user(session, session.get(User, target_id))
        session.rollback()

    references = {entry["reference"] for entry in raised.value.references}
    expected_name = {
        "cases": "cases",
        "appointments": "appointments",
        "conversations": "conversations",
        "messages": "messages",
        "notification_operations": "notification_operations",
        "projects": "projects",
        "project_aliases": "project_aliases",
        "memories": "memories",
        "settings": "settings",
        "panel_secrets": "panel_secrets",
        "project_files": "project_files",
    }[kind]
    assert expected_name in references
    assert expected_name in str(raised.value)

    with SessionLocal() as session:
        assert session.get(User, target_id) is not None
        stored = session.get(model, row_pk)
        assert stored is not None
        assert getattr(stored, column) == target_id


def test_delete_user_blocks_on_booked_appointment_with_reference_list():
    with SessionLocal() as session:
        tech = _user(session, role="tecnico")
        customer = _customer(session)
        case = Case(customer_id=customer.id, summary="scope")
        session.add(case)
        session.flush()
        start = datetime.now(timezone.utc) + timedelta(days=1)
        session.add(Appointment(
            service="x", customer_id=customer.id, case_id=case.id, technician_id=tech.id,
            local_start=start.replace(tzinfo=None), timezone="UTC",
            starts_at=start, ends_at=start + timedelta(hours=1),
            duration_minutes=60, status=AppointmentStatus.BOOKED,
        ))
        session.commit()
        tech_id = tech.id

    with SessionLocal() as session:
        with pytest.raises(UserDeleteBlocked) as raised:
            delete_user(session, session.get(User, tech_id))
        session.rollback()
    assert any(entry["reference"] == "appointments" for entry in raised.value.references)
    with SessionLocal() as session:
        assert session.get(User, tech_id) is not None


def test_delete_user_removes_only_auxiliaries_and_keeps_text_attribution(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    with SessionLocal() as session:
        target = _user(session, username="aux-target", role="operador", mcp_enabled=True)
        customer = _customer(session)
        note = CustomerNote(customer_id=customer.id, note="nota", author="aux-target")
        session.add(note)
        audit = record_audit(
            session, actor="aux-target", action="case.created", entity="case", entity_id="1"
        )
        panel_sessions.issue(session, target.id, "ua")
        panel_sessions.issue_browser_session(session, target.id, "ua")
        issued = mcp_connections.issue(session, target, client_id="chatgpt", client_name="ChatGPT")
        session.add(McpAuthorizationCode(
            code_hash=f"code-{uuid4().hex}", client_id="chatgpt",
            redirect_uri="https://example.test/cb", user_id=target.id,
            code_challenge="challenge", resource="https://api.test/mcp",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        ))
        session.add(NotificationPreference(user_id=target.id, event="visits.booked", enabled=True))
        session.add(PushSubscription(user_id=target.id, endpoint=f"https://push/{uuid4().hex}", p256dh="k", auth="s"))
        operation = NotificationOperation(
            recipient="dest", channel="panel", content="c", source_entity="case",
            source_id="1", idempotency_key=f"aux-{uuid4().hex}", user_id=None, status="sent",
        )
        session.add(operation)
        session.flush()
        session.add(PanelNotification(
            user_id=target.id, operation_id=operation.id, title="t", content="c",
            source="case", status="sent",
        ))
        now = datetime.now(timezone.utc)
        session.add(TechnicianAvailability(technician_id=target.id, starts_at=now, ends_at=now + timedelta(hours=1)))
        session.add(TechnicianWeeklySchedule(technician_id=target.id, weekday=0, opens_at=now.time(), closes_at=(now + timedelta(hours=1)).time()))
        thread = InternalChatThread(user_id=target.id)
        session.add(thread)
        session.flush()
        artifact = assistant_artifacts.store_artifact(session, thread, "r.md", "abc", "assistant")
        blob_path = str(artifact.stored_path)
        session.commit()
        target_id, thread_id, connection_id = target.id, thread.id, issued.connection.id
        connection_ids = [connection_id]
        note_id, audit_id = note.id, audit.id
        assert Path(blob_path).read_bytes() == b"abc"

    with SessionLocal() as session:
        delete_user(session, session.get(User, target_id))
        session.commit()

    with SessionLocal() as session:
        assert session.get(User, target_id) is None
        assert session.get(InternalChatThread, thread_id) is None
        assert session.scalar(select(func.count()).select_from(PanelSession).where(PanelSession.user_id == target_id)) == 0
        assert session.scalar(select(func.count()).select_from(McpConnection).where(McpConnection.id.in_(connection_ids))) == 0
        assert session.scalar(select(func.count()).select_from(McpCredential)) == 0
        assert session.scalar(select(func.count()).select_from(McpAuthorizationCode)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationPreference)) == 0
        assert session.scalar(select(func.count()).select_from(PushSubscription)) == 0
        assert session.scalar(select(func.count()).select_from(PanelNotification)) == 0
        assert session.scalar(select(func.count()).select_from(TechnicianAvailability)) == 0
        assert session.scalar(select(func.count()).select_from(TechnicianWeeklySchedule)) == 0
        # Historical text attribution is preserved verbatim.
        assert session.get(CustomerNote, note_id).author == "aux-target"
        stored_audit = session.get(AuditLog, audit_id)
        assert stored_audit is not None and stored_audit.actor == "aux-target"
    assert not Path(blob_path).exists()
    get_settings.cache_clear()


def test_delete_user_keeps_blobs_when_the_transaction_rolls_back(monkeypatch, tmp_path):
    """R3-002: a rollback keeps the user and thread rows, so the files must survive it too."""
    monkeypatch.setenv("MEDIA_DIR", str(tmp_path))
    get_settings.cache_clear()
    with SessionLocal() as session:
        owner = _user(session, role="operador")
        thread = InternalChatThread(user_id=owner.id)
        session.add(thread)
        session.flush()
        artifact = assistant_artifacts.store_artifact(session, thread, "r.md", "abc", "assistant")
        session.commit()
        owner_id, thread_id, blob_path = owner.id, thread.id, str(artifact.stored_path)
        assert Path(blob_path).exists()

    with SessionLocal() as session:
        delete_user(session, session.get(User, owner_id))
        session.rollback()

    with SessionLocal() as session:
        assert session.get(User, owner_id) is not None
        assert session.get(InternalChatThread, thread_id) is not None
        assert Path(blob_path).exists()
    get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Last active admin guard lives in the domain for delete and deactivate
# ---------------------------------------------------------------------------


def test_last_active_admin_is_protected_in_domain_for_delete_and_deactivate():
    with SessionLocal() as session:
        admin = _user(session, role="admin", active=True)
        session.commit()
        admin_id = admin.id

    with SessionLocal() as session:
        admin = session.get(User, admin_id)
        with pytest.raises(LastActiveAdminProtected):
            set_user_active(session, admin, False)
        session.rollback()
    with SessionLocal() as session:
        assert session.get(User, admin_id).active is True

    with SessionLocal() as session:
        admin = session.get(User, admin_id)
        with pytest.raises(LastActiveAdminProtected):
            delete_user(session, admin)
        session.rollback()
    with SessionLocal() as session:
        assert session.get(User, admin_id) is not None


def test_second_admin_can_be_deactivated_but_the_last_one_cannot():
    with SessionLocal() as session:
        first = _user(session, role="admin")
        second = _user(session, role="admin")
        session.commit()
        first_id, second_id = first.id, second.id

    with SessionLocal() as session:
        set_user_active(session, session.get(User, second_id), False)
        session.commit()
    with SessionLocal() as session:
        with pytest.raises(LastActiveAdminProtected):
            set_user_active(session, session.get(User, first_id), False)
        session.rollback()
    with SessionLocal() as session:
        assert session.get(User, first_id).active is True
        assert session.get(User, second_id).active is False


# ---------------------------------------------------------------------------
# set_user_active: explicit value, flip, session revocation, MCP enforcement
# ---------------------------------------------------------------------------


def test_set_user_active_explicit_and_flip_revoke_panel_sessions_and_mcp():
    with SessionLocal() as session:
        target = _user(session, role="operador", mcp_enabled=True)
        panel_sessions.issue(session, target.id, "ua")
        panel_sessions.issue_browser_session(session, target.id, "ua")
        issued = mcp_connections.issue(session, target, client_id="chatgpt", client_name="ChatGPT")
        session.commit()
        target_id, access_token, connection_id = target.id, issued.access_token, issued.connection.id

    with SessionLocal() as session:
        updated = set_user_active(session, session.get(User, target_id), False)
        session.commit()
        assert updated.active is False
    with SessionLocal() as session:
        assert session.get(User, target_id).active is False
        rows = list(session.scalars(select(PanelSession).where(PanelSession.user_id == target_id)))
        assert rows and all(row.revoked_at is not None for row in rows)
        assert mcp_connections.resolve_access(session, access_token) is None
        session.commit()
    with SessionLocal() as session:
        connection = session.get(McpConnection, connection_id)
        assert connection.revoked_at is not None
        assert all(c.revoked_at is not None for c in session.scalars(select(McpCredential).where(McpCredential.connection_id == connection_id)))

    with SessionLocal() as session:
        updated = set_user_active(session, session.get(User, target_id), True)
        session.commit()
        assert updated.active is True
    with SessionLocal() as session:
        target = session.get(User, target_id)
        panel_sessions.issue(session, target.id, "ua2")
        session.flush()
        assert session.scalar(select(func.count()).select_from(PanelSession).where(PanelSession.user_id == target_id, PanelSession.revoked_at.is_(None))) == 1
        set_user_active(session, target, None)  # None keeps today's flip semantics
        session.commit()
    with SessionLocal() as session:
        assert session.get(User, target_id).active is False
        assert session.scalar(select(func.count()).select_from(PanelSession).where(PanelSession.user_id == target_id, PanelSession.revoked_at.is_(None))) == 0


# ---------------------------------------------------------------------------
# execute_tool and approval execution revalidate authorization (D-2)
# ---------------------------------------------------------------------------


def test_execute_tool_refuses_inactive_or_role_changed_actor(monkeypatch):
    called: list = []
    _install_write_tool(monkeypatch, called)
    with SessionLocal() as session:
        _user(session, role="admin", active=True)
        target = _user(session, role="admin", active=True)
        session.commit()
        target_id = target.id

    with SessionLocal() as session:
        result = execute_tool(session, "lifecycle.write", {}, role="admin", owner_id=target_id)
        session.commit()
        assert result["status"] == "completed"
    assert called

    with SessionLocal() as session:
        set_user_active(session, session.get(User, target_id), False)
        session.commit()
    called.clear()
    with SessionLocal() as session:
        with pytest.raises(ActorAuthorizationRevoked):
            execute_tool(session, "lifecycle.write", {}, role="admin", owner_id=target_id)
        session.rollback()
    assert called == []

    with SessionLocal() as session:
        actor = session.get(User, target_id)
        set_user_active(session, actor, True)
        actor.role = UserRole.TECNICO
        session.commit()
    with SessionLocal() as session:
        with pytest.raises(ActorAuthorizationRevoked):
            execute_tool(session, "lifecycle.write", {}, role="admin", owner_id=target_id)
        session.rollback()
    assert called == []


def _seed_pending_approval(actor_id: int):
    run_id = f"life-approval-{uuid4().hex[:10]}"
    arguments = {"key": "tone.style", "value": "formal"}
    plan = {
        "kind": "tool", "tool": "settings.update", "arguments": arguments,
        "summary": "actualizar tono", "requires_approval": True, "follow_up": False,
    }
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        thread = InternalChatThread(
            user_id=actor.id, proyecto="default", active_run_id=run_id, current_plan=plan
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        issued = execution_context_inputs(
            session, "settings.update", arguments, actor=actor, actor_role="admin", scope=scope
        )
        approval = issue_approval(plan, context=issued)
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
            thread_id=thread.id, author="admin", content="cambiá el tono",
            status="approval_pending", assistant_metadata={"run_id": run_id, "approval": approval},
        ))
        session.commit()
        return thread.id, approval["token"], run_id


@pytest.mark.parametrize("mutation", ["deactivate", "downgrade_role"])
def test_approve_plan_revalidates_stale_actor_before_consuming_or_executing(mutation):
    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        session.commit()
        actor_id = actor.id
    thread_id, token, run_id = _seed_pending_approval(actor_id)

    # The approving session loaded its actor while still authorized; the mutation
    # happens on a separate connection and commits, leaving the in-memory row stale.
    with SessionLocal() as session:
        stale_actor = session.get(User, actor_id)
        thread = session.get(InternalChatThread, thread_id)
        assert stale_actor.active is True
        assert stale_actor.role is UserRole.ADMIN
        with SessionLocal() as concurrent:
            if mutation == "deactivate":
                set_user_active(concurrent, concurrent.get(User, actor_id), False)
            else:
                concurrent.get(User, actor_id).role = UserRole.TECNICO
            concurrent.commit()
        with pytest.raises(ApprovalStaleError):
            approve_plan(session, thread, stale_actor, run_id, token)
        session.rollback()

    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        assert thread.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(select(func.count()).select_from(Settings)) == 0
        assert session.scalars(select(AuditLog).where(AuditLog.action.like("internal_chat.%"))).all() == []


def test_role_downgrade_during_approval_execution_blocks_consumption_and_effect(monkeypatch):
    """Concurrent role downgrade (threading.Event) vs approval execution (D-2)."""
    import app.services.agent_chat as agent_chat

    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        session.commit()
        actor_id = actor.id
    thread_id, token, run_id = _seed_pending_approval(actor_id)

    paused = threading.Event()
    allow = threading.Event()
    original_validate = agent_chat.validate_approval

    def parked_validate(*args, **kwargs):
        valid = original_validate(*args, **kwargs)
        paused.set()
        if not allow.wait(timeout=15):
            raise RuntimeError("timed out waiting for role downgrade")
        return valid

    monkeypatch.setattr(agent_chat, "validate_approval", parked_validate)
    errors: dict[str, BaseException] = {}

    def approve():
        with SessionLocal() as session:
            try:
                actor = session.get(User, actor_id)
                thread = session.get(InternalChatThread, thread_id)
                approve_plan(session, thread, actor, run_id, token)
            except BaseException as exc:
                errors["approve"] = exc
                session.rollback()
            finally:
                paused.set()

    thread_approve = threading.Thread(target=approve)
    thread_approve.start()
    assert paused.wait(timeout=10), "approval did not reach its validation boundary"
    try:
        with SessionLocal() as concurrent:
            concurrent.get(User, actor_id).role = UserRole.TECNICO
            concurrent.commit()
    finally:
        allow.set()
    _join(thread_approve)

    assert isinstance(errors.get("approve"), ApprovalStaleError), errors
    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        assert thread.assistant_state["approval"]["status"] == "pending"
        assert session.scalar(select(func.count()).select_from(Settings)) == 0
        assert session.scalars(
            select(AuditLog).where(AuditLog.action.like("internal_chat.%"))
        ).all() == []


# ---------------------------------------------------------------------------
# D-2 concurrency: deactivation vs in-flight assistant run and tool execution
# ---------------------------------------------------------------------------


def test_deactivation_during_in_flight_run_blocks_effect_and_sensitive_delivery(monkeypatch):
    called: list = []
    _install_write_tool(monkeypatch, called)
    started = threading.Event()
    allow = threading.Event()
    errors: dict[str, BaseException] = {}
    published: list = []

    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        thread = InternalChatThread(user_id=actor.id, proyecto="default")
        session.add(thread)
        session.flush()
        message = create_run_message(session, thread, actor, "hacé algo sensible")
        confirmed_audit = record_audit(
            session, actor=actor.username, action="internal_chat.execution",
            entity="internal_chat_thread", entity_id=str(thread.id),
            after={"run_id": "prior-confirmed", "tool": "cases.update", "status": "completed"},
        )
        session.commit()
        actor_id, thread_id, message_id = actor.id, thread.id, message.id
        confirmed_audit_id = confirmed_audit.id
        run_id = message.assistant_metadata["run_id"]

    def fake_run_assistant(**kwargs):
        started.set()
        if not allow.wait(timeout=15):
            raise RuntimeError("timed out waiting for deactivation")
        try:
            tool_registry.execute_tool(
                kwargs["session"], "lifecycle.write", {},
                role=kwargs["actor_role"], owner_id=kwargs["user_id"],
                trusted_thread_id=kwargs["thread_id"],
            )
        except BaseException as exc:  # recorded, then still tries to deliver a result
            errors["tool"] = exc
        on_token = kwargs.get("on_token")
        if on_token is not None:
            try:
                for _ in range(50):
                    on_token("SENSITIVE-STREAM")
            except BaseException as exc:
                errors["stream"] = exc
        return {"status": "completed", "response": "SENSITIVE-RESULT"}

    monkeypatch.setattr("app.services.agent_chat.run_assistant", fake_run_assistant)
    monkeypatch.setattr(
        "app.services.agent_chat.publish_live",
        lambda *_a, **kwargs: published.append(kwargs),
    )

    def run():
        try:
            run_agent_turn(
                thread_id=thread_id, run_id=run_id, user_id=actor_id,
                attachment_ids=[], sdb_requested=None,
            )
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors["run"] = exc

    thread_run = threading.Thread(target=run)
    thread_run.start()
    assert started.wait(timeout=10), "assistant run did not start"
    try:
        with SessionLocal() as session:
            set_user_active(session, session.get(User, actor_id), False)
            session.commit()
    finally:
        allow.set()
    thread_run.join(timeout=15)
    assert not thread_run.is_alive(), "assistant run did not finish after deactivation"

    assert isinstance(errors.get("tool"), ActorAuthorizationRevoked)
    assert isinstance(errors.get("stream"), ActorAuthorizationRevoked)
    assert "run" not in errors
    assert called == []
    with SessionLocal() as session:
        assert session.get(User, actor_id).active is False
        stored_message = session.get(InternalChatMessage, message_id)
        assert stored_message.status == "failed"
        rows = session.scalars(
            select(InternalChatMessage).where(InternalChatMessage.thread_id == thread_id)
        ).all()
        assert all("SENSITIVE-RESULT" not in (row.content or "") for row in rows)
        thread = session.get(InternalChatThread, thread_id)
        assert "SENSITIVE-RESULT" not in str(thread.assistant_state)
        assert thread.assistant_state["live"]["status"] == "failed"
        # Already-confirmed operations and their audit rows are preserved verbatim.
        preserved = session.get(AuditLog, confirmed_audit_id)
        assert preserved is not None
        assert preserved.action == "internal_chat.execution"
        assert preserved.after == {
            "run_id": "prior-confirmed", "tool": "cases.update", "status": "completed",
        }
    assert all("SENSITIVE-RESULT" not in str(item) and "SENSITIVE-STREAM" not in str(item) for item in published)


def _wait_for_lock_wait_or_completion(pid: int, finished: threading.Event, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if finished.is_set():
            return "completed"
        with SessionLocal() as observer:
            wait_type = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
        if wait_type == "Lock":
            return "blocked"
        time.sleep(0.01)
    raise AssertionError("timed out observing the concurrent transaction lock state")


def _join(thread: threading.Thread) -> None:
    thread.join(timeout=15)
    assert not thread.is_alive(), "concurrent thread did not finish (possible deadlock)"


def test_tool_execution_holds_user_lock_and_serializes_with_concurrent_deactivation(monkeypatch):
    called: list = []
    entered = threading.Event()
    release_handler = threading.Event()

    def handler(session, args, *, actor=None):
        called.append(getattr(actor, "username", None))
        entered.set()
        if not release_handler.wait(timeout=15):
            raise RuntimeError("timed out holding handler")
        return {"ok": True}

    _install_write_tool(monkeypatch, called, handler=handler)
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        session.commit()
        target_id = target.id

    a_finished = threading.Event()
    b_finished = threading.Event()
    b_ready = threading.Event()
    b_pid: dict[str, int] = {}
    errors: dict[str, BaseException] = {}

    def execute_write():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                execute_tool(session, "lifecycle.write", {}, role="operador", owner_id=target_id)
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["a"] = exc
                session.rollback()
            finally:
                a_finished.set()

    def deactivate():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                b_pid["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                b_ready.set()
                set_user_active(session, session.get(User, target_id), False)
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["b"] = exc
                session.rollback()
            finally:
                b_finished.set()

    thread_a = threading.Thread(target=execute_write)
    thread_a.start()
    assert entered.wait(timeout=10), "tool handler did not start"
    thread_b = threading.Thread(target=deactivate)
    thread_b.start()
    assert b_ready.wait(timeout=10), "deactivation thread did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(b_pid["pid"], b_finished, timeout=10)
        assert outcome == "blocked", "deactivation did not wait for the tool's user lock"
    finally:
        release_handler.set()
        _join(thread_a)
        _join(thread_b)

    assert "a" not in errors, errors.get("a")
    assert "b" not in errors, errors.get("b")
    assert len(called) == 1
    with SessionLocal() as session:
        assert session.get(User, target_id).active is False


# ---------------------------------------------------------------------------
# Deletion vs concurrent assignment / deactivation (lock order, no deadlock)
# ---------------------------------------------------------------------------


def test_delete_user_serializes_with_concurrent_case_assignment_without_partial_effect(monkeypatch):
    from app.services import cases

    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        customer = _customer(session)
        case = Case(customer_id=customer.id, service="x", status="abierto")
        session.add(case)
        session.commit()
        admin_name, target_id, case_id = admin.username, target.id, case.id

    paused = threading.Event()
    allow_delete = threading.Event()
    original_collect = getattr(users, "_collect_user_delete_references", None)

    def parked_collect(session, user_id):
        if user_id == target_id:
            paused.set()
            if not allow_delete.wait(timeout=15):
                raise RuntimeError("timed out waiting to continue delete")
        return original_collect(session, user_id)

    monkeypatch.setattr(users, "_collect_user_delete_references", parked_collect, raising=False)

    errors: dict[str, BaseException] = {}
    delete_finished = threading.Event()
    assign_finished = threading.Event()
    assign_ready = threading.Event()
    assign_pid: dict[str, int] = {}

    def run_delete():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                delete_user(session, session.get(User, target_id))
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["delete"] = exc
                session.rollback()
            finally:
                delete_finished.set()

    def run_assignment():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                assign_pid["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                assign_ready.set()
                case = session.get(Case, case_id)
                cases.update_case(session, case, responsible_id=target_id, actor=admin_name)
                session.commit()
            except BaseException as exc:
                errors["assign"] = exc
                session.rollback()
            finally:
                assign_finished.set()

    thread_delete = threading.Thread(target=run_delete)
    thread_delete.start()
    assert paused.wait(timeout=10), "delete did not lock the target before collecting references"
    thread_assign = threading.Thread(target=run_assignment)
    thread_assign.start()
    assert assign_ready.wait(timeout=10), "assignment thread did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(assign_pid["pid"], assign_finished, timeout=10)
        assert outcome == "blocked", "assignment did not wait for the deleting user's lock"
    finally:
        allow_delete.set()
        _join(thread_delete)
        _join(thread_assign)

    assert "delete" not in errors, errors.get("delete")
    failure = errors.get("assign")
    assert isinstance(failure, cases.CaseValidationError), failure
    assert getattr(failure, "code", None).value == "INELIGIBLE_RESPONSIBLE"
    with SessionLocal() as session:
        assert session.get(User, target_id) is None
        assert session.get(Case, case_id).responsible_id is None
        assert session.scalars(select(AuditLog).where(AuditLog.action == "case.updated")).all() == []


def test_delete_user_serializes_with_concurrent_deactivation_without_deadlock(monkeypatch):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        panel_sessions.issue(session, target.id, "ua")
        session.commit()
        target_id = target.id

    locked_once = threading.Event()
    pause_used = threading.Event()
    allow_deactivate = threading.Event()
    original_lock = getattr(users, "_lock_lifecycle_target", None)

    def parked_lock(session, user_id):
        locked = original_lock(session, user_id)
        if user_id == target_id and not pause_used.is_set():
            pause_used.set()
            locked_once.set()
            if not allow_deactivate.wait(timeout=15):
                raise RuntimeError("timed out waiting to continue deactivation")
        return locked

    monkeypatch.setattr(users, "_lock_lifecycle_target", parked_lock, raising=False)

    errors: dict[str, BaseException] = {}
    deactivate_finished = threading.Event()
    delete_finished = threading.Event()
    delete_ready = threading.Event()
    delete_pid: dict[str, int] = {}

    def run_deactivate():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                set_user_active(session, session.get(User, target_id), False)
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["deactivate"] = exc
                session.rollback()
            finally:
                deactivate_finished.set()

    def run_delete():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                delete_pid["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                delete_ready.set()
                delete_user(session, session.get(User, target_id))
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["delete"] = exc
                session.rollback()
            finally:
                delete_finished.set()

    thread_deactivate = threading.Thread(target=run_deactivate)
    thread_deactivate.start()
    assert locked_once.wait(timeout=10), "deactivation did not lock the target"
    thread_delete = threading.Thread(target=run_delete)
    thread_delete.start()
    assert delete_ready.wait(timeout=10), "delete thread did not start"
    try:
        outcome = _wait_for_lock_wait_or_completion(delete_pid["pid"], delete_finished, timeout=10)
        assert outcome == "blocked", "delete did not wait for the in-flight deactivation"
    finally:
        allow_deactivate.set()
        _join(thread_deactivate)
        _join(thread_delete)

    assert "deactivate" not in errors, errors.get("deactivate")
    assert "delete" not in errors, errors.get("delete")
    with SessionLocal() as session:
        assert session.get(User, target_id) is None
        assert session.scalar(
            select(func.count()).select_from(PanelSession).where(PanelSession.user_id == target_id)
        ) == 0


def test_execute_tool_after_deactivation_refuses_before_handler(monkeypatch):
    called: list = []
    _install_write_tool(monkeypatch, called)
    with SessionLocal() as session:
        target = _user(session, role="operador", active=True)
        session.commit()
        target_id = target.id

    with SessionLocal() as session:
        set_user_active(session, session.get(User, target_id), False)
        session.commit()

    with SessionLocal() as session:
        with pytest.raises(ActorAuthorizationRevoked):
            execute_tool(session, "lifecycle.write", {}, role="operador", owner_id=target_id)
        session.rollback()
    assert called == []


def test_execute_tool_write_keeps_case_then_user_lock_order_without_deadlock(monkeypatch):
    """R4-001: authorization serialization never takes a User row lock before Case.

    The actor-auth lock is a transaction-scoped advisory lock, so a write tool that
    holds it and then locks a Case cannot deadlock with an assignment that holds the
    Case row and then locks the same User row (Case -> User).
    """
    from app.services import cases

    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        customer = _customer(session)
        case = Case(customer_id=customer.id, service="x", status="abierto")
        session.add(case)
        session.commit()
        admin_name, target_id, case_id = admin.username, target.id, case.id

    a_handler_started = threading.Event()

    def handler(session, args, *, actor=None):
        a_handler_started.set()
        cases.lock_case(session, case_id)
        return {"ok": True}

    _install_write_tool(monkeypatch, [], handler=handler)

    pause = threading.Event()
    allow = threading.Event()
    original_current = cases.current_case_responsible

    def parked_current(session, responsible_id, *, actor=None):
        pause.set()
        if not allow.wait(timeout=15):
            raise RuntimeError("timed out waiting to continue assignment")
        return original_current(session, responsible_id, actor=actor)

    monkeypatch.setattr(cases, "current_case_responsible", parked_current)

    errors: dict[str, BaseException] = {}
    a_done = threading.Event()
    b_done = threading.Event()

    def assign_case():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '8s'"))
                case = session.get(Case, case_id)
                cases.update_case(
                    session, case, responsible_id=target_id, actor=admin_name
                )
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["assign"] = exc
                session.rollback()
            finally:
                b_done.set()

    def run_tool():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                execute_tool(
                    session, "lifecycle.write", {}, role="operador", owner_id=target_id
                )
                session.commit()
            except BaseException as exc:  # pragma: no cover - surfaced
                errors["tool"] = exc
                session.rollback()
            finally:
                a_done.set()

    thread_b = threading.Thread(target=assign_case)
    thread_b.start()
    assert pause.wait(timeout=10), "assignment did not reach the User lock step"

    thread_a = threading.Thread(target=run_tool)
    thread_a.start()
    assert a_handler_started.wait(timeout=10), "tool handler did not start"

    allow.set()
    _join(thread_b)
    _join(thread_a)

    assert "assign" not in errors, errors.get("assign")
    assert "tool" not in errors, errors.get("tool")
    with SessionLocal() as session:
        assert session.get(Case, case_id).responsible_id == target_id


# ---------------------------------------------------------------------------
# A3/A4/A9/A10 block-3 advisories (D-2 / authorization / concurrency)
# ---------------------------------------------------------------------------


def test_execute_tool_refuses_deleted_actor_before_handler_and_persists_nothing(monkeypatch):
    called: list = []

    def handler(session, args, *, actor=None):
        called.append(getattr(actor, "id", None))
        record_audit(
            session, actor="assistant", action="lifecycle.should_not_run",
            entity="customer", entity_id="1",
        )
        return {"ok": True}

    _install_write_tool(monkeypatch, called, handler=handler)
    with SessionLocal() as session:
        target = _user(session, role="operador")
        session.commit()
        target_id = target.id

    with SessionLocal() as session:
        delete_user(session, session.get(User, target_id))
        session.commit()

    with SessionLocal() as session:
        with pytest.raises(ActorAuthorizationRevoked):
            execute_tool(
                session, "lifecycle.write", {}, role="operador", owner_id=target_id
            )
        session.rollback()

    assert called == []
    with SessionLocal() as session:
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "lifecycle.should_not_run")
        ).all() == []


def test_execute_tool_allows_internal_context_without_owner(monkeypatch):
    called: list = []
    _install_write_tool(monkeypatch, called)
    with SessionLocal() as session:
        result = execute_tool(session, "lifecycle.write", {}, role="operador", owner_id=None)
        session.commit()
        assert result["status"] == "completed"
    assert called == [None]


def _seed_custom_approval(
    actor_id: int, *, consumed: bool = False, stage: str = "approval_pending",
):
    run_id = f"life-custom-{uuid4().hex[:10]}"
    plan = {
        "kind": "tool", "tool": "lifecycle.write", "arguments": {},
        "summary": "custom write", "requires_approval": not consumed, "follow_up": False,
    }
    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        thread = InternalChatThread(
            user_id=actor.id, proyecto="default", active_run_id=run_id, current_plan=plan
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        inputs = execution_context_inputs(
            session, "lifecycle.write", {}, actor=actor, actor_role="admin", scope=scope
        )
        approval = issue_approval(plan, context=inputs)
        if consumed:
            assert consume_approval(approval, approval["token"]) is True
        thread.assistant_state = {
            "stage": stage,
            "execution_status": "pending",
            "approval": approval,
            "actor_role": "admin",
            "tool_results": [],
            "tool_steps": 0,
            "live": {
                "run_id": run_id, "stage": stage,
                "status": "running" if consumed else "approval_pending",
            },
        }
        session.add(InternalChatMessage(
            thread_id=thread.id, author="admin", content="do the write",
            status="processing" if consumed else "approval_pending",
            assistant_metadata={"run_id": run_id, "approval": approval},
        ))
        session.commit()
        return thread.id, approval, run_id


def _seed_committing_approval_fixture(monkeypatch):
    effect_committed = threading.Event()
    allow_finish = threading.Event()
    called: list = []
    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        customer = _customer(session)
        session.commit()
        actor_id, customer_id = actor.id, customer.id

    def handler(session, args, *, actor=None):
        called.append(getattr(actor, "id", None))
        session.add(CustomerNote(
            customer_id=customer_id, note="COMMITTED-EFFECT", author="assistant"
        ))
        record_audit(
            session, actor="assistant", action="lifecycle.effect",
            entity="customer", entity_id=str(customer_id), after={"committed": True},
        )
        session.commit()
        effect_committed.set()
        if not allow_finish.wait(timeout=15):
            raise RuntimeError("timed out waiting to finish the approved tool")
        return {"ok": True}

    _install_write_tool(monkeypatch, called, approved=True, handler=handler)
    monkeypatch.setattr(
        "app.services.agent_chat.is_tool_allowed_for_role", lambda _name, _role: True
    )

    def fake_run_assistant(**kwargs):
        tool_registry.execute_tool(
            kwargs["session"], "lifecycle.write", {},
            approval=kwargs["resume_approval"], role="admin",
            owner_id=actor_id, trusted_thread_id=kwargs["thread_id"],
        )
        return {
            "status": "completed", "response": "SENSITIVE-RESULT",
            "tool_results": [{"tool": "lifecycle.write", "status": "completed"}],
            "evidence": [],
        }

    monkeypatch.setattr("app.services.agent_chat.run_assistant", fake_run_assistant)
    return actor_id, customer_id, called, effect_committed, allow_finish


def _assert_committed_facts_and_no_sensitive_response(thread_id, actor_id, customer_id):
    with SessionLocal() as session:
        assert session.get(User, actor_id).active is False
        notes = session.scalars(
            select(CustomerNote).where(
                CustomerNote.customer_id == customer_id,
                CustomerNote.note == "COMMITTED-EFFECT",
            )
        ).all()
        assert len(notes) == 1
        assert session.scalars(
            select(AuditLog).where(AuditLog.action == "lifecycle.effect")
        ).all() != []
        agent_rows = session.scalars(
            select(InternalChatMessage).where(
                InternalChatMessage.thread_id == thread_id,
                InternalChatMessage.author == "agent",
            )
        ).all()
        assert agent_rows == []
        assert all("SENSITIVE-RESULT" not in (row.content or "") for row in agent_rows)
        thread = session.get(InternalChatThread, thread_id)
        assert "SENSITIVE-RESULT" not in str(thread.assistant_state)


def test_approve_plan_deactivation_after_committing_tool_blocks_sensitive_response(monkeypatch):
    actor_id, customer_id, called, effect_committed, allow_finish = (
        _seed_committing_approval_fixture(monkeypatch)
    )
    thread_id, approval, run_id = _seed_custom_approval(actor_id)
    errors: dict[str, BaseException] = {}
    outcome: dict = {}

    def approve():
        with SessionLocal() as session:
            try:
                actor = session.get(User, actor_id)
                thread = session.get(InternalChatThread, thread_id)
                message = approve_plan(session, thread, actor, run_id, approval["token"])
                session.commit()
                outcome["status"] = getattr(message, "status", None)
            except BaseException as exc:
                session.rollback()
                errors["approve"] = exc

    worker = threading.Thread(target=approve)
    worker.start()
    committed = effect_committed.wait(timeout=10)
    if not committed:
        allow_finish.set()
        _join(worker)
        raise AssertionError(f"approved tool did not commit its effect: {errors}")
    try:
        with SessionLocal() as session:
            set_user_active(session, session.get(User, actor_id), False)
            session.commit()
    finally:
        allow_finish.set()
    _join(worker)

    assert isinstance(errors.get("approve"), ApprovalStaleError), errors
    assert "status" not in outcome
    assert called == [actor_id]
    _assert_committed_facts_and_no_sensitive_response(thread_id, actor_id, customer_id)


def test_resume_thread_deactivation_after_committing_tool_blocks_sensitive_response(monkeypatch):
    actor_id, customer_id, called, effect_committed, allow_finish = (
        _seed_committing_approval_fixture(monkeypatch)
    )
    thread_id, _approval, _run_id = _seed_custom_approval(
        actor_id, consumed=True, stage="executing"
    )
    errors: dict[str, BaseException] = {}
    outcome: dict = {}

    def resume():
        with SessionLocal() as session:
            try:
                actor = session.get(User, actor_id)
                thread = session.get(InternalChatThread, thread_id)
                outcome["resumed"] = resume_thread(session, thread, actor)
                session.commit()
            except BaseException as exc:
                session.rollback()
                errors["resume"] = exc

    worker = threading.Thread(target=resume)
    worker.start()
    committed = effect_committed.wait(timeout=10)
    if not committed:
        allow_finish.set()
        _join(worker)
        raise AssertionError(f"resumed tool did not commit its effect: {errors}")
    try:
        with SessionLocal() as session:
            set_user_active(session, session.get(User, actor_id), False)
            session.commit()
    finally:
        allow_finish.set()
    _join(worker)

    assert errors == {}
    assert outcome.get("resumed") is False
    assert called == [actor_id]
    _assert_committed_facts_and_no_sensitive_response(thread_id, actor_id, customer_id)


def test_delete_user_serializes_with_approval_starting_before_thread_lock(monkeypatch):
    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        session.commit()
        actor_id = actor.id
    thread_id, token, run_id = _seed_pending_approval(actor_id)

    validate_paused = threading.Event()
    allow_validate = threading.Event()
    plan_paused = threading.Event()
    allow_plan = threading.Event()
    original_validate = agent_chat.validate_approval

    def parked_validate(*args, **kwargs):
        result = original_validate(*args, **kwargs)
        validate_paused.set()
        if not allow_validate.wait(timeout=15):
            raise RuntimeError("timed out waiting to continue approval validation")
        return result

    monkeypatch.setattr(agent_chat, "validate_approval", parked_validate)

    def fake_run_approved_plan(*args, **kwargs):
        plan_paused.set()
        if not allow_plan.wait(timeout=15):
            raise RuntimeError("timed out waiting to continue approved plan")
        return {"status": "completed", "response": "ok", "tool_results": [], "evidence": []}

    monkeypatch.setattr(agent_chat, "_run_approved_plan", fake_run_approved_plan)
    errors: dict[str, BaseException] = {}
    outcome: dict = {}

    def approve():
        with SessionLocal() as session:
            try:
                actor = session.get(User, actor_id)
                thread = session.get(InternalChatThread, thread_id)
                message = approve_plan(session, thread, actor, run_id, token)
                session.commit()
                outcome["status"] = getattr(message, "status", None)
            except BaseException as exc:
                session.rollback()
                errors["approve"] = exc

    delete_done = threading.Event()
    delete_ready = threading.Event()
    delete_pid: dict[str, int] = {}

    def run_delete():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                delete_pid["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                delete_ready.set()
                delete_user(session, session.get(User, actor_id))
                session.commit()
            except BaseException as exc:
                errors["delete"] = exc
                session.rollback()
            finally:
                delete_done.set()

    thread_approve = threading.Thread(target=approve)
    thread_approve.start()
    assert validate_paused.wait(timeout=10), "approval did not reach validation"
    thread_delete = threading.Thread(target=run_delete)
    thread_delete.start()
    assert delete_ready.wait(timeout=10), "delete thread did not start"
    early_outcome = None
    plan_reached = False
    mid_outcome = None
    try:
        early_outcome = _wait_for_lock_wait_or_completion(
            delete_pid["pid"], delete_done, timeout=10
        )
        allow_validate.set()
        plan_reached = plan_paused.wait(timeout=10)
        if plan_reached:
            mid_outcome = _wait_for_lock_wait_or_completion(
                delete_pid["pid"], delete_done, timeout=10
            )
    finally:
        allow_validate.set()
        allow_plan.set()
    _join(thread_approve)
    _join(thread_delete)

    assert early_outcome == "blocked", "delete_user did not wait for the approval's actor lock"
    assert plan_reached, "approval did not reach plan execution"
    assert mid_outcome == "blocked", "delete_user did not wait while approval held the thread"
    assert errors == {}
    assert outcome.get("status") == "processed"
    with SessionLocal() as session:
        assert session.get(User, actor_id) is None
        assert session.get(InternalChatThread, thread_id) is None


def test_delete_user_serializes_with_resume_holding_thread(monkeypatch):
    with SessionLocal() as session:
        _user(session, role="admin")
        actor = _user(session, role="admin")
        session.commit()
        actor_id = actor.id
    _install_write_tool(monkeypatch, [], approved=True)
    thread_id, _approval, _run_id = _seed_custom_approval(
        actor_id, consumed=True, stage="executing"
    )

    expected_paused = threading.Event()
    allow_expected = threading.Event()
    plan_paused = threading.Event()
    allow_plan = threading.Event()
    original_expected = agent_chat._approval_expected_role

    def parked_expected(*args, **kwargs):
        result = original_expected(*args, **kwargs)
        expected_paused.set()
        if not allow_expected.wait(timeout=15):
            raise RuntimeError("timed out waiting to continue resume role lookup")
        return result

    monkeypatch.setattr(agent_chat, "_approval_expected_role", parked_expected)

    def fake_run_approved_plan(*args, **kwargs):
        plan_paused.set()
        if not allow_plan.wait(timeout=15):
            raise RuntimeError("timed out waiting to continue resume plan")
        return {"status": "completed", "response": "ok", "tool_results": [], "evidence": []}

    monkeypatch.setattr(agent_chat, "_run_approved_plan", fake_run_approved_plan)
    errors: dict[str, BaseException] = {}
    outcome: dict = {}

    def resume():
        with SessionLocal() as session:
            try:
                actor = session.get(User, actor_id)
                thread = session.get(InternalChatThread, thread_id)
                outcome["resumed"] = resume_thread(session, thread, actor)
                session.commit()
            except BaseException as exc:
                session.rollback()
                errors["resume"] = exc

    delete_done = threading.Event()
    delete_ready = threading.Event()
    delete_pid: dict[str, int] = {}

    def run_delete():
        with SessionLocal() as session:
            try:
                session.execute(text("SET LOCAL statement_timeout = '15s'"))
                delete_pid["pid"] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                delete_ready.set()
                delete_user(session, session.get(User, actor_id))
                session.commit()
            except BaseException as exc:
                errors["delete"] = exc
                session.rollback()
            finally:
                delete_done.set()

    thread_resume = threading.Thread(target=resume)
    thread_resume.start()
    assert expected_paused.wait(timeout=10), "resume did not reach its role lookup"
    thread_delete = threading.Thread(target=run_delete)
    thread_delete.start()
    assert delete_ready.wait(timeout=10), "delete thread did not start"
    early_outcome = None
    plan_reached = False
    mid_outcome = None
    try:
        early_outcome = _wait_for_lock_wait_or_completion(
            delete_pid["pid"], delete_done, timeout=10
        )
        allow_expected.set()
        plan_reached = plan_paused.wait(timeout=10)
        if plan_reached:
            mid_outcome = _wait_for_lock_wait_or_completion(
                delete_pid["pid"], delete_done, timeout=10
            )
    finally:
        allow_expected.set()
        allow_plan.set()
    _join(thread_resume)
    _join(thread_delete)

    assert early_outcome == "blocked", "delete_user did not wait for resume's actor lock"
    assert plan_reached, "resume did not reach plan execution"
    assert mid_outcome == "blocked", "delete_user did not wait while resume held the thread"
    assert errors == {}
    assert outcome.get("resumed") is True
    with SessionLocal() as session:
        assert session.get(User, actor_id) is None
        assert session.get(InternalChatThread, thread_id) is None


def _seed_stream_thread(actor_id: int, *, preview: str, content: str, status: str = "completed"):
    run_id = f"stream-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        thread = InternalChatThread(
            user_id=actor_id, proyecto="default", active_run_id=run_id,
        )
        session.add(thread)
        session.flush()
        thread.assistant_state = {
            "stage": status,
            "live": {
                "run_id": run_id, "stage": status, "preview": preview, "status": status,
            },
            "events": [{
                "type": "response", "thread_id": thread.id, "run_id": run_id,
                "sequence": 0, "content": content,
            }],
        }
        session.commit()
        return thread.id, run_id


def test_stream_events_delivers_content_for_authorized_owner():
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        session.commit()
        actor_id = actor.id
    thread_id, run_id = _seed_stream_thread(
        actor_id, preview="NORMAL-PREVIEW", content="NORMAL-RESULT"
    )

    sync_events = list(stream_events(SessionLocal, thread_id, run_id, timeout=1, interval=0))
    sync_text = json.dumps(sync_events)
    assert "NORMAL-PREVIEW" in sync_text
    assert "NORMAL-RESULT" in sync_text

    async def collect():
        return [
            event
            async for event in stream_events_async(
                SessionLocal, thread_id, run_id, timeout=1, interval=0
            )
        ]

    async_text = json.dumps(asyncio.run(collect()))
    assert "NORMAL-PREVIEW" in async_text
    assert "NORMAL-RESULT" in async_text


def test_publish_live_refuses_preview_after_revocation_and_preserves_last_state():
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        session.commit()
        actor_id = actor.id
    thread_id, run_id = _seed_stream_thread(
        actor_id, preview="BEFORE-REVOCATION", content="BEFORE-RESULT", status="running"
    )
    with SessionLocal() as session:
        set_user_active(session, session.get(User, actor_id), False)
        session.commit()

    with pytest.raises(ActorAuthorizationRevoked):
        publish_live(
            SessionLocal, thread_id, run_id, preview="POST-REVOCATION-PERSISTED"
        )

    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        assert thread.assistant_state["live"]["preview"] == "BEFORE-REVOCATION"
        assert "POST-REVOCATION-PERSISTED" not in str(thread.assistant_state)


def test_stream_events_withholds_stored_preview_and_result_after_revocation():
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        session.commit()
        actor_id = actor.id
    thread_id, run_id = _seed_stream_thread(
        actor_id, preview="BEFORE-REVOCATION", content="BEFORE-RESULT", status="running"
    )
    with SessionLocal() as session:
        set_user_active(session, session.get(User, actor_id), False)
        session.commit()
    # Simulate content already stored in the race window (or written before revocation).
    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        thread.assistant_state = {
            "stage": "completed",
            "live": {
                "run_id": run_id, "stage": "completed",
                "preview": "POST-REVOCATION-PREVIEW", "status": "completed",
            },
            "events": [{
                "type": "response", "thread_id": thread_id, "run_id": run_id,
                "sequence": 0, "content": "POST-REVOCATION-RESULT",
            }],
        }
        session.commit()

    assert list(stream_events(SessionLocal, thread_id, run_id, timeout=1, interval=0)) == []

    async def collect():
        return [
            event
            async for event in stream_events_async(
                SessionLocal, thread_id, run_id, timeout=1, interval=0
            )
        ]

    assert asyncio.run(collect()) == []
