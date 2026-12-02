"""Regression tests for capture work after an already-answered chat turn."""

from datetime import datetime, time, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.state import get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    Conversation,
    ConversationEvent,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    TechnicianWeeklySchedule,
    User,
    UserRole,
)
from app.services import technician_schedule
from app.services.customers import get_or_create_customer
from app.services.settings import REPLY_TEXT_DEFAULTS, set_setting
from _testdb import admin_database_url


@pytest.fixture(autouse=True)
def clean_silent_turn_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, technician_availability, technician_weekly_schedule, "
            "audit_log, conversation_events, cases, messages, conversations, customers, users "
            "RESTART IDENTITY CASCADE"
        )


def _start(*, pending="failure", comuna=None):
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conversation = get_or_create_conversation(session, customer, customer.phone_e164)
        conversation.captured_data = {
            "_pending": [pending],
            "_asked": {pending: 1},
        }
        if comuna is not None:
            conversation.captured_data["comuna"] = comuna
        conversation.turn_count = 1
        now = datetime.now(timezone.utc)
        set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6, 7], "open": "00:00", "close": "23:59"}],
        )
        technician = User(
            username="silent-turn-tech", password_hash="test", role=UserRole.TECNICO
        )
        session.add(technician)
        session.flush()
        for weekday in range(1, 8):
            session.add(
                TechnicianWeeklySchedule(
                    technician_id=technician.id,
                    weekday=weekday,
                    opens_at=time(9, 0),
                    closes_at=time(17, 0),
                )
            )
        session.flush()
        technician_schedule.materialize(session, technician.id, now)
        session.commit()
        return conversation.id


def _turn(conversation_id, text, wamid):
    with SessionLocal() as session:
        message = Message(
            wamid=wamid,
            conversation_id=conversation_id,
            direction=MessageDirection.INBOUND,
            msg_type=MessageType.TEXT,
            text=text,
            status=MessageStatus.RECEIVED,
        )
        session.add(message)
        session.commit()
        replies = run_conversation(session, message)
        session.commit()
        return replies


def _captured(conversation_id):
    with SessionLocal() as session:
        return session.get(Conversation, conversation_id).captured_data or {}


def _extract_preview_fields(monkeypatch):
    from app.chat import graph

    original = graph.classify_intent

    def classify_with_fields(state):
        result = original(state)
        text = (state.window[-1].get("text") or "").casefold() if state.window else ""
        if "sábado" in text:
            extracted = {**(result.get("extracted") or {}), "availability": "sábado"}
            if "maipú" in text:
                extracted["comuna"] = "Maipú"
            return {**result, "extracted": extracted}
        return result

    monkeypatch.setattr(graph, "classify_intent", classify_with_fields)


def test_preview_turn_does_not_spend_pending_ask_budget(mock_openai_chat, monkeypatch):
    _extract_preview_fields(monkeypatch)
    conversation_id = _start()

    preview = _turn(
        conversation_id,
        "El sábado me acomoda, ¿tienen disponibilidad?",
        "wamid.silent.preview",
    )
    assert len(preview) == 1

    _turn(conversation_id, "ok", "wamid.silent.ok")

    captured = _captured(conversation_id)
    assert captured["_asked"]["failure"] == 1
    assert "campo_sin_respuesta" not in _causes(conversation_id)


def test_out_of_coverage_derivation_is_delivered_on_answered_turn(mock_openai_chat):
    conversation_id = _start(comuna="Maipú")

    replies = _turn(
        conversation_id,
        "El sábado me acomoda, ¿tienen disponibilidad?",
        "wamid.silent.coverage",
    )

    expected = REPLY_TEXT_DEFAULTS["handoff_cobertura"].replace(
        "{{comuna}}", "Maipú"
    ).replace("{{equipo}}", "equipo")
    assert expected in replies
    assert "handoff:cobertura" in _causes(conversation_id)


def test_plain_answered_turn_keeps_preference_and_pending_without_an_extra_ask(
    mock_openai_chat, monkeypatch,
):
    _extract_preview_fields(monkeypatch)
    conversation_id = _start()

    replies = _turn(
        conversation_id,
        "El sábado me acomoda, ¿tienen disponibilidad?",
        "wamid.silent.preference",
    )

    captured = _captured(conversation_id)
    assert len(replies) == 1
    assert captured["availability"] == "sábado"
    assert captured["_pending"] == ["failure"]


def _causes(conversation_id):
    with SessionLocal() as session:
        return list(session.scalars(
            select(ConversationEvent.cause).where(
                ConversationEvent.conversation_id == conversation_id
            )
        ).all())
