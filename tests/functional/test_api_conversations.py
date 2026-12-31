"""Panel JSON API conversations (B3/T3.1; PDW-API, PDW-API-3, PDW-AUTH-1, D1, D4).

The JSON surface reads one conversation + its messages in chronological
order with linked `media_url` files rendered as plain URLs (PDW-TST-3
pattern — the SPA renders media as links, same as the Jinja thread). No new
business logic; no ORM leak (dicts, snake_case service keys, ISO-8601
datetimes). Error shape contract (PDW-API-3): every 404 is JSON
{"detail": "..."}, never an HTML page. Auth is the JSON-401 dependency (D4):
unauthenticated calls get 401, never a 302 (PDW-AUTH-1). No CORS (D1).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

from fastapi import HTTPException
from sqlalchemy import select

from app.db import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    AuditLog,
    Conversation,
    ConversationState,
    Customer,
    Case,
    DeliveryStatus,
    Message,
    MessageDirection,
    MessageType,
    User,
    UserRole,
)
from app.services.conversations import change_state


def _seed_conversation(
    *,
    phone: str = "+56911112222",
    name: str = "Ana Martínez",
    state: ConversationState = ConversationState.HUMAN,
) -> tuple[int, int]:
    """Create a customer + one conversation with 3 messages (1 with media)."""
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name=name)
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=phone, state=state, summary="needs visita"
        )
        session.add(conversation)
        session.flush()
        # Chronological: inbound text, outbound text, inbound image with media_url.
        session.add_all(
            [
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text="hola, mi calefont no enciende",
                ),
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.OUTBOUND,
                    msg_type=MessageType.TEXT,
                    text="te ayudo con eso",
                ),
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.IMAGE,
                    media_url="https://example.com/media/photo.jpg",
                    text="foto de la instalación",
                ),
            ]
        )
        session.commit()
        return customer.id, conversation.id


def _login(client, username: str = "oper", password: str = "oper-pass") -> None:
    resp = client.post(
        "/panel/api/login",
        json={"username": username, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 200, f"api login must succeed: {resp.status_code} {resp.text}"


# ---------------------------------------------------------------------------
# PDW-AUTH-1 — unauthenticated: 401 JSON, no redirect
# ---------------------------------------------------------------------------


def test_conversation_endpoint_requires_login_401_json(client):
    """No session -> GET /conversations/{id} answers 401 JSON, never a 302."""
    resp = client.get("/panel/api/conversations/1", follow_redirects=False)

    assert resp.status_code == 401
    assert "location" not in resp.headers, "must not redirect (PDW-AUTH-1)"
    assert resp.headers["content-type"].startswith("application/json"), (
        "error must be JSON (PDW-API-3)"
    )
    assert resp.json() == {"detail": "unauthorized"}
    assert "access-control-allow-origin" not in resp.headers, "no CORS (D1)"


def test_conversations_list_requires_login_401_json(client):
    """No session -> GET /conversations answers 401 JSON, never a 302."""
    resp = client.get("/panel/api/conversations", follow_redirects=False)

    assert resp.status_code == 401
    assert "location" not in resp.headers
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "unauthorized"}


def test_active_conversations_requires_login_401_json(client):
    """The active summary keeps the panel JSON authentication contract."""
    resp = client.get("/panel/api/conversations/active", follow_redirects=False)

    assert resp.status_code == 401
    assert "location" not in resp.headers
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "unauthorized"}


def test_active_conversations_joins_customer_and_filters_recent_open_rows(client, make_user):
    """Active rows include customer names and exclude closed, stale, and null recency."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customers = [
            Customer(phone_e164="+56950000001", name="Newest Customer"),
            Customer(phone_e164="+56950000002", name="Tie Later ID"),
            Customer(phone_e164="+56950000003", name=None),
            Customer(phone_e164="+56950000004", name="Closed Customer"),
            Customer(phone_e164="+56950000005", name="Stale Customer"),
            Customer(phone_e164="+56950000006", name="Null Recency"),
        ]
        session.add_all(customers)
        session.flush()
        rows = [
            Conversation(customer_id=customers[0].id, wa_phone=customers[0].phone_e164,
                         state=ConversationState.BOT, last_message_at=now),
            Conversation(customer_id=customers[1].id, wa_phone=customers[1].phone_e164,
                         state=ConversationState.HUMAN, last_message_at=now - timedelta(hours=1)),
            Conversation(customer_id=customers[2].id, wa_phone=customers[2].phone_e164,
                         state=ConversationState.BOT, last_message_at=now - timedelta(hours=2)),
            Conversation(customer_id=customers[3].id, wa_phone=customers[3].phone_e164,
                         state=ConversationState.CLOSED, last_message_at=now),
            Conversation(customer_id=customers[4].id, wa_phone=customers[4].phone_e164,
                         state=ConversationState.HUMAN, last_message_at=now - timedelta(hours=25)),
            Conversation(customer_id=customers[5].id, wa_phone=customers[5].phone_e164,
                         state=ConversationState.BOT),
        ]
        session.add_all(rows)
        session.flush()
        # Same timestamp proves the secondary id DESC ordering.
        rows[1].last_message_at = rows[0].last_message_at
        expected = [rows[1].id, rows[0].id, rows[2].id]
        session.commit()

    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/conversations/active", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"conversations"}
    assert [row["id"] for row in body["conversations"]] == expected
    assert [row["customer_name"] for row in body["conversations"]] == [
        "Tie Later ID", "Newest Customer", None
    ]
    assert [row["state"] for row in body["conversations"]] == ["human", "bot", "bot"]
    assert all(set(row) == {"id", "customer_name", "state", "last_message_at"}
               for row in body["conversations"])
    assert all(datetime.fromisoformat(row["last_message_at"]) <= now
               for row in body["conversations"])


# ---------------------------------------------------------------------------
# PDW-API — GET /conversations/{id}: conversation + chronological messages
# ---------------------------------------------------------------------------


def test_conversations_list_returns_serialized_rows_in_activity_order(client, make_user):
    """List is envelope-shaped, read-only, and ordered with nulls last."""
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56944445555", name="Sofía Rojas")
        session.add(customer)
        session.flush()
        rows = [
            Conversation(
                customer_id=customer.id,
                wa_phone=customer.phone_e164,
                last_message_at=datetime(2026, 8, 24, 12, tzinfo=timezone.utc),
            ),
            Conversation(
                customer_id=customer.id,
                wa_phone=customer.phone_e164,
                last_message_at=datetime(2026, 8, 24, 12, tzinfo=timezone.utc),
            ),
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164),
            Conversation(
                customer_id=customer.id,
                wa_phone=customer.phone_e164,
                last_message_at=datetime(2026, 8, 24, 13, tzinfo=timezone.utc),
            ),
        ]
        session.add_all(rows)
        session.flush()
        expected_ids = [rows[3].id, rows[1].id, rows[0].id, rows[2].id]
        session.commit()

    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/conversations", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"items", "total", "offset", "limit", "counts", "conversations"}
    assert body["total"] == 4
    assert body["offset"] == 0
    assert body["limit"] >= 4
    assert [row["id"] for row in body["items"]] == expected_ids
    assert body["conversations"] == body["items"]
    assert all(
        set(row)
        == {
            "id",
            "customer_id",
            "wa_phone",
            "state",
            "summary",
            "latest_inbound_at",
            "reply_window_open",
            "delivery_summary",
            "last_message_at",
            "created_at",
            "closed_at",
            "responsible_id",
            "version",
            "customer",
            "case",
            "case_id",
            "emergency",
            "acknowledged_at",
            "case_status",
            "case_priority",
            "captured_data",
        }
        for row in body["items"]
    )
    assert body["items"][-1]["last_message_at"] is None
    assert all("latest_inbound_at" in row and "reply_window_open" in row for row in body["items"])
    assert all(row["latest_inbound_at"] is None and row["reply_window_open"] is False for row in body["items"])
    assert all(
        row["delivery_summary"] == {status.value: 0 for status in DeliveryStatus}
        for row in body["items"]
    )


def test_conversations_list_searches_paginates_and_selects_ranked_case(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977770000", name="Searchable Client")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=customer.phone_e164,
            summary="needs emergency visit",
            last_message_at=datetime(2026, 8, 24, 12, tzinfo=timezone.utc),
        )
        session.add(conversation)
        session.flush()
        session.add_all([
            Case(conversation_id=conversation.id, customer_id=customer.id, status="pendiente", priority="low", created_at=datetime(2026, 8, 24, 10, tzinfo=timezone.utc)),
            Case(conversation_id=conversation.id, customer_id=customer.id, status="escalado", priority="high", emergency=True, created_at=datetime(2026, 8, 24, 11, tzinfo=timezone.utc)),
        ])
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get("/panel/api/conversations?q=Searchable&limit=1&offset=0")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    row = body["items"][0]
    assert row["customer"]["name"] == "Searchable Client"
    assert row["case"]["priority"] == "high"
    assert row["case_id"] == row["case"]["id"]
    assert row["emergency"] is True
    assert row["case_status"] == "escalado"


def test_conversations_queue_does_not_assign_manual_case(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977770001", name="Manual Case Client")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164
        )
        manual_case = Case(
            conversation_id=None,
            customer_id=customer.id,
            status="pendiente",
            emergency=True,
        )
        session.add_all([conversation, manual_case])
        session.commit()
        manual_case_id = manual_case.id

    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get("/panel/api/conversations")

    assert response.status_code == 200
    rows = response.json()["items"]
    assert rows
    assert all(row["case_id"] != manual_case_id for row in rows)
    assert all(row["case"]["id"] != manual_case_id for row in rows if row["case"])


def test_conversation_detail_uses_same_selected_case_and_captured_data(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56966660000", name="Detail Client")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, captured_data={"size": "large"})
        session.add(conversation)
        session.flush()
        selected = Case(conversation_id=conversation.id, customer_id=customer.id, status="pendiente", emergency=True, acknowledged_at=None)
        session.add(selected)
        session.commit()
        conversation_id = conversation.id
        selected_id = selected.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/conversations/{conversation_id}")

    assert response.status_code == 200
    body = response.json()
    row = body["conversation"]
    assert row["case_id"] == selected_id
    assert row["case"]["id"] == selected_id
    # R1-001: while the emergency stays pending the detail is locked and the
    # captured data is withheld; it returns once the team acknowledges.
    assert body["content_locked"] is True
    assert row["captured_data"] is None
    assert client.post(f"/panel/api/cases/{selected_id}/ack").status_code == 200
    unlocked = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert unlocked["content_locked"] is False
    assert unlocked["conversation"]["captured_data"] == {"size": "large"}


def test_conversation_detail_locks_content_and_orders_pending_emergencies(
    client, make_user
):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56966660001", name="Multi Emergencia")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, captured_data={"ok": True}
        )
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="socorro",
            )
        )
        older = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        later = datetime(2026, 1, 1, 11, tzinfo=timezone.utc)
        pending_late = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status="abierto",
            emergency=True,
            summary="Gas",
            service="calefont",
            escalated_at=later,
            created_at=older,
        )
        pending_early = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status="pendiente",
            emergency=True,
            summary="Incendio",
            service="caldera",
            escalated_at=older,
            created_at=older,
        )
        pending_no_time = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status=None,
            emergency=True,
            summary="Humo",
            service="calefont",
            escalated_at=None,
            created_at=later,
        )
        session.add_all(
            [
                pending_late,
                pending_early,
                pending_no_time,
                Case(
                    conversation_id=conversation.id,
                    customer_id=customer.id,
                    status="abierto",
                    emergency=True,
                    escalated_at=older,
                    acknowledged_at=older,
                    ack_by="oper",
                ),
                Case(
                    conversation_id=conversation.id,
                    customer_id=customer.id,
                    status="cerrado",
                    emergency=True,
                    escalated_at=older,
                ),
                Case(
                    conversation_id=conversation.id,
                    customer_id=customer.id,
                    status="escalado",
                    emergency=False,
                    escalated_at=older,
                ),
            ]
        )
        session.commit()
        conversation_id = conversation.id
        expected_ids = [pending_early.id, pending_late.id, pending_no_time.id]
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/conversations/{conversation_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["content_locked"] is True
    assert body["messages"] == []
    assert body["messages_total"] == 0
    assert [item["id"] for item in body["pending_emergencies"]] == expected_ids
    assert all(
        set(item) == {"id", "summary", "service", "escalated_at", "created_at"}
        for item in body["pending_emergencies"]
    )
    assert body["pending_emergencies"][0]["summary"] == "Incendio"
    assert body["pending_emergencies"][1]["service"] == "calefont"
    assert body["pending_emergencies"][2]["escalated_at"] is None


def test_multiple_pending_emergencies_require_separate_acknowledgements(
    client, make_user
):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56966660002", name="Dos Emergencias")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="ayuda",
            )
        )
        first = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status="abierto",
            emergency=True,
            summary="Primera",
        )
        second = Case(
            conversation_id=conversation.id,
            customer_id=customer.id,
            status="abierto",
            emergency=True,
            summary="Segunda",
        )
        session.add_all([first, second])
        session.commit()
        conversation_id = conversation.id
        first_id, second_id = first.id, second.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    one = client.post(f"/panel/api/cases/{first_id}/ack")
    assert one.status_code == 200 and one.json()["acknowledged"] is True
    detail = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert detail["content_locked"] is True
    assert detail["messages"] == []
    assert [item["id"] for item in detail["pending_emergencies"]] == [second_id]

    two = client.post(f"/panel/api/cases/{second_id}/ack")
    assert two.status_code == 200 and two.json()["acknowledged"] is True
    unlocked = client.get(f"/panel/api/conversations/{conversation_id}").json()
    assert unlocked["content_locked"] is False
    assert unlocked["pending_emergencies"] == []
    assert unlocked["messages_total"] == 1
    assert [message["text"] for message in unlocked["messages"]] == ["ayuda"]


def test_conversation_emergency_queue_filter_and_count_require_pending_emergency(
    client, make_user
):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56966660003", name="Cola Urgencias")
        session.add(customer)
        session.flush()
        pending_conv = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, last_message_at=now
        )
        closed_conv = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, last_message_at=now
        )
        handoff_conv = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, last_message_at=now
        )
        legacy_conv = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, last_message_at=now
        )
        ranked_conv = Conversation(
            customer_id=customer.id, wa_phone=customer.phone_e164, last_message_at=now
        )
        session.add_all(
            [pending_conv, closed_conv, handoff_conv, legacy_conv, ranked_conv]
        )
        session.flush()
        session.add_all(
            [
                Case(
                    conversation_id=pending_conv.id,
                    customer_id=customer.id,
                    status="abierto",
                    emergency=True,
                ),
                Case(
                    conversation_id=closed_conv.id,
                    customer_id=customer.id,
                    status="cerrado",
                    emergency=True,
                ),
                Case(
                    conversation_id=handoff_conv.id,
                    customer_id=customer.id,
                    status="escalado",
                    emergency=False,
                    escalated_at=now,
                ),
                Case(
                    conversation_id=legacy_conv.id,
                    customer_id=customer.id,
                    status="abierto",
                    emergency=True,
                    acknowledged_at=now,
                    ack_by="customer_reply",
                ),
                Case(
                    conversation_id=ranked_conv.id,
                    customer_id=customer.id,
                    status="cerrado",
                    emergency=True,
                    created_at=now,
                ),
                Case(
                    conversation_id=ranked_conv.id,
                    customer_id=customer.id,
                    status="abierto",
                    emergency=True,
                    created_at=now - timedelta(hours=1),
                ),
            ]
        )
        session.commit()
        pending_conv_id = pending_conv.id
        ranked_conv_id = ranked_conv.id
        ranked_case_id = session.scalar(
            select(Case.id).where(
                Case.conversation_id == ranked_conv.id, Case.status == "abierto"
            )
        )
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get("/panel/api/conversations?emergency=true")

    assert response.status_code == 200
    body = response.json()
    assert {row["id"] for row in body["items"]} == {pending_conv_id, ranked_conv_id}
    assert body["counts"]["emergency"] == 2
    ranked = next(row for row in body["items"] if row["id"] == ranked_conv_id)
    assert ranked["case_id"] == ranked_case_id
    assert ranked["case"]["status"] == "abierto"
    all_rows = client.get("/panel/api/conversations").json()
    assert all_rows["counts"]["emergency"] == 2


def test_conversation_returns_metadata_and_messages_chronological(client, make_user):
    _, conversation_id = _seed_conversation()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/conversations/{conversation_id}", follow_redirects=False)

    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {
        "conversation",
        "messages",
        "messages_total",
        "pending_emergencies",
        "content_locked",
    }
    assert body["pending_emergencies"] == []
    assert body["content_locked"] is False
    # conversation metadata: snake_case service keys, ISO-8601, no ORM leak
    conversation = body["conversation"]
    assert conversation["id"] == conversation_id
    assert conversation["state"] == "human"
    assert conversation["summary"] == "needs visita"
    assert conversation["customer_id"] is not None
    assert conversation["responsible_id"] is None
    assert conversation["version"] == 0
    assert conversation["latest_inbound_at"] is not None
    assert conversation["reply_window_open"] is True
    datetime.fromisoformat(conversation["created_at"])  # ISO-8601 parseable
    # messages: chronological (created_at then id), media_url as plain URL
    messages = body["messages"]
    assert len(messages) == 3
    assert [m["text"] for m in messages] == [
        "hola, mi calefont no enciende",
        "te ayudo con eso",
        "foto de la instalación",
    ]
    assert messages[0]["direction"] == "inbound"
    assert messages[0]["msg_type"] == "text"
    assert messages[0]["author_id"] is None
    assert messages[0]["request_id"] is None
    assert messages[0]["delivery_status"] is None
    assert messages[0]["delivery_attempts"] == 0
    assert messages[0]["delivery_error"] is None
    assert [m["created_at"] for m in messages] == sorted(m["created_at"] for m in messages)
    # media link renders as a URL on the message that carries it (PDW-TST-3 pattern)
    media_message = messages[2]
    assert media_message["media_url"] == "https://example.com/media/photo.jpg"
    assert media_message["msg_type"] == "image"


def test_conversation_limits_to_latest_messages_and_reports_total(client, make_user):
    _, conversation_id = _seed_conversation()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        session.add_all(
            [
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text=f"extra {index}",
                )
                for index in range(2)
            ]
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    limited = client.get(
        f"/panel/api/conversations/{conversation_id}", params={"messages_limit": 2}
    )
    full = client.get(f"/panel/api/conversations/{conversation_id}")

    assert limited.status_code == 200
    body = limited.json()
    assert [message["text"] for message in body["messages"]] == ["extra 0", "extra 1"]
    assert body["messages_total"] == 5
    assert len(full.json()["messages"]) == 5


def test_conversation_reply_window_is_closed_without_recent_customer_message(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56988889999")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone=customer.phone_e164)
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="old",
                created_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            )
        )
        conversation_id = conversation.id
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/conversations/{conversation_id}")

    assert response.status_code == 200
    assert response.json()["conversation"]["reply_window_open"] is False
    assert response.json()["conversation"]["latest_inbound_at"].startswith("2020-01-01")


def test_conversation_serializes_authoritative_delivery_summary(client, make_user):
    _, conversation_id = _seed_conversation()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        session.add_all(
            [
                Message(
                    conversation_id=conversation.id,
                    direction=MessageDirection.OUTBOUND,
                    msg_type=MessageType.TEXT,
                    text=status.value,
                    delivery_status=status,
                )
                for status in (DeliveryStatus.PENDING, DeliveryStatus.FAILED, DeliveryStatus.FAILED)
            ]
        )
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.get(f"/panel/api/conversations/{conversation_id}")

    assert response.status_code == 200
    assert response.json()["conversation"]["delivery_summary"] == {
        "pending": 1,
        "sending": 0,
        "sent": 0,
        "failed": 2,
        "unknown": 0,
    }


def test_conversation_messages_keep_order_by_id_when_timestamps_tie(client, make_user):
    """Two messages in the same second still render in insertion order (id asc)."""
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56922223333", name="Pedro Soto")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone="+56922223333")
        session.add(conversation)
        session.flush()
        # Same created_at slice written in reverse message order intentionally.
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.OUTBOUND,
                msg_type=MessageType.TEXT,
                text="reviso con mi colega",
            )
        )
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="mensaje primero en id",
            )
        )
        conversation_id = conversation.id
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/conversations/{conversation_id}", follow_redirects=False)

    assert resp.status_code == 200
    texts = [m["text"] for m in resp.json()["messages"]]
    assert texts == ["reviso con mi colega", "mensaje primero en id"]


def test_conversation_no_messages_returns_empty_list(client, make_user):
    """A conversation with zero messages still answers 200 with an empty list."""
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56933334444", name="Lucía Pérez")
        session.add(customer)
        session.flush()
        conversation = Conversation(customer_id=customer.id, wa_phone="+56933334444")
        session.add(conversation)
        session.flush()
        conversation_id = conversation.id
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get(f"/panel/api/conversations/{conversation_id}", follow_redirects=False)

    assert resp.status_code == 200
    assert resp.json()["messages"] == []
    assert resp.json()["conversation"]["id"] == conversation_id


def test_conversation_missing_returns_404_json(client, make_user):
    """Missing conversation -> 404 {"detail":"conversation not found"} (PDW-API-3)."""
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    resp = client.get("/panel/api/conversations/999999", follow_redirects=False)

    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"detail": "conversation not found"}


def test_state_commands_require_json_auth_and_reject_stale_requests(client, make_user):
    """Commands use JSON 401 and optimistic version conflicts without mutation."""
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "take-1"},
    )
    assert response.status_code == 401
    assert response.json() == {"detail": "unauthorized"}

    make_user("oper", "oper-pass", role="operador")
    _login(client)
    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "take-1"},
    )
    assert response.status_code == 200
    assert response.json()["conversation"]["state"] == "human"
    assert response.json()["conversation"]["responsible_id"] is not None
    assert response.json()["conversation"]["version"] == 1

    stale = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "closed", "expected_version": 0, "request_id": "close-stale"},
    )
    assert stale.status_code == 409
    assert stale.json() == {"detail": "conversation version conflict"}

    with SessionLocal() as session:
        row = session.get(Conversation, conversation_id)
        assert row.state == ConversationState.HUMAN
        assert row.version == 1
        audit = session.scalar(
            select(AuditLog).where(AuditLog.action == "conversation.state_rejected")
        )
        assert audit is not None
        assert audit.after["request_id"] == "close-stale"


def test_state_command_duplicate_is_idempotent_and_payload_mismatch_conflicts(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    payload = {"state": "human", "expected_version": 0, "request_id": "same-key"}
    first = client.post(f"/panel/api/conversations/{conversation_id}/state", json=payload)
    duplicate = client.post(f"/panel/api/conversations/{conversation_id}/state", json=payload)
    assert first.status_code == duplicate.status_code == 200
    assert duplicate.json() == first.json()

    mismatch = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "closed", "expected_version": 1, "request_id": "same-key"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json() == {"detail": "request_id already used for another command"}


def test_state_commands_follow_legal_return_and_close_transitions(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)

    take = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "take"},
    )
    returned = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "bot", "expected_version": 1, "request_id": "return"},
    )
    closed = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 2, "request_id": "take-again"},
    )
    closed = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "closed", "expected_version": 3, "request_id": "close"},
    )
    assert take.json()["conversation"]["responsible_id"] == operator_id
    assert returned.json()["conversation"]["state"] == "bot"
    assert returned.json()["conversation"]["responsible_id"] is None
    assert closed.status_code == 200
    assert closed.json()["conversation"]["state"] == "closed"


def test_assignment_enforces_owner_rules_and_audits_denials(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.HUMAN)
    operator_id = make_user("oper", "oper-pass", role="operador")
    other_id = make_user("other", "other-pass", role="operador")
    _login(client)

    forbidden = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={"responsible_id": other_id, "expected_version": 0, "request_id": "assign-other"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json() == {"detail": "operators may assign only themselves"}

    taken = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={"responsible_id": operator_id, "expected_version": 0, "request_id": "assign-self"},
    )
    assert taken.status_code == 200
    assert taken.json()["conversation"]["responsible_id"] == operator_id

    with SessionLocal() as session:
        inactive = session.get(User, other_id)
        inactive.active = False
        session.commit()
    make_user("admin", "admin-pass", role="admin")
    _login(client, "admin", "admin-pass")
    invalid = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={"responsible_id": other_id, "expected_version": 1, "request_id": "inactive"},
    )
    assert invalid.status_code == 422
    body = invalid.json()
    # D-5/U0: legacy detail string unchanged; U4 adds the additive error channel.
    assert body["detail"] == "assignment target must be an active operator"
    assert body["error"]["code"] == "INELIGIBLE_RESPONSIBLE"


def test_list_supports_state_and_assignee_filters(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977778888")
        session.add(customer)
        session.flush()
        rows = [
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.BOT),
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.HUMAN),
        ]
        session.add_all(rows)
        session.flush()
        operator = User(username="filter-oper", password_hash="unused", role="operador")
        session.add(operator)
        session.flush()
        rows[1].responsible_id = operator.id
        session.commit()
        human_id, operator_id = rows[1].id, operator.id
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    state = client.get("/panel/api/conversations?state=human")
    assignee = client.get(f"/panel/api/conversations?responsible_id={operator_id}")
    assert [row["id"] for row in state.json()["conversations"]] == [human_id]
    assert [row["id"] for row in assignee.json()["conversations"]] == [human_id]


def test_conversation_queue_filters_and_counts_are_tab_independent(client, make_user):
    with SessionLocal() as session:
        customer = Customer(phone_e164="+56977778889", name="Queue Filters")
        session.add(customer)
        session.flush()
        rows = [
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.BOT),
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.HUMAN),
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.CLOSED),
            Conversation(customer_id=customer.id, wa_phone=customer.phone_e164, state=ConversationState.BOT),
        ]
        session.add_all(rows)
        session.flush()
        session.add_all([
            Case(conversation_id=rows[0].id, customer_id=customer.id, status="escalado", emergency=True, acknowledged_at=None),
            Case(conversation_id=rows[1].id, customer_id=customer.id, status="pendiente", emergency=True, acknowledged_at=datetime.now(timezone.utc)),
            Case(conversation_id=rows[2].id, customer_id=customer.id, status="pendiente", emergency=True, acknowledged_at=None),
            Case(conversation_id=rows[3].id, customer_id=customer.id, status="pendiente", emergency=False),
        ])
        session.commit()
        expected = [rows[0].id, rows[1].id, rows[2].id, rows[3].id]

    make_user("oper", "oper-pass", role="operador")
    _login(client)
    all_response = client.get("/panel/api/conversations?exclude_closed=true")
    emergency_response = client.get("/panel/api/conversations?exclude_closed=true&emergency=true")
    case_response = client.get("/panel/api/conversations?exclude_closed=true&has_case=true")
    closed_response = client.get("/panel/api/conversations?state=closed")

    assert all_response.json()["counts"] == {"all": 3, "human": 1, "emergency": 2, "case": 3, "closed": 1}
    assert {row["id"] for row in all_response.json()["items"]} == set(expected) - {expected[2]}
    assert [row["id"] for row in emergency_response.json()["items"]] == [expected[0]]
    # The emergency count and the Emergencias queue include a pending emergency even
    # when its conversation is closed (S5 dashboard/counter parity).
    emergency_any_state = client.get("/panel/api/conversations?emergency=true")
    assert {row["id"] for row in emergency_any_state.json()["items"]} == {expected[0], expected[2]}
    assert {row["id"] for row in case_response.json()["items"]} == {expected[0], expected[1], expected[3]}
    assert [row["id"] for row in closed_response.json()["items"]] == [expected[2]]


def test_command_contract_rejects_missing_preconditions_as_json_422(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": -1, "request_id": ""},
    )
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/json")


def test_illegal_transition_is_rejected_and_audited(client, make_user):
    # S1/U7: closed -> human stays illegal without the emergency cause.
    _, conversation_id = _seed_conversation(state=ConversationState.CLOSED)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "illegal"},
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "illegal conversation state transition"}
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        audit = session.scalar(
            select(AuditLog).where(AuditLog.after["request_id"].as_string() == "illegal")
        )
        assert conversation.state == ConversationState.CLOSED
        assert conversation.version == 0
        assert audit.action == "conversation.state_rejected"


def test_bot_to_closed_panel_command_is_legal_and_audited(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "closed", "expected_version": 0, "request_id": "close-bot"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["conversation"]["state"] == "closed"
    assert response.json()["conversation"]["version"] == 1
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.CLOSED
        assert conversation.closed_at is not None
        assert conversation.version == 1
        audits = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "conversation.state_changed",
                AuditLog.entity_id == str(conversation_id),
            )
        ).all()
        assert len(audits) == 1
        assert audits[0].after["cause"] == "panel:close-bot"
        assert audits[0].after["actor"] == "oper"
        assert audits[0].after["from"] == "bot"
        assert audits[0].after["to"] == "closed"


def test_reopen_closed_panel_command_clears_closed_at(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.CLOSED)
    with SessionLocal() as session:
        session.get(Conversation, conversation_id).closed_at = datetime.now(timezone.utc)
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "bot", "expected_version": 0, "request_id": "reopen"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["conversation"]["state"] == "bot"
    assert response.json()["conversation"]["closed_at"] is None
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.BOT
        assert conversation.closed_at is None
        assert conversation.version == 1
        audit = session.scalar(
            select(AuditLog).where(AuditLog.after["request_id"].as_string() == "reopen")
        )
        assert audit.action == "conversation.state_changed"
        assert audit.after["from"] == "closed"
        assert audit.after["to"] == "bot"


def test_assignment_on_closed_conversation_returns_409_conversation_closed(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.CLOSED)
    operator_id = make_user("oper", "oper-pass", role="operador")
    make_user("admin", "admin-pass", role="admin")
    _login(client, "admin", "admin-pass")

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={
            "responsible_id": operator_id,
            "expected_version": 0,
            "request_id": "assign-closed",
        },
    )

    assert response.status_code == 409
    body = response.json()
    assert body["detail"] == "conversation is closed"
    assert body["error"]["code"] == "CONVERSATION_CLOSED"
    assert body["error"]["message"] == "conversation closed"
    assert body["error"]["category"] == "state"
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.responsible_id is None
        assert conversation.version == 0
        rejected = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "conversation.assignment_rejected",
                AuditLog.after["request_id"].as_string() == "assign-closed",
            )
        )
        assert rejected is not None
        changed = session.scalars(
            select(AuditLog).where(
                AuditLog.action == "conversation.assignment_changed",
                AuditLog.entity_id == str(conversation_id),
            )
        ).all()
        assert changed == []


def test_nonexistent_assignment_target_is_rejected_and_audited(client, make_user):
    _, conversation_id = _seed_conversation()
    make_user("admin", "admin-pass", role="admin")
    _login(client, "admin", "admin-pass")

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={"responsible_id": 999999, "expected_version": 0, "request_id": "missing-target"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["detail"] == "assignment target must be an active operator"
    assert body["error"]["code"] == "INELIGIBLE_RESPONSIBLE"
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.after["request_id"].as_string() == "missing-target"
            )
        )
        assert audit.action == "conversation.assignment_rejected"


def test_successful_command_is_audited(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    operator_id = make_user("oper", "oper-pass", role="operador")
    _login(client)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "human", "expected_version": 0, "request_id": "audited-take"},
    )

    assert response.status_code == 200
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.after["request_id"].as_string() == "audited-take"
            )
        )
        assert audit.action == "conversation.state_changed"
        assert audit.actor == "oper"
        assert audit.after["responsible_id"] == operator_id


def test_mismatched_request_id_is_rejected_and_audited(client, make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    payload = {"state": "human", "expected_version": 0, "request_id": "reused"}
    assert client.post(f"/panel/api/conversations/{conversation_id}/state", json=payload).status_code == 200

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={"state": "closed", "expected_version": 1, "request_id": "reused"},
    )

    assert response.status_code == 409
    with SessionLocal() as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.after["request_id"].as_string() == "reused",
                AuditLog.after["detail"].as_string()
                == "request_id already used for another command",
            )
        )
        assert audit is not None
        assert audit.action == "conversation.request_rejected"


def test_concurrent_state_commands_serialize_on_conversation_row(make_user):
    _, conversation_id = _seed_conversation(state=ConversationState.BOT)
    first_id = make_user("first", "first-pass", role="operador")
    second_id = make_user("second", "second-pass", role="operador")
    barrier = Barrier(2)

    def submit(actor_id: int):
        with SessionLocal() as session:
            actor = session.get(User, actor_id)
            barrier.wait()
            try:
                change_state(
                    session, conversation_id, actor, ConversationState.HUMAN, 0,
                    f"race-{actor_id}",
                )
                session.commit()
                return "ok"
            except HTTPException as error:
                session.rollback()
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (first_id, second_id)))

    assert set(results) == {"ok", 409}
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        assert conversation.state == ConversationState.HUMAN
        assert conversation.version == 1


def test_admin_assigns_conversation_to_an_active_admin_third_party(client, make_user):
    """S4/U4: conversations admit active admins as eligible destinations."""
    _, conversation_id = _seed_conversation(state=ConversationState.HUMAN)
    admin_id = make_user("admin", "admin-pass", role="admin")
    other_admin_id = make_user("other-admin", "other-pass", role="admin")
    _login(client, "admin", "admin-pass")

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={
            "responsible_id": other_admin_id,
            "expected_version": 0,
            "request_id": "assign-admin",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["conversation"]["responsible_id"] == other_admin_id
    with SessionLocal() as session:
        row = session.get(Conversation, conversation_id)
        assert row.responsible_id == other_admin_id
        assert row.version == 1
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.after["request_id"].as_string() == "assign-admin"
            )
        )
        assert audit.action == "conversation.assignment_changed"
        assert audit.actor == "admin"
        assert audit.after["responsible_id"] == other_admin_id
        assert admin_id != other_admin_id


def test_operator_cannot_assign_conversation_to_an_eligible_admin(client, make_user):
    """S4/U4: destination eligibility does not widen the operator's own rules."""
    _, conversation_id = _seed_conversation(state=ConversationState.HUMAN)
    operator_id = make_user("oper", "oper-pass", role="operador")
    admin_id = make_user("admin", "admin-pass", role="admin")
    _login(client)

    response = client.post(
        f"/panel/api/conversations/{conversation_id}/assignment",
        json={
            "responsible_id": admin_id,
            "expected_version": 0,
            "request_id": "operator-admin",
        },
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "operators may assign only themselves"}
    with SessionLocal() as session:
        row = session.get(Conversation, conversation_id)
        assert row.responsible_id is None
        assert row.version == 0
        audits = session.scalars(
            select(AuditLog).where(AuditLog.action == "conversation.assignment_changed")
        ).all()
        assert audits == []
        assert operator_id != admin_id


def test_historical_ineligible_conversation_responsible_stays_readable(client, make_user):
    """S4/U4: historical attribution is preserved; no silent reassignment."""
    _, conversation_id = _seed_conversation(state=ConversationState.HUMAN)
    technician_id = make_user("former-tech", "tech-pass", role="tecnico")
    make_user("oper", "oper-pass", role="operador")
    with SessionLocal() as session:
        row = session.get(Conversation, conversation_id)
        row.responsible_id = technician_id
        session.commit()
    _login(client)

    detail = client.get(f"/panel/api/conversations/{conversation_id}")
    listing = client.get("/panel/api/conversations")

    assert detail.status_code == 200
    assert detail.json()["conversation"]["responsible_id"] == technician_id
    assert listing.status_code == 200
    listed = next(
        item for item in listing.json()["items"] if item["id"] == conversation_id
    )
    assert listed["responsible_id"] == technician_id
    with SessionLocal() as session:
        assert session.get(Conversation, conversation_id).responsible_id == technician_id
        active_users = session.scalars(
            select(User).where(User.id == technician_id)
        ).one()
        assert active_users.role is UserRole.TECNICO


def test_close_with_open_case_succeeds_and_reports_impact(client, make_user):
    """F3 U8 (S2/P-02): closing with open cases is warned, never blocked."""
    customer_id, conversation_id = _seed_conversation(state=ConversationState.BOT)
    with SessionLocal() as session:
        case = Case(
            customer_id=customer_id,
            conversation_id=conversation_id,
            service="calefont",
            status="abierto",
        )
        session.add(case)
        session.flush()
        case_id = case.id
        session.commit()
    make_user("oper", "oper-pass", role="operador")
    _login(client)

    impact = client.get(
        f"/panel/api/impact?entity=conversation&id={conversation_id}"
    )
    assert impact.status_code == 200
    assert impact.json()["open_cases"] == 1

    closed = client.post(
        f"/panel/api/conversations/{conversation_id}/state",
        json={
            "state": "closed",
            "expected_version": 0,
            "request_id": "close-with-open-case",
        },
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["conversation"]["state"] == "closed"
    assert closed.json()["conversation"]["closed_at"] is not None

    with SessionLocal() as session:
        case = session.get(Case, case_id)
        assert case.status == "abierto"
        assert case.closed_at is None
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "conversation.state_changed",
                AuditLog.entity_id == str(conversation_id),
            )
        )
        assert audit is not None
        assert audit.after["open_cases"] == 1
