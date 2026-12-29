"""Runtime coverage for the approval-gated assistant conversation write tools (Slice 4, S1-S5)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    consume_approval,
    execution_context_inputs,
    issue_approval,
    validate_execution,
)
from app.chat.assistant.tools import registry
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Customer,
    InternalChatMessage,
    InternalChatThread,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import conversations, users
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config

EXPECTED_CONVERSATION_FIELDS = [
    "id", "customer_id", "customer_name", "wa_phone", "state", "responsible_id",
    "version", "summary", "reply_window", "last_message_at", "created_at", "closed_at",
]
CONVERSATION_WRITES = ("conversations.set_state", "conversations.assign")
SCOPE = {"thread_id": 1, "proyecto": "default"}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="operador", username=None, active=True) -> User:
    user = User(
        username=username or f"conv-writer-{uuid4().hex[:10]}",
        password_hash="unused",
        role=UserRole(role),
        active=active,
    )
    session.add(user)
    session.flush()
    return user


def _seed_customer(session) -> Customer:
    customer = Customer(
        phone_e164=f"+569{uuid4().hex[:10]}",
        name="Cliente Conversación",
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_conversation(
    session,
    *,
    customer=None,
    state=ConversationState.BOT,
    responsible_id=None,
    version=0,
    summary="conversación de prueba",
) -> Conversation:
    if customer is None:
        customer = _seed_customer(session)
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        state=state,
        responsible_id=responsible_id,
        version=version,
        summary=summary,
        last_message_at=datetime.now(timezone.utc),
    )
    session.add(conversation)
    session.flush()
    return conversation


def _seed_inbound(session, conversation, *, created_at=None) -> Message:
    message = Message(
        conversation_id=conversation.id,
        direction=MessageDirection.INBOUND,
        msg_type=MessageType.TEXT,
        text="hola",
        status=MessageStatus.PROCESSED,
        created_at=created_at or datetime.now(timezone.utc),
    )
    session.add(message)
    session.flush()
    return message


def _approve(session, tool, arguments, *, actor=None, role=None, scope=None) -> dict:
    role = role or (actor.role.value if actor is not None else "admin")
    context = execution_context_inputs(
        session,
        tool,
        arguments,
        actor=actor,
        actor_role=role,
        scope=scope if scope is not None else SCOPE,
    )
    approval = issue_approval({"tool": tool, "arguments": arguments}, context=context)
    assert consume_approval(approval, approval["token"]) is True
    return approval


def _run(session, tool, arguments, approval, *, actor=None, role=None, scope=None) -> dict:
    role = role or (actor.role.value if actor is not None else "admin")
    scope = scope if scope is not None else SCOPE
    return execute_tool(
        session,
        tool,
        arguments,
        approval=approval,
        whitelist=_whitelist(),
        role=role,
        owner_id=actor.id if actor is not None else None,
        trusted_thread_id=scope.get("thread_id"),
        proyecto=scope.get("proyecto", "default"),
    )


def _execute(session, tool, arguments, *, actor=None, role=None, scope=None) -> dict:
    approval = _approve(session, tool, arguments, actor=actor, role=role, scope=scope)
    return _run(session, tool, arguments, approval, actor=actor, role=role, scope=scope)


def _audits(session, action: str, entity_id: str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


# ---------------------------------------------------------------------------
# T3/S1/S3 — execution-context providers
# ---------------------------------------------------------------------------


def test_execution_context_providers_capture_preconditions_and_effects(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        operator = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.BOT)
        inbound = _seed_inbound(session, conversation)
        session.commit()

        state_inputs = execution_context_inputs(
            session,
            "conversations.set_state",
            {"conversation_id": conversation.id, "state": "human"},
            actor=admin,
            actor_role="admin",
            scope=SCOPE,
        )
        snapshot = state_inputs["preconditions"]["conversation"]
        assert list(snapshot) == ["id", "state", "version", "responsible_id", "reply_window"]
        assert snapshot["id"] == conversation.id
        assert snapshot["state"] == "bot"
        assert snapshot["version"] == 0
        assert snapshot["responsible_id"] is None
        window = snapshot["reply_window"]
        assert list(window) == [
            "open", "latest_inbound_id", "latest_inbound_at", "expires_at",
        ]
        assert window["open"] is True
        assert window["latest_inbound_id"] == inbound.id
        assert datetime.fromisoformat(window["expires_at"]) - datetime.fromisoformat(
            window["latest_inbound_at"]
        ) == timedelta(hours=24)
        assert state_inputs["effects"]["entity"] == "conversation"
        assert state_inputs["effects"]["operation"] == "set_state"
        assert state_inputs["effects"]["from_state"] == "bot"
        assert state_inputs["effects"]["to_state"] == "human"
        assert state_inputs["recipient"] is None

        assign_inputs = execution_context_inputs(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": operator.id},
            actor=admin,
            actor_role="admin",
            scope=SCOPE,
        )
        assign_preconditions = assign_inputs["preconditions"]
        assert assign_preconditions["conversation"]["id"] == conversation.id
        assert assign_preconditions["conversation"]["state"] == "bot"
        assert assign_preconditions["conversation"]["version"] == 0
        assert assign_preconditions["conversation"]["responsible_id"] is None
        assert assign_preconditions["responsible_target"] == {
            "id": operator.id,
            "username": operator.username,
            "role": "operador",
            "active": True,
        }
        assert assign_inputs["effects"]["entity"] == "conversation"
        assert assign_inputs["effects"]["operation"] == "assign"
        assert assign_inputs["effects"]["from_responsible_id"] is None
        assert assign_inputs["effects"]["to_responsible_id"] == operator.id
        assert assign_inputs["recipient"] is None

        clear_inputs = execution_context_inputs(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": None},
            actor=admin,
            actor_role="admin",
            scope=SCOPE,
        )
        assert "responsible_target" not in clear_inputs["preconditions"]
        assert clear_inputs["effects"]["to_responsible_id"] is None


def test_conversation_write_providers_reject_missing_conversation(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        session.commit()
        for tool, arguments in (
            ("conversations.set_state", {"conversation_id": 999999, "state": "human"}),
            ("conversations.assign", {"conversation_id": 999999, "responsible_id": None}),
        ):
            with pytest.raises(ToolValidationError, match="^conversation not found$"):
                execution_context_inputs(
                    session, tool, arguments, actor=admin, actor_role="admin", scope=SCOPE
                )


# ---------------------------------------------------------------------------
# T4/S1/S3 — the two approved writes
# ---------------------------------------------------------------------------


def test_conversations_set_state_bot_to_human_assigns_actor_bumps_version_and_audits(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT, summary="x" * 2500
        )
        _seed_inbound(session, conversation)
        session.commit()
        before_messages = session.scalar(select(func.count()).select_from(Message))

        result = _execute(
            session,
            "conversations.set_state",
            {"conversation_id": conversation.id, "state": "human"},
            actor=actor,
        )
        session.commit()

        assert result["status"] == "completed"
        assert result["read_only"] is False
        payload = result["result"]
        assert list(payload) == EXPECTED_CONVERSATION_FIELDS
        assert list(payload["reply_window"]) == [
            "open", "latest_inbound_id", "latest_inbound_at", "expires_at",
        ]
        assert payload["id"] == conversation.id
        assert payload["state"] == "human"
        assert payload["responsible_id"] == actor.id
        assert payload["version"] == 1
        assert len(payload["summary"]) == 2000
        assert payload["summary"].endswith("…")

        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.HUMAN
        assert row.responsible_id == actor.id
        assert row.version == 1
        audits = _audits(session, "conversation.state_changed", str(conversation.id))
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor == actor.username
        assert audit.after["operation"] == "state"
        assert audit.after["payload"] == {"state": "human", "expected_version": 0}
        assert audit.after["responsible_id"] == actor.id
        assert session.scalar(select(func.count()).select_from(Message)) == before_messages

        read = execute_tool(
            session,
            "conversations.get",
            {"conversation_id": conversation.id},
            whitelist=_whitelist(),
            role="operador",
        )
        assert list(read["result"]) == EXPECTED_CONVERSATION_FIELDS
        assert read["result"]["state"] == payload["state"]
        assert read["result"]["version"] == payload["version"]


def test_conversations_set_state_human_to_bot_clears_only_actors_own_assignment(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        other = _user(session, role="operador")
        customer = _seed_customer(session)
        own = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN, responsible_id=actor.id
        )
        foreign = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN, responsible_id=other.id
        )
        session.commit()

        own_result = _execute(
            session,
            "conversations.set_state",
            {"conversation_id": own.id, "state": "bot"},
            actor=actor,
        )
        session.commit()
        assert own_result["result"]["state"] == "bot"
        assert own_result["result"]["responsible_id"] is None
        assert own_result["result"]["version"] == 1
        assert session.get(Conversation, own.id).responsible_id is None

        foreign_result = _execute(
            session,
            "conversations.set_state",
            {"conversation_id": foreign.id, "state": "bot"},
            actor=actor,
        )
        session.commit()
        assert foreign_result["result"]["state"] == "bot"
        assert foreign_result["result"]["responsible_id"] == other.id
        assert session.get(Conversation, foreign.id).responsible_id == other.id
        assert len(_audits(session, "conversation.state_changed", str(own.id))) == 1
        assert len(_audits(session, "conversation.state_changed", str(foreign.id))) == 1


def test_conversations_set_state_human_to_closed_closes_and_audits(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN
        )
        session.commit()

        result = _execute(
            session,
            "conversations.set_state",
            {"conversation_id": conversation.id, "state": "closed"},
            actor=actor,
        )
        session.commit()

        assert result["result"]["state"] == "closed"
        assert result["result"]["version"] == 1
        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.CLOSED
        assert row.closed_at is not None
        audits = _audits(session, "conversation.state_changed", str(conversation.id))
        assert len(audits) == 1
        assert audits[0].after["payload"] == {"state": "closed", "expected_version": 0}


def test_conversations_set_state_bot_to_closed_is_legal_and_audited(migrated_db):
    """S1/U7: BOT -> CLOSED (farewell-style close) is now a legal edge."""
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        session.commit()

        result = _execute(
            session,
            "conversations.set_state",
            {"conversation_id": conversation.id, "state": "closed"},
            actor=actor,
        )
        session.commit()

        assert result["result"]["state"] == "closed"
        assert result["result"]["version"] == 1
        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.CLOSED
        assert row.closed_at is not None
        audits = _audits(session, "conversation.state_changed", str(conversation.id))
        assert len(audits) == 1
        assert audits[0].after["from"] == "bot"
        assert audits[0].after["to"] == "closed"
        assert audits[0].after["cause"].startswith("panel:")


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ConversationState.BOT, "bot"),
        (ConversationState.HUMAN, "human"),
        (ConversationState.CLOSED, "human"),
    ],
)
def test_illegal_transitions_are_rejected_with_no_write_or_audit(migrated_db, current, target):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=current)
        session.commit()

        with pytest.raises(
            ToolValidationError, match="^illegal conversation state transition$"
        ):
            _execute(
                session,
                "conversations.set_state",
                {"conversation_id": conversation.id, "state": target},
                actor=actor,
            )

        row = session.get(Conversation, conversation.id)
        assert row.state == current
        assert row.version == 0
        assert _audits(session, "conversation.state_changed", str(conversation.id)) == []
        assert _audits(session, "conversation.state_rejected", str(conversation.id)) == []


def test_stale_conversation_preconditions_reject_execution_without_effect(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        operator = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "state": "human"}
        approval = _approve(session, "conversations.set_state", arguments, actor=admin)
        stored_plan = {"tool": "conversations.set_state", "arguments": approval["arguments"]}

        # A different write bumps the version while keeping bot -> human legal.
        conversations.assign(session, conversation.id, admin, operator.id, 0, "bump-version")
        session.commit()
        before_audits = len(
            _audits(session, "conversation.state_changed", str(conversation.id))
        )

        current_inputs = execution_context_inputs(
            session,
            "conversations.set_state",
            arguments,
            actor=admin,
            actor_role=admin.role.value,
            scope=SCOPE,
        )
        current_context = {
            "tool": "conversations.set_state",
            "arguments": approval["arguments"],
            **current_inputs,
        }
        assert validate_execution(stored_plan, approval, current_context=current_context) is False

        with pytest.raises(
            ToolValidationError, match="approval does not match exact tool arguments"
        ):
            _run(session, "conversations.set_state", arguments, approval, actor=admin)

        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.BOT
        assert row.responsible_id == operator.id
        assert row.version == 1
        assert len(
            _audits(session, "conversation.state_changed", str(conversation.id))
        ) == before_audits


def test_reply_window_change_after_approval_is_stale_without_effect(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=2),
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "state": "human"}
        approval = _approve(session, "conversations.set_state", arguments, actor=admin)
        assert approval["execution_context"]["preconditions"]["conversation"]["reply_window"]["open"] is True
        stored_plan = {"tool": "conversations.set_state", "arguments": approval["arguments"]}

        # A new inbound message moves the 24h window without touching the version.
        _seed_inbound(session, conversation, created_at=datetime.now(timezone.utc))
        session.commit()

        current_inputs = execution_context_inputs(
            session,
            "conversations.set_state",
            arguments,
            actor=admin,
            actor_role=admin.role.value,
            scope=SCOPE,
        )
        current_context = {
            "tool": "conversations.set_state",
            "arguments": approval["arguments"],
            **current_inputs,
        }
        assert validate_execution(stored_plan, approval, current_context=current_context) is False

        with pytest.raises(
            ToolValidationError, match="approval does not match exact tool arguments"
        ):
            _run(session, "conversations.set_state", arguments, approval, actor=admin)

        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.BOT
        assert row.version == 0
        assert _audits(session, "conversation.state_changed", str(conversation.id)) == []


def test_conversation_write_rejects_concurrent_version_change_after_validation(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        other_admin = _user(session, role="admin")
        operator = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "state": "human"}
        approval = _approve(session, "conversations.set_state", arguments, actor=admin)
        # The request Session already holds the conversation in its identity map.
        assert session.get(Conversation, conversation.id).version == 0

        with SessionLocal() as concurrent:
            conversations.assign(
                concurrent, conversation.id, other_admin, operator.id, 0, "concurrent-assign"
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match="^conversation version conflict$"):
            _run(session, "conversations.set_state", arguments, approval, actor=admin)
        session.rollback()

        with SessionLocal() as reader:
            row = reader.get(Conversation, conversation.id)
            assert row.state == ConversationState.BOT
            assert row.responsible_id == operator.id
            assert row.version == 1
            assert _audits(reader, "conversation.state_changed", str(conversation.id)) == []


def test_conversation_write_rejects_reply_window_change_detected_under_lock(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=2),
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "state": "human"}
        approval = _approve(session, "conversations.set_state", arguments, actor=admin)
        approved_context = approval["execution_context"]
        assert approved_context["preconditions"]["conversation"]["reply_window"]["open"] is True

        # A new inbound message changes the approved 24h window after validation passed.
        with SessionLocal() as concurrent:
            _seed_inbound(
                concurrent,
                concurrent.get(Conversation, conversation.id),
                created_at=datetime.now(timezone.utc),
            )
            concurrent.commit()

        with pytest.raises(ToolValidationError, match="^preconditions are no longer satisfied$"):
            registry._set_conversation_state_tool(
                session,
                registry.ConversationSetStateArgs.model_validate(arguments),
                actor=admin,
                operation_id="op-window",
                request_id="op-window",
                execution_context=approved_context,
            )
        session.rollback()

        with SessionLocal() as reader:
            row = reader.get(Conversation, conversation.id)
            assert row.state == ConversationState.BOT
            assert row.version == 0
            assert _audits(reader, "conversation.state_changed", str(conversation.id)) == []


def test_conversations_assign_by_admin_assigns_active_operator_and_audits(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN
        )
        session.commit()
        before_messages = session.scalar(select(func.count()).select_from(Message))

        result = _execute(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": target.id},
            actor=admin,
        )
        session.commit()

        payload = result["result"]
        assert list(payload) == EXPECTED_CONVERSATION_FIELDS
        assert payload["responsible_id"] == target.id
        assert payload["state"] == "human"
        assert payload["version"] == 1
        row = session.get(Conversation, conversation.id)
        assert row.responsible_id == target.id
        assert row.version == 1
        audits = _audits(session, "conversation.assignment_changed", str(conversation.id))
        assert len(audits) == 1
        assert audits[0].actor == admin.username
        assert audits[0].after["payload"] == {
            "responsible_id": target.id,
            "expected_version": 0,
        }
        assert audits[0].after["responsible_id"] == target.id
        assert session.scalar(select(func.count()).select_from(Message)) == before_messages


def test_conversations_assign_rejects_ineligible_targets_without_write(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        inactive = _user(session, role="operador", active=False)
        technician = _user(session, role="tecnico", active=True)
        other_admin = _user(session, role="admin", active=True)
        # S4/U4: active admins are now eligible for conversations.
        assert users.eligible_responsible_user(
            session, domain="conversations", user_id=other_admin.id, actor=admin
        ) is other_admin
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN
        )
        session.commit()

        for target_id in (inactive.id, technician.id, 999999):
            with pytest.raises(
                ToolValidationError, match="^assignment target must be an active operator$"
            ):
                _execute(
                    session,
                    "conversations.assign",
                    {"conversation_id": conversation.id, "responsible_id": target_id},
                    actor=admin,
                )
            row = session.get(Conversation, conversation.id)
            assert row.responsible_id is None
            assert row.version == 0
            assert _audits(session, "conversation.assignment_changed", str(conversation.id)) == []


def test_conversations_assign_by_admin_accepts_an_active_admin_target(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="admin", active=True)
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN
        )
        session.commit()

        result = _execute(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": target.id},
            actor=admin,
        )
        session.commit()

        assert result["result"]["responsible_id"] == target.id
        row = session.get(Conversation, conversation.id)
        assert row.responsible_id == target.id
        assert row.version == 1
        audits = _audits(session, "conversation.assignment_changed", str(conversation.id))
        assert len(audits) == 1
        assert audits[0].after["responsible_id"] == target.id


def test_conversations_assign_enforces_operator_self_and_clear_rules(migrated_db):
    with SessionLocal() as session:
        operator = _user(session, role="operador")
        other = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session,
            customer=customer,
            state=ConversationState.HUMAN,
            responsible_id=other.id,
        )
        session.commit()

        with pytest.raises(
            ToolValidationError, match="^operators may assign only themselves$"
        ):
            _execute(
                session,
                "conversations.assign",
                {"conversation_id": conversation.id, "responsible_id": other.id},
                actor=operator,
            )
        assert session.get(Conversation, conversation.id).responsible_id == other.id
        assert _audits(session, "conversation.assignment_changed", str(conversation.id)) == []

        self_result = _execute(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": operator.id},
            actor=operator,
        )
        session.commit()
        assert self_result["result"]["responsible_id"] == operator.id
        assert self_result["result"]["version"] == 1

        with pytest.raises(
            ToolValidationError, match="^operators may clear only their own assignment$"
        ):
            _execute(
                session,
                "conversations.assign",
                {"conversation_id": conversation.id, "responsible_id": None},
                actor=other,
            )
        row = session.get(Conversation, conversation.id)
        assert row.responsible_id == operator.id
        assert row.version == 1
        assert len(
            _audits(session, "conversation.assignment_changed", str(conversation.id))
        ) == 1

        cleared = _execute(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": None},
            actor=operator,
        )
        session.commit()
        assert cleared["result"]["responsible_id"] is None
        assert session.get(Conversation, conversation.id).responsible_id is None


def test_conversations_assign_explicit_null_clears_any_assignment_for_admin(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        operator = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session,
            customer=customer,
            state=ConversationState.HUMAN,
            responsible_id=operator.id,
        )
        session.commit()

        result = _execute(
            session,
            "conversations.assign",
            {"conversation_id": conversation.id, "responsible_id": None},
            actor=admin,
        )
        session.commit()
        assert result["result"]["responsible_id"] is None
        assert result["result"]["version"] == 1
        assert session.get(Conversation, conversation.id).responsible_id is None


def test_conversations_assign_revalidates_target_eligibility_after_approval(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        target = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.HUMAN
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "responsible_id": target.id}
        approval = _approve(session, "conversations.assign", arguments, actor=admin)
        assert approval["execution_context"]["preconditions"]["responsible_target"] == {
            "id": target.id,
            "username": target.username,
            "role": "operador",
            "active": True,
        }

        target.active = False
        session.commit()

        with pytest.raises(
            ToolValidationError, match="^assignment target must be an active operator$"
        ):
            _run(session, "conversations.assign", arguments, approval, actor=admin)

        row = session.get(Conversation, conversation.id)
        assert row.responsible_id is None
        assert row.version == 0
        assert _audits(session, "conversation.assignment_changed", str(conversation.id)) == []


class _ResponderCompletions:
    def __init__(self, text="Listo."):
        self.text = text

    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))])
        ]


def test_approve_plan_replay_of_conversation_write_executes_once_and_keeps_recorded_result(
    migrated_db, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=_ResponderCompletions())
        ),
    )
    run_id = f"conv-replay-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        conversation_id = conversation.id
        plan = {
            "kind": "tool",
            "tool": "conversations.set_state",
            "arguments": {"conversation_id": conversation_id, "state": "human"},
            "summary": "Tomar la conversación",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=user.id, proyecto="default", active_run_id=run_id, current_plan=plan
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        inputs = execution_context_inputs(
            session,
            plan["tool"],
            plan["arguments"],
            actor=user,
            actor_role="admin",
            scope=scope,
        )
        approval = issue_approval(plan, context=inputs)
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
                content="tomá la conversación",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()

        first = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()
        assert first is not None and first.status == "processed"
        original_id = first.id
        session.refresh(thread)

        replay = approve_plan(session, thread, user, run_id, approval["token"])
        session.commit()

        assert replay is not None and replay.id == original_id
        row = session.get(Conversation, conversation_id)
        assert row.state == ConversationState.HUMAN
        assert row.version == 1
        assert row.responsible_id == user.id
        audits = _audits(session, "conversation.state_changed", str(conversation_id))
        assert len(audits) == 1
        assert audits[0].actor == user.username


# ---------------------------------------------------------------------------
# T4/S1/S2 — role gate, actor gate, panel service contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("conversations.set_state", {"conversation_id": 1, "state": "human"}),
        ("conversations.assign", {"conversation_id": 1, "responsible_id": 1}),
    ],
)
def test_conversation_writes_are_denied_to_tecnico_role(migrated_db, tool, arguments):
    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="not authorized"):
            execute_tool(
                session,
                tool,
                arguments,
                whitelist=_whitelist(),
                role="tecnico",
                owner_id=1,
                trusted_thread_id=1,
            )


def test_conversation_write_handlers_require_authenticated_actor(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(
            session, customer=customer, state=ConversationState.BOT
        )
        session.commit()

        arguments = {"conversation_id": conversation.id, "state": "human"}
        approval = _approve(session, "conversations.set_state", arguments, actor=None, role="admin")
        with pytest.raises(ToolValidationError, match="^authenticated actor required$"):
            _run(
                session,
                "conversations.set_state",
                arguments,
                approval,
                actor=None,
                role="admin",
            )
        row = session.get(Conversation, conversation.id)
        assert row.state == ConversationState.BOT
        assert row.version == 0
        assert _audits(session, "conversation.state_changed", str(conversation.id)) == []

        with pytest.raises(ToolValidationError, match="^authenticated actor required$"):
            registry._assign_conversation_tool(
                session,
                registry.ConversationAssignArgs(
                    conversation_id=conversation.id, responsible_id=admin.id
                ),
                actor=None,
                operation_id="op-actor-required",
            )
        row = session.get(Conversation, conversation.id)
        assert row.responsible_id is None
        assert _audits(session, "conversation.assignment_changed", str(conversation.id)) == []


def test_panel_conversation_service_contract_keeps_statuses_and_messages(migrated_db):
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        operator = _user(session, role="operador")
        other = _user(session, role="operador")
        inactive = _user(session, role="operador", active=False)
        customer = _seed_customer(session)
        bot = _seed_conversation(session, customer=customer, state=ConversationState.BOT)
        human = _seed_conversation(
            session,
            customer=customer,
            state=ConversationState.HUMAN,
            responsible_id=other.id,
        )
        session.commit()

        with pytest.raises(HTTPException) as illegal:
            conversations.change_state(
                session, bot.id, admin, ConversationState.BOT, 0, "svc-illegal"
            )
        assert (illegal.value.status_code, illegal.value.detail) == (
            409,
            "illegal conversation state transition",
        )
        session.rollback()

        with pytest.raises(HTTPException) as stale:
            conversations.change_state(
                session, bot.id, admin, ConversationState.HUMAN, 5, "svc-stale"
            )
        assert (stale.value.status_code, stale.value.detail) == (
            409,
            "conversation version conflict",
        )
        session.rollback()

        with pytest.raises(HTTPException) as assign_other:
            conversations.assign(session, human.id, operator, other.id, 0, "svc-other")
        assert (assign_other.value.status_code, assign_other.value.detail) == (
            403,
            "operators may assign only themselves",
        )
        session.rollback()

        with pytest.raises(HTTPException) as clear_foreign:
            conversations.assign(session, human.id, operator, None, 0, "svc-clear")
        assert (clear_foreign.value.status_code, clear_foreign.value.detail) == (
            403,
            "operators may clear only their own assignment",
        )
        session.rollback()

        # Panel contract: the operator self-assignment rule runs before target validation,
        # so even a negative id is refused as 403 for an operator (admin gets the 422 below).
        with pytest.raises(HTTPException) as operator_negative:
            conversations.assign(session, human.id, operator, -1, 0, "svc-operator-negative")
        assert (operator_negative.value.status_code, operator_negative.value.detail) == (
            403,
            "operators may assign only themselves",
        )
        session.rollback()

        with pytest.raises(HTTPException) as inactive_target:
            conversations.assign(session, human.id, admin, inactive.id, 0, "svc-inactive")
        assert (inactive_target.value.status_code, inactive_target.value.detail) == (
            422,
            "assignment target must be an active operator",
        )
        session.rollback()
