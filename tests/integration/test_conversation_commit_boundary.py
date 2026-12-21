"""Transactional boundary of the conversation/messaging services used by the assistant.

Panel routes keep the default commit behavior; an assistant handler that calls these
services inside the boundary savepoint passes `commit=False` so the outer transaction
(approval consumption, handler effect, audit) stays atomic. External delivery is never
attempted inside that transaction, and an unknown outcome is never resent automatically.
"""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from fastapi import HTTPException
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services.users import hash_password
from app.services.conversations import (
    change_state,
    retry_operator_message,
    send_operator_message,
)


def _seed() -> tuple[int, int]:
    with SessionLocal() as session:
        user = User(username="conv-boundary-operator", password_hash=hash_password("pass"), role=UserRole.OPERADOR)
        session.add(user)
        customer = Customer(phone_e164="+56912345670", name="Ana Boundary")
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
        session.add(Message(
            conversation_id=conversation.id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="Necesito ayuda",
            status=MessageStatus.PROCESSED,
            created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        ))
        session.commit()
        return user.id, conversation.id


def _audit_count(action: str, request_id: str) -> int:
    with SessionLocal() as session:
        rows = list(session.scalars(select(AuditLog).where(AuditLog.action == action)))
        return sum(1 for row in rows if (row.after or {}).get("request_id") == request_id)


def test_change_state_without_commit_stays_in_the_outer_transaction():
    user_id, conversation_id = _seed()
    with SessionLocal() as session:
        actor = session.get(User, user_id)
        conversation = change_state(
            session, conversation_id, actor, ConversationState.BOT, 0, "boundary-1", commit=False
        )
        assert conversation.state == ConversationState.BOT
        assert conversation.version == 1
        assert session.in_transaction()
        session.rollback()

    with SessionLocal() as session:
        stored = session.get(Conversation, conversation_id)
        assert stored.state == ConversationState.HUMAN
        assert stored.version == 0
    assert _audit_count("conversation.state_changed", "boundary-1") == 0


def test_stale_transition_without_commit_does_not_commit_its_audit_and_rolls_back():
    user_id, conversation_id = _seed()
    with SessionLocal() as session:
        actor = session.get(User, user_id)
        with pytest.raises(HTTPException) as rejected:
            change_state(session, conversation_id, actor, ConversationState.BOT, 5, "boundary-2", commit=False)
        assert rejected.value.status_code == 409
        session.rollback()

    with SessionLocal() as session:
        assert session.get(Conversation, conversation_id).version == 0
    assert _audit_count("conversation.state_rejected", "boundary-2") == 0


def test_stale_transition_with_default_commit_keeps_panel_behavior():
    user_id, conversation_id = _seed()
    with SessionLocal() as session:
        actor = session.get(User, user_id)
        with pytest.raises(HTTPException) as rejected:
            change_state(session, conversation_id, actor, ConversationState.BOT, 5, "boundary-3")
        assert rejected.value.status_code == 409
    assert _audit_count("conversation.state_rejected", "boundary-3") == 1


def test_send_without_commit_persists_pending_without_network_and_rolls_back():
    user_id, conversation_id = _seed()
    with respx.mock(base_url="https://graph.facebook.com", assert_all_called=False) as router:
        route = router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.never"}]})
        )
        with SessionLocal() as session:
            actor = session.get(User, user_id)
            message = send_operator_message(
                session, conversation_id, actor, "Voy en camino", "boundary-4", commit=False
            )
            assert message.id is not None
            assert message.delivery_status == DeliveryStatus.PENDING
            assert route.calls.call_count == 0
            assert session.in_transaction()
            session.rollback()

    with SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Message).where(Message.request_id == "boundary-4")) == 0
    assert _audit_count("message.send_requested", "boundary-4") == 0


def test_retry_of_an_unknown_outcome_is_refused_and_never_resent():
    user_id, conversation_id = _seed()
    with SessionLocal() as session:
        actor = session.get(User, user_id)
        outbound = Message(
            conversation_id=conversation_id,
            author_id=user_id,
            request_id="boundary-unknown",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Hola",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.UNKNOWN,
        )
        session.add(outbound)
        session.commit()
        message_id = outbound.id

    with respx.mock(base_url="https://graph.facebook.com", assert_all_called=False) as router:
        route = router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.never"}]})
        )
        with SessionLocal() as session:
            actor = session.get(User, user_id)
            with pytest.raises(HTTPException) as refused:
                retry_operator_message(
                    session, conversation_id, message_id, actor, "boundary-5", "failed", commit=False
                )
            assert refused.value.status_code == 409
            assert refused.value.detail == {
                "code": "message_outcome_unknown",
                "message": "No pudimos confirmar si el mensaje fue entregado. Revisá su estado antes de volver a enviarlo.",
            }
        assert route.calls.call_count == 0
