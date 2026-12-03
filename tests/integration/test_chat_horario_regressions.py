"""Regressions for the silent availability turn and the explained address (S1/S2).

Written by the independent verifier that found the defects, promoted from its
scratch probes because they are exactly what a later refactor would reintroduce:
F1 -- an unsent capture question must not charge the ask budget (`_asked`),
including the consent counter; F2 -- derivations, the exhausted-attempt handoff
and the stored-contact offer raised while computing that unsent question must
still be delivered; F3 -- the rejected-address motive names the street and number
when the validator knows them and stays generic when it does not.
"""

import uuid
from datetime import datetime, time, timezone

import psycopg
import pytest
from sqlalchemy import select

from app.chat.graph import run_conversation
from app.chat.nodes import capture as capture_node
from app.chat.state import ConversationState, get_or_create_conversation
from app.db import SessionLocal
from app.models import (
    Conversation,
    ConversationEvent,
    Customer,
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
def clean_probe_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, technician_availability, technician_weekly_schedule, "
            "audit_log, conversation_events, cases, messages, conversations, customers, users "
            "RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture(autouse=True)
def deterministic_phrasing(monkeypatch):
    monkeypatch.setattr(
        capture_node, "phrase", lambda _session, _key, rendered, **_kw: rendered
    )


def _start(captured=None, *, stored_contact=False):
    with SessionLocal() as session:
        phone = f"+5691{uuid.uuid4().int % 10_000_000:07d}"
        customer = get_or_create_customer(session, phone)
        if stored_contact:
            customer.comuna = "Ñuñoa"
            customer.address = "Avenida Irarrázaval 40"
            customer.email = "ana@example.cl"
        conversation = get_or_create_conversation(session, customer, customer.phone_e164)
        conversation.captured_data = dict(captured or {})
        conversation.turn_count = 1
        now = datetime.now(timezone.utc)
        set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6, 7], "open": "00:00", "close": "23:59"}],
        )
        technician = User(
            username=f"probe-tech-{uuid.uuid4().hex[:10]}",
            password_hash="t",
            role=UserRole.TECNICO,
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
        return dict(session.get(Conversation, conversation_id).captured_data or {})


def _causes(conversation_id):
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(ConversationEvent.cause).where(
                    ConversationEvent.conversation_id == conversation_id
                )
            ).all()
        )


def _saturday(monkeypatch, *, comuna=None):
    from app.chat import graph

    original = graph.classify_intent

    def classify(state):
        result = original(state)
        text = (state.window[-1].get("text") or "").casefold() if state.window else ""
        if "sábado" in text:
            extracted = {**(result.get("extracted") or {}), "availability": "sábado"}
            if comuna:
                extracted["comuna"] = comuna
            return {**result, "extracted": extracted}
        return result

    monkeypatch.setattr(graph, "classify_intent", classify)


# ---- F1: the unsent question must not charge the counters -------------------

def test_f1_asked_counter_unchanged_and_next_turn_asks_normally(
    mock_openai_chat, monkeypatch
):
    _saturday(monkeypatch)
    cid = _start({"_pending": ["failure"], "_asked": {"failure": 1}})

    preview = _turn(cid, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.p1")
    assert len(preview) == 1, preview
    after_preview = _captured(cid)
    assert after_preview["_asked"] == {"failure": 1}, after_preview["_asked"]
    assert after_preview["_pending"] == ["failure"], after_preview["_pending"]
    assert after_preview["availability"] == "sábado"

    asked_next = _turn(cid, "ok", "wamid.p2")
    assert asked_next, "no question on the next turn"
    after_ok = _captured(cid)
    print("AFTER_OK_ASKED=", after_ok["_asked"], "REPLY=", asked_next)
    assert REPLY_TEXT_DEFAULTS["handoff_campo_sin_respuesta"] not in asked_next
    assert "campo_sin_respuesta" not in _causes(cid), _causes(cid)
    assert after_ok["_asked"]["failure"] == 1, after_ok["_asked"]


def test_f1_consent_counter_untouched_by_silent_turn(
    mock_openai_chat, monkeypatch
):
    _saturday(monkeypatch)
    cid = _start(
        {
            "failure": "no enciende",
            "equipment": "calefont",
            "comuna": "Ñuñoa",
            "availability": "mañana",
            "name": "Ana",
            "email": "ana@example.cl",
            "address": "Avenida Irarrázaval 40",
            "_pending": ["consent"],
            "_asked": {"failure": 1},
        }
    )

    preview = _turn(cid, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.c1")
    assert len(preview) == 1, preview
    captured = _captured(cid)
    assert "consent" not in captured["_asked"], captured["_asked"]
    assert captured["_pending"] == "consent"

    granted = _turn(cid, "sí", "wamid.c2")
    assert granted, "no reply to the consent answer"
    assert _captured(cid)["_asked"].get("consent") == 1 or _captured(cid).get("consent")


# ---- F2: derivations raised inside the silent capture must be delivered ----

def _messages(conversation_id):
    with SessionLocal() as session:
        return list(
            session.scalars(
                select(Message.text).where(
                    Message.conversation_id == conversation_id,
                    Message.direction == MessageDirection.OUTBOUND,
                )
            ).all()
        )


def test_f2_out_of_coverage_derivation_is_delivered(mock_openai_chat):
    cid = _start(
        {"_pending": ["failure"], "_asked": {"failure": 1}, "comuna": "Maipú"}
    )
    replies = _turn(
        cid, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.o1"
    )
    expected = REPLY_TEXT_DEFAULTS["handoff_cobertura"].replace(
        "{{comuna}}", "Maipú"
    ).replace("{{equipo}}", "equipo")
    print("OUT_OF_COVERAGE_REPLIES=", replies)
    assert expected in replies, replies
    assert "handoff:cobertura" in _causes(cid)


def test_f2_exhausted_handoff_is_delivered(mock_openai_chat):
    cid = _start({"_pending": ["failure"], "_asked": {"failure": 2}})
    replies = _turn(
        cid, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.e1"
    )
    print("EXHAUSTED_REPLIES=", replies)
    assert REPLY_TEXT_DEFAULTS["handoff_campo_sin_respuesta"] in replies, replies
    assert "handoff:campo_sin_respuesta" in _causes(cid)


def test_f2_stored_contact_offer_is_delivered(mock_openai_chat):
    cid = _start(
        {
            "failure": "no enciende",
            "equipment": "calefont",
            "availability": "mañana",
            "name": "Ana",
            "_pending": ["failure"],
            "_asked": {"failure": 1},
        },
        stored_contact=True,
    )
    replies = _turn(
        cid, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.s1"
    )
    print("STORED_CONTACT_REPLIES=", replies)
    assert len(replies) == 2, replies
    assert "Avenida Irarrázaval 40" in replies[1], replies[1]


# ---- item 5: how many messages does an answered turn send? -----------------

def test_message_count_plain_vs_out_of_coverage(mock_openai_chat, monkeypatch):
    _saturday(monkeypatch)
    plain = _start({"_pending": ["failure"], "_asked": {"failure": 1}})
    _turn(plain, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.m1")
    plain_out = _messages(plain)

    ooc = _start({"_pending": ["failure"], "_asked": {"failure": 1}, "comuna": "Maipú"})
    _turn(ooc, "El sábado me acomoda, ¿tienen disponibilidad?", "wamid.m2")
    ooc_out = _messages(ooc)

    print("PLAIN_OUTBOUND=", plain_out)
    print("OOC_OUTBOUND=", ooc_out)
    assert len(plain_out) == 1, plain_out
    assert len(ooc_out) == 2, ooc_out


# ---- F3 / S2: the address motive ------------------------------------------

def _address_state(customer_id, conversation_id, text, *, asked=1):
    data = {
        "failure": "no enciende",
        "equipment": "calefont",
        "comuna": "Ñuñoa",
        "availability": "mañana",
        "name": "Ana",
        "email": "ana@example.cl",
        "consent": "si",
        "_pending": ["address"],
        "_asked": {"address": asked},
    }
    return ConversationState(
        customer_id=customer_id,
        conversation_id=conversation_id,
        phone="+56912345678",
        captured=data,
        extracted={"address": text},
        window=[{"text": text}],
    )


def _customer_and_conversation():
    with SessionLocal() as session:
        customer = get_or_create_customer(session, "+56912345678")
        conversation = get_or_create_conversation(session, customer, customer.phone_e164)
        session.commit()
        return customer.id, conversation.id


def test_f3_motive_names_street_and_number_then_stays_clean():
    customer_id, conversation_id = _customer_and_conversation()

    first = capture_node.capture(
        _address_state(customer_id, conversation_id, "Avenida Irarrázaval 65")
    )
    print("FIRST_REASK=", first["replies"])
    assert "el número 65 no aparece en AVENIDA IRARRAZAVAL" in first["replies"][0]
    assert "pin de WhatsApp" in first["replies"][0]
    assert "¿Cuál es tu dirección?" not in first["replies"][0]

    second = capture_node.capture(
        _address_state(customer_id, conversation_id, "Pasaje Inexistente 912")
    )
    print("SECOND_REASK=", second["replies"])
    assert "Irarrázaval" not in second["replies"][0], second["replies"][0]
    assert "65 no aparece" not in second["replies"][0], second["replies"][0]


def test_f3_generic_when_the_validator_does_not_know_the_street():
    assert capture_node._address_reason_motive(
        "number_outside_ranges", street_name=None, number="01"
    ) == "ese número no aparece en esa calle"
    assert capture_node._address_reason_motive("unparseable") == (
        "no se pudo leer la dirección"
    )
    assert capture_node._address_reason_motive(None) == "no pude comprobarla"


def test_s2_pin_offered_only_on_the_last_allowed_ask():
    customer_id, conversation_id = _customer_and_conversation()

    courtesy = capture_node.capture(
        _address_state(customer_id, conversation_id, "Avenida Irarrázaval 65", asked=0)
    )
    print("COURTESY_REASK=", courtesy["replies"])
    assert "No pude validar esa dirección" in courtesy["replies"][0]
    assert "pin de WhatsApp" not in courtesy["replies"][0]

    fallback = capture_node.capture(
        _address_state(customer_id, conversation_id, "Avenida Irarrázaval 65", asked=2)
    )
    captured = fallback["captured"]
    print("MAX_ASKS_FALLBACK=", captured.get("address"), captured.get("direccion_estado"))
    assert captured.get("address") == "Avenida Irarrázaval 65"
    assert captured.get("direccion_estado") == "cliente"
