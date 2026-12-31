"""F4.1 T1 — LLM measurement ledger, rates, instrumentation and control separation."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import (
    AuditLog,
    Conversation,
    Customer,
    InternalChatMessage,
    InternalChatThread,
    LlmUsageEvent,
    Message,
    MessageDirection,
    MessageStatus,
    MessageType,
    User,
    UserRole,
)
from app.chat import phrasing
from app.services import costs, relations, tukulpan
from app.services.settings import get_setting, set_setting


def _conversation(session, phone: str = "+56990000001") -> Conversation:
    customer = Customer(phone_e164=phone)
    session.add(customer)
    session.flush()
    conv = Conversation(customer_id=customer.id, wa_phone=phone)
    session.add(conv)
    session.flush()
    return conv


def _message(session, conv: Conversation, **kwargs) -> Message:
    row = Message(
        conversation_id=conv.id,
        direction=MessageDirection.OUTBOUND,
        msg_type=MessageType.TEXT,
        text="ok",
        status=MessageStatus.PROCESSED,
        **kwargs,
    )
    session.add(row)
    session.flush()
    return row


def _thread(session) -> tuple[InternalChatThread, User]:
    user = User(username=f"u-{id(session)}", password_hash="x", role=UserRole.ADMIN)
    session.add(user)
    session.flush()
    thread = InternalChatThread(user_id=user.id)
    session.add(thread)
    session.flush()
    return thread, user


def test_measurement_rates_builtin_values_and_unknown():
    with SessionLocal() as session:
        conv = _conversation(session)
        msg = _message(session, conv)
        deepseek_id = costs.record_llm_usage(
            session,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            dedupe_key="t:deepseek",
            message_id=msg.id,
        )
        gemini_id = costs.record_llm_usage(
            session,
            origin="assistant",
            purpose="planner",
            provider="openrouter",
            model="google/gemini-2.5-flash",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            dedupe_key="t:gemini",
        )
        unknown_id = costs.record_llm_usage(
            session,
            origin="other",
            purpose="relations_judge",
            provider=None,
            model="no-such-model",
            prompt_tokens=100,
            completion_tokens=100,
            dedupe_key="t:unknown",
        )
        session.commit()

        deepseek = session.get(LlmUsageEvent, deepseek_id)
        assert deepseek.cost_usd == Decimal("1.370000")
        assert deepseek.rate_source == "builtin:2026-09-11"
        assert deepseek.rate_effective_date == date(2026, 9, 11)
        assert deepseek.rate_in_per_1m == Decimal("0.270000")
        assert deepseek.rate_out_per_1m == Decimal("1.100000")

        gemini = session.get(LlmUsageEvent, gemini_id)
        assert gemini.cost_usd == Decimal("2.800000")
        assert gemini.rate_source == "builtin:2026-09-25"
        assert gemini.rate_effective_date == date(2026, 9, 25)
        assert gemini.rate_in_per_1m == Decimal("0.300000")
        assert gemini.rate_out_per_1m == Decimal("2.500000")

        unknown = session.get(LlmUsageEvent, unknown_id)
        assert unknown.cost_usd is None
        assert unknown.rate_source == "unknown"
        assert unknown.rate_effective_date is None
        assert unknown.rate_in_per_1m is None
        assert unknown.rate_out_per_1m is None


def test_measurement_rate_setting_precedence_and_history_immutability():
    with SessionLocal() as session:
        set_setting(
            session,
            "cost.measurement_rates",
            {
                "openrouter:my-model": {
                    "input_per_1m": 1.0,
                    "output_per_1m": 2.0,
                    "effective_date": "2026-12-01",
                },
                "my-other": {"input_per_1m": 3.0, "output_per_1m": 4.0},
                "gpt-4o-mini": {"input_per_1m": 9.0, "output_per_1m": 9.0},
            },
        )
        session.commit()

    with SessionLocal() as session:
        first_id = costs.record_llm_usage(
            session,
            origin="other",
            purpose="planner",
            provider="openrouter",
            model="my-model",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            dedupe_key="rate:provider-model",
        )
        second_id = costs.record_llm_usage(
            session,
            origin="other",
            purpose="planner",
            provider=None,
            model="my-other",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            dedupe_key="rate:model",
        )
        overridden_id = costs.record_llm_usage(
            session,
            origin="other",
            purpose="planner",
            provider="openai",
            model="gpt-4o-mini",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            dedupe_key="rate:override",
        )
        session.commit()

        first = session.get(LlmUsageEvent, first_id)
        assert first.cost_usd == Decimal("1.000000")
        assert first.rate_source == "setting"
        assert first.rate_effective_date == date(2026, 12, 1)
        second = session.get(LlmUsageEvent, second_id)
        assert second.cost_usd == Decimal("7.000000")
        assert second.rate_source == "setting"
        assert second.rate_in_per_1m == Decimal("3.000000")
        assert overridden_id is not None

        # Changing prices later never rewrites a recorded row.
        set_setting(session, "cost.measurement_rates", {})
        session.commit()

    with SessionLocal() as session:
        stored = session.get(LlmUsageEvent, first_id)
        assert stored.cost_usd == Decimal("1.000000")
        assert stored.rate_source == "setting"
        assert stored.rate_in_per_1m == Decimal("1.000000")


def test_measurement_rates_are_independent_of_control_llm_rates():
    with SessionLocal() as session:
        assert get_setting(session, "cost.measurement_rates") == {}
        set_setting(
            session,
            "cost.llm_rates",
            {"gpt-4o-mini": {"input_per_1m": 100.0, "output_per_1m": 100.0}},
        )
        session.commit()
        thread, _ = _thread(session)
        target = InternalChatMessage(
            thread_id=thread.id,
            author="assistant",
            content="reply",
            status="processed",
        )
        session.add(target)
        session.flush()
        control_cost = costs.record_llm_cost(
            session,
            target=target,
            call_key="run-1:planner",
            model="gpt-4o-mini",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            origin="assistant",
            purpose="planner",
            provider="openai",
        )
        session.commit()
        # Control uses cost.llm_rates (100/1M) ...
        assert control_cost == Decimal("100")
        assert float(target.cost_llm) == pytest.approx(100.0)
        # ... while measurement still uses the built-in reference rate (0.15/1M).
        row = session.scalar(select(LlmUsageEvent))
        assert row.cost_usd == Decimal("0.150000")
        assert row.rate_source == "builtin:2026-09-11"


def test_record_llm_usage_dedupes_and_never_raises():
    with SessionLocal() as session:
        first = costs.record_llm_usage(
            session,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=100,
            completion_tokens=10,
            dedupe_key="dup:1",
        )
        second = costs.record_llm_usage(
            session,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=100,
            completion_tokens=10,
            dedupe_key="dup:1",
        )
        session.commit()
        assert first is not None
        assert second is None
        assert session.scalar(select(func.count(LlmUsageEvent.id))) == 1

    class BrokenSession:
        def begin_nested(self):
            raise RuntimeError("db down")

    assert costs.record_llm_usage(
        BrokenSession(),
        origin="chatbot",
        purpose="respond",
        provider="deepseek",
        model="deepseek-chat",
        prompt_tokens=1,
        completion_tokens=1,
        dedupe_key="broken",
    ) is None


def test_record_llm_cost_chatbot_ledger_and_dedupe_key():
    with SessionLocal() as session:
        conv = _conversation(session)
        msg = _message(session, conv)
        costs.record_llm_cost(
            session,
            message_id=msg.id,
            model="gpt-4o-mini",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
        )
        costs.record_llm_cost(
            session,
            message_id=msg.id,
            model="gpt-4o-mini",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
        )
        session.commit()
        rows = list(session.scalars(select(LlmUsageEvent)))
        assert len(rows) == 1
        row = rows[0]
        assert row.origin == "chatbot"
        assert row.purpose == "respond"
        assert row.provider == "deepseek"
        assert row.dedupe_key == f"chatbot:respond:{msg.id}"
        assert row.message_id == msg.id
        assert row.cost_usd == Decimal("0.150000")
        # Control keeps its existing accumulation.
        assert float(msg.cost_llm) == pytest.approx(0.30)


def test_record_llm_cost_chatbot_without_message_id_uses_uuid_suffix():
    with SessionLocal() as session:
        costs.record_llm_cost(
            session,
            message_id=0,
            model="gpt-4o-mini",
            prompt_tokens=100_000,
            completion_tokens=0,
            origin="chatbot",
            purpose="summary",
            provider="deepseek",
        )
        session.commit()
        row = session.scalar(select(LlmUsageEvent))
        assert row.dedupe_key.startswith("chatbot:summary:")
        suffix = row.dedupe_key.rsplit(":", 1)[1]
        assert len(suffix) == 36
        assert row.message_id is None


def test_record_llm_cost_assistant_gemini_ledger_without_changing_control():
    with SessionLocal() as session:
        thread, _ = _thread(session)
        target = InternalChatMessage(
            thread_id=thread.id,
            author="assistant",
            content="reply",
            status="processed",
        )
        session.add(target)
        session.flush()
        cost = costs.record_llm_cost(
            session,
            target=target,
            call_key="run-abc:planner",
            model="google/gemini-2.5-flash",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            origin="assistant",
            purpose="planner",
            provider="openrouter",
        )
        session.commit()
        # Control still has no reference rate for gemini -> zero + diagnostic.
        assert cost == Decimal("0")
        assert float(target.cost_llm) == pytest.approx(0.0)
        assert target.assistant_metadata["cost_calls"]["run-abc:planner"]["cost"] == 0.0
        assert target.assistant_metadata["cost_diagnostics"][0]["type"] == "unknown_model"
        # Ledger records the measurability of the paid call.
        row = session.scalar(select(LlmUsageEvent))
        assert row.origin == "assistant"
        assert row.purpose == "planner"
        assert row.provider == "openrouter"
        assert row.dedupe_key == f"assistant:planner:{target.id}:run-abc:planner"
        assert row.message_id == target.id
        assert row.cost_usd == Decimal("2.800000")


def test_three_new_consumers_record_only_ledger_rows(monkeypatch):
    with SessionLocal() as session:
        conv = _conversation(session)
        message = _message(session, conv)
        thread, _ = _thread(session)
        target = InternalChatMessage(
            thread_id=thread.id,
            author="assistant",
            content="reply",
            status="processed",
        )
        session.add(target)
        session.flush()
        session.commit()

        # A failure of the operational control writer must not affect new consumers.
        monkeypatch.setattr(
            costs,
            "record_llm_cost",
            lambda *args, **kwargs: pytest.fail("new consumers must not call record_llm_cost"),
        )

        # 1. phrasing
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="¿En qué comuna estás?"))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        )
        fake_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **kwargs: completion)
            )
        )
        monkeypatch.setattr(phrasing, "get_conduct", lambda _session: {"redaccion": "llm"})
        monkeypatch.setattr(phrasing.llm, "openai_client", lambda *a, **k: fake_client)
        with SessionLocal() as inner:
            rewritten = phrasing.phrase(
                inner,
                "capture_question",
                "¿En qué comuna te encuentras?",
                facts={},
                pending=["comuna"],
            )
            assert rewritten == "¿En qué comuna estás?"
            inner.commit()

        # 2. verification
        from app.chat.assistant import verification

        verdict = json.dumps({"status": "confirmed", "reason": "checked"})
        verify_completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=verdict, tool_calls=[]))],
            usage=SimpleNamespace(prompt_tokens=200, completion_tokens=80),
        )
        verify_client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=lambda **kwargs: verify_completion)
            )
        )
        monkeypatch.setattr(
            "app.chat.assistant.nodes._assistant_client", lambda: verify_client
        )
        with SessionLocal() as inner:
            result = verification.run_verification(
                criterion="Visible in list",
                steps=[],
                evidence=[],
                client=verify_client,
                session=inner,
            )
            assert result.status == "confirmed"
            inner.commit()

        # 3. relations
        monkeypatch.setattr(relations.llm, "openai_client", lambda *a, **k: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                    "verdicts": [{
                        "candidate_id": 1,
                        "relation": "conflicts",
                        "confidence": 0.9,
                        "reason": "different",
                    }]
                })))],
                usage=SimpleNamespace(prompt_tokens=300, completion_tokens=40),
            )))
        ))
        with SessionLocal() as inner:
            old = tukulpan.upsert(
                inner,
                scope="customer",
                entity_id="rel-customer",
                topic_key="old",
                tipo=tukulpan.MemoryType.DECISION,
                titulo="old",
                contenido="The customer prefers mornings.",
            )
            current = tukulpan.upsert(
                inner,
                scope="customer",
                entity_id="rel-customer",
                topic_key="new",
                tipo=tukulpan.MemoryType.DECISION,
                titulo="new",
                contenido="The customer prefers afternoons.",
            )
            inner.flush()
            monkeypatch.setattr(relations, "find_candidates", lambda _s, _m, top_k=5: [old])
            rows = relations.judge_memory_relations(inner, current)
            assert len(rows) == 1
            inner.commit()

        with SessionLocal() as inner:
            events = list(inner.scalars(select(LlmUsageEvent).order_by(LlmUsageEvent.id)))
            by_purpose = {event.purpose: event for event in events}
            assert set(by_purpose) == {"phrasing", "verification", "relations_judge"}
            assert by_purpose["phrasing"].origin == "chatbot"
            assert by_purpose["phrasing"].dedupe_key.startswith("chatbot:phrasing:")
            assert by_purpose["verification"].origin == "assistant"
            assert by_purpose["verification"].dedupe_key.startswith("assistant:verification:")
            assert by_purpose["relations_judge"].origin == "other"
            assert by_purpose["relations_judge"].dedupe_key.startswith("other:relations_judge:")
            assert by_purpose["phrasing"].prompt_tokens == 100
            assert by_purpose["verification"].prompt_tokens == 200
            assert by_purpose["relations_judge"].completion_tokens == 40
            assert by_purpose["phrasing"].cost_usd is not None
            assert by_purpose["verification"].cost_usd is not None
            assert by_purpose["relations_judge"].cost_usd is not None
            # No operational message columns were touched by any new consumer.
            all_messages = list(inner.scalars(select(Message)))
            assert all(row.cost_llm in (None, 0) for row in all_messages)
            internal = list(inner.scalars(select(InternalChatMessage)))
            assert all(row.cost_llm in (None, 0) for row in internal)


def test_new_consumer_recording_failures_do_not_interrupt_flows(monkeypatch):
    from app.chat.assistant import verification

    def broken(*_args, **_kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(phrasing, "record_llm_usage", broken)
    monkeypatch.setattr(verification, "record_llm_usage", broken)
    monkeypatch.setattr(relations, "record_llm_usage", broken)

    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="¿En qué comuna estás?"))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
    )
    monkeypatch.setattr(phrasing, "get_conduct", lambda _session: {"redaccion": "llm"})
    monkeypatch.setattr(
        phrasing.llm,
        "openai_client",
        lambda *a, **k: SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: completion))
        ),
    )
    assert phrasing.phrase(
        object(), "capture_question", "¿En qué comuna te encuentras?", facts={}, pending=["comuna"]
    ) == "¿En qué comuna estás?"

    verdict = json.dumps({"status": "confirmed", "reason": "checked"})
    verify_completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=verdict, tool_calls=[]))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
    )
    fake_verify = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: verify_completion))
    )
    result = verification.run_verification(
        criterion="Visible", steps=[], evidence=[], client=fake_verify, session=object()
    )
    assert result.status == "confirmed"

    monkeypatch.setattr(relations.llm, "openai_client", lambda *a, **k: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                "verdicts": [{
                    "candidate_id": 1,
                    "relation": "conflicts",
                    "confidence": 0.9,
                    "reason": "different",
                }]
            })))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
        )))
    ))
    with SessionLocal() as session:
        old = tukulpan.upsert(
            session,
            scope="customer",
            entity_id="rel-failure",
            topic_key="old",
            tipo=tukulpan.MemoryType.DECISION,
            titulo="old",
            contenido="The customer prefers mornings.",
        )
        current = tukulpan.upsert(
            session,
            scope="customer",
            entity_id="rel-failure",
            topic_key="new",
            tipo=tukulpan.MemoryType.DECISION,
            titulo="new",
            contenido="The customer prefers afternoons.",
        )
        session.flush()
        monkeypatch.setattr(relations, "find_candidates", lambda _s, _m, top_k=5: [old])
        assert len(relations.judge_memory_relations(session, current)) == 1


def test_ledger_usage_does_not_change_operational_control_numbers():
    with SessionLocal() as session:
        conv = _conversation(session, phone="+56990000002")
        message = _message(
            session,
            conv,
            cost_llm=0.02,
            cost_meta=0.01,
            created_at=datetime.now(timezone.utc),
        )
        thread, _ = _thread(session)
        target = InternalChatMessage(
            thread_id=thread.id,
            author="assistant",
            content="reply",
            status="processed",
            cost_llm=0.03,
            created_at=datetime.now(timezone.utc),
        )
        session.add(target)
        session.flush()
        session.commit()

        def snapshot():
            return {
                "message_cost": float(message.cost_llm),
                "internal_cost": float(target.cost_llm),
                "daily_spend": costs.daily_spend(session),
                "spend_snapshot": costs.spend_snapshot(session, conversation_id=conv.id),
                "conversation_state": costs.conversation_cost_state(session, conv.id),
                "daily_state": costs.daily_cost_state(session),
                "thread_state": costs.internal_thread_cost_state(session, thread.id),
                "alerts": session.scalar(
                    select(func.count(AuditLog.id)).where(
                        AuditLog.action.like("cost.alert.%")
                    )
                ),
            }

        before = snapshot()

        # Gemini through the existing assistant path: ledger gets a real rate, control keeps 0.
        costs.record_llm_cost(
            session,
            target=target,
            call_key="run-gem:planner",
            model="google/gemini-2.5-flash",
            prompt_tokens=500_000,
            completion_tokens=200_000,
            origin="assistant",
            purpose="planner",
            provider="openrouter",
        )
        # New consumer ledger rows (same functions they use in production).
        costs.record_llm_usage(
            session,
            origin="chatbot",
            purpose="phrasing",
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=1000,
            completion_tokens=200,
            dedupe_key="sep:phrasing",
        )
        costs.record_llm_usage(
            session,
            origin="assistant",
            purpose="verification",
            provider="openrouter",
            model="google/gemini-2.5-flash",
            prompt_tokens=1000,
            completion_tokens=200,
            dedupe_key="sep:verification",
        )
        costs.record_llm_usage(
            session,
            origin="other",
            purpose="relations_judge",
            provider="deepseek",
            model="deepseek-chat",
            prompt_tokens=1000,
            completion_tokens=200,
            dedupe_key="sep:relations",
        )
        conv_percent, conv_mode = costs.conversation_cost_state(session, conv.id)
        day_percent, day_mode = costs.daily_cost_state(session)
        thread_percent, thread_mode = costs.internal_thread_cost_state(session, thread.id)
        alerts_before = costs.maybe_alert_owner(
            session,
            scope="conversation",
            entity_id=str(conv.id),
            percent=conv_percent,
            spend=0.02,
        )
        alerts_daily = costs.maybe_alert_owner(
            session,
            scope="daily",
            entity_id=str(datetime.now(timezone.utc).date()),
            percent=day_percent,
            spend=costs.daily_spend(session),
        )
        session.commit()
        after = snapshot()

        assert after == before
        assert alerts_before is False
        assert alerts_daily is False
        assert (conv_percent, conv_mode) == before["conversation_state"]
        assert (day_percent, day_mode) == before["daily_state"]
        assert (thread_percent, thread_mode) == before["thread_state"]
        # Ledger did record the three categories.
        assert session.scalar(
            select(func.count(LlmUsageEvent.id)).where(LlmUsageEvent.origin.in_(
                ("chatbot", "assistant", "other")
            ))
        ) == 4


def test_measurement_rate_failure_does_not_abort_operational_transaction(monkeypatch):
    """R3-001/R4-003: a DB error while resolving the measurement rate must be
    absorbed inside the ledger savepoint, so the caller's operational
    transaction stays usable and the control column is still written."""
    from sqlalchemy import text

    def _aborting_resolve(session, model, provider=None):
        session.execute(text("SELECT 1 / 0"))
        raise AssertionError("unreachable")

    monkeypatch.setattr(costs, "resolve_measurement_rate", _aborting_resolve)
    with SessionLocal() as session:
        conv = _conversation(session)
        message = _message(session, conv)
        message_id = message.id
        session.commit()
    with SessionLocal() as session:
        message = session.get(Message, message_id)
        cost = costs.record_llm_cost(
            session,
            message_id=message_id,
            model="deepseek-chat",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            origin="chatbot",
            purpose="respond",
            provider="deepseek",
        )
        # The operational transaction is still usable after the failed ledger write.
        assert session.execute(text("SELECT 1")).scalar() == 1
        session.commit()
        assert float(cost) == pytest.approx(1.37)
    with SessionLocal() as session:
        assert float(session.get(Message, message_id).cost_llm) == pytest.approx(1.37)
        assert session.scalar(
            select(func.count(LlmUsageEvent.id)).where(LlmUsageEvent.message_id == message_id)
        ) == 0
