"""Runtime coverage for the Slice 5 assistant messaging tools (T2/T3/T4, S2-S3)."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.chat.assistant import nodes as assistant_nodes
from app.chat.assistant.approval import (
    ApprovalStaleError,
    consume_approval,
    execution_context_inputs,
    execution_context_mismatch,
    issue_approval,
)
from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    InternalChatMessage,
    InternalChatThread,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import conversations
from app.services.agent_chat import approve_plan
from app.services.prompts import load_assistant_config
from app.services.send import APPROVED_RECIPIENT_CHANGED_ERROR, deliver_message

EXPECTED_MESSAGE_WRITE_FIELDS = [
    "id", "conversation_id", "direction", "msg_type", "text", "delivery_status",
    "delivery_error", "delivery_attempts", "last_attempt_at", "delivered_at",
]
SCOPE = {"thread_id": 1, "proyecto": "default"}


def _whitelist() -> set[str]:
    return set(load_assistant_config().tools_whitelist)


def _user(session, *, role="operador", username=None, active=True) -> User:
    user = User(
        username=username or f"msg-writer-{uuid4().hex[:10]}",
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
        name="Cliente Mensajería",
    )
    session.add(customer)
    session.flush()
    return customer


def _seed_conversation(
    session,
    *,
    customer=None,
    state=ConversationState.HUMAN,
    responsible_id=None,
    version=0,
    summary="conversación de mensajería",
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


def _seed_inbound(session, conversation, *, created_at=None, text="hola") -> Message:
    message = Message(
        conversation_id=conversation.id,
        direction=MessageDirection.INBOUND,
        msg_type=MessageType.TEXT,
        text=text,
        status=MessageStatus.PROCESSED,
        created_at=created_at or datetime.now(timezone.utc),
    )
    session.add(message)
    session.flush()
    return message


def _seed_outbound(
    session,
    conversation,
    *,
    text="mensaje fallido",
    delivery_status=DeliveryStatus.FAILED,
    msg_type=MessageType.TEXT,
    author_id=None,
    recipient_phone="__conversation__",
) -> Message:
    message = Message(
        conversation_id=conversation.id,
        author_id=author_id,
        direction=MessageDirection.OUTBOUND,
        msg_type=msg_type,
        text=text,
        status=MessageStatus.PROCESSED,
        delivery_status=delivery_status,
        delivery_error="Meta rejected delivery" if delivery_status == DeliveryStatus.FAILED else None,
        recipient_phone=(
            conversation.wa_phone if recipient_phone == "__conversation__" else recipient_phone
        ),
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


def _audits(session, action: str, entity_id: str | None = None) -> list[AuditLog]:
    statement = select(AuditLog).where(AuditLog.action == action)
    if entity_id is not None:
        statement = statement.where(AuditLog.entity_id == entity_id)
    return list(session.scalars(statement.order_by(AuditLog.id)).all())


def _outbound_count(session) -> int:
    return session.scalar(
        select(func.count()).select_from(Message).where(Message.direction == MessageDirection.OUTBOUND)
    ) or 0


@pytest.fixture
def provider(monkeypatch):
    calls: list[tuple[str, str]] = []

    def recorder(phone, text):
        calls.append((phone, text))
        return "wamid-test"

    monkeypatch.setattr("app.services.send.send_text", recorder)
    return calls


# ---------------------------------------------------------------------------
# T3/S2 — conversations.reply through the real approval boundary
# ---------------------------------------------------------------------------


def test_conversations_reply_happy_path_sends_to_approved_phone_and_returns_bounded_projection(
    migrated_db, provider
):
    text = "Hola, ya te atendemos"
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        approved_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": text}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        result = _run(session, "conversations.reply", arguments, approval, actor=actor)

    assert result["status"] == "completed"
    assert result["read_only"] is False
    payload = result["result"]
    assert list(payload) == EXPECTED_MESSAGE_WRITE_FIELDS
    assert set(payload) == set(EXPECTED_MESSAGE_WRITE_FIELDS)
    assert "wa_phone" not in payload
    assert payload["id"] > 0
    assert payload["conversation_id"] == conversation_id
    assert payload["direction"] == "outbound"
    assert payload["msg_type"] == "text"
    assert payload["text"] == text
    assert payload["delivery_status"] == "sent"
    assert payload["delivery_error"] is None
    assert payload["delivery_attempts"] == 1
    assert payload["last_attempt_at"] is not None
    assert payload["delivered_at"] is not None

    assert provider == [(approved_phone, text)]
    with SessionLocal() as reader:
        row = reader.get(Message, payload["id"])
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1
        assert row.wamid == "wamid-test"
        assert row.text == text
        assert row.direction == MessageDirection.OUTBOUND


# ---------------------------------------------------------------------------
# T2/S2 — approved recipient guarantee at the three phone-change moments
# ---------------------------------------------------------------------------


class _ResponderCompletions:
    def __init__(self, text="Listo."):
        self.text = text

    def create(self, **kwargs):
        if not kwargs.get("stream"):
            raise AssertionError("a resumed approval must never re-plan")
        return [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=self.text))])
        ]


def test_phone_change_after_proposal_is_stale_and_approve_plan_rejects(
    migrated_db, provider, monkeypatch
):
    monkeypatch.setattr(
        assistant_nodes,
        "_assistant_client",
        lambda: SimpleNamespace(
            chat=SimpleNamespace(completions=_ResponderCompletions())
        ),
    )
    run_id = f"msg-stale-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        admin = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.commit()
        conversation_id = conversation.id

        arguments = {"conversation_id": conversation_id, "text": "Hola desde el asistente"}
        plan = {
            "kind": "tool",
            "tool": "conversations.reply",
            "arguments": arguments,
            "summary": "Responder al cliente",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=admin.id, proyecto="default", active_run_id=run_id, current_plan=plan
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        issued = execution_context_inputs(
            session,
            "conversations.reply",
            arguments,
            actor=admin,
            actor_role="admin",
            scope=scope,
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
        session.add(
            InternalChatMessage(
                thread_id=thread.id,
                author="admin",
                content="respondé al cliente",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()

        with SessionLocal() as concurrent:
            row = concurrent.get(Conversation, conversation_id)
            row.wa_phone = "+56990000001"
            concurrent.commit()

        session.expire_all()
        current = execution_context_inputs(
            session,
            "conversations.reply",
            arguments,
            actor=admin,
            actor_role="admin",
            scope=scope,
        )
        assert execution_context_mismatch(issued, current) == "recipient differs from approved context"
        assert provider == []
        with SessionLocal() as reader:
            assert _outbound_count(reader) == 0

        with pytest.raises(ApprovalStaleError):
            approve_plan(session, thread, admin, run_id, approval["token"])
        session.rollback()

        assert provider == []
        with SessionLocal() as reader:
            assert _outbound_count(reader) == 0


def test_phone_change_after_approval_is_rejected_in_fresh_and_stale_sessions(
    migrated_db, provider
):
    with SessionLocal() as seed:
        actor = _user(seed, role="admin")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        original_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "text": "Hola"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000002"
        concurrent.commit()

    # A new request session sees the changed phone and rejects before the handler.
    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(
            ToolValidationError, match="^approval does not match exact tool arguments$"
        ):
            _run(fresh, "conversations.reply", arguments, approval, actor=actor)

    assert provider == []
    with SessionLocal() as reader:
        assert _outbound_count(reader) == 0

    # Same-session stale identity map: the handler precondition check must reject it.
    with SessionLocal() as seed:
        actor = _user(seed, role="admin")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        seed.commit()
        actor_id = actor.id
        stale_conversation_id = conversation.id
        stale_original_phone = conversation.wa_phone
        assert stale_conversation_id != conversation_id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": stale_conversation_id, "text": "Hola"}
        approval = _approve(session, "conversations.reply", arguments, actor=actor)
        stale_conversation = session.get(Conversation, stale_conversation_id)
        assert stale_conversation.wa_phone == stale_original_phone

        with SessionLocal() as concurrent:
            row = concurrent.get(Conversation, stale_conversation_id)
            row.wa_phone = "+56990000003"
            concurrent.commit()

        # The original session still holds the old phone in its identity map.
        assert stale_conversation.wa_phone == stale_original_phone
        assert session.get(Conversation, stale_conversation_id).wa_phone == stale_original_phone
        with pytest.raises(
            ToolValidationError, match="^preconditions are no longer satisfied$"
        ):
            _run(session, "conversations.reply", arguments, approval, actor=actor)

    assert provider == []
    with SessionLocal() as reader:
        stale_messages = reader.scalars(
            select(Message).where(
                Message.conversation_id == stale_conversation_id,
                Message.direction == MessageDirection.OUTBOUND,
            )
        ).all()
        assert stale_messages == []
        assert _audits(reader, "message.send_requested") == []


def test_phone_change_between_message_persistence_and_provider_call_fails_closed(
    migrated_db, provider
):
    with SessionLocal() as session:
        actor = _user(session, role="operador")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        approved_phone = conversation.wa_phone

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        message = conversations.send_operator_message(
            session,
            conversation_id,
            actor,
            "Mensaje persistido antes del envío",
            "scenario-3-request",
            commit=False,
        )
        session.commit()
        message_id = message.id

    with SessionLocal() as concurrent:
        row = concurrent.get(Conversation, conversation_id)
        row.wa_phone = "+56990000004"
        concurrent.commit()

    delivered = deliver_message(message_id, recipient=approved_phone)

    assert provider == []
    assert delivered.id == message_id
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert delivered.delivery_attempts == 0
    assert delivered.delivered_at is None
    assert delivered.wamid is None

    with SessionLocal() as reader:
        row = reader.get(Message, message_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
        assert row.delivery_attempts == 0
        failed = _audits(reader, "message.delivery_failed", str(message_id))
        assert len(failed) == 1
        assert failed[0].after["status"] == "failed"
        assert failed[0].after["error"] == APPROVED_RECIPIENT_CHANGED_ERROR
        assert failed[0].after["conversation_id"] == conversation_id
        assert _audits(reader, "message.delivery_sent", str(message_id)) == []


# ---------------------------------------------------------------------------
# T3/T4/S3 — conversations.retry_message eligibility and execution
# ---------------------------------------------------------------------------


def test_conversations_retry_message_happy_path_sends_once_and_replay_returns_recorded_result(
    migrated_db, provider
):
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Texto aprobado para reintento")
        seed.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        failed_id = failed.id
        approved_phone = conversation.wa_phone
        approved_text = failed.text

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        result = _run(session, "conversations.retry_message", arguments, approval, actor=actor)
        same_session_replay = _run(
            session, "conversations.retry_message", arguments, approval, actor=actor
        )
    assert same_session_replay["result"] == result["result"]

    assert result["status"] == "completed"
    assert result["result"]["id"] == failed_id
    assert result["result"]["delivery_status"] == "sent"
    assert list(result["result"]) == EXPECTED_MESSAGE_WRITE_FIELDS
    assert provider == [(approved_phone, approved_text)]

    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1
        assert row.wamid == "wamid-test"
        retry_audits = _audits(reader, "message.retry_requested", str(failed_id))
        assert len(retry_audits) == 1
        assert retry_audits[0].after == {
            "request_id": approval["operation_id"],
            "conversation_id": conversation_id,
        }
        assert len(_audits(reader, "message.delivery_sent", str(failed_id))) == 1

    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        replay = _run(fresh, "conversations.retry_message", arguments, approval, actor=actor)

    assert replay["status"] == "completed"
    assert replay["tool"] == "conversations.retry_message"
    assert replay["read_only"] is False
    assert set(replay) == set(result)
    assert replay["result"] == result["result"]
    assert replay["result"]["delivery_status"] == "sent"
    assert replay["result"]["delivery_attempts"] == 1
    assert replay["result"]["id"] == failed_id
    assert list(replay["result"]) == EXPECTED_MESSAGE_WRITE_FIELDS

    assert provider == [(approved_phone, approved_text)]
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.SENT
        assert row.delivery_attempts == 1
        assert row.wamid == "wamid-test"
        assert len(_audits(reader, "message.retry_requested", str(failed_id))) == 1
        assert len(_audits(reader, "message.delivery_sent", str(failed_id))) == 1

    # The approval binds the attempt generation and recipient without exposing the phone.
    assert approved_phone not in json.dumps(approval["arguments"])
    assert approved_phone not in json.dumps(approval["execution_context"]["preconditions"])
    with SessionLocal() as reader:
        for entry in reader.scalars(select(AuditLog).order_by(AuditLog.id)).all():
            serialized = json.dumps(
                {"action": entry.action, "before": entry.before, "after": entry.after},
                default=str,
            )
            assert approved_phone not in serialized


def test_conversations_retry_message_rejects_stored_template_without_offering_approval(
    migrated_db, provider
):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        template = _seed_outbound(
            session, conversation, text="Plantilla renderizada como texto"
        )
        template.payload = {
            "template": {"name": "recordatorio", "language": {"code": "es"}}
        }
        session.commit()
        arguments = {"conversation_id": conversation.id, "message_id": template.id}

        with pytest.raises(
            ToolValidationError,
            match=(
                "^Las plantillas fallidas se reenvían desde el flujo de "
                "plantillas aprobadas\\.$"
            ),
        ) as rejected_template:
            execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="admin",
                scope=SCOPE,
            )
        assert rejected_template.value.code == "template_requires_template_flow"
        session.rollback()
        with pytest.raises(
            ToolValidationError,
            match=(
                "^Las plantillas fallidas se reenvían desde el flujo de "
                "plantillas aprobadas\\.$"
            ),
        ):
            execute_tool(
                session,
                "conversations.retry_message",
                arguments,
                whitelist=_whitelist(),
                role="admin",
                owner_id=actor.id,
                trusted_thread_id=1,
            )
        template_id = template.id

    assert provider == []
    with SessionLocal() as reader:
        row = reader.get(Message, template_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert row.payload == {
            "template": {"name": "recordatorio", "language": {"code": "es"}}
        }
        assert _audits(reader, "message.retry_requested", str(template_id)) == []
        assert _audits(reader, "message.delivery_sent", str(template_id)) == []


def test_conversations_retry_message_rejects_media_message(migrated_db, provider):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        image = _seed_outbound(
            session,
            conversation,
            text=None,
            msg_type=MessageType.IMAGE,
        )
        session.commit()
        arguments = {"conversation_id": conversation.id, "message_id": image.id}

        with pytest.raises(
            ToolValidationError,
            match="^El asistente solo puede reintentar mensajes de texto\\.$",
        ) as rejected_media:
            execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="admin",
                scope=SCOPE,
            )
        assert rejected_media.value.code == "media_not_supported"
        session.rollback()
        with pytest.raises(
            ToolValidationError,
            match="^El asistente solo puede reintentar mensajes de texto\\.$",
        ):
            execute_tool(
                session,
                "conversations.retry_message",
                arguments,
                whitelist=_whitelist(),
                role="admin",
                owner_id=actor.id,
                trusted_thread_id=1,
            )
        image_id = image.id

    assert provider == []
    with SessionLocal() as reader:
        assert reader.get(Message, image_id).delivery_status == DeliveryStatus.FAILED
        assert _audits(reader, "message.retry_requested", str(image_id)) == []
        assert _audits(reader, "message.delivery_sent") == []


def test_conversations_retry_message_requires_human_conversation(migrated_db, provider):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.BOT)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(session, conversation)
        session.commit()
        arguments = {"conversation_id": conversation.id, "message_id": failed.id}

        with pytest.raises(
            ToolValidationError,
            match="^Tomá el control de la conversación para reintentar\\.$",
        ):
            execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="admin",
                scope=SCOPE,
            )
        session.rollback()
        with pytest.raises(
            ToolValidationError,
            match="^Tomá el control de la conversación para reintentar\\.$",
        ):
            execute_tool(
                session,
                "conversations.retry_message",
                arguments,
                whitelist=_whitelist(),
                role="admin",
                owner_id=actor.id,
                trusted_thread_id=1,
            )
        failed_id = failed.id

    assert provider == []
    with SessionLocal() as reader:
        assert reader.get(Message, failed_id).delivery_status == DeliveryStatus.FAILED
        assert _audits(reader, "message.retry_requested", str(failed_id)) == []


def test_conversations_retry_message_requires_open_reply_window(migrated_db, provider):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=25),
        )
        failed = _seed_outbound(session, conversation)
        session.commit()
        arguments = {"conversation_id": conversation.id, "message_id": failed.id}

        with pytest.raises(
            ToolValidationError,
            match="^La ventana de atención de 24 horas venció\\. Utilizá una plantilla aprobada para volver a contactar al cliente\\.$",
        ):
            execution_context_inputs(
                session,
                "conversations.retry_message",
                arguments,
                actor=actor,
                actor_role="admin",
                scope=SCOPE,
            )
        session.rollback()
        with pytest.raises(
            ToolValidationError,
            match="^La ventana de atención de 24 horas venció\\. Utilizá una plantilla aprobada para volver a contactar al cliente\\.$",
        ):
            execute_tool(
                session,
                "conversations.retry_message",
                arguments,
                whitelist=_whitelist(),
                role="admin",
                owner_id=actor.id,
                trusted_thread_id=1,
            )
        failed_id = failed.id

    assert provider == []
    with SessionLocal() as reader:
        assert reader.get(Message, failed_id).delivery_status == DeliveryStatus.FAILED
        assert _audits(reader, "message.retry_requested", str(failed_id)) == []


def test_panel_retry_rejects_bot_and_expired_window_without_effects(migrated_db, provider):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.BOT)
        _seed_inbound(
            session,
            conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        image = _seed_outbound(session, conversation, text=None, msg_type=MessageType.IMAGE)
        session.commit()
        conversation_id = conversation.id
        image_id = image.id
        actor_id = actor.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(HTTPException) as rejected:
            conversations.retry_operator_message(
                session,
                conversation_id,
                image_id,
                actor,
                "panel-retry-bot",
                "failed",
                commit=False,
            )
        assert rejected.value.status_code == 422
        assert rejected.value.detail == {
            "code": "conversation_not_human",
            "message": "Tomá el control de la conversación para reintentar.",
        }
        session.rollback()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        conversation.state = ConversationState.HUMAN
        inbound = session.scalar(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.direction == MessageDirection.INBOUND,
            )
        )
        inbound.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
        session.commit()

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        with pytest.raises(HTTPException) as rejected:
            conversations.retry_operator_message(
                session,
                conversation_id,
                image_id,
                actor,
                "panel-retry-expired",
                "failed",
                commit=False,
            )
        assert rejected.value.status_code == 422
        assert rejected.value.detail == {
            "code": "reply_window_expired",
            "message": "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada para volver a contactar al cliente.",
        }
        session.rollback()

    assert provider == []
    with SessionLocal() as reader:
        row = reader.get(Message, image_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_error == "Meta rejected delivery"
        assert row.delivery_attempts == 0
        assert row.last_attempt_at is None
        assert row.delivered_at is None
        assert row.wamid is None
        assert _audits(reader, "message.retry_requested", str(image_id)) == []


def test_retry_rejects_stale_message_preconditions_detected_under_lock(
    migrated_db, provider
):
    with SessionLocal() as seed:
        actor = _user(seed, role="admin")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Texto original aprobado")
        seed.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        failed_id = failed.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        stale_conversation = session.get(Conversation, conversation_id)
        stale_message = session.get(Message, failed_id)
        assert stale_conversation.wa_phone
        assert stale_message.text == "Texto original aprobado"

        with SessionLocal() as concurrent:
            row = concurrent.get(Message, failed_id)
            row.text = "Texto cambiado después de aprobar"
            concurrent.commit()

        # Provider still sees the stale identity-mapped row; the handler reloads under lock.
        assert stale_message.text == "Texto original aprobado"
        assert session.get(Message, failed_id).text == "Texto original aprobado"
        with pytest.raises(
            ToolValidationError, match="^preconditions are no longer satisfied$"
        ):
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)

    assert provider == []
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.text == "Texto cambiado después de aprobar"
        assert row.delivery_status == DeliveryStatus.FAILED
        assert _audits(reader, "message.retry_requested", str(failed_id)) == []
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


@pytest.mark.parametrize("mutation", ["delivery_attempts", "recipient_phone"])
def test_retry_rejects_stale_attempt_generation_or_recipient_digest_under_lock(
    migrated_db, provider, mutation
):
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Texto con intento aprobado")
        seed.commit()
        actor_id = actor.id
        conversation_id = conversation.id
        failed_id = failed.id
        approved_phone = conversation.wa_phone
        assert failed.delivery_attempts == 0

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)
        stale_message = session.get(Message, failed_id)
        assert stale_message.delivery_attempts == 0
        assert stale_message.recipient_phone == approved_phone

        with SessionLocal() as concurrent:
            row = concurrent.get(Message, failed_id)
            if mutation == "delivery_attempts":
                row.delivery_attempts = 1
            else:
                row.recipient_phone = "+56990000777"
            concurrent.commit()

        # The handler reloads the message under lock; the stale identity map hides the change.
        assert session.get(Message, failed_id).delivery_attempts == 0
        with pytest.raises(
            ToolValidationError, match="^preconditions are no longer satisfied$"
        ) as rejected:
            _run(session, "conversations.retry_message", arguments, approval, actor=actor)
        assert approved_phone not in str(rejected.value)
        assert "+56990000777" not in str(rejected.value)

    assert provider == []
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == (1 if mutation == "delivery_attempts" else 0)
        assert _audits(reader, "message.retry_requested", str(failed_id)) == []
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


@pytest.mark.parametrize(
    ("mutation", "expected_detail"),
    [
        (
            "wa_phone",
            "El destinatario cambió desde el intento anterior. "
            "Iniciá un nuevo envío verificado.",
        ),
        ("state", "Tomá el control de la conversación para reintentar."),
        (
            "window",
            "La ventana de atención de 24 horas venció. Utilizá una plantilla aprobada "
            "para volver a contactar al cliente.",
        ),
        ("archived", "El cliente está archivado. Desarchivalo antes de reintentar el envío."),
    ],
)
def test_retry_rejects_stale_conversation_or_customer_after_approval(
    migrated_db, provider, mutation, expected_detail
):
    with SessionLocal() as seed:
        actor = _user(seed, role="operador")
        customer = _seed_customer(seed)
        conversation = _seed_conversation(seed, customer=customer, state=ConversationState.HUMAN)
        inbound = _seed_inbound(
            seed, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(seed, conversation, text="Texto antes del cambio")
        seed.commit()
        actor_id = actor.id
        customer_id = customer.id
        conversation_id = conversation.id
        failed_id = failed.id
        inbound_id = inbound.id

    with SessionLocal() as session:
        actor = session.get(User, actor_id)
        arguments = {"conversation_id": conversation_id, "message_id": failed_id}
        approval = _approve(session, "conversations.retry_message", arguments, actor=actor)

    with SessionLocal() as concurrent:
        conversation = concurrent.get(Conversation, conversation_id)
        if mutation == "wa_phone":
            conversation.wa_phone = "+56990000888"
        elif mutation == "state":
            conversation.state = ConversationState.BOT
        elif mutation == "window":
            concurrent.get(Message, inbound_id).created_at = (
                datetime.now(timezone.utc) - timedelta(hours=25)
            )
        else:
            concurrent.get(Customer, customer_id).archived_at = datetime.now(timezone.utc)
        concurrent.commit()

    with SessionLocal() as fresh:
        actor = fresh.get(User, actor_id)
        with pytest.raises(ToolValidationError) as rejected:
            _run(fresh, "conversations.retry_message", arguments, approval, actor=actor)
        assert str(rejected.value) == expected_detail

    assert provider == []
    with SessionLocal() as reader:
        row = reader.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == 0
        assert _audits(reader, "message.retry_requested", str(failed_id)) == []
        assert _audits(reader, "message.delivery_sent", str(failed_id)) == []


# ---------------------------------------------------------------------------
# T3/S2 — trusted execution-context provider shape
# ---------------------------------------------------------------------------


def test_messaging_provider_context_shape_for_reply_and_retry(migrated_db):
    with SessionLocal() as session:
        actor = _user(session, role="admin")
        customer = _seed_customer(session)
        conversation = _seed_conversation(session, customer=customer, state=ConversationState.HUMAN)
        _seed_inbound(
            session, conversation,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        failed = _seed_outbound(session, conversation, text="texto exacto del mensaje")
        session.commit()
        conversation_id = conversation.id
        failed_id = failed.id
        phone = conversation.wa_phone
        stored_text = failed.text

        reply_inputs = execution_context_inputs(
            session,
            "conversations.reply",
            {"conversation_id": conversation_id, "text": "Hola"},
            actor=actor,
            actor_role="admin",
            scope=SCOPE,
        )
        assert set(reply_inputs["preconditions"]) == {"conversation"}
        assert "recipient" not in reply_inputs["preconditions"]
        assert reply_inputs["recipient"] == {"phone": phone}
        assert reply_inputs["effects"]["entity"] == "message"
        assert reply_inputs["effects"]["operation"] == "reply"
        assert reply_inputs["effects"]["conversation_id"] == conversation_id
        assert reply_inputs["effects"]["msg_type"] == "text"

        retry_inputs = execution_context_inputs(
            session,
            "conversations.retry_message",
            {"conversation_id": conversation_id, "message_id": failed_id},
            actor=actor,
            actor_role="admin",
            scope=SCOPE,
        )
        assert set(retry_inputs["preconditions"]) == {"conversation", "message"}
        assert "recipient" not in retry_inputs["preconditions"]
        assert retry_inputs["recipient"] == {"phone": phone}
        message_preconditions = retry_inputs["preconditions"]["message"]
        assert list(message_preconditions) == [
            "id", "conversation_id", "delivery_status", "msg_type", "text_sha256",
            "delivery_attempts", "recipient_phone_sha256",
        ]
        assert message_preconditions == {
            "id": failed_id,
            "conversation_id": conversation_id,
            "delivery_status": "failed",
            "msg_type": "text",
            "text_sha256": hashlib.sha256(stored_text.encode("utf-8")).hexdigest(),
            "delivery_attempts": failed.delivery_attempts,
            "recipient_phone_sha256": hashlib.sha256(phone.encode("utf-8")).hexdigest(),
        }
        assert phone not in json.dumps(retry_inputs["preconditions"])
        assert retry_inputs["effects"]["entity"] == "message"
        assert retry_inputs["effects"]["operation"] == "retry_message"
        assert retry_inputs["effects"]["conversation_id"] == conversation_id
        assert retry_inputs["effects"]["message_id"] == failed_id
