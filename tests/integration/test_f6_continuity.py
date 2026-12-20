"""F6b chat continuity integration tests (S3, S4, S5, S6).

- T3 (S3/S6): 24 h conversation inactivity resets the bot flow (turn counter +
  pending capture marker) while keeping history, customer data and memories.
- T4 (S4): a closed conversation opens a new linked conversation without
  modifying the closed row; the bot sees the previous summary + last 10
  messages in its prompt context.
- T5 (S5/S6): returning attention from human to bot clears the stale pending
  capture marker, keeps captured data + turn count, exposes the conversation
  summary, and stays independent from the WhatsApp reply window.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.state import (
    ConversationState,
    get_or_create_conversation,
)
from app.db import SessionLocal
from app.models import (
    Case,
    Conversation,
    ConversationEvent,
    ConversationState as ConvState,
    Customer,
    Memory,
    MemoryType,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
)
from app.services import memory as memory_service
from app.services.conversations import reply_window
from app.services.customers import get_or_create_customer
from app.services.settings import MESSAGE_DEFAULTS

PHONE = "+56912345678"
RESET_AFTER = timedelta(hours=24)


def _seed_conversation(
    *,
    phone: str = PHONE,
    state: ConvState = ConvState.BOT,
    captured: dict | None = None,
    turn_count: int = 0,
    summary: str | None = None,
) -> tuple[int, int]:
    with SessionLocal() as session:
        customer = get_or_create_customer(session, phone)
        conversation = get_or_create_conversation(session, customer, phone)
        conversation.state = state
        if captured is not None:
            conversation.captured_data = captured
        conversation.turn_count = turn_count
        if summary is not None:
            conversation.summary = summary
        session.commit()
        return conversation.id, customer.id


def _add_message(
    conv_id: int,
    text: str,
    *,
    direction: MessageDirection = MessageDirection.INBOUND,
    created_at: datetime | None = None,
    wamid: str | None = None,
    status: MessageStatus = MessageStatus.RECEIVED,
) -> int:
    with SessionLocal() as session:
        message = Message(
            wamid=wamid or f"wamid.{uuid4().hex}",
            conversation_id=conv_id,
            direction=direction,
            msg_type=MessageType.TEXT,
            text=text,
            status=status,
        )
        if created_at is not None:
            message.created_at = created_at
        session.add(message)
        session.commit()
        return message.id


def _run_message(message_id: int) -> list[str]:
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        replies = run_conversation(session, message)
        session.commit()
        return replies


def _stub_graph(monkeypatch, seen: list | None = None):
    """Replace the compiled graph so a run only exercises the entry point."""
    from app.chat import graph as graph_module

    class _FakeGraph:
        def invoke(self, state):
            if seen is not None:
                seen.append(state)
            return {"replies": []}

    monkeypatch.setattr(graph_module, "build_graph", lambda: _FakeGraph())


def _events(conv_id: int, event: str | None = None) -> list[ConversationEvent]:
    with SessionLocal() as session:
        statement = select(ConversationEvent).where(
            ConversationEvent.conversation_id == conv_id
        )
        if event is not None:
            statement = statement.where(ConversationEvent.event == event)
        return list(session.scalars(statement.order_by(ConversationEvent.id)))


# ---------------------------------------------------------------------------
# T3 / S3 — inactivity resets the bot flow after 24 h
# ---------------------------------------------------------------------------


def test_t3_inactivity_reset_after_24h_resets_flow_keeps_history_data_and_memories(
    mock_openai_chat, fake_embedder
):
    now = datetime.now(timezone.utc)
    captured = {
        "name": "Ana Pérez",
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "_skipped": ["email"],
        "_pending": ["address"],
        "_asked": {"address": 1},
    }
    conv_id, customer_id = _seed_conversation(captured=captured, turn_count=3)
    with SessionLocal() as session:
        memory_service.upsert(
            session,
            scope="customer",
            entity_id=str(customer_id),
            topic_key="customer_memo",
            tipo=MemoryType.CUSTOMER_MEMO,
            titulo="customer_memo",
            contenido="Cliente prefiere atención en la tarde.",
        )
        session.commit()

    old_inbound_id = _add_message(
        conv_id,
        "Hola",
        created_at=now - RESET_AFTER - timedelta(hours=1),
        wamid="wamid.t3.old",
    )
    _add_message(
        conv_id,
        "Respuesta anterior del bot",
        direction=MessageDirection.OUTBOUND,
        created_at=now - RESET_AFTER - timedelta(minutes=30),
        status=MessageStatus.PROCESSED,
    )
    current_id = _add_message(
        conv_id,
        "hola",
        created_at=now,
        wamid="wamid.t3.current",
    )

    replies = _run_message(current_id)

    # Reset applies to the triggering inbound's own turn: it is turn 1 again,
    # so the first-contact greeting path runs for this message.
    assert replies == [MESSAGE_DEFAULTS["greeting"]]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        assert conversation.turn_count == 1
        assert conversation.captured_data == {
            "name": "Ana Pérez",
            "failure": "no enciende",
            "equipment": "calefont",
            "comuna": "Ñuñoa",
            "_skipped": ["email"],
            "_asked": {"address": 1},
        }
        assert "_pending" not in conversation.captured_data

    events = _events(conv_id, "inactivity_reset")
    assert len(events) == 1
    assert events[0].cause

    with SessionLocal() as session:
        customer = session.get(Customer, customer_id)
        assert customer.phone_e164 == PHONE
        assert customer.name is None
        assert session.get(Message, old_inbound_id).text == "Hola"
        memo_rows = list(
            session.scalars(
                select(Memory).where(
                    Memory.scope == "customer",
                    Memory.entity_id == str(customer_id),
                    Memory.tipo == MemoryType.CUSTOMER_MEMO,
                )
            )
        )
        assert len(memo_rows) == 1
        assert "tarde" in memo_rows[0].contenido


def test_t3_inactivity_reset_boundary_exact_24h_triggers_and_24h_minus_one_second_does_not(
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    seen: list[ConversationState] = []
    _stub_graph(monkeypatch, seen)

    # Exactly 24 h triggers.
    conv_id, _ = _seed_conversation(
        captured={"failure": "no enciende", "_pending": ["address"]},
        turn_count=2,
    )
    _add_message(
        conv_id,
        "actividad previa",
        direction=MessageDirection.OUTBOUND,
        created_at=now - RESET_AFTER,
        status=MessageStatus.PROCESSED,
    )
    current_id = _add_message(conv_id, "nuevo mensaje", created_at=now)

    _run_message(current_id)

    assert [state.turn for state in seen] == [1]
    assert "_pending" not in seen[0].captured
    assert len(_events(conv_id, "inactivity_reset")) == 1

    # One second short of 24 h keeps the flow and pending marker.
    seen.clear()
    conv_id2, _ = _seed_conversation(
        phone="+56912340002",
        captured={"failure": "no enciende", "_pending": ["address"]},
        turn_count=2,
    )
    _add_message(
        conv_id2,
        "actividad previa",
        direction=MessageDirection.OUTBOUND,
        created_at=now - RESET_AFTER + timedelta(seconds=1),
        status=MessageStatus.PROCESSED,
    )
    current_id2 = _add_message(conv_id2, "nuevo mensaje", created_at=now)

    _run_message(current_id2)

    assert [state.turn for state in seen] == [3]
    assert seen[0].captured["_pending"] == ["address"]
    assert _events(conv_id2, "inactivity_reset") == []
    with SessionLocal() as session:
        assert session.get(Conversation, conv_id2).turn_count == 3


def test_t3_inactivity_never_triggers_for_human_or_closed(mock_openai_chat):
    now = datetime.now(timezone.utc)
    for state in (ConvState.HUMAN, ConvState.CLOSED):
        conv_id, _ = _seed_conversation(
            state=state,
            captured={"failure": "no enciende", "_pending": ["address"]},
            turn_count=3,
        )
        _add_message(
            conv_id,
            "actividad previa",
            direction=MessageDirection.OUTBOUND,
            created_at=now - RESET_AFTER - timedelta(hours=2),
            status=MessageStatus.PROCESSED,
        )
        current_id = _add_message(conv_id, "hola", created_at=now)

        replies = _run_message(current_id)

        assert replies == []
        assert _events(conv_id, "inactivity_reset") == []
        with SessionLocal() as session:
            conversation = session.get(Conversation, conv_id)
            assert conversation.state == state
            assert conversation.turn_count == 3
            assert conversation.captured_data["_pending"] == ["address"]


def test_t3_reset_measures_conversation_activity_not_the_inbound_window(monkeypatch):
    """S6: the reset is measured on the thread's own activity, not latest inbound.

    Activity from any direction (here an outbound reply) keeps the flow inside
    24 h even when the latest INBOUND is older than the WhatsApp reply window.
    """
    now = datetime.now(timezone.utc)
    seen: list[ConversationState] = []
    _stub_graph(monkeypatch, seen)

    conv_id, _ = _seed_conversation(
        captured={"failure": "no enciende", "_pending": ["address"]},
        turn_count=3,
    )
    _add_message(
        conv_id,
        "inbound antiguo",
        direction=MessageDirection.INBOUND,
        created_at=now - timedelta(hours=30),
    )
    _add_message(
        conv_id,
        "respuesta reciente",
        direction=MessageDirection.OUTBOUND,
        created_at=now - timedelta(hours=1),
        status=MessageStatus.PROCESSED,
    )
    current_id = _add_message(conv_id, "nuevo mensaje", created_at=now)

    _run_message(current_id)

    assert _events(conv_id, "inactivity_reset") == []
    assert seen[0].captured["_pending"] == ["address"]
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        assert conversation.turn_count == 4


def test_t3_and_s6_inactivity_reset_does_not_change_derived_reply_window_open(
    monkeypatch,
):
    base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    seen: list[ConversationState] = []
    _stub_graph(monkeypatch, seen)

    conv_id, _ = _seed_conversation(
        captured={"failure": "no enciende", "_pending": ["address"]},
        turn_count=2,
    )
    previous_id = _add_message(
        conv_id,
        "actividad muy antigua",
        direction=MessageDirection.OUTBOUND,
        created_at=base - timedelta(hours=50),
        status=MessageStatus.PROCESSED,
    )
    current_id = _add_message(
        conv_id,
        "mensaje que dispara el reinicio",
        created_at=base - timedelta(hours=25),
    )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        before_at_base = reply_window(session, conversation, now=base)
        before_inside = reply_window(
            session, conversation, now=base - timedelta(hours=23)
        )

    _run_message(current_id)

    assert _events(conv_id, "inactivity_reset")
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        after_at_base = reply_window(session, conversation, now=base)
        after_inside = reply_window(
            session, conversation, now=base - timedelta(hours=23)
        )
        assert conversation.state == ConvState.BOT
        assert session.get(Message, previous_id).text == "actividad muy antigua"
        assert session.get(Message, current_id).created_at == base - timedelta(hours=25)

    assert before_at_base["latest_inbound_at"] == after_at_base["latest_inbound_at"]
    assert before_at_base["open"] == after_at_base["open"] is False
    assert before_inside["open"] == after_inside["open"] is True


# ---------------------------------------------------------------------------
# T4 / S4 — closed thread opens a new linked conversation untouched
# ---------------------------------------------------------------------------


def _row_snapshot(session, model_cls, row_id: int) -> dict:
    row = session.get(model_cls, row_id)
    assert row is not None
    return {column.name: getattr(row, column.name) for column in model_cls.__table__.columns}


def _closed_conversation(
    session,
    customer: Customer,
    *,
    summary: str | None = None,
    created_at: datetime | None = None,
    captured: dict | None = None,
    turn_count: int = 0,
) -> Conversation:
    conversation = Conversation(
        customer_id=customer.id,
        wa_phone=customer.phone_e164,
        state=ConvState.CLOSED,
        closed_at=datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc),
        summary=summary,
        captured_data=captured,
        turn_count=turn_count,
    )
    if created_at is not None:
        conversation.created_at = created_at
    session.add(conversation)
    session.flush()
    return conversation


def test_t4_closed_thread_opens_new_linked_conversation_and_closed_row_stays_byte_identical(
    mock_openai_chat,
):
    with SessionLocal() as session:
        customer = get_or_create_customer(session, PHONE)
        first = get_or_create_conversation(session, customer, PHONE)
        first.state = ConvState.CLOSED
        first.closed_at = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
        first.summary = "Resumen del hilo cerrado: visita agendada el lunes."
        first.captured_data = {
            "failure": "no enciende",
            "_skipped": ["email"],
            "_pending": ["address"],
        }
        first.turn_count = 4
        first.last_message_at = datetime(2026, 1, 2, 11, 0, tzinfo=timezone.utc)
        first_id = first.id
        session.add_all(
            [
                Message(
                    wamid="wamid.t4.closed.1",
                    conversation_id=first.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text="quiero revisar mi calefont",
                    status=MessageStatus.RECEIVED,
                    created_at=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc),
                ),
                Message(
                    conversation_id=first.id,
                    direction=MessageDirection.OUTBOUND,
                    msg_type=MessageType.TEXT,
                    text="te ayudo con eso",
                    status=MessageStatus.PROCESSED,
                    created_at=datetime(2026, 1, 2, 10, 1, tzinfo=timezone.utc),
                ),
            ]
        )
        session.commit()
        snapshot_before = _row_snapshot(session, Conversation, first_id)

    with SessionLocal() as session:
        customer = session.scalar(select(Customer).where(Customer.phone_e164 == PHONE))
        second = get_or_create_conversation(session, customer, PHONE)
        session.commit()
        assert second.id != first_id
        assert second.previous_conversation_id == first_id
        assert second.state == ConvState.BOT
        second_id = second.id
        assert _row_snapshot(session, Conversation, first_id) == snapshot_before

    # First turn in the new conversation still leaves the closed row intact.
    message_id = _add_message(
        second_id,
        "hola",
        created_at=datetime(2026, 1, 3, 9, 0, tzinfo=timezone.utc),
        wamid="wamid.t4.new.1",
    )
    replies = _run_message(message_id)
    assert replies == [MESSAGE_DEFAULTS["greeting"]]

    with SessionLocal() as session:
        assert _row_snapshot(session, Conversation, first_id) == snapshot_before
        closed_messages = list(
            session.scalars(
                select(Message)
                .where(Message.conversation_id == first_id)
                .order_by(Message.id)
            )
        )
        assert [message.text for message in closed_messages] == [
            "quiero revisar mi calefont",
            "te ayudo con eso",
        ]


def test_t4_link_uses_latest_closed_by_created_at_then_id():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, PHONE)
        session.flush()
        older = _closed_conversation(
            session,
            customer,
            created_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
        )
        newer = _closed_conversation(
            session,
            customer,
            created_at=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc),
        )
        tie_first = _closed_conversation(
            session,
            customer,
            created_at=datetime(2026, 1, 3, 10, 0, tzinfo=timezone.utc),
        )
        tie_second = _closed_conversation(
            session,
            customer,
            created_at=datetime(2026, 1, 3, 10, 0, tzinfo=timezone.utc),
        )
        session.commit()
        expected = tie_second.id
        assert older.id < newer.id < tie_first.id < tie_second.id

    with SessionLocal() as session:
        customer = session.scalar(select(Customer).where(Customer.phone_e164 == PHONE))
        linked = get_or_create_conversation(session, customer, PHONE)
        session.commit()

    assert linked.previous_conversation_id == expected
    assert linked.state == ConvState.BOT


def test_t4_state_previous_context_renders_summary_and_last_10_messages():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, PHONE)
        first = _closed_conversation(
            session,
            customer,
            summary="Resumen del hilo anterior: cliente con calefont.",
        )
        for index in range(12):
            inbound = index % 2 == 0
            session.add(
                Message(
                    wamid=f"wamid.t4.history.{index}" if inbound else None,
                    conversation_id=first.id,
                    direction=(
                        MessageDirection.INBOUND
                        if inbound
                        else MessageDirection.OUTBOUND
                    ),
                    msg_type=MessageType.TEXT,
                    text=f"prev-{index:02d}",
                    status=(
                        MessageStatus.RECEIVED
                        if inbound
                        else MessageStatus.PROCESSED
                    ),
                )
            )
        session.flush()
        first_id = first.id
        second = get_or_create_conversation(session, customer, PHONE)
        session.commit()
        second_id = second.id
        assert second.previous_conversation_id == first_id

    with SessionLocal() as session:
        state = ConversationState.from_db(session, second_id)
        old_state = ConversationState.from_db(session, first_id)

    assert state.previous_context is not None
    assert "Resumen del hilo anterior: cliente con calefont." in state.previous_context
    assert "Cliente: prev-10" in state.previous_context
    assert "Asistente: prev-11" in state.previous_context
    for index in range(2, 12):
        assert f"prev-{index:02d}" in state.previous_context
    assert "prev-00" not in state.previous_context
    assert "prev-01" not in state.previous_context
    assert old_state.previous_context is None


def test_t4_previous_context_reaches_respond_prompt_for_new_conversation_only(
    mock_openai_chat,
):
    from app.chat.nodes.respond import respond

    with SessionLocal() as session:
        customer = get_or_create_customer(session, PHONE)
        first = _closed_conversation(
            session,
            customer,
            summary="Resumen del hilo anterior 123.",
        )
        session.add_all(
            [
                Message(
                    wamid="wamid.t4.prompt.old",
                    conversation_id=first.id,
                    direction=MessageDirection.INBOUND,
                    msg_type=MessageType.TEXT,
                    text="dato histórico del hilo anterior",
                    status=MessageStatus.RECEIVED,
                ),
                Message(
                    conversation_id=first.id,
                    direction=MessageDirection.OUTBOUND,
                    msg_type=MessageType.TEXT,
                    text="respuesta histórica del asistente",
                    status=MessageStatus.PROCESSED,
                ),
            ]
        )
        session.flush()
        first_id = first.id
        second = get_or_create_conversation(session, customer, PHONE)
        second_id = second.id
        current = Message(
            wamid="wamid.t4.prompt.new",
            conversation_id=second_id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text="necesito hablar sobre la garantía",
            status=MessageStatus.RECEIVED,
        )
        session.add(current)
        session.commit()
        current_id = current.id

    with SessionLocal() as session:
        state = ConversationState.from_db(
            session, second_id, through_message_id=current_id
        )
        old_state = ConversationState.from_db(session, first_id)

    assert old_state.previous_context is None
    assert state.previous_context is not None
    state.intent = "consulta"
    state.cost_mode = "normal"
    state.memory_context = ""
    state.template_id = None
    state.retrieval = [{"content": "Contenido de prueba de la base de conocimiento."}]
    result = respond(state)

    assert result["replies"]
    assert state.summary is None  # T5 populates summary; T4 only adds previous_context
    respond_calls = [
        body
        for body in mock_openai_chat
        if "<kb>" in body["messages"][-1]["content"]
    ]
    assert respond_calls
    user = respond_calls[-1]["messages"][-1]["content"]
    conversation_block = user.split("<conversation>")[1].split("</conversation>")[0]
    assert "Resumen del hilo anterior 123." in conversation_block
    assert "dato histórico del hilo anterior" in conversation_block
    assert "respuesta histórica del asistente" in conversation_block


# ---------------------------------------------------------------------------
# T5 / S5 — handback to bot keeps context and avoids re-asking answered fields
# ---------------------------------------------------------------------------


def test_t5_human_to_bot_drops_pending_keeps_captured_fields_skipped_turn_count_and_summary():
    from app.chat.nodes.capture import CAPTURE_FIELD_ORDER, _missing_fields
    from app.chat.state import set_conversation_state

    captured = {
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "name": "Ana",
        "address": "Avenida Siempre Viva 742",
        "_skipped": ["email"],
        "_pending": ["address"],
        "_asked": {"address": 2},
    }
    summary = "Resumen del operador: cliente ya entregó su dirección."
    conv_id, _ = _seed_conversation(
        state=ConvState.HUMAN,
        captured=captured,
        turn_count=4,
        summary=summary,
    )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        set_conversation_state(
            session, conversation, ConvState.BOT, cause="panel:return"
        )
        session.commit()

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        assert conversation.state == ConvState.BOT
        assert conversation.turn_count == 4
        assert conversation.summary == summary
        assert conversation.captured_data == {
            "failure": "no enciende",
            "equipment": "calefont",
            "comuna": "Ñuñoa",
            "name": "Ana",
            "address": "Avenida Siempre Viva 742",
            "_skipped": ["email"],
            "_asked": {"address": 2},
        }
        assert "_pending" not in conversation.captured_data
        state = ConversationState.from_db(session, conv_id)
        assert state.summary == summary
        assert state.turn == 5
        assert "_pending" not in state.captured
        assert _missing_fields(state.captured, CAPTURE_FIELD_ORDER) == [
            "availability"
        ]


def test_t5_return_to_bot_next_inbound_keeps_operator_context_and_prompt_carries_summary(
    mock_openai_chat,
):
    from app.chat.nodes.capture import CAPTURE_FIELD_ORDER, _missing_fields
    from app.chat.nodes.respond import respond
    from app.chat.state import set_conversation_state

    summary = "Resumen del operador: cliente espera respuesta sobre su calefont."
    captured = {
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "name": "Ana",
        "address": "Avenida Siempre Viva 742",
        "_skipped": ["email"],
        "_pending": ["address"],
        "_asked": {"address": 2},
    }
    base = datetime(2026, 1, 4, 10, 0, tzinfo=timezone.utc)
    conv_id, _ = _seed_conversation(
        state=ConvState.HUMAN,
        captured=captured,
        turn_count=2,
        summary=summary,
    )
    _add_message(
        conv_id,
        "Necesito ayuda con mi calefont",
        direction=MessageDirection.INBOUND,
        created_at=base,
        wamid="wamid.t5.customer1",
    )
    _add_message(
        conv_id,
        "Hola, soy la operadora Ana. Ya revisé tu caso.",
        direction=MessageDirection.OUTBOUND,
        created_at=base + timedelta(minutes=1),
        status=MessageStatus.PROCESSED,
    )

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        set_conversation_state(
            session, conversation, ConvState.BOT, cause="panel:return"
        )
        session.commit()

    current_id = _add_message(
        conv_id,
        "sigo esperando respuesta sobre mi calefont",
        created_at=base + timedelta(minutes=10),
        wamid="wamid.t5.customer2",
    )

    with SessionLocal() as session:
        state = ConversationState.from_db(
            session, conv_id, through_message_id=current_id
        )

    assert state.summary == summary
    assert "_pending" not in state.captured
    assert state.captured["failure"] == "no enciende"
    assert state.captured["_skipped"] == ["email"]
    assert state.turn == 3
    assert _missing_fields(state.captured, CAPTURE_FIELD_ORDER) == ["availability"]
    assert [entry["text"] for entry in state.window] == [
        "Necesito ayuda con mi calefont",
        "Hola, soy la operadora Ana. Ya revisé tu caso.",
        "sigo esperando respuesta sobre mi calefont",
    ]
    assert any(
        entry["direction"] == "outbound"
        and entry["text"] == "Hola, soy la operadora Ana. Ya revisé tu caso."
        for entry in state.window
    )

    state.intent = "consulta"
    state.cost_mode = "normal"
    state.memory_context = ""
    state.template_id = None
    state.retrieval = [{"content": "Contenido de prueba de la base de conocimiento."}]
    result = respond(state)

    assert result["replies"]
    respond_calls = [
        body
        for body in mock_openai_chat
        if "<kb>" in body["messages"][-1]["content"]
    ]
    assert respond_calls
    user = respond_calls[-1]["messages"][-1]["content"]
    conversation_block = user.split("<conversation>")[1].split("</conversation>")[0]
    assert summary in conversation_block
    assert "Asistente: Hola, soy la operadora Ana. Ya revisé tu caso." in conversation_block


def test_t5_handoff_fallback_summary_is_shared_and_reaches_prompt_after_return(
    monkeypatch, mock_openai_chat
):
    from app.chat.nodes.handoff import handoff
    from app.chat.nodes.respond import respond
    from app.chat.state import set_conversation_state

    def fail_summary(state, customer):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", fail_summary)
    captured = {
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "_skipped": ["email"],
        "_pending": ["address"],
    }
    conv_id, _ = _seed_conversation(
        captured=captured,
        turn_count=3,
        summary="Resumen obsoleto de un handoff anterior.",
    )
    base = datetime(2026, 1, 4, 10, 0, tzinfo=timezone.utc)
    old_id = _add_message(
        conv_id,
        "Hola, necesito ayuda con mi calefont",
        created_at=base,
        wamid="wamid.handoff.fallback.old",
    )
    with SessionLocal() as session:
        state = ConversationState.from_db(
            session, conv_id, through_message_id=old_id
        )
    state.case = {
        "service": "calefont",
        "priority": "alta",
        "status": "en_evaluacion",
    }

    result = handoff(state)

    expected = "Motivo: calefont. Clasificación: prioridad alta, estado en_evaluacion."
    assert result["summary"] == expected
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        case = session.scalar(select(Case).where(Case.conversation_id == conv_id))
        assert conversation.state == ConvState.HUMAN
        assert conversation.summary == expected
        assert case.summary == expected
        assert case.bundle["summary"] == expected

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        set_conversation_state(
            session, conversation, ConvState.BOT, cause="panel:return"
        )
        session.commit()
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        assert conversation.summary == expected
        assert "_pending" not in conversation.captured_data
        assert conversation.captured_data["failure"] == "no enciende"
        assert conversation.captured_data["equipment"] == "calefont"
        assert conversation.captured_data["_skipped"] == ["email"]
        assert session.get(Message, old_id).text == (
            "Hola, necesito ayuda con mi calefont"
        )

    _add_message(
        conv_id,
        "Hola, soy la operadora Ana.",
        direction=MessageDirection.OUTBOUND,
        created_at=base + timedelta(minutes=1),
        status=MessageStatus.PROCESSED,
    )
    current_id = _add_message(
        conv_id,
        "sigo esperando respuesta",
        created_at=base + timedelta(minutes=10),
        wamid="wamid.handoff.fallback.new",
    )
    with SessionLocal() as session:
        state = ConversationState.from_db(
            session, conv_id, through_message_id=current_id
        )
    assert state.summary == expected
    assert "_pending" not in state.captured
    assert state.captured["failure"] == "no enciende"

    state.intent = "consulta"
    state.cost_mode = "normal"
    state.memory_context = ""
    state.template_id = None
    state.retrieval = [{"content": "Contenido de prueba de la base de conocimiento."}]
    reply_result = respond(state)

    assert reply_result["replies"]
    respond_calls = [
        body
        for body in mock_openai_chat
        if "<kb>" in body["messages"][-1]["content"]
    ]
    assert respond_calls
    user = respond_calls[-1]["messages"][-1]["content"]
    conversation_block = user.split("<conversation>")[1].split("</conversation>")[0]
    assert expected in conversation_block
    assert "Asistente: Hola, soy la operadora Ana." in conversation_block


def test_t5_handoff_summary_survives_24h_inactivity_reset(monkeypatch):
    from app.chat.nodes.handoff import handoff
    from app.chat.state import set_conversation_state

    def fail_summary(state, customer):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr("app.chat.nodes.handoff.generate_summary", fail_summary)
    now = datetime.now(timezone.utc)
    captured = {
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "_skipped": ["email"],
        "_pending": ["address"],
    }
    conv_id, customer_id = _seed_conversation(
        captured=captured,
        turn_count=3,
        summary="Resumen obsoleto de un handoff anterior.",
    )
    old_id = _add_message(
        conv_id,
        "Hola, necesito ayuda con mi calefont",
        created_at=now - RESET_AFTER - timedelta(hours=2),
        wamid="wamid.handoff.reset.old",
    )
    with SessionLocal() as session:
        state = ConversationState.from_db(
            session, conv_id, through_message_id=old_id
        )
    state.case = {"service": "calefont"}

    result = handoff(state)
    expected = "Motivo: calefont."
    assert result["summary"] == expected

    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        set_conversation_state(
            session, conversation, ConvState.BOT, cause="panel:return"
        )
        session.commit()

    seen: list[ConversationState] = []
    _stub_graph(monkeypatch, seen)
    current_id = _add_message(
        conv_id,
        "nuevo mensaje tras 24 h",
        created_at=now,
        wamid="wamid.handoff.reset.new",
    )
    _run_message(current_id)

    assert [state.turn for state in seen] == [1]
    assert seen[0].summary == expected
    assert "_pending" not in seen[0].captured
    assert seen[0].captured["failure"] == "no enciende"
    assert seen[0].captured["_skipped"] == ["email"]
    assert len(_events(conv_id, "inactivity_reset")) == 1
    with SessionLocal() as session:
        conversation = session.get(Conversation, conv_id)
        assert conversation.turn_count == 1
        assert conversation.summary == expected
        assert conversation.captured_data == {
            "failure": "no enciende",
            "equipment": "calefont",
            "comuna": "Ñuñoa",
            "_skipped": ["email"],
        }
        assert session.get(Message, old_id).text == (
            "Hola, necesito ayuda con mi calefont"
        )
        assert session.get(Customer, customer_id).phone_e164 == PHONE


# ---------------------------------------------------------------------------
# S6 — WhatsApp reply window and internal conversation state are independent
# ---------------------------------------------------------------------------


def test_s6_state_transitions_never_change_reply_window_open():
    from app.chat.state import set_conversation_state

    now = datetime.now(timezone.utc)
    for index, (inbound_age, expected_open) in enumerate(
        (
            (timedelta(hours=1), True),
            (timedelta(hours=26), False),
        )
    ):
        phone = PHONE if index == 0 else f"+5691234000{index + 2}"
        conv_id, _ = _seed_conversation(phone=phone)
        _add_message(
            conv_id,
            "mensaje del cliente",
            direction=MessageDirection.INBOUND,
            created_at=now - inbound_age,
            wamid=f"wamid.s6.transitions.{index}",
        )
        with SessionLocal() as session:
            conversation = session.get(Conversation, conv_id)
            before = reply_window(session, conversation, now=now)
            assert before["open"] is expected_open

            for target in (ConvState.HUMAN, ConvState.CLOSED):
                set_conversation_state(
                    session, conversation, target, cause="s6-independence"
                )
                session.flush()
                after = reply_window(session, conversation, now=now)
                assert after["open"] is expected_open
                assert after["latest_inbound_id"] == before["latest_inbound_id"]
                assert after["latest_inbound_at"] == before["latest_inbound_at"]
            session.commit()
            assert conversation.state == ConvState.CLOSED


def test_s6_window_expiring_and_reopening_never_changes_state():
    now = datetime.now(timezone.utc)
    for index, initial_state in enumerate(
        (ConvState.BOT, ConvState.HUMAN, ConvState.CLOSED)
    ):
        phone = f"+569123411{index:02d}"
        conv_id, _ = _seed_conversation(phone=phone, state=initial_state)
        _add_message(
            conv_id,
            "inbound antiguo",
            direction=MessageDirection.INBOUND,
            created_at=now - timedelta(hours=30),
        )
        with SessionLocal() as session:
            conversation = session.get(Conversation, conv_id)
            assert reply_window(session, conversation, now=now)["open"] is False
            assert conversation.state == initial_state

        _add_message(
            conv_id,
            "inbound nuevo",
            direction=MessageDirection.INBOUND,
            created_at=now,
        )
        with SessionLocal() as session:
            conversation = session.get(Conversation, conv_id)
            assert reply_window(session, conversation, now=now)["open"] is True
            assert conversation.state == initial_state
