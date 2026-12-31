"""F4.2 T2 — cost history service and GET /panel/api/costs/history contract."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.db import SessionLocal
from app.models import (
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
from app.services import cost_history
from app.services.settings import set_setting
from app.services.users import hash_password

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)


def _conversation(session, phone: str = "+56991000001") -> Conversation:
    customer = session.scalar(select(Customer).where(Customer.phone_e164 == phone))
    if customer is None:
        customer = Customer(phone_e164=phone)
        session.add(customer)
        session.flush()
    conv = session.scalar(
        select(Conversation).where(Conversation.customer_id == customer.id)
    )
    if conv is None:
        conv = Conversation(customer_id=customer.id, wa_phone=phone)
        session.add(conv)
        session.flush()
    return conv


def _message(session, when: datetime, *, cost_llm=None, cost_meta=None) -> Message:
    conv = _conversation(session, phone=f"+5699{int(when.timestamp()) % 10_000_000:07d}")
    row = Message(
        conversation_id=conv.id,
        direction=MessageDirection.OUTBOUND,
        msg_type=MessageType.TEXT,
        text="x",
        status=MessageStatus.PROCESSED,
        cost_llm=cost_llm,
        cost_meta=cost_meta,
        created_at=when,
    )
    session.add(row)
    session.flush()
    return row


def _internal_thread(session) -> InternalChatThread:
    user = session.scalar(select(User).where(User.username == "history-user"))
    if user is None:
        user = User(username="history-user", password_hash="x", role=UserRole.ADMIN)
        session.add(user)
        session.flush()
    thread = InternalChatThread(user_id=user.id)
    session.add(thread)
    session.flush()
    return thread


def _internal_message(
    session,
    when: datetime,
    *,
    cost_llm=None,
    cost_calls: dict | None = None,
) -> InternalChatMessage:
    thread = _internal_thread(session)
    metadata = {"cost_calls": cost_calls} if cost_calls is not None else {}
    row = InternalChatMessage(
        thread_id=thread.id,
        author="assistant",
        content="reply",
        status="processed",
        cost_llm=cost_llm,
        assistant_metadata=metadata,
        created_at=when,
    )
    session.add(row)
    session.flush()
    return row


def _event(
    session,
    when: datetime,
    *,
    origin: str = "chatbot",
    purpose: str = "respond",
    model: str = "gpt-4o-mini",
    provider: str | None = "openai",
    cost=None,
    prompt_tokens: int | None = 1000,
    completion_tokens: int | None = 500,
    dedupe_key: str | None = None,
    message_id: int | None = None,
) -> LlmUsageEvent:
    row = LlmUsageEvent(
        created_at=when,
        message_id=message_id,
        origin=origin,
        purpose=purpose,
        provider=provider,
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_usd=Decimal(str(cost)) if cost is not None else None,
        dedupe_key=dedupe_key or f"test:{when.isoformat()}:{origin}:{purpose}:{model}",
        rate_source="builtin:2026-09-11",
        rate_effective_date=date(2026, 9, 11),
    )
    session.add(row)
    session.flush()
    return row


def _login(client, username: str, role: UserRole, password: str = "pw") -> None:
    with SessionLocal() as session:
        session.add(
            User(
                username=username,
                password_hash=hash_password(password),
                role=role,
                active=True,
            )
        )
        session.commit()
    response = client.post(
        "/panel/api/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200


def test_custom_day_series_totals_and_unknown_events():
    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc),
            origin="chatbot",
            cost="0.10",
            prompt_tokens=1000,
            completion_tokens=100,
        )
        _event(
            session,
            datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc),
            origin="assistant",
            model="google/gemini-2.5-flash",
            provider="openrouter",
            cost="0.20",
            prompt_tokens=2000,
            completion_tokens=200,
        )
        _event(
            session,
            datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc),
            origin="other",
            purpose="relations_judge",
            model="deepseek-chat",
            provider="deepseek",
            cost="0.05",
            prompt_tokens=300,
            completion_tokens=30,
        )
        _event(
            session,
            datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc),
            origin="assistant",
            model="unknown-model",
            provider=None,
            cost=None,
            prompt_tokens=400,
            completion_tokens=40,
        )
        _message(
            session,
            datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc),
            cost_meta=0.03,
        )
        session.commit()

    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 12, 1),
            to_date=date(2026, 12, 3),
            now=NOW,
        )

    assert data["range"] == "custom"
    assert data["timezone"] == "America/Santiago"
    assert data["from"] == "2026-12-01"
    assert data["to"] == "2026-12-03"
    assert data["bucket"] == "day"
    assert [item["start"] for item in data["series"]] == [
        "2026-12-01",
        "2026-12-02",
        "2026-12-03",
    ]
    day1, day2, day3 = data["series"]
    assert day1["chatbot_usd"] == pytest.approx(0.10)
    assert day1["meta_usd"] == pytest.approx(0.03)
    assert day1["llm_usd"] == pytest.approx(0.10)
    assert day1["total_usd"] == pytest.approx(0.13)
    assert day2["assistant_usd"] == pytest.approx(0.20)
    assert day2["other_usd"] == pytest.approx(0.05)
    assert day2["llm_usd"] == pytest.approx(0.25)
    assert day2["unknown_events"] == 0
    assert day3["unknown_events"] == 1
    assert day3["total_usd"] == pytest.approx(0.0)

    assert data["totals"] == {
        "chatbot_usd": pytest.approx(0.10),
        "assistant_usd": pytest.approx(0.20),
        "other_usd": pytest.approx(0.05),
        "llm_usd": pytest.approx(0.35),
        "meta_usd": pytest.approx(0.03),
        "total_usd": pytest.approx(0.38),
        "unknown_events": 1,
    }
    assert data["series"][0].keys() == {
        "start",
        "chatbot_usd",
        "assistant_usd",
        "other_usd",
        "llm_usd",
        "meta_usd",
        "total_usd",
        "unknown_events",
    }
    assert data["tokens"] == {
        "prompt": 3700 + 0,
        "completion": 370,
        "partial": True,
    }
    assert data["coverage"]["history_start"] == "2026-12-01"
    assert data["coverage"]["partial"] is False
    assert data["coverage"]["unknown_rate_events"] == 1
    assert data["coverage"]["reconstructed_events"] == 0
    assert data["coverage"]["includes_legacy"] is True
    assert data["lifetime"]["total_usd"] == pytest.approx(0.38)
    assert data["lifetime"]["llm_usd"] == pytest.approx(0.35)
    assert data["lifetime"]["meta_usd"] == pytest.approx(0.03)
    assert data["lifetime"]["first_recorded_date"] == "2026-12-01"

    # Series, subtotals, totals and lifetime are consistent.
    for key in ("chatbot_usd", "assistant_usd", "other_usd", "llm_usd", "meta_usd", "total_usd"):
        assert sum(item[key] for item in data["series"]) == pytest.approx(data["totals"][key])


def test_day_range_hour_bucket_has_24_local_buckets():
    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 12, 30, 13, 30, tzinfo=timezone.utc),
            origin="chatbot",
            cost="0.12",
        )
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(session, range_name="day", now=NOW)
    assert data["from"] == "2026-12-30"
    assert data["to"] == "2026-12-30"
    assert data["bucket"] == "hour"
    assert len(data["series"]) == 24
    assert data["series"][0]["start"] == "2026-12-30T00:00"
    assert data["series"][-1]["start"] == "2026-12-30T23:00"
    hour10 = next(item for item in data["series"] if item["start"] == "2026-12-30T10:00")
    assert hour10["chatbot_usd"] == pytest.approx(0.12)
    assert data["previous"]["from"] == "2026-12-29"
    assert data["previous"]["to"] == "2026-12-29"
    assert data["previous"]["available"] is False


def test_custom_bucket_thresholds_day_week_month():
    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 9, 15, 15, 0, tzinfo=timezone.utc),
            cost="0.10",
            dedupe_key="bucket:day",
        )
        session.commit()
    with SessionLocal() as session:
        day = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 9, 1),
            to_date=date(2026, 11, 1),
            now=NOW,
        )
    assert day["bucket"] == "day"
    assert len(day["series"]) == 62
    assert day["totals"]["total_usd"] == pytest.approx(0.10)

    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 9, 10, 15, 0, tzinfo=timezone.utc),
            cost="0.20",
            dedupe_key="bucket:week",
        )
        session.commit()
    with SessionLocal() as session:
        week = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 9, 1),
            to_date=date(2026, 11, 2),
            now=NOW,
        )
    assert week["bucket"] == "week"
    # 2026-09-10 is a Thursday; ISO week starts Monday 2026-09-07.
    week_bucket = next(
        item for item in week["series"] if item["start"] == "2026-09-07"
    )
    assert week_bucket["total_usd"] == pytest.approx(0.20)
    assert sum(item["total_usd"] for item in week["series"]) == pytest.approx(0.30)

    with SessionLocal() as session:
        _event(
            session,
            datetime(2024, 3, 15, 15, 0, tzinfo=timezone.utc),
            cost="0.30",
            dedupe_key="bucket:month",
        )
        session.commit()
    with SessionLocal() as session:
        month = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2024, 1, 1),
            to_date=date(2025, 1, 2),
            now=NOW,
        )
    assert month["bucket"] == "month"
    march = next(item for item in month["series"] if item["start"] == "2024-03-01")
    assert march["total_usd"] == pytest.approx(0.30)
    assert month["series"][0]["start"] == "2024-01-01"
    assert month["series"][-1]["start"] == "2025-01-01"


def test_named_range_windows_and_previous_clamping():
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session,
            range_name="month",
            now=datetime(2026, 3, 31, 15, 0, tzinfo=timezone.utc),
        )
    assert data["from"] == "2026-03-01"
    assert data["to"] == "2026-03-31"
    assert data["previous"]["from"] == "2026-02-01"
    assert data["previous"]["to"] == "2026-02-28"
    assert data["bucket"] == "day"

    with SessionLocal() as session:
        week = cost_history.get_cost_history(session, range_name="week", now=NOW)
    assert week["from"] == "2026-12-24"
    assert week["to"] == "2026-12-30"
    assert week["previous"]["from"] == "2026-12-17"
    assert week["previous"]["to"] == "2026-12-23"

    with SessionLocal() as session:
        year = cost_history.get_cost_history(
            session,
            range_name="year",
            now=datetime(2024, 2, 29, 15, 0, tzinfo=timezone.utc),
        )
    assert year["from"] == "2024-01-01"
    assert year["to"] == "2024-02-29"
    assert year["bucket"] == "month"
    assert year["previous"]["from"] == "2023-01-01"
    assert year["previous"]["to"] == "2023-02-28"


def test_previous_availability_and_delta_percent():
    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc),
            cost="0",
            dedupe_key="prev:history-start",
        )
        _event(
            session,
            datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc),
            cost="0.10",
            dedupe_key="prev:previous",
        )
        _event(
            session,
            datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc),
            cost="0.15",
            dedupe_key="prev:current",
        )
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 12, 10),
            to_date=date(2026, 12, 12),
            now=NOW,
        )
    assert data["previous"] == {
        "from": "2026-12-07",
        "to": "2026-12-09",
        "total_usd": pytest.approx(0.10),
        "delta_percent": pytest.approx(50.0),
        "available": True,
    }
    assert data["totals"]["total_usd"] == pytest.approx(0.15)

    with SessionLocal() as session:
        no_history = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2025, 1, 10),
            to_date=date(2025, 1, 12),
            now=NOW,
        )
    assert no_history["previous"]["available"] is False
    assert no_history["previous"]["delta_percent"] is None
    assert no_history["coverage"]["history_start"] == "2026-12-01"
    assert no_history["coverage"]["partial"] is True
    assert no_history["lifetime"]["total_usd"] == pytest.approx(0.25)


def test_legacy_reconstruction_cutoff_meta_and_no_writes():
    with SessionLocal() as session:
        _event(
            session,
            datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc),
            origin="assistant",
            cost="0.40",
            prompt_tokens=1000,
            completion_tokens=500,
            dedupe_key="legacy:ledger",
        )
        _message(
            session,
            datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc),
            cost_llm=0.50,
            cost_meta=0.02,
        )
        _message(
            session,
            datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc),
            cost_llm=0.99,
            cost_meta=0.04,
        )
        _internal_message(
            session,
            datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc),
            cost_calls={
                "run:planner": {
                    "model": "gpt-4o-mini",
                    "prompt_tokens": 1_000_000,
                    "completion_tokens": 0,
                    "cost": 0.30,
                }
            },
        )
        _internal_message(
            session,
            datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc),
            cost_calls={
                "run:response": {
                    "model": "google/gemini-2.5-flash",
                    "prompt_tokens": 1_000_000,
                    "completion_tokens": 0,
                    "cost": 0.0,
                }
            },
        )
        _internal_message(
            session,
            datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc),
            cost_calls={
                "run:unknown": {
                    "model": "unknown-model",
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "cost": 0.0,
                }
            },
        )
        _internal_message(
            session,
            datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc),
            cost_llm=0.25,
        )
        _internal_message(
            session,
            datetime(2026, 12, 13, 15, 0, tzinfo=timezone.utc),
            cost_llm=0.88,
        )
        session.commit()
        before_messages = {
            row.id: (row.cost_llm, row.assistant_metadata)
            for row in session.scalars(select(InternalChatMessage))
        }
        before_ledger = session.scalar(select(LlmUsageEvent.id).order_by(LlmUsageEvent.id))

    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 12, 5),
            to_date=date(2026, 12, 13),
            now=NOW,
        )

    assert data["totals"]["chatbot_usd"] == pytest.approx(0.50)
    # 0.40 ledger + 0.30 registered cost_call + 0.30 reconstructed + 0.25 cost_llm
    assert data["totals"]["assistant_usd"] == pytest.approx(1.25)
    assert data["totals"]["other_usd"] == pytest.approx(0.0)
    assert data["totals"]["llm_usd"] == pytest.approx(1.75)
    assert data["totals"]["meta_usd"] == pytest.approx(0.06)
    assert data["totals"]["total_usd"] == pytest.approx(1.81)
    assert data["totals"]["unknown_events"] == 1
    assert data["coverage"]["history_start"] == "2026-12-05"
    assert data["coverage"]["unknown_rate_events"] == 0
    assert data["coverage"]["reconstructed_events"] == 1
    assert data["coverage"]["includes_legacy"] is True
    assert data["coverage"]["partial"] is False
    assert data["lifetime"] == {
        "total_usd": pytest.approx(1.81),
        "llm_usd": pytest.approx(1.75),
        "meta_usd": pytest.approx(0.06),
        "first_recorded_date": "2026-12-05",
    }
    assert data["tokens"] == {
        "prompt": pytest.approx(2_001_100),
        "completion": pytest.approx(550),
        "partial": True,
    }
    by_day = {item["start"]: item for item in data["series"]}
    assert by_day["2026-12-05"]["chatbot_usd"] == pytest.approx(0.50)
    assert by_day["2026-12-05"]["meta_usd"] == pytest.approx(0.02)
    assert by_day["2026-12-06"]["assistant_usd"] == pytest.approx(0.30)
    assert by_day["2026-12-07"]["assistant_usd"] == pytest.approx(0.30)
    assert by_day["2026-12-08"]["unknown_events"] == 1
    assert by_day["2026-12-08"]["assistant_usd"] == pytest.approx(0.0)
    assert by_day["2026-12-09"]["assistant_usd"] == pytest.approx(0.25)
    assert by_day["2026-12-10"]["assistant_usd"] == pytest.approx(0.40)
    assert by_day["2026-12-12"]["meta_usd"] == pytest.approx(0.04)
    assert by_day["2026-12-12"]["chatbot_usd"] == pytest.approx(0.0)
    for key in ("chatbot_usd", "assistant_usd", "other_usd", "llm_usd", "meta_usd", "total_usd"):
        assert sum(item[key] for item in data["series"]) == pytest.approx(data["totals"][key])

    with SessionLocal() as session:
        after_messages = {
            row.id: (row.cost_llm, row.assistant_metadata)
            for row in session.scalars(select(InternalChatMessage))
        }
        assert after_messages == before_messages
        assert session.scalar(select(LlmUsageEvent.id).order_by(LlmUsageEvent.id)) == before_ledger


def test_business_timezone_controls_local_buckets():
    with SessionLocal() as session:
        set_setting(session, "hours.timezone", "Asia/Tokyo")
        _event(
            session,
            datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc),
            origin="chatbot",
            cost="0.10",
        )
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session,
            range_name="custom",
            from_date=date(2026, 12, 1),
            to_date=date(2026, 12, 2),
            now=NOW,
        )
    assert data["timezone"] == "Asia/Tokyo"
    # 2026-12-01 20:00 UTC is 2026-12-02 05:00 in Tokyo.
    assert data["series"][0]["total_usd"] == pytest.approx(0.0)
    assert data["series"][1]["chatbot_usd"] == pytest.approx(0.10)


def test_history_validation_and_admin_only_access(client):
    with SessionLocal() as session:
        _event(session, datetime.now(timezone.utc), origin="chatbot", cost="0.01")
        session.commit()

    unauth = client.get("/panel/api/costs/history", params={"range": "day"})
    assert unauth.status_code == 401

    _login(client, "oper-history", UserRole.OPERADOR)
    forbidden = client.get("/panel/api/costs/history", params={"range": "day"})
    assert forbidden.status_code == 403
    client.post("/panel/api/logout")

    _login(client, "admin-history", UserRole.ADMIN)
    ok = client.get("/panel/api/costs/history", params={"range": "day"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["range"] == "day"
    assert body["bucket"] == "hour"
    assert body["timezone"] == "America/Santiago"
    assert "series" in body and "totals" in body and "coverage" in body

    bad_range = client.get("/panel/api/costs/history", params={"range": "bogus"})
    assert bad_range.status_code == 422

    missing_from = client.get(
        "/panel/api/costs/history", params={"range": "custom", "to": "2026-12-02"}
    )
    assert missing_from.status_code == 422
    missing_to = client.get(
        "/panel/api/costs/history", params={"range": "custom", "from": "2026-12-01"}
    )
    assert missing_to.status_code == 422
    invalid_date = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "2026-13-01", "to": "2026-12-02"},
    )
    assert invalid_date.status_code == 422
    reversed_dates = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "2026-12-03", "to": "2026-12-02"},
    )
    assert reversed_dates.status_code == 422
    too_early = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "1999-12-31", "to": "2000-01-02"},
    )
    assert too_early.status_code == 422
    too_long = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "2020-01-01", "to": "2023-01-01"},
    )
    assert too_long.status_code == 422
    max_span = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "2020-01-01", "to": "2022-12-31"},
    )
    assert max_span.status_code == 200
    assert max_span.json()["bucket"] == "month"

    custom = client.get(
        "/panel/api/costs/history",
        params={"range": "custom", "from": "2026-12-01", "to": "2026-12-03"},
    )
    assert custom.status_code == 200
    assert custom.json()["series"][0]["start"] == "2026-12-01"


def test_missing_usage_is_unknown_not_zero():
    """F4.1 S3/S16: known rate with unreported usage is unknown, never a real zero."""
    from app.services import costs

    with SessionLocal() as session:
        target = _internal_message(session, NOW)
        costs.record_llm_cost(
            session,
            target=target,
            call_key="run-1:response",
            model="google/gemini-2.5-flash",
            prompt_tokens=None,
            completion_tokens=None,
            origin="assistant",
            purpose="responder",
            provider="openrouter",
        )
        session.flush()
        # Pin the ledger row to the test clock: created_at defaults to now().
        session.execute(
            update(LlmUsageEvent)
            .where(LlmUsageEvent.message_id == target.id)
            .values(created_at=NOW)
        )
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(session, range_name="day", now=NOW)
    assert data["totals"]["assistant_usd"] == 0.0
    assert data["totals"]["unknown_events"] >= 1
    assert data["coverage"]["unknown_rate_events"] >= 1


def test_legacy_ledger_cutoff_does_not_double_count_inflight_call():
    """F4.1 S4/S16: a legacy row whose call already produced a ledger row counts once."""
    with SessionLocal() as session:
        message = _message(session, NOW - timedelta(hours=2), cost_llm=0.10)
        _event(session, NOW - timedelta(hours=1), origin="other", purpose="relations_judge",
               cost=0.07, dedupe_key="cut:other")
        _event(session, NOW, origin="chatbot", purpose="respond", cost=0.10,
               dedupe_key="cut:inflight", message_id=message.id)
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session, range_name="custom", from_date="2026-12-30", to_date="2026-12-30", now=NOW
        )
    assert data["totals"]["total_usd"] == pytest.approx(0.17)
    assert data["totals"]["chatbot_usd"] == pytest.approx(0.10)
    assert data["totals"]["other_usd"] == pytest.approx(0.07)


def test_series_and_totals_additive_identities_hold():
    """F4.1 S14/S16: rounded components add up to subtotal, total and series sums."""
    with SessionLocal() as session:
        _message(session, NOW, cost_llm=0.000027)
        _internal_message(
            session,
            NOW,
            cost_llm=0.0000405,
            cost_calls={
                "run:p": {
                    "model": "deepseek-chat",
                    "prompt_tokens": 150,
                    "completion_tokens": 0,
                    "cost": 0.0000405,
                }
            },
        )
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session, range_name="custom", from_date="2026-12-30", to_date="2026-12-30", now=NOW
        )
    for item in [*data["series"], data["totals"]]:
        assert item["llm_usd"] == round(
            item["chatbot_usd"] + item["assistant_usd"] + item["other_usd"], 6
        )
        assert item["total_usd"] == round(item["llm_usd"] + item["meta_usd"], 6)
    series_sum = round(sum(item["total_usd"] for item in data["series"]), 6)
    assert data["totals"]["total_usd"] == series_sum


def test_malformed_cost_calls_keeps_registered_cost_llm():
    """F4.1 S4: unusable cost_calls entries never drop an already registered cost."""
    with SessionLocal() as session:
        _internal_message(session, NOW, cost_llm=0.10, cost_calls={"run": 5})
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session, range_name="custom", from_date="2026-12-30", to_date="2026-12-30", now=NOW
        )
    assert data["totals"]["assistant_usd"] == pytest.approx(0.10)


def test_ledger_anti_join_is_scoped_by_message_family():
    """F4.2 correction R3-001: ids from Message and InternalChatMessage are
    independent sequences, so a ledger row of one family must never suppress a
    legacy row of the other family with the same numeric id."""
    with SessionLocal() as session:
        internal_message = _internal_message(
            session,
            NOW - timedelta(hours=2),
            cost_llm=0.07,
            cost_calls={
                "run:p": {
                    "model": "deepseek-chat",
                    "prompt_tokens": 100,
                    "completion_tokens": 0,
                    "cost": 0.07,
                }
            },
        )
        _message(session, NOW - timedelta(hours=3))  # placeholder id 1, no cost
        chatbot_message = _message(session, NOW - timedelta(hours=2), cost_llm=0.10)
        assert chatbot_message.id != internal_message.id
        # Ledger rows that reuse the other family's numeric id.
        _event(session, NOW - timedelta(hours=1), origin="assistant", purpose="planner",
               cost=0.05, dedupe_key="family:assistant", message_id=chatbot_message.id)
        _event(session, NOW - timedelta(minutes=30), origin="chatbot", purpose="respond",
               cost=0.03, dedupe_key="family:chatbot", message_id=internal_message.id)
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(
            session, range_name="custom", from_date="2026-12-30", to_date="2026-12-30", now=NOW
        )
    assert data["totals"]["chatbot_usd"] == pytest.approx(0.10 + 0.03)
    assert data["totals"]["assistant_usd"] == pytest.approx(0.07 + 0.05)


def test_previous_comparison_requires_history_covering_the_previous_window():
    """F4.2: a period whose previous window predates the available history must
    not present a comparison, even when the current period has data."""
    with SessionLocal() as session:
        _message(session, datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc), cost_llm=0.20)
        session.commit()
    with SessionLocal() as session:
        data = cost_history.get_cost_history(session, range_name="year", now=NOW)
    assert data["totals"]["total_usd"] > 0
    assert data["coverage"]["history_start"] == "2026-10-15"
    assert data["previous"]["from"] == "2025-01-01"
    assert data["previous"]["available"] is False
    assert data["previous"]["delta_percent"] is None
