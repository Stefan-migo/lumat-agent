"""Independent F6 verifier probes (S1-S6): cross-path regressions not covered verbatim
by the feature suites — real webhook S4 closed-row immutability, S6 window/state matrix,
S5 panel handback route, S3 microsecond inactivity boundary and reset data preservation."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from _testdb import admin_database_url
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.nodes.capture import CAPTURE_FIELD_ORDER, _missing_fields
from app.chat.nodes.respond import _conversation_context
from app.chat.state import ConversationState, conversation_transcript, get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    Conversation,
    ConversationEvent,
    ConversationState as CS,
    Customer,
    Memory,
    MemoryType,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
)
from app.services import memory as memory_service
from app.services import notify
from app.services.customers import normalize_phone_e164
from app.services.settings import set_setting
from app.services.templates import publish
from tests.functional.test_api_conversations import _login
from tests.webhook_helpers import post_message

ADMIN_DB_URL = admin_database_url()
PHONE = normalize_phone_e164("56912345678")
EVENT = "customer.maintenance"


@pytest.fixture(autouse=True)
def _clean_templates(clean_db):
    with psycopg.connect(ADMIN_DB_URL, autocommit=True) as conn:
        conn.execute("TRUNCATE notification_template_versions RESTART IDENTITY CASCADE")
    yield


def _seed(phone=PHONE, state=CS.HUMAN, inbound_age=timedelta(hours=26), captured=None, turn_count=0, summary=None):
    with SessionLocal() as session:
        customer = Customer(phone_e164=phone, name="Probe")
        session.add(customer)
        session.flush()
        conv = Conversation(customer_id=customer.id, wa_phone=phone, state=state,
                            captured_data=captured, turn_count=turn_count, summary=summary)
        session.add(conv)
        session.flush()
        if inbound_age is not None:
            session.add(Message(conversation_id=conv.id, direction=MessageDirection.INBOUND,
                                msg_type=MessageType.TEXT, text="hola", status=MessageStatus.RECEIVED,
                                created_at=datetime.now(timezone.utc) - inbound_age))
        session.commit()
        return conv.id, customer.id


def _hash(session, row_id):
    row = session.get(Conversation, row_id)
    data = {c.name: getattr(row, c.name) for c in Conversation.__table__.columns}
    return hashlib.sha256(json.dumps(data, default=str, sort_keys=True).encode()).hexdigest()


def test_s6_window_and_state_independent_and_template_allowed_with_open_window(client, make_user, monkeypatch):
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    with SessionLocal() as session:
        publish(session, event=EVENT, channel="whatsapp", locale="es",
                content="Hola {nombre}.", required_variables=["nombre"], approved=True,
                actor="probe", smtp_allowed=True)
        set_setting(session, "notify.maintenance_template_name", "mantencion_custom", actor="probe")
        session.commit()
    closed_id, _ = _seed(phone="+56955550101", state=CS.CLOSED, inbound_age=timedelta(hours=1))
    view = client.get(f"/panel/api/conversations/{closed_id}").json()["conversation"]
    assert view["reply_window_open"] is True and view["state"] == "closed"
    refused = client.post(f"/panel/api/conversations/{closed_id}/messages/template",
                          json={"event": EVENT, "variables": {"nombre": "Ana"}, "request_id": "v-closed"})
    assert refused.status_code == 422
    assert refused.json() == {"detail": "operator messages require human conversation"}

    human_id, _ = _seed(phone="+56955550102", state=CS.HUMAN, inbound_age=timedelta(hours=2))
    calls = []
    monkeypatch.setattr(notify, "send_template", lambda phone, params, *, template_name="": calls.append((phone, params, template_name)) or "wamid.probe")
    sent = client.post(f"/panel/api/conversations/{human_id}/messages/template",
                       json={"event": EVENT, "variables": {"nombre": "Ana"}, "request_id": "v-open"})
    assert sent.status_code == 200 and sent.json()["message"]["delivery_status"] == "sent"
    assert calls == [(normalize_phone_e164("56955550102"), ["Ana"], "mantencion_custom")]
    after = client.get(f"/panel/api/conversations/{human_id}").json()["conversation"]
    assert after["reply_window_open"] is True and after["state"] == "human"


def test_s4_webhook_after_closed_links_new_thread_and_closed_row_byte_identical(client, mock_openai_chat, mock_meta_send):
    with SessionLocal() as session:
        customer = Customer(phone_e164=PHONE, name="Probe")
        session.add(customer)
        session.flush()
        closed = get_or_create_conversation(session, customer, PHONE)
        closed.state = CS.CLOSED
        closed.closed_at = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
        closed.summary = "Resumen hilo cerrado."
        closed.captured_data = {"failure": "no enciende", "_skipped": ["email"]}
        closed.turn_count = 2
        session.add_all([
            Message(wamid="wamid.s4.closed.1", conversation_id=closed.id, direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT, text="mensaje cerrado", status=MessageStatus.PROCESSED),
            Message(conversation_id=closed.id, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
                    text="respuesta cerrada", status=MessageStatus.PROCESSED),
        ])
        session.commit()
        closed_id = closed.id
        closed_hash = _hash(session, closed_id)
        closed_rows = [(m.id, m.text) for m in session.scalars(select(Message).where(Message.conversation_id == closed_id))]

    assert post_message(client, "wamid.s4.new.1", "hola de nuevo").status_code == 200
    with SessionLocal() as session:
        rows = list(session.scalars(select(Conversation).where(Conversation.customer_id == customer.id).order_by(Conversation.id)))
        assert len(rows) == 2 and rows[0].id == closed_id
        new = rows[1]
        assert new.state == CS.BOT and new.previous_conversation_id == closed_id
        assert _hash(session, closed_id) == closed_hash
        assert [(m.id, m.text) for m in session.scalars(select(Message).where(Message.conversation_id == closed_id))] == closed_rows
        state = ConversationState.from_db(session, new.id)
        assert state.previous_context and "Resumen hilo cerrado." in state.previous_context
        assert "Cliente: mensaje cerrado" in state.previous_context


def test_s5_panel_handback_drops_pending_keeps_data_and_context(client, make_user):
    summary = "Resumen operador: dirección ya entregada."
    captured = {"name": "Ana", "failure": "no enciende", "equipment": "calefont", "comuna": "Ñuñoa",
                "address": "Calle 1", "availability": "mañana", "_skipped": ["email"], "_pending": ["address"]}
    conv_id, _ = _seed(phone="+56955550103", inbound_age=None, captured=captured, turn_count=4, summary=summary)
    make_user("oper", "oper-pass", role="operador")
    _login(client)
    resp = client.post(f"/panel/api/conversations/{conv_id}/state",
                       json={"state": "bot", "expected_version": 0, "request_id": "v-handback"})
    assert resp.status_code == 200 and resp.json()["conversation"]["state"] == "bot"
    with SessionLocal() as session:
        conv = session.get(Conversation, conv_id)
        assert conv.turn_count == 4 and conv.summary == summary
        assert conv.captured_data == {k: v for k, v in captured.items() if k != "_pending"}
        base = datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc)
        session.add_all([
            Message(conversation_id=conv_id, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
                    text="Hola, soy la operadora.", status=MessageStatus.PROCESSED, created_at=base),
            Message(wamid="wamid.s5.in", conversation_id=conv_id, direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT, text="Gracias, ¿cuándo viene?", status=MessageStatus.RECEIVED,
                    created_at=base + timedelta(minutes=5)),
        ])
        session.commit()
        inbound = session.scalar(select(Message).where(Message.wamid == "wamid.s5.in"))
        state = ConversationState.from_db(session, conv_id, through_message_id=inbound.id)
        assert state.turn == 5 and state.summary == summary
        assert _missing_fields(state.captured, CAPTURE_FIELD_ORDER) == []
        assert "Asistente: Hola, soy la operadora." in _conversation_context(state)
        assert summary in _conversation_context(state)


def test_s3_microsecond_boundary_resets_flow_keeps_history_customer_and_memories(monkeypatch):
    now = datetime.now(timezone.utc)
    seen = []

    class _Graph:
        def invoke(self, state):
            seen.append(state)
            return {"replies": []}

    from app.chat import graph as graph_module
    monkeypatch.setattr(graph_module, "build_graph", lambda: _Graph())
    captured = {"failure": "no enciende", "name": "Ana", "_skipped": ["email"], "_pending": ["address"]}

    for phone, gap, expect_reset in (("+56955550104", timedelta(hours=24), True),
                                      ("+56955550105", timedelta(hours=24) - timedelta(microseconds=1), False)):
        conv_id, customer_id = _seed(phone=phone, state=CS.BOT, inbound_age=None, captured=dict(captured), turn_count=2)
        with SessionLocal() as session:
            memory_service.upsert(session, scope="customer", entity_id=str(customer_id),
                                  topic_key="customer_memo", tipo=MemoryType.CUSTOMER_MEMO,
                                  titulo="customer_memo", contenido="memo-vive")
            session.add(Message(conversation_id=conv_id, direction=MessageDirection.OUTBOUND, msg_type=MessageType.TEXT,
                                text="previo", status=MessageStatus.PROCESSED, created_at=now - gap))
            current = Message(wamid=f"wamid.s3.{phone}", conversation_id=conv_id, direction=MessageDirection.INBOUND,
                              msg_type=MessageType.TEXT, text="hola", status=MessageStatus.RECEIVED, created_at=now)
            session.add(current)
            session.commit()
            current_id = current.id
        seen.clear()
        with SessionLocal() as session:
            run_conversation(session, session.get(Message, current_id))
            session.commit()
        assert seen[0].turn == (1 if expect_reset else 3)
        with SessionLocal() as session:
            conv = session.get(Conversation, conv_id)
            events = list(session.scalars(select(ConversationEvent).where(
                ConversationEvent.conversation_id == conv_id, ConversationEvent.event == "inactivity_reset")))
            assert bool(events) is expect_reset
            if expect_reset:
                assert conv.turn_count == 1 and "_pending" not in conv.captured_data
                assert conv.captured_data["_skipped"] == ["email"]
            else:
                assert conv.turn_count == 3 and conv.captured_data["_pending"] == ["address"]
            assert [m.contenido for m in session.scalars(select(Memory).where(Memory.entity_id == str(customer_id), Memory.tipo == MemoryType.CUSTOMER_MEMO))] == ["memo-vive"]
            assert session.scalars(select(Message).where(Message.conversation_id == conv_id,
                                                          Message.text == "previo")).one() is not None
            assert session.get(Customer, customer_id).phone_e164 == phone


def test_s5_conversation_context_renders_declared_fields_and_transcript_byte_identically():
    window = [{
        "id": 1,
        "direction": "inbound",
        "msg_type": "text",
        "text": "hola",
        "status": "processed",
        "created_at": None,
    }]
    state = ConversationState(customer_id=1, conversation_id=1, phone=PHONE, window=window)
    transcript = conversation_transcript(window)
    assert _conversation_context(state) == transcript

    state.previous_context = "Hilo anterior: resumen y mensajes."
    state.summary = "Resumen del operador."
    assert _conversation_context(state) == (
        f"Hilo anterior: resumen y mensajes.\n\n"
        f"Resumen del caso: Resumen del operador.\n\n{transcript}"
    )
