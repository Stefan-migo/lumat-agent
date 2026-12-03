"""Integration coverage for the availability coverage gate (T1/T2, S1-S3)."""

from datetime import date, datetime, time, timezone
from types import SimpleNamespace

import psycopg
import pytest

from app.chat.nodes import configured_answers
from app.chat.state import ConversationState
from app.db import SessionLocal
from app.models import Customer
from app.services.settings import REPLY_TEXT_DEFAULTS, set_setting
from _testdb import admin_database_url


@pytest.fixture(autouse=True)
def clean_cobertura_preview_db(migrated_db):
    with psycopg.connect(admin_database_url(), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE settings, audit_log, conversation_events, cases, messages, "
            "conversations, customers, users RESTART IDENTITY CASCADE"
        )


def _state(text: str, *, captured=None) -> ConversationState:
    return ConversationState(
        customer_id=1,
        conversation_id=1,
        phone="+56912345678",
        turn=2,
        intent="consulta",
        window=[{"id": 1, "text": text}],
        captured=captured or {},
    )


def _known_customer(session, comuna):
    customer = Customer(phone_e164="+56912345678", comuna=comuna)
    session.add(customer)
    session.flush()
    return customer


def _mock_preview(monkeypatch):
    calls = []
    monkeypatch.setattr(
        configured_answers, "datetime",
        SimpleNamespace(now=lambda tz=None: datetime(2026, 12, 1, tzinfo=timezone.utc)),
    )
    monkeypatch.setattr(configured_answers, "_local_today", lambda *_args: date(2026, 12, 1))
    monkeypatch.setattr(
        configured_answers, "open_slots_for_assignment",
        lambda *_args, **kwargs: calls.append(kwargs) or [
            (1, date(2026, 12, 5), time(9, 0)),
            (1, date(2026, 12, 5), time(9, 30)),
        ],
    )
    return calls


def test_known_uncovered_commune_gets_existing_coverage_explanation_without_slots(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, "Maipú")
        set_setting(session, "coverage.communes", ["Ñuñoa"])
        reply_texts = {**REPLY_TEXT_DEFAULTS, "coverage_out_of_area": "Sin cobertura en {{comuna}}."}
        set_setting(session, "reply.texts", reply_texts)
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Tienen disponibilidad para reservar?"),
        )
    assert reply == "Sin cobertura en Maipú."
    assert "09:00" not in reply
    assert calls == []


def test_known_covered_commune_keeps_the_existing_slot_preview(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, "ñuñoa")
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Tienen disponibilidad para reservar?"),
        )
    assert reply == "Tengo disponibilidad el sábado 5. ¿Te sirve alguno de esos días?"
    assert len(calls) == 1


def test_unknown_commune_affirms_a_served_named_day_then_asks_for_commune(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Hay disponibilidad el sábado?"),
        )
    assert reply == "Sí, atendemos el sábado 05/12. Para confirmarte que llegamos hasta allá, ¿en qué comuna estás?"
    assert calls == []


def test_unknown_commune_without_a_day_asks_for_commune_without_slots(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Tienen disponibilidad para reservar?"),
        )
    assert reply == "Para confirmarte la disponibilidad necesito saber tu comuna. ¿En qué comuna estás?"
    assert calls == []


def test_unknown_commune_does_not_affirm_a_day_the_schedule_closes(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Hay disponibilidad el sábado?"),
        )
    assert reply == "Las visitas se agendan de lunes a viernes, de 09:00 a 18:00."
    assert calls == []


def test_known_covered_schedule_turn_still_gets_hours_answer(monkeypatch):
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, "Ñuñoa")
        set_setting(session, "hours.schedule", [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}])
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Qué horario tienen los sábados?"),
        )
    assert reply == "Las visitas se agendan de lunes a sábado, de 09:00 a 18:00."
    assert calls == []


def test_capture_skip_sentinel_asks_for_the_commune(monkeypatch):
    """S2: "unknown" is capture's sentinel for a skipped answer, not a commune."""
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "coverage.communes", ["Ñuñoa"])
        set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}],
        )
        session.flush()
        reply = configured_answers.configuration_reply(
            session,
            _state("¿Tienen disponibilidad para reservar?", captured={"comuna": "unknown"}),
        )

    assert reply == REPLY_TEXT_DEFAULTS["availability_ask_commune"]
    assert "unknown" not in reply
    assert calls == []


def test_franja_only_turn_never_affirms_an_unserved_time_of_day(monkeypatch):
    """S2: a franja is a time-of-day claim the day alone cannot confirm."""
    calls = _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "coverage.communes", ["Ñuñoa"])
        set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "12:00"}],
        )
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Tienen disponibilidad en la tarde?")
        )

    assert "atendemos la tarde" not in reply
    assert calls == []


def test_hours_beyond_the_configured_week_are_not_affirmed(monkeypatch):
    """S2: the affirmation covers only what the schedule serves."""
    _mock_preview(monkeypatch)
    with SessionLocal() as session:
        _known_customer(session, None)
        set_setting(session, "coverage.communes", ["Ñuñoa"])
        set_setting(
            session,
            "hours.schedule",
            [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "12:00"}],
        )
        session.flush()
        reply = configured_answers.configuration_reply(
            session, _state("¿Tienen disponibilidad el sábado a partir de las 17:00?")
        )

    assert "a partir de las 17:00" not in reply
