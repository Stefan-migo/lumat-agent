"""Slice 0 and Slice 6: MCP read projections keep the explicit contract and are never silently truncated."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from app.chat.assistant.tools.registry import FAILED_MESSAGE_FIELDS, ToolValidationError
from app.db import SessionLocal
from app.mcp.adapter import call_tool
from app.mcp.catalog import list_tools
from app.mcp.limits import cap_payload
from app.models import (
    Case,
    Conversation,
    ConversationState,
    Customer,
    DeliveryStatus,
    MemoryProducer,
    MemoryType,
    MemoryVisibility,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.services import tukulpan

CUSTOMER_MEMORY_FIELDS = {
    "id",
    "scope",
    "entity_id",
    "topic_key",
    "titulo",
    "tipo",
    "contenido",
    "pin",
    "review_after",
    "created_at",
    "updated_at",
}


def test_mcp_memory_read_customer_projection_is_explicit_and_not_truncated(fake_embedder):
    with SessionLocal() as session:
        user = User(username="mcp-projection-owner", password_hash="test", role="operador")
        session.add(user)
        session.flush()
        for index in range(3):
            tukulpan.upsert(
                session,
                scope="customer",
                entity_id="customer:888",
                proyecto="default",
                topic_key=f"topic:{index}",
                tipo=MemoryType.PREFERENCE,
                titulo=f"Titulo {index}",
                contenido=f"{index}" + "C" * 4999,
                producer=MemoryProducer.SYSTEM,
                visibility=MemoryVisibility.THREAD,
            )
        session.commit()
        out = call_tool(
            session,
            "memory.read",
            {"scope": "customer", "entity_id": "customer:888", "limit": 20},
            owner_id=user.id,
            role="operador",
            whitelist=frozenset({"memory.read"}),
        )

        rows = out["result"]
        assert len(rows) == 3
        assert all(set(row) == CUSTOMER_MEMORY_FIELDS for row in rows)
        assert all(len(row["contenido"]) == 500 for row in rows)
        serialized = json.dumps(out, default=str)
        assert "embedding" not in serialized
        assert "normalized_hash" not in serialized
        assert "owner_id" not in serialized

        capped, truncated = cap_payload(out)
        assert truncated is False
        assert len(capped["result"]) == len(rows)


def test_mcp_catalog_stays_read_only_and_has_no_write_tools():
    entries = list_tools()
    assert len(entries) == 21
    assert all(entry["annotations"]["readOnlyHint"] is True for entry in entries)
    names = {entry["name"] for entry in entries}
    for write_tool in (
        "cases.create",
        "cases.update",
        "cases.archive",
        "cases.unarchive",
        "cases.ack",
        "cases.start_evaluation",
        "conversations.set_state",
        "conversations.assign",
        "conversations.reply",
        "conversations.retry_message",
    ):
        assert write_tool not in names


# ---------------------------------------------------------------------------
# Slice 6 — the four reviewed reads through the MCP adapter
# ---------------------------------------------------------------------------


def _user_row(
    session,
    username: str,
    role: UserRole,
    *,
    active: bool = True,
    name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    position: str | None = None,
) -> User:
    user = User(
        username=username,
        password_hash=f"hash-{username}",
        role=role,
        active=active,
        name=name,
        email=email,
        phone=phone,
        position=position,
        mcp_enabled=True,
    )
    session.add(user)
    session.flush()
    return user


def _customer_row(session, phone: str, name: str = "Cliente") -> Customer:
    customer = Customer(phone_e164=phone, name=name)
    session.add(customer)
    session.flush()
    return customer


def _conversation_row(
    session,
    customer: Customer,
    *,
    state: ConversationState = ConversationState.HUMAN,
    responsible_id: int | None = None,
    version: int = 0,
    summary: str | None = None,
) -> Conversation:
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        state=state,
        responsible_id=responsible_id,
        version=version,
        summary=summary,
    )
    session.add(conversation)
    session.flush()
    return conversation


def _inbound_row(session, conversation: Conversation, created_at: datetime) -> Message:
    message = Message(
        conversation_id=conversation.id,
        direction=MessageDirection.INBOUND,
        msg_type=MessageType.TEXT,
        text="hola",
        status=MessageStatus.PROCESSED,
        created_at=created_at,
    )
    session.add(message)
    session.flush()
    return message


def test_mcp_users_assignable_projection_permissions_and_isolation():
    with SessionLocal() as session:
        admin = _user_row(
            session, "mcp-assign-admin", UserRole.ADMIN, name="Admin One",
            email="admin@private.test", phone="+56911111111", position="Chief",
        )
        op_a = _user_row(
            session, "mcp-assign-op-a", UserRole.OPERADOR, name="Oper A",
            email="opa@private.test",
        )
        op_b = _user_row(session, "mcp-assign-op-b", UserRole.OPERADOR, name=None)
        op_off = _user_row(
            session, "mcp-assign-off", UserRole.OPERADOR, name="Off Op", active=False
        )
        tecnico = _user_row(session, "mcp-assign-tec", UserRole.TECNICO, name="Tec One")
        session.commit()
        admin_id, op_a_id, op_b_id = admin.id, op_a.id, op_b.id
        op_off_username, tecnico_username = op_off.username, tecnico.username
        tecnico_id = tecnico.id

    with SessionLocal() as session:
        admin_out = call_tool(
            session,
            "users.assignable",
            {"domain": "conversations", "limit": 20},
            owner_id=admin_id,
            role="admin",
        )
        admin_rows = admin_out["result"]["users"]
        # S4/U4: conversations admit active admins as well as active operators.
        assert [row["id"] for row in admin_rows] == [admin_id, op_a_id, op_b_id]
        assert admin_rows[0] == {
            "id": admin_id, "username": "mcp-assign-admin",
            "name": "Admin One", "role": "admin",
        }
        assert admin_rows[1] == {
            "id": op_a_id, "username": "mcp-assign-op-a",
            "name": "Oper A", "role": "operador",
        }
        assert admin_rows[2] == {
            "id": op_b_id, "username": "mcp-assign-op-b", "role": "operador",
        }
        assert "name" not in admin_rows[2]
        for row in admin_rows:
            assert set(row) <= {"id", "username", "name", "role"}

        operator_out = call_tool(
            session,
            "users.assignable",
            {"domain": "conversations", "limit": 20},
            owner_id=op_a_id,
            role="operador",
        )
        assert operator_out["result"]["users"] == [{
            "id": op_a_id, "username": "mcp-assign-op-a",
            "name": "Oper A", "role": "operador",
        }]

        cases_out = call_tool(
            session,
            "users.assignable",
            {"domain": "cases"},
            owner_id=admin_id,
            role="admin",
        )
        case_users = cases_out["result"]["users"]
        case_usernames = {row["username"] for row in case_users}
        assert tecnico_username in case_usernames
        assert op_off_username not in case_usernames

        serialized = json.dumps(
            {"admin": admin_out, "operator": operator_out, "cases": cases_out},
            default=str,
        )
        for leaked in (
            "admin@private.test", "opa@private.test", "+56911111111", "Chief",
            "hash-mcp-assign", "password_hash", "mcp_enabled", "position", "email",
            "phone", "active",
        ):
            assert leaked not in serialized

        with pytest.raises(ToolValidationError, match="caller-supplied identity argument: role"):
            call_tool(
                session,
                "users.assignable",
                {"domain": "cases", "role": "admin"},
                owner_id=admin_id,
                role="admin",
            )

        with pytest.raises(ToolValidationError, match="not authorized for role tecnico"):
            call_tool(
                session,
                "users.assignable",
                {"domain": "cases"},
                owner_id=tecnico_id,
                role="tecnico",
            )

        for out in (admin_out, operator_out, cases_out):
            _capped, truncated = cap_payload(out)
            assert truncated is False


def test_mcp_conversations_get_projects_exact_detail_through_the_adapter():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operator = _user_row(session, "mcp-conv-op", UserRole.OPERADOR)
        customer = _customer_row(session, "+56920000111", "Ana MCP")
        conversation = _conversation_row(
            session,
            customer,
            state=ConversationState.HUMAN,
            responsible_id=operator.id,
            version=3,
            summary="S" * 3000,
        )
        _inbound_row(session, conversation, now - timedelta(hours=1))
        session.commit()
        operator_id, conversation_id = operator.id, conversation.id

    with SessionLocal() as session:
        out = call_tool(
            session,
            "conversations.get",
            {"conversation_id": conversation_id},
            owner_id=operator_id,
            role="operador",
        )
        result = out["result"]
        assert list(result) == [
            "id", "customer_id", "customer_name", "wa_phone", "state",
            "responsible_id", "version", "summary", "reply_window",
            "last_message_at", "created_at", "closed_at",
        ]
        assert result["reply_window"]["open"] is True
        assert set(result["reply_window"]) == {
            "open", "latest_inbound_id", "latest_inbound_at", "expires_at",
        }
        assert result["summary"] == "S" * 1999 + "…"
        assert result["version"] == 3
        serialized = json.dumps(out, default=str)
        for leaked in ("captured_data", "turn_count", "simulated"):
            assert leaked not in serialized
        capped, truncated = cap_payload(out)
        assert truncated is False
        assert capped["result"] == result

        with pytest.raises(ToolValidationError, match="conversation not found"):
            call_tool(
                session,
                "conversations.get",
                {"conversation_id": 99_999_999},
                owner_id=operator_id,
                role="operador",
            )


def test_mcp_failed_messages_projection_through_the_adapter():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operator = _user_row(session, "mcp-failed-op", UserRole.OPERADOR)
        customer = _customer_row(session, "+56920000112", "Fallas MCP")
        conversation = _conversation_row(session, customer, state=ConversationState.HUMAN)
        _inbound_row(session, conversation, now - timedelta(hours=1))
        failed = Message(
            conversation_id=conversation.id,
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="T" * 200,
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="E" * 100,
            delivery_attempts=2,
            last_attempt_at=now - timedelta(minutes=5),
            recipient_phone=conversation.wa_phone,
        )
        session.add(failed)
        session.commit()
        operator_id, customer_id = operator.id, customer.id

    with SessionLocal() as session:
        out = call_tool(
            session,
            "conversations.failed_messages",
            {"customer_id": customer_id},
            owner_id=operator_id,
            role="operador",
        )
        result = out["result"]
        assert set(result) == {"timezone", "fields", "rows", "has_more"}
        assert result["fields"] == list(FAILED_MESSAGE_FIELDS)
        assert len(result["fields"]) == 10
        assert len(result["rows"]) == 1
        row = result["rows"][0]
        assert len(row) == 10
        mapped = dict(zip(result["fields"], row))
        assert mapped["text"] == "T" * 47 + "…"
        assert len(mapped["text"]) == 48
        assert mapped["delivery_error"] == "E" * 29 + "…"
        assert len(mapped["delivery_error"]) == 30
        assert mapped["delivery_status"] == "failed"
        assert mapped["retryable"] is True
        assert result["has_more"] is False
        serialized = json.dumps(out, default=str)
        for leaked in ("request_id", "wamid", "author_id"):
            assert leaked not in serialized
        assert cap_payload(out)[1] is False


def test_mcp_cases_get_projection_through_the_adapter():
    with SessionLocal() as session:
        operator = _user_row(session, "mcp-case-op", UserRole.OPERADOR)
        customer = _customer_row(session, "+56920000113", "Caso MCP")
        case = Case(
            customer_id=customer.id,
            service="Reparación",
            summary="M" * 7000,
            amount=Decimal("123.45"),
            status="escalado",
            priority="alta",
            emergency=True,
            responsible_id=operator.id,
            evaluation_started_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            evaluation_started_by="legacy-operator",
            ack_by="legacy-ack",
            reminder_count=4,
            bundle={"secret": "must not leak"},
            simulated=True,
        )
        session.add(case)
        session.commit()
        operator_id, case_id = operator.id, case.id

    with SessionLocal() as session:
        out = call_tool(
            session,
            "cases.get",
            {"case_id": case_id},
            owner_id=operator_id,
            role="operador",
        )
        result = out["result"]
        assert list(result) == [
            "id", "customer_id", "conversation_id", "origin_case_id", "service",
            "summary", "amount", "status", "priority", "emergency", "responsible_id",
            "created_at", "escalated_at", "closed_at", "evaluation_started_at",
            "evaluation_started_by", "archived_at", "notified_at", "acknowledged_at",
            "ack_by", "reminder_count",
        ]
        assert result["summary"] == "M" * 5999 + "…"
        assert result["amount"] == 123.45
        assert result["evaluation_started_by"] == "legacy-operator"
        assert result["ack_by"] == "legacy-ack"
        serialized = json.dumps(out, default=str)
        for leaked in ("bundle", "must not leak", "simulated"):
            assert leaked not in serialized
        assert cap_payload(out)[1] is False

        with pytest.raises(ToolValidationError, match="case not found"):
            call_tool(
                session,
                "cases.get",
                {"case_id": 99_999_999},
                owner_id=operator_id,
                role="operador",
            )


def test_mcp_read_tools_fit_cap_payload_at_max_limit():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        admin = _user_row(session, "mcp-cap-admin", UserRole.ADMIN)
        for index in range(20):
            _user_row(session, f"mcp-cap-op-{index:02d}", UserRole.OPERADOR)
        customer = _customer_row(session, "+56990000999", "Cap MCP")
        conversation = _conversation_row(session, customer, state=ConversationState.HUMAN)
        _inbound_row(session, conversation, now - timedelta(hours=1))
        for index in range(20):
            session.add(Message(
                conversation_id=conversation.id,
                direction=MessageDirection.OUTBOUND,
                msg_type=MessageType.TEXT,
                text="T" * 4096,
                status=MessageStatus.PROCESSED,
                delivery_status=DeliveryStatus.FAILED,
                delivery_error="E" * 4096,
                delivery_attempts=3,
                last_attempt_at=now - timedelta(minutes=1 + index),
            ))
        session.commit()
        admin_id, customer_id = admin.id, customer.id

    with SessionLocal() as session:
        users_out = call_tool(
            session,
            "users.assignable",
            {"domain": "conversations", "limit": 20},
            owner_id=admin_id,
            role="admin",
        )
        assert len(users_out["result"]["users"]) == 20
        capped_users, truncated_users = cap_payload(users_out)
        assert truncated_users is False
        assert len(capped_users["result"]["users"]) == 20

        messages_out = call_tool(
            session,
            "conversations.failed_messages",
            {"customer_id": customer_id, "limit": 20},
            owner_id=admin_id,
            role="admin",
        )
        assert len(messages_out["result"]["rows"]) == 20
        capped_messages, truncated_messages = cap_payload(messages_out)
        assert truncated_messages is False
        assert len(capped_messages["result"]["rows"]) == 20
