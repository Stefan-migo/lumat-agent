"""DB-backed behavior of the Slice 2 operational assistant reads.

Every assertion goes through `execute_tool` (or the users service for its fail-closed
actor gate) against a real session, so the service SQL, enum serialization and business
timezone conversion are exercised for real.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from app.chat.assistant.tools.registry import ToolValidationError, execute_tool
from app.db import SessionLocal
from app.mcp.adapter import call_tool
from app.models import (
    Case,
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
from app.services import users as users_service


def _user(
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


def _customer(session, phone: str, name: str | None = "Cliente") -> Customer:
    customer = Customer(phone_e164=phone, name=name)
    session.add(customer)
    session.flush()
    return customer


def _conversation(
    session,
    customer: Customer,
    *,
    state: ConversationState = ConversationState.BOT,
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


def _message(
    session,
    conversation: Conversation,
    *,
    direction: MessageDirection = MessageDirection.OUTBOUND,
    msg_type: MessageType = MessageType.TEXT,
    text: str | None = None,
    delivery_status: DeliveryStatus | None = None,
    delivery_error: str | None = None,
    delivery_attempts: int = 0,
    last_attempt_at: datetime | None = None,
    created_at: datetime | None = None,
    recipient_phone: str | None = None,
) -> Message:
    kwargs = {
        "conversation_id": conversation.id,
        "direction": direction,
        "msg_type": msg_type,
        "text": text,
        "status": MessageStatus.PROCESSED,
        "delivery_status": delivery_status,
        "delivery_error": delivery_error,
        "delivery_attempts": delivery_attempts,
        "last_attempt_at": last_attempt_at,
        "recipient_phone": recipient_phone,
    }
    if created_at is not None:
        kwargs["created_at"] = created_at
    message = Message(**kwargs)
    session.add(message)
    session.flush()
    return message


def _minute_stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")


# ---------------------------------------------------------------------------
# users.assignable
# ---------------------------------------------------------------------------

def test_users_assignable_conversations_domain_respects_actor_and_active_operators():
    with SessionLocal() as session:
        admin = _user(
            session, "admin1", UserRole.ADMIN, name="Admin One",
            email="admin@secret.test", phone="+56911111111", position="Chief",
        )
        op1 = _user(session, "op1", UserRole.OPERADOR, name="Oper One", email="op1@secret.test")
        op2 = _user(session, "op2", UserRole.OPERADOR, name=None)
        _user(session, "op3", UserRole.OPERADOR, active=False, name="Inactive Op")
        _user(session, "tec1", UserRole.TECNICO, name="Tec One")
        session.commit()
        admin_id, op1_id, op2_id = admin.id, op1.id, op2.id

    with SessionLocal() as session:
        admin_result = execute_tool(
            session, "users.assignable", {"domain": "conversations"},
            role="admin", owner_id=admin_id,
        )["result"]
        # S4/U4: conversations admit active admins as well as active operators.
        assert admin_result["users"] == [
            {"id": admin_id, "username": "admin1", "name": "Admin One", "role": "admin"},
            {"id": op1_id, "username": "op1", "name": "Oper One", "role": "operador"},
            {"id": op2_id, "username": "op2", "role": "operador"},
        ]
        assert "name" not in admin_result["users"][2]

        operator_result = execute_tool(
            session, "users.assignable", {"domain": "conversations"},
            role="operador", owner_id=op1_id,
        )["result"]
        assert operator_result["users"] == [
            {"id": op1_id, "username": "op1", "name": "Oper One", "role": "operador"},
        ]

        serialized = json.dumps({"admin": admin_result, "operator": operator_result})
        for forbidden in (
            "admin@secret.test", "op1@secret.test", "+56911111111", "Chief",
            "hash-admin1", "hash-op1", "mcp_enabled", "password_hash",
            "email", "phone", "position",
        ):
            assert forbidden not in serialized
        for row in admin_result["users"] + operator_result["users"]:
            assert set(row) <= {"id", "username", "name", "role"}

        # The service itself fails closed without an actor for conversation assignment.
        assert users_service.list_assignable_users(session, domain="conversations", actor=None) == []
        cases_without_actor = users_service.list_assignable_users(session, domain="cases", actor=None)
        assert {user.username for user in cases_without_actor} == {"admin1", "op1", "op2", "tec1"}


def test_users_assignable_cases_domain_filters_query_case_insensitively_and_caps_limit():
    with SessionLocal() as session:
        admin = _user(session, "ana_admin", UserRole.ADMIN, name="Sys Admin")
        operator = _user(session, "oper_ana", UserRole.OPERADOR, name="Other")
        technician = _user(session, "beto", UserRole.TECNICO, name="Ana Beto")
        _user(session, "off_ana", UserRole.TECNICO, active=False, name="Ana Off")
        _user(session, "carlos", UserRole.OPERADOR, name="Carlos")
        session.commit()
        admin_id, operator_id = admin.id, operator.id

    with SessionLocal() as session:
        filtered = execute_tool(
            session, "users.assignable", {"domain": "cases", "query": "ANA"},
            role="admin", owner_id=admin_id,
        )["result"]
        assert [row["username"] for row in filtered["users"]] == ["ana_admin", "beto", "oper_ana"]
        assert [row["role"] for row in filtered["users"]] == ["admin", "tecnico", "operador"]

        limited = execute_tool(
            session, "users.assignable", {"domain": "cases", "limit": 2},
            role="operador", owner_id=operator_id,
        )["result"]
        assert [row["username"] for row in limited["users"]] == ["ana_admin", "beto"]

        with pytest.raises(ToolValidationError):
            execute_tool(
                session, "users.assignable", {"domain": "cases", "role": "admin"},
                role="admin", owner_id=admin_id,
            )


def test_users_assignable_query_escapes_like_wildcards():
    with SessionLocal() as session:
        _user(session, "percent_user", UserRole.OPERADOR)
        _user(session, "percentXuser", UserRole.OPERADOR)
        session.commit()

    with SessionLocal() as session:
        result = execute_tool(
            session, "users.assignable", {"domain": "cases", "query": "percent_"},
            role="admin",
        )["result"]
        assert [row["username"] for row in result["users"]] == ["percent_user"]


# ---------------------------------------------------------------------------
# conversations.get
# ---------------------------------------------------------------------------

def test_conversations_get_returns_version_responsible_and_reply_window():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        operator = _user(session, "op_reply", UserRole.OPERADOR)
        customer = _customer(session, "+56920000001", "Ana Detail")
        recent = _conversation(
            session, customer, state=ConversationState.HUMAN,
            responsible_id=operator.id, version=3, summary="S" * 3000,
        )
        inbound_recent = _message(
            session, recent, direction=MessageDirection.INBOUND, text="hola",
            created_at=now - timedelta(hours=1),
        )
        old = _conversation(
            session, customer, state=ConversationState.HUMAN,
            responsible_id=operator.id, version=1,
        )
        inbound_old = _message(
            session, old, direction=MessageDirection.INBOUND, text="viejo",
            created_at=now - timedelta(hours=25),
        )
        silent = _conversation(session, customer, state=ConversationState.BOT)
        session.commit()
        operator_id, customer_id = operator.id, customer.id
        recent_id, old_id, silent_id = recent.id, old.id, silent.id
        inbound_recent_id, inbound_old_id = inbound_recent.id, inbound_old.id

    with SessionLocal() as session:
        result = execute_tool(
            session, "conversations.get", {"conversation_id": recent_id}, role="admin"
        )["result"]
        assert list(result) == [
            "id", "customer_id", "customer_name", "wa_phone", "state",
            "responsible_id", "version", "summary", "reply_window",
            "last_message_at", "created_at", "closed_at",
        ]
        assert result["customer_id"] == customer_id
        assert result["customer_name"] == "Ana Detail"
        assert result["wa_phone"] == "+56920000001"
        assert result["state"] == "human"
        assert result["responsible_id"] == operator_id
        assert result["version"] == 3
        assert result["summary"] == "S" * 1999 + "…"
        assert result["reply_window"]["open"] is True
        assert result["reply_window"]["latest_inbound_id"] == inbound_recent_id
        assert result["reply_window"]["latest_inbound_at"] is not None
        assert result["reply_window"]["expires_at"] is not None
        serialized = json.dumps(result)
        for internal in ("captured_data", "turn_count", "simulated"):
            assert internal not in serialized

        old_result = execute_tool(
            session, "conversations.get", {"conversation_id": old_id}, role="admin"
        )["result"]
        assert old_result["reply_window"]["open"] is False
        assert old_result["reply_window"]["latest_inbound_id"] == inbound_old_id
        assert old_result["reply_window"]["expires_at"] is not None

        silent_result = execute_tool(
            session, "conversations.get", {"conversation_id": silent_id}, role="admin"
        )["result"]
        assert silent_result["reply_window"] == {
            "open": False,
            "latest_inbound_id": None,
            "latest_inbound_at": None,
            "expires_at": None,
        }

        with pytest.raises(ToolValidationError, match="conversation not found"):
            execute_tool(session, "conversations.get", {"conversation_id": 99_999_999}, role="admin")


# ---------------------------------------------------------------------------
# cases.get
# ---------------------------------------------------------------------------

def test_cases_get_returns_historical_strings_amount_and_dates():
    with SessionLocal() as session:
        customer = _customer(session, "+56920000002", "Caso Cliente")
        responsible = _user(session, "resp", UserRole.OPERADOR)
        case = Case(
            customer_id=customer.id,
            conversation_id=None,
            origin_case_id=None,
            service="Reparación",
            summary="M" * 7000,
            amount=Decimal("123.45"),
            status="escalado",
            priority="alta",
            emergency=True,
            responsible_id=responsible.id,
            evaluation_started_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
            evaluation_started_by="legacy-operator",
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            escalated_at=datetime(2026, 1, 1, 1, tzinfo=timezone.utc),
            notified_at=datetime(2026, 1, 1, 2, tzinfo=timezone.utc),
            acknowledged_at=datetime(2026, 1, 1, 3, tzinfo=timezone.utc),
            ack_by="legacy-ack",
            reminder_count=4,
            bundle={"secret": "must not leak"},
            simulated=True,
        )
        minimal = Case(customer_id=customer.id, service=None)
        session.add_all([case, minimal])
        session.commit()
        case_id, minimal_id = case.id, minimal.id
        customer_id, responsible_id = customer.id, responsible.id

    with SessionLocal() as session:
        result = execute_tool(session, "cases.get", {"case_id": case_id}, role="admin")["result"]
        assert list(result) == [
            "id", "customer_id", "conversation_id", "origin_case_id", "service",
            "summary", "amount", "status", "priority", "emergency", "responsible_id",
            "created_at", "escalated_at", "closed_at", "evaluation_started_at",
            "evaluation_started_by", "archived_at", "notified_at", "acknowledged_at",
            "ack_by", "reminder_count",
        ]
        assert result["customer_id"] == customer_id
        assert result["responsible_id"] == responsible_id
        assert result["evaluation_started_by"] == "legacy-operator"
        assert result["ack_by"] == "legacy-ack"
        assert result["amount"] == 123.45
        assert result["created_at"] == "2026-01-01T00:00:00+00:00"
        assert result["escalated_at"] == "2026-01-01T01:00:00+00:00"
        assert result["evaluation_started_at"] == "2026-01-02T00:00:00+00:00"
        assert result["notified_at"] == "2026-01-01T02:00:00+00:00"
        assert result["acknowledged_at"] == "2026-01-01T03:00:00+00:00"
        assert result["summary"] == "M" * 5999 + "…"
        assert result["emergency"] is True
        assert result["reminder_count"] == 4
        serialized = json.dumps(result)
        for internal in ("bundle", "must not leak", "simulated"):
            assert internal not in serialized

        minimal_result = execute_tool(
            session, "cases.get", {"case_id": minimal_id}, role="admin"
        )["result"]
        assert minimal_result["evaluation_started_by"] is None
        assert minimal_result["ack_by"] is None
        assert minimal_result["amount"] is None

        with pytest.raises(ToolValidationError, match="case not found"):
            execute_tool(session, "cases.get", {"case_id": 99_999_999}, role="admin")


# ---------------------------------------------------------------------------
# conversations.failed_messages
# ---------------------------------------------------------------------------

def test_failed_messages_lists_only_currently_failed_outbound_and_distinguishes_retryable():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session, "+56930000001", "Fallas")
        human = _conversation(session, customer, state=ConversationState.HUMAN)
        bot = _conversation(session, customer, state=ConversationState.BOT)
        old_conv = _conversation(session, customer, state=ConversationState.HUMAN)
        _message(
            session, human, direction=MessageDirection.INBOUND, text="reciente",
            created_at=now - timedelta(hours=1),
        )
        _message(
            session, bot, direction=MessageDirection.INBOUND, text="reciente bot",
            created_at=now - timedelta(hours=1),
        )
        _message(
            session, old_conv, direction=MessageDirection.INBOUND, text="viejo",
            created_at=now - timedelta(hours=25),
        )
        attempt_at = now - timedelta(minutes=10)
        fail_text = _message(
            session, human, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="Fallo texto", delivery_status=DeliveryStatus.FAILED, delivery_error="timeout",
            delivery_attempts=2, last_attempt_at=attempt_at,
            created_at=now - timedelta(hours=2),
            recipient_phone=human.wa_phone,
        )
        fallback = _message(
            session, human, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="Fallback", delivery_status=DeliveryStatus.FAILED, delivery_error=None,
            delivery_attempts=1, last_attempt_at=None,
            created_at=now - timedelta(minutes=20),
            recipient_phone=human.wa_phone,
        )
        image = _message(
            session, human, direction=MessageDirection.OUTBOUND, msg_type=MessageType.IMAGE,
            text=None, delivery_status=DeliveryStatus.FAILED, delivery_error="media",
            delivery_attempts=1, last_attempt_at=now - timedelta(minutes=30),
            created_at=now - timedelta(hours=3),
        )
        bot_fail = _message(
            session, bot, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="bot fail", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(minutes=40), created_at=now - timedelta(hours=4),
        )
        old_fail = _message(
            session, old_conv, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="old fail", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(minutes=50), created_at=now - timedelta(hours=5),
        )
        unknown = _message(
            session, human, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="unknown", delivery_status=DeliveryStatus.UNKNOWN,
            last_attempt_at=now - timedelta(minutes=60), created_at=now - timedelta(hours=6),
        )
        pending = _message(
            session, human, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="pending", delivery_status=DeliveryStatus.PENDING,
            last_attempt_at=now - timedelta(minutes=70), created_at=now - timedelta(hours=7),
        )
        inbound_failed = _message(
            session, human, direction=MessageDirection.INBOUND, msg_type=MessageType.TEXT,
            text="inbound", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(minutes=80), created_at=now - timedelta(hours=8),
        )
        session.commit()
        customer_id, human_id = customer.id, human.id
        fail_text_id, fallback_id, image_id = fail_text.id, fallback.id, image.id
        bot_fail_id, old_fail_id = bot_fail.id, old_fail.id
        excluded_ids = {unknown.id, pending.id, inbound_failed.id}

    with SessionLocal() as session:
        result = execute_tool(
            session, "conversations.failed_messages", {}, role="admin"
        )["result"]
        assert result["timezone"] == "America/Santiago"
        assert result["fields"] == [
            "id", "conversation_id", "customer_id", "msg_type", "text",
            "delivery_status", "delivery_error", "delivery_attempts",
            "attempt_at", "retryable",
        ]
        assert result["has_more"] is False
        rows_by_id = {row[0]: row for row in result["rows"]}
        assert set(rows_by_id) == {fail_text_id, fallback_id, image_id, bot_fail_id, old_fail_id}
        assert not excluded_ids & set(rows_by_id)
        assert [row[0] for row in result["rows"]] == [
            fail_text_id, fallback_id, image_id, bot_fail_id, old_fail_id,
        ]
        assert rows_by_id[fail_text_id] == [
            fail_text_id, human_id, customer_id, "text", "Fallo texto", "failed",
            "timeout", 2, _minute_stamp(attempt_at), True,
        ]
        assert rows_by_id[fallback_id][8] == _minute_stamp(now - timedelta(minutes=20))
        assert rows_by_id[fail_text_id][9] is True
        assert rows_by_id[fallback_id][9] is True
        assert rows_by_id[image_id][9] is False
        assert rows_by_id[bot_fail_id][9] is False
        assert rows_by_id[old_fail_id][9] is False


def test_failed_messages_date_range_uses_local_calendar_days_across_dst():
    with SessionLocal() as session:
        customer = _customer(session, "+56940000001", "DST")
        conversation = _conversation(session, customer, state=ConversationState.HUMAN)
        before_day = datetime(2026, 9, 6, 3, 59, tzinfo=timezone.utc)
        after_day = datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)
        msg_before = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="local 5", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=before_day, created_at=before_day,
        )
        msg_after = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="local 6", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=after_day, created_at=after_day,
        )
        session.commit()
        before_id, after_id = msg_before.id, msg_after.id

    with SessionLocal() as session:
        result = execute_tool(
            session, "conversations.failed_messages",
            {"date_from": "2026-09-06", "date_to": "2026-09-06"},
            role="admin",
        )["result"]
        assert result["timezone"] == "America/Santiago"
        assert [row[0] for row in result["rows"]] == [after_id]

        previous_day = execute_tool(
            session, "conversations.failed_messages",
            {"date_from": "2026-09-05", "date_to": "2026-09-05"},
            role="admin",
        )["result"]
        assert [row[0] for row in previous_day["rows"]] == [before_id]


def test_failed_messages_date_range_handles_fall_back_dst_day():
    with SessionLocal() as session:
        customer = _customer(session, "+56940000002", "DST back")
        conversation = _conversation(session, customer, state=ConversationState.HUMAN)
        # 2026-04-05 00:00 in America/Santiago happens twice (UTC-3 then UTC-4).
        before_day = datetime(2026, 4, 5, 3, 30, tzinfo=timezone.utc)
        first_after_local_midnight = datetime(2026, 4, 5, 4, 0, tzinfo=timezone.utc)
        msg_before = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="local 4", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=before_day, created_at=before_day,
        )
        msg_after = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="local 5", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=first_after_local_midnight, created_at=first_after_local_midnight,
        )
        session.commit()
        before_id, after_id = msg_before.id, msg_after.id

    with SessionLocal() as session:
        april_fifth = execute_tool(
            session, "conversations.failed_messages",
            {"date_from": "2026-04-05", "date_to": "2026-04-05"},
            role="admin",
        )["result"]
        assert [row[0] for row in april_fifth["rows"]] == [after_id]

        april_fourth = execute_tool(
            session, "conversations.failed_messages",
            {"date_from": "2026-04-04", "date_to": "2026-04-04"},
            role="admin",
        )["result"]
        assert [row[0] for row in april_fourth["rows"]] == [before_id]


def test_failed_messages_rejects_max_date_to_on_assistant_and_mcp_paths():
    with SessionLocal() as session:
        admin = _user(session, "maxdate_admin", UserRole.ADMIN)
        session.commit()
        admin_id = admin.id

    with SessionLocal() as session:
        with pytest.raises(ToolValidationError, match="invalid arguments for conversations.failed_messages"):
            execute_tool(
                session,
                "conversations.failed_messages",
                {"date_to": "9999-12-31"},
                role="admin",
                owner_id=admin_id,
            )
        with pytest.raises(ToolValidationError, match="invalid arguments for conversations.failed_messages"):
            call_tool(
                session,
                "conversations.failed_messages",
                {"date_to": "9999-12-31"},
                owner_id=admin_id,
                role="admin",
            )


def test_failed_messages_accepts_date_to_boundary_with_business_timezone():
    with SessionLocal() as session:
        result = execute_tool(
            session,
            "conversations.failed_messages",
            {"date_to": "9999-12-30"},
            role="admin",
        )
        assert result["status"] == "completed"
        assert result["result"]["timezone"] == "America/Santiago"
        assert result["result"]["rows"] == []
        assert result["result"]["has_more"] is False


def test_failed_messages_since_hours_uses_last_attempt_at_with_created_at_fallback():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = _customer(session, "+56950000001", "Ventana")
        conversation = _conversation(session, customer, state=ConversationState.HUMAN)
        recent = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="reciente", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=1), created_at=now - timedelta(hours=10),
        )
        fallback_recent = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="fallback", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=None, created_at=now - timedelta(hours=2),
        )
        stale_attempt = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="stale", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=48), created_at=now - timedelta(hours=1),
        )
        old = _message(
            session, conversation, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="old", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=None, created_at=now - timedelta(hours=48),
        )
        session.commit()
        recent_id, fallback_id = recent.id, fallback_recent.id
        stale_id, old_id = stale_attempt.id, old.id

    with SessionLocal() as session:
        result = execute_tool(
            session, "conversations.failed_messages", {"since_hours": 24}, role="admin"
        )["result"]
        assert {row[0] for row in result["rows"]} == {recent_id, fallback_id}
        assert stale_id not in {row[0] for row in result["rows"]}
        assert old_id not in {row[0] for row in result["rows"]}


def test_failed_messages_filters_by_conversation_and_customer_and_marks_has_more():
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer_one = _customer(session, "+56960000001", "Uno")
        customer_two = _customer(session, "+56960000002", "Dos")
        conv_one = _conversation(session, customer_one, state=ConversationState.HUMAN)
        conv_two = _conversation(session, customer_two, state=ConversationState.HUMAN)
        msg_one = _message(
            session, conv_one, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="uno", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=1), created_at=now - timedelta(hours=1),
        )
        msg_two = _message(
            session, conv_one, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="dos", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=2), created_at=now - timedelta(hours=2),
        )
        msg_three = _message(
            session, conv_one, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="tres", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=3), created_at=now - timedelta(hours=3),
        )
        msg_other = _message(
            session, conv_two, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
            text="otro", delivery_status=DeliveryStatus.FAILED,
            last_attempt_at=now - timedelta(hours=4), created_at=now - timedelta(hours=4),
        )
        session.commit()
        customer_one_id, customer_two_id = customer_one.id, customer_two.id
        conv_one_id, conv_two_id = conv_one.id, conv_two.id
        msg_one_id, msg_two_id, msg_three_id = msg_one.id, msg_two.id, msg_three.id
        msg_other_id = msg_other.id

    with SessionLocal() as session:
        by_conversation = execute_tool(
            session, "conversations.failed_messages",
            {"conversation_id": conv_one_id, "limit": 2},
            role="admin",
        )["result"]
        assert by_conversation["has_more"] is True
        assert [row[0] for row in by_conversation["rows"]] == [msg_one_id, msg_two_id]

        complete_page = execute_tool(
            session, "conversations.failed_messages",
            {"conversation_id": conv_one_id, "limit": 3},
            role="admin",
        )["result"]
        assert complete_page["has_more"] is False
        assert [row[0] for row in complete_page["rows"]] == [msg_one_id, msg_two_id, msg_three_id]

        by_customer = execute_tool(
            session, "conversations.failed_messages",
            {"customer_id": customer_one_id, "limit": 10},
            role="admin",
        )["result"]
        assert [row[0] for row in by_customer["rows"]] == [msg_one_id, msg_two_id, msg_three_id]

        other_conversation = execute_tool(
            session, "conversations.failed_messages",
            {"conversation_id": conv_two_id},
            role="admin",
        )["result"]
        assert [row[0] for row in other_conversation["rows"]] == [msg_other_id]

        other_customer = execute_tool(
            session, "conversations.failed_messages",
            {"customer_id": customer_two_id},
            role="admin",
        )["result"]
        assert [row[0] for row in other_customer["rows"]] == [msg_other_id]
