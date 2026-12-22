"""F1/U2 (S20, D2 option B) — persist the original outbound recipient.

Covers the additive 090 migration, model mapping, original-recipient persistence in
every send claim path, no-overwrite on later attempts, and recipient privacy.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg
import pytest
import respx
from sqlalchemy import select

from _testdb import admin_database_url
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
from app.panel.api.serializers import to_message_dict
from app.services import notify
from app.services.conversations import send_operator_media, send_operator_message
from app.services.send import (
    APPROVED_RECIPIENT_CHANGED_ERROR,
    deliver_message,
    deliver_outbound,
)
from app.services.settings import set_setting
from app.services.templates import publish
from app.services.users import hash_password
from integration.test_migrations import _scratch_migration_db

CONFIRMATION_EVENT = "appointment.confirmation"


@pytest.fixture()
def admin_conn():
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        yield conn


def _seed_conversation(*, phone: str = "+56912000001", state: ConversationState = ConversationState.HUMAN) -> tuple[int, int]:
    with SessionLocal() as session:
        actor = User(
            username=f"rp-{phone[-4:]}",
            password_hash=hash_password("pass"),
            role=UserRole.OPERADOR,
        )
        session.add(actor)
        customer = Customer(phone_e164=phone, name="Cliente Recipiente")
        session.add(customer)
        session.flush()
        conversation = Conversation(
            customer_id=customer.id,
            wa_phone=phone,
            state=state,
            last_message_at=datetime.now(timezone.utc),
        )
        session.add(conversation)
        session.flush()
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=MessageDirection.INBOUND,
                msg_type=MessageType.TEXT,
                text="hola",
                status=MessageStatus.PROCESSED,
                created_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
        )
        session.commit()
        return actor.id, conversation.id


def _login(client, username: str) -> None:
    response = client.post("/panel/api/login", json={"username": username, "password": "pass"})
    assert response.status_code == 200, response.text


def _outbound_row(conversation_id: int, request_id: str) -> Message:
    with SessionLocal() as session:
        return session.scalar(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == request_id,
            )
        )


def test_migration_090_adds_nullable_column_without_backfill_or_index(tmp_path):
    with _scratch_migration_db(tmp_path, 86, 90) as (conn, apply_090, _):
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56909000001') RETURNING id"
        ).fetchone()[0]
        conversation_id = conn.execute(
            "INSERT INTO conversations (customer_id, wa_phone) VALUES (%s, '+56909000001') RETURNING id",
            (customer_id,),
        ).fetchone()[0]
        historical_id = conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, text, status, delivery_status) "
            "VALUES (%s, 'outbound', 'text', 'histórico', 'processed', 'sent') RETURNING id",
            (conversation_id,),
        ).fetchone()[0]

        result = apply_090()
        assert result.returncode == 0, f"090 failed:\n{result.stdout}\n{result.stderr}"

        column = conn.execute(
            "SELECT data_type, character_maximum_length, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name = 'messages' "
            "AND column_name = 'recipient_phone'"
        ).fetchone()
        assert column == ("character varying", 20, "YES", None)
        assert conn.execute(
            "SELECT recipient_phone FROM messages WHERE id = %s", (historical_id,)
        ).fetchone() == (None,)
        assert conn.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'messages' "
            "AND indexdef ILIKE '%recipient_phone%'"
        ).fetchall() == []


def test_migration_090_second_application_is_safe_and_preserves_data(tmp_path):
    """Applying 090 twice (runner and raw SQL) neither fails nor alters stored rows."""
    repo_root = Path(__file__).resolve().parents[2]
    migration_sql = (repo_root / "db" / "migrations" / "090_message_recipient_phone.sql").read_text()
    with _scratch_migration_db(tmp_path, 86, 90) as (conn, apply_090, _):
        customer_id = conn.execute(
            "INSERT INTO customers (phone_e164) VALUES ('+56909000002') RETURNING id"
        ).fetchone()[0]
        conversation_id = conn.execute(
            "INSERT INTO conversations (customer_id, wa_phone) VALUES (%s, '+56909000002') RETURNING id",
            (customer_id,),
        ).fetchone()[0]
        inbound_id = conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, text, status) "
            "VALUES (%s, 'inbound', 'text', 'hola', 'processed') RETURNING id",
            (conversation_id,),
        ).fetchone()[0]
        outbound_id = conn.execute(
            "INSERT INTO messages (conversation_id, direction, msg_type, text, status, delivery_status) "
            "VALUES (%s, 'outbound', 'text', 'histórico', 'processed', 'failed') RETURNING id",
            (conversation_id,),
        ).fetchone()[0]

        first = apply_090()
        assert first.returncode == 0, f"090 failed:\n{first.stdout}\n{first.stderr}"
        conn.execute(
            "UPDATE messages SET recipient_phone = %s WHERE id = %s",
            ("+56909000002", outbound_id),
        )

        second = apply_090()
        assert second.returncode == 0, f"second 090 failed:\n{second.stdout}\n{second.stderr}"
        assert "skip 090_message_recipient_phone" in second.stdout
        # Raw SQL re-execution is also a no-op (ADD COLUMN IF NOT EXISTS).
        conn.execute(migration_sql)
        conn.execute(migration_sql)

        assert conn.execute(
            "SELECT recipient_phone FROM messages WHERE id = %s", (outbound_id,)
        ).fetchone() == ("+56909000002",)
        assert conn.execute(
            "SELECT recipient_phone FROM messages WHERE id = %s", (inbound_id,)
        ).fetchone() == (None,)
        column = conn.execute(
            "SELECT data_type, character_maximum_length, is_nullable "
            "FROM information_schema.columns WHERE table_name = 'messages' "
            "AND column_name = 'recipient_phone'"
        ).fetchone()
        assert column == ("character varying", 20, "YES")


def test_message_recipient_phone_is_mapped_and_nullable(migrated_db, admin_conn):
    column = admin_conn.execute(
        "SELECT data_type, character_maximum_length, is_nullable "
        "FROM information_schema.columns WHERE table_name = 'messages' "
        "AND column_name = 'recipient_phone'"
    ).fetchone()
    assert column == ("character varying", 20, "YES")

    actor_id, conversation_id = _seed_conversation(phone="+56912000002")
    with SessionLocal() as session:
        row = Message(
            conversation_id=conversation_id,
            author_id=actor_id,
            request_id="mapped-null",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="hola",
            status=MessageStatus.PROCESSED,
        )
        session.add(row)
        session.commit()
        assert row.recipient_phone is None
        row.recipient_phone = "+56912000002"
        session.commit()
    with SessionLocal() as session:
        stored = session.get(Message, row.id)
        assert stored.recipient_phone == "+56912000002"


def test_panel_text_send_persists_effective_recipient_phone(client):
    phone = "+56912000003"
    actor_id, conversation_id = _seed_conversation(phone=phone)
    with SessionLocal() as session:
        username = session.get(User, actor_id).username
    _login(client, username)
    with respx.mock(base_url="https://graph.facebook.com") as router:
        router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.rp-text"}]})
        )
        response = client.post(
            f"/panel/api/conversations/{conversation_id}/messages",
            json={"text": "Hola", "request_id": "rp-text-1"},
        )
    assert response.status_code == 200
    body = response.json()
    assert "recipient_phone" not in body["message"]
    assert phone not in json.dumps(body)
    row = _outbound_row(conversation_id, "rp-text-1")
    assert row.recipient_phone == phone
    assert row.delivery_status == DeliveryStatus.SENT


def test_panel_media_send_persists_effective_recipient_phone(tmp_path):
    phone = "+56912000004"
    actor_id, conversation_id = _seed_conversation(phone=phone)
    source = Path(tmp_path / "foto.png")
    source.write_bytes(b"image-bytes")
    with respx.mock(base_url="https://graph.facebook.com") as router:
        router.post("/v20.0/123456789/media").mock(
            return_value=httpx.Response(200, json={"id": "media-rp"})
        )
        router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.rp-media"}]})
        )
        with SessionLocal() as session:
            send_operator_media(
                session,
                conversation_id,
                path=source,
                content_type="image/png",
                filename="foto.png",
                caption="hola",
                actor=session.get(User, actor_id),
                request_id="rp-media-1",
            )
    row = _outbound_row(conversation_id, "rp-media-1")
    assert row.msg_type == MessageType.IMAGE
    assert row.delivery_status == DeliveryStatus.SENT
    assert row.recipient_phone == phone


def test_panel_template_send_persists_effective_recipient_phone(client, monkeypatch):
    phone = "+56912000005"
    actor_id, conversation_id = _seed_conversation(phone=phone)
    with SessionLocal() as session:
        username = session.get(User, actor_id).username
        set_setting(session, "notify.confirmation_template_name", "confirmacion_clinica", actor="test")
        publish(
            session,
            event=CONFIRMATION_EVENT,
            channel="whatsapp",
            locale="es",
            content="Hola, tu visita es el {fecha} a las {hora}.",
            required_variables=["fecha", "hora"],
            approved=True,
            actor="test",
            smtp_allowed=True,
        )
        session.commit()
    calls = []

    def fake_send_template(phone_e164, body_params, *, template_name=""):
        calls.append((phone_e164, template_name))
        return "wamid.rp-template"

    monkeypatch.setattr(notify, "send_template", fake_send_template)
    _login(client, username)
    response = client.post(
        f"/panel/api/conversations/{conversation_id}/messages/template",
        json={
            "event": CONFIRMATION_EVENT,
            "variables": {"fecha": "28/12/2026", "hora": "10:00"},
            "request_id": "rp-template-1",
        },
    )
    assert response.status_code == 200
    assert calls == [(phone, "confirmacion_clinica")]
    assert "recipient_phone" not in response.json()["message"]
    row = _outbound_row(conversation_id, "rp-template-1")
    assert row.delivery_status == DeliveryStatus.SENT
    assert row.recipient_phone == phone


def test_assistant_approved_recipient_send_persists_approved_phone():
    phone = "+56912000006"
    actor_id, conversation_id = _seed_conversation(phone=phone)
    with respx.mock(base_url="https://graph.facebook.com") as router:
        send_route = router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.rp-assistant"}]})
        )
        with SessionLocal() as session:
            send_operator_message(
                session,
                conversation_id,
                session.get(User, actor_id),
                "Respuesta aprobada",
                "rp-assistant-1",
                recipient=phone,
            )
    assert b'"to":"+56912000006"' in send_route.calls[0].request.content
    row = _outbound_row(conversation_id, "rp-assistant-1")
    assert row.delivery_status == DeliveryStatus.SENT
    assert row.recipient_phone == phone


def test_legacy_deliver_outbound_persists_effective_recipient_phone():
    phone = "+56912000007"
    actor_id, conversation_id = _seed_conversation(phone=phone)
    with SessionLocal() as session:
        legacy = Message(
            conversation_id=conversation_id,
            author_id=actor_id,
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="respuesta legacy",
            status=MessageStatus.PROCESSED,
        )
        session.add(legacy)
        session.commit()
        legacy_id = legacy.id
    with respx.mock(base_url="https://graph.facebook.com") as router:
        send_route = router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.rp-legacy"}]})
        )
        with SessionLocal() as session:
            assert deliver_outbound(session, conversation_id) == 1
            session.commit()
    assert b'"to":"+56912000007"' in send_route.calls[0].request.content
    with SessionLocal() as session:
        row = session.get(Message, legacy_id)
        assert row.wamid == "wamid.rp-legacy"
        assert row.recipient_phone == phone


def test_later_delivery_with_changed_recipient_fails_closed_and_preserves_recipient_phone():
    original_phone = "+56912000008"
    current_phone = "+56912000009"
    actor_id, conversation_id = _seed_conversation(phone=current_phone)
    with SessionLocal() as session:
        failed = Message(
            conversation_id=conversation_id,
            author_id=actor_id,
            request_id="rp-no-overwrite",
            direction=MessageDirection.OUTBOUND,
            msg_type=MessageType.TEXT,
            text="Reintento",
            status=MessageStatus.PROCESSED,
            delivery_status=DeliveryStatus.FAILED,
            delivery_error="fallo previo",
            recipient_phone=original_phone,
        )
        session.add(failed)
        session.commit()
        failed_id = failed.id
    with respx.mock(base_url="https://graph.facebook.com", assert_all_called=False) as router:
        send_route = router.post("/v20.0/123456789/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "wamid.rp-retry"}]})
        )
        delivered = deliver_message(failed_id)
    assert send_route.call_count == 0
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert delivered.delivery_attempts == 0
    with SessionLocal() as session:
        row = session.get(Message, failed_id)
        assert row.delivery_status == DeliveryStatus.FAILED
        assert row.recipient_phone == original_phone


def test_recipient_phone_is_private_in_message_dict_audits_and_errors():
    approved_phone = "+56912000010"
    changed_phone = "+56912000011"
    actor_id, conversation_id = _seed_conversation(phone=approved_phone)
    with SessionLocal() as session:
        message = send_operator_message(
            session,
            conversation_id,
            session.get(User, actor_id),
            "Privado",
            "rp-private-1",
            commit=False,
        )
        session.commit()
        message_id = message.id
    with SessionLocal() as session:
        conversation = session.get(Conversation, conversation_id)
        conversation.wa_phone = changed_phone
        session.commit()

    delivered = deliver_message(message_id, recipient=approved_phone)
    assert delivered.delivery_status == DeliveryStatus.FAILED
    assert delivered.delivery_error == APPROVED_RECIPIENT_CHANGED_ERROR
    assert approved_phone not in delivered.delivery_error
    assert changed_phone not in delivered.delivery_error

    serialized = to_message_dict(delivered)
    assert "recipient_phone" not in serialized
    assert approved_phone not in json.dumps(serialized)

    with SessionLocal() as session:
        audits = list(
            session.scalars(select(AuditLog).where(AuditLog.entity_id == str(message_id)))
        )
    assert audits
    for audit in audits:
        payload = audit.after or {}
        assert "recipient_phone" not in payload
        assert approved_phone not in json.dumps(payload)
        assert changed_phone not in json.dumps(payload)
