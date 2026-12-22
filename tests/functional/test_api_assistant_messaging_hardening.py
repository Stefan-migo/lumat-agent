"""Real approval endpoint classification (S4): stale eligibility returns 409 with rollback."""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.chat.assistant.approval import execution_context_inputs, issue_approval
from app.config import get_settings
from app.db import SessionLocal
from app.main import create_app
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
)


def _login(client, username, password="pass"):
    response = client.post("/panel/api/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def _seed_pending_reply_approval(user_id: int):
    run_id = f"stale-reply-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = session.get(User, user_id)
        customer = Customer(phone_e164=f"+569{uuid4().hex[:8]}", name="Cliente stale")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=customer.phone_e164,
            state=ConversationState.HUMAN,
            last_message_at=datetime.now(timezone.utc),
        )
        session.add(conversation)
        session.flush()
        inbound = Message(
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="hola",
            status=MessageStatus.PROCESSED,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.add(inbound)
        session.flush()
        arguments = {"conversation_id": conversation.id, "text": "Respuesta aprobada"}
        plan = {
            "kind": "tool",
            "tool": "conversations.reply",
            "arguments": arguments,
            "summary": "Responder al cliente",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=user.id,
            proyecto="default",
            active_run_id=run_id,
            current_plan=plan,
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        issued = execution_context_inputs(
            session,
            plan["tool"],
            arguments,
            actor=user,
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
        return {
            "thread_id": thread.id,
            "run_id": run_id,
            "token": approval["token"],
            "conversation_id": conversation.id,
            "inbound_id": inbound.id,
        }


def _seed_pending_retry_approval(user_id: int):
    run_id = f"stale-retry-{uuid4().hex[:10]}"
    with SessionLocal() as session:
        user = session.get(User, user_id)
        customer = Customer(phone_e164=f"+569{uuid4().hex[:8]}", name="Cliente retry stale")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=customer.phone_e164,
            state=ConversationState.HUMAN,
            last_message_at=datetime.now(timezone.utc),
        )
        session.add(conversation)
        session.flush()
        inbound = Message(
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="hola",
            status=MessageStatus.PROCESSED,
            created_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        session.add(inbound)
        session.flush()
        failed = Message(
            conversation_id=conversation.id,
            author_id=user.id,
            request_id=f"origin-{uuid4().hex[:10]}",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Reintento aprobado",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="Meta rejected delivery",
            recipient_phone=conversation.wa_phone,
        )
        session.add(failed)
        session.flush()
        arguments = {"conversation_id": conversation.id, "message_id": failed.id}
        plan = {
            "kind": "tool",
            "tool": "conversations.retry_message",
            "arguments": arguments,
            "summary": "Reintentar envío",
            "requires_approval": True,
            "follow_up": False,
        }
        thread = InternalChatThread(
            user_id=user.id,
            proyecto="default",
            active_run_id=run_id,
            current_plan=plan,
        )
        session.add(thread)
        session.flush()
        scope = {"thread_id": thread.id, "proyecto": "default"}
        issued = execution_context_inputs(
            session,
            plan["tool"],
            arguments,
            actor=user,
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
                content="reintentá el mensaje",
                status="approval_pending",
                assistant_metadata={"run_id": run_id, "approval": approval},
            )
        )
        session.commit()
        return {
            "thread_id": thread.id,
            "run_id": run_id,
            "token": approval["token"],
            "conversation_id": conversation.id,
            "customer_id": customer.id,
            "failed_id": failed.id,
            "inbound_id": inbound.id,
            "phone": conversation.wa_phone,
        }


def _snapshot(thread_id: int):
    with SessionLocal() as session:
        thread = session.get(InternalChatThread, thread_id)
        pending = session.scalar(
            select(InternalChatMessage).where(
                InternalChatMessage.thread_id == thread_id,
                InternalChatMessage.author == "admin",
            )
        )
        audits = list(session.scalars(select(AuditLog).order_by(AuditLog.id)).all())
        outbound = session.scalar(
            select(func.count(Message.id)).where(Message.direction == MessageDirection.OUTBOUND)
        )
        return {
            "stage": thread.assistant_state["stage"],
            "execution_status": thread.assistant_state["execution_status"],
            "approval_status": thread.assistant_state["approval"]["status"],
            "message_status": pending.status,
            "audit_ids": [row.id for row in audits],
            "outbound": outbound,
        }


@pytest.mark.parametrize(
    ("mutation", "expected_detail"),
    [
        ("state", "operator messages require human conversation"),
        ("window", "customer reply window expired"),
        ("recipient", "recipient differs from approved context"),
    ],
)
def test_approval_endpoint_stale_eligibility_returns_409_rollback_without_effects(
    migrated_db, make_user, monkeypatch, mutation, expected_detail
):
    provider_calls = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (provider_calls.append((phone, text)), "wamid-never")[1],
    )
    username = f"stale-admin-{uuid4().hex[:10]}"
    user_id = make_user(username, "pass", role="admin")
    seeded = _seed_pending_reply_approval(user_id)

    with SessionLocal() as mutator:
        conversation = mutator.get(Conversation, seeded["conversation_id"])
        if mutation == "state":
            conversation.state = ConversationState.BOT
        elif mutation == "window":
            inbound = mutator.get(Message, seeded["inbound_id"])
            inbound.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
        else:
            conversation.wa_phone = "+56990000999"
        mutator.commit()

    get_settings.cache_clear()
    client = TestClient(create_app(), raise_server_exceptions=False)
    _login(client, username)
    before = _snapshot(seeded["thread_id"])
    assert before["approval_status"] == "pending"
    assert before["stage"] == "approval_pending"
    assert before["execution_status"] == "pending"
    assert before["message_status"] == "approval_pending"
    assert before["outbound"] == 0
    response = client.post(
        f"/panel/api/chat/threads/{seeded['thread_id']}/approval",
        json={"run_id": seeded["run_id"], "token": seeded["token"]},
    )

    assert response.status_code == 409, response.text
    assert response.json() == {"detail": expected_detail}
    assert provider_calls == []
    assert _snapshot(seeded["thread_id"]) == before


@pytest.mark.parametrize(
    ("mutation", "expected_detail"),
    [
        ("delivery_attempts", "preconditions are no longer satisfied"),
        (
            "recipient_phone",
            "El destinatario cambió desde el intento anterior. "
            "Iniciá un nuevo envío verificado.",
        ),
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
def test_retry_approval_endpoint_stale_state_returns_409_and_keeps_approval_pending(
    migrated_db, make_user, monkeypatch, mutation, expected_detail
):
    provider_calls = []
    monkeypatch.setattr(
        "app.services.send.send_text",
        lambda phone, text: (provider_calls.append((phone, text)), "wamid-never")[1],
    )
    username = f"stale-retry-admin-{uuid4().hex[:10]}"
    user_id = make_user(username, "pass", role="admin")
    seeded = _seed_pending_retry_approval(user_id)

    with SessionLocal() as mutator:
        message = mutator.get(Message, seeded["failed_id"])
        conversation = mutator.get(Conversation, seeded["conversation_id"])
        if mutation == "delivery_attempts":
            message.delivery_attempts = 1
        elif mutation == "recipient_phone":
            message.recipient_phone = "+56990000777"
        elif mutation == "wa_phone":
            conversation.wa_phone = "+56990000777"
        elif mutation == "state":
            conversation.state = ConversationState.BOT
        elif mutation == "window":
            mutator.get(Message, seeded["inbound_id"]).created_at = (
                datetime.now(timezone.utc) - timedelta(hours=25)
            )
        else:
            mutator.get(Customer, seeded["customer_id"]).archived_at = datetime.now(timezone.utc)
        mutator.commit()

    get_settings.cache_clear()
    client = TestClient(create_app(), raise_server_exceptions=False)
    _login(client, username)
    before = _snapshot(seeded["thread_id"])
    assert before["approval_status"] == "pending"
    assert before["stage"] == "approval_pending"
    assert before["execution_status"] == "pending"
    assert before["message_status"] == "approval_pending"
    response = client.post(
        f"/panel/api/chat/threads/{seeded['thread_id']}/approval",
        json={"run_id": seeded["run_id"], "token": seeded["token"]},
    )

    assert response.status_code == 409, response.text
    assert response.json() == {"detail": expected_detail}
    assert provider_calls == []
    assert _snapshot(seeded["thread_id"]) == before
    assert seeded["phone"] not in json.dumps(response.json())
    with SessionLocal() as reader:
        retry_audits = list(
            reader.scalars(
                select(AuditLog).where(
                    AuditLog.entity_id == str(seeded["failed_id"]),
                    AuditLog.action == "message.retry_requested",
                )
            ).all()
        )
        assert retry_audits == []
        row = reader.get(Message, seeded["failed_id"])
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.delivery_attempts == (1 if mutation == "delivery_attempts" else 0)
