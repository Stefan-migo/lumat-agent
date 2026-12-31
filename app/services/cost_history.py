"""Historical LLM/Meta estimated spend (F4.2 T2 — S4, S8, S9, S14).

Read-only aggregation over three sources:

1. the measurement ledger (`llm_usage_events`) from its earliest row onward;
2. legacy rows before that cutoff: `messages.cost_llm`, expanded
   `internal_chat_messages.assistant_metadata->'cost_calls'` (registered when
   cost > 0, reconstructed at the measurement rate when cost == 0 with tokens),
   and `internal_chat_messages.cost_llm` without `cost_calls`;
3. `messages.cost_meta` in every period.

Nothing is written or backfilled: legacy reconstruction happens only in the
query result.
"""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Date, cast, exists, func, select, text
from sqlalchemy.orm import Session

from app.models import InternalChatMessage, LlmUsageEvent, Message
from app.services.costs import _money, resolve_measurement_rate
from app.services.settings import get_hours_timezone

VALID_RANGES = ("day", "week", "month", "year", "custom")
MIN_FROM_DATE = date(2000, 1, 1)
MAX_SPAN_DAYS = 1096
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CostHistoryValidationError(ValueError):
    """Invalid range/date input (mapped to HTTP 422 by the panel endpoint)."""


@dataclass
class _Agg:
    buckets: dict[str, dict[str, object]]
    tokens_prompt: int
    tokens_completion: int
    reconstructed_events: int
    ledger_unknown_events: int
    has_legacy: bool
    has_data: bool


def _zero_bucket() -> dict[str, object]:
    return {
        "chatbot_usd": Decimal("0"),
        "assistant_usd": Decimal("0"),
        "other_usd": Decimal("0"),
        "meta_usd": Decimal("0"),
        "unknown_events": 0,
    }


def _dec(value: object) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _money_out(value: Decimal) -> float:
    return float(_money(value))


def _coerce_date(value: object, field: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise CostHistoryValidationError(f"{field} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CostHistoryValidationError(f"{field} must be a valid YYYY-MM-DD date") from exc


def _resolve_window(
    range_name: str,
    from_date: object,
    to_date: object,
    today: date,
) -> tuple[date, date, str, date, date]:
    if range_name not in VALID_RANGES:
        raise CostHistoryValidationError(
            f"range must be one of {', '.join(VALID_RANGES)}"
        )
    if range_name == "day":
        return today, today, "hour", today - timedelta(days=1), today - timedelta(days=1)
    if range_name == "week":
        return (
            today - timedelta(days=6),
            today,
            "day",
            today - timedelta(days=13),
            today - timedelta(days=7),
        )
    if range_name == "month":
        start = today.replace(day=1)
        previous_first = (start - timedelta(days=1)).replace(day=1)
        previous_last_day = min(
            today.day,
            calendar.monthrange(previous_first.year, previous_first.month)[1],
        )
        previous_end = previous_first.replace(day=previous_last_day)
        return start, today, "day", previous_first, previous_end
    if range_name == "year":
        start = date(today.year, 1, 1)
        previous_start = date(today.year - 1, 1, 1)
        previous_last_day = min(
            today.day,
            calendar.monthrange(today.year - 1, today.month)[1],
        )
        previous_end = date(today.year - 1, today.month, previous_last_day)
        return start, today, "month", previous_start, previous_end

    if from_date is None or to_date is None or from_date == "" or to_date == "":
        raise CostHistoryValidationError("range custom requires both from and to")
    start = _coerce_date(from_date, "from")
    end = _coerce_date(to_date, "to")
    if end < start:
        raise CostHistoryValidationError("to must be on or after from")
    if start < MIN_FROM_DATE:
        raise CostHistoryValidationError("from must be on or after 2000-01-01")
    span = (end - start).days + 1
    if span > MAX_SPAN_DAYS:
        raise CostHistoryValidationError(
            f"custom range span must be at most {MAX_SPAN_DAYS} days"
        )
    bucket = "day" if span <= 62 else "week" if span <= 366 else "month"
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=span - 1)
    return start, end, bucket, previous_start, previous_end


def _utc_bounds(start: date, end: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start_local = datetime.combine(start, time.min, tzinfo=tz)
    end_local = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _bucket_expr(column, bucket: str, tz_name: str):
    local = func.timezone(tz_name, column)
    if bucket == "hour":
        return func.to_char(local, 'YYYY-MM-DD"T"HH24:00')
    if bucket == "week":
        return cast(func.date_trunc("week", local), Date)
    if bucket == "month":
        return cast(func.date_trunc("month", local), Date)
    return cast(local, Date)


def _bucket_sql(column: str, bucket: str) -> str:
    local = f"timezone(:tz, {column})"
    if bucket == "hour":
        return f"to_char({local}, 'YYYY-MM-DD\"T\"HH24:00')"
    if bucket == "week":
        return f"date_trunc('week', {local})::date"
    if bucket == "month":
        return f"date_trunc('month', {local})::date"
    return f"({local})::date"


def _normalize_bucket_key(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _series_keys(
    start: date, end: date, bucket: str, tz: ZoneInfo
) -> list[str]:
    keys: list[str] = []
    if bucket == "hour":
        day = start
        while day <= end:
            for hour in range(24):
                keys.append(f"{day.isoformat()}T{hour:02d}:00")
            day += timedelta(days=1)
        return keys
    if bucket == "day":
        day = start
        while day <= end:
            keys.append(day.isoformat())
            day += timedelta(days=1)
        return keys
    if bucket == "week":
        day = start - timedelta(days=start.weekday())
        last = end - timedelta(days=end.weekday())
        while day <= last:
            keys.append(day.isoformat())
            day += timedelta(days=7)
        return keys
    month = start.replace(day=1)
    last_month = end.replace(day=1)
    while month <= last_month:
        keys.append(month.isoformat())
        if month.month == 12:
            month = date(month.year + 1, 1, 1)
        else:
            month = date(month.year, month.month + 1, 1)
    return keys


def _history_start(session: Session, tz: ZoneInfo) -> date | None:
    candidates = [
        session.execute(
            text("SELECT MIN(created_at) FROM llm_usage_events")
        ).scalar(),
        session.execute(
            text(
                "SELECT MIN(created_at) FROM messages "
                "WHERE cost_llm IS NOT NULL OR cost_meta IS NOT NULL"
            )
        ).scalar(),
        session.execute(
            text(
                "SELECT MIN(created_at) FROM internal_chat_messages "
                "WHERE cost_llm IS NOT NULL OR "
                "(jsonb_typeof(assistant_metadata->'cost_calls') = 'object' "
                "AND assistant_metadata->'cost_calls' <> '{}'::jsonb)"
            )
        ).scalar(),
    ]
    present = [value for value in candidates if value is not None]
    if not present:
        return None
    earliest = min(present)
    if earliest.tzinfo is None:
        earliest = earliest.replace(tzinfo=timezone.utc)
    return earliest.astimezone(tz).date()


def _aggregate(
    session: Session,
    *,
    tz_name: str,
    bucket: str,
    ledger_start: datetime | None,
    start_utc: datetime | None,
    end_utc: datetime | None,
    legacy_cutoff_utc: datetime | None,
    initial_keys: list[str] | None = None,
) -> _Agg:
    buckets: dict[str, dict[str, object]] = defaultdict(_zero_bucket)
    if initial_keys:
        for key in initial_keys:
            buckets[key] = _zero_bucket()
    tokens_prompt = 0
    tokens_completion = 0
    reconstructed_events = 0
    ledger_unknown_events = 0
    has_legacy = False
    has_data = False

    # 1. Ledger source (from ledger_start onward).
    if ledger_start is not None:
        bucket_expr = _bucket_expr(LlmUsageEvent.created_at, bucket, tz_name)
        conditions = [LlmUsageEvent.created_at >= ledger_start]
        if start_utc is not None:
            conditions.append(LlmUsageEvent.created_at >= start_utc)
        if end_utc is not None:
            conditions.append(LlmUsageEvent.created_at < end_utc)
        ledger_rows = session.execute(
            select(
                bucket_expr.label("bucket"),
                LlmUsageEvent.origin,
                func.coalesce(func.sum(LlmUsageEvent.cost_usd), 0).label("amount"),
                func.count(LlmUsageEvent.id)
                .filter(LlmUsageEvent.cost_usd.is_(None))
                .label("unknown"),
                func.coalesce(func.sum(LlmUsageEvent.prompt_tokens), 0).label("prompt"),
                func.coalesce(func.sum(LlmUsageEvent.completion_tokens), 0).label(
                    "completion"
                ),
            )
            .where(*conditions)
            .group_by(bucket_expr, LlmUsageEvent.origin)
        ).all()
        for key_raw, origin, amount, unknown, prompt, completion in ledger_rows:
            key = _normalize_bucket_key(key_raw)
            row_bucket = buckets[key]
            has_data = True
            row_bucket["unknown_events"] = int(row_bucket["unknown_events"]) + int(unknown or 0)
            ledger_unknown_events += int(unknown or 0)
            tokens_prompt += int(prompt or 0)
            tokens_completion += int(completion or 0)
            if origin == "chatbot":
                row_bucket["chatbot_usd"] = _dec(row_bucket["chatbot_usd"]) + _dec(amount)
            elif origin == "assistant":
                row_bucket["assistant_usd"] = _dec(row_bucket["assistant_usd"]) + _dec(amount)
            elif origin == "other":
                row_bucket["other_usd"] = _dec(row_bucket["other_usd"]) + _dec(amount)

    # 2a. Legacy chatbot (messages.cost_llm before ledger_start).
    legacy_bounds = []
    if start_utc is not None:
        legacy_bounds.append(Message.created_at >= start_utc)
    if end_utc is not None:
        legacy_bounds.append(Message.created_at < end_utc)
    if legacy_cutoff_utc is not None:
        legacy_bounds.append(Message.created_at < legacy_cutoff_utc)
    message_bucket = _bucket_expr(Message.created_at, bucket, tz_name)
    # A legacy message whose call already produced a ledger row (in-flight
    # request across the rollout boundary) must not be counted twice: the
    # ledger row owns that call.
    chatbot_rows = session.execute(
        select(
            message_bucket.label("bucket"),
            func.coalesce(func.sum(Message.cost_llm), 0).label("amount"),
            func.count(Message.id).label("rows"),
        )
        .where(
            *legacy_bounds,
            Message.cost_llm.is_not(None),
            # Scope the anti-join to the chatbot family: Message.id and
            # InternalChatMessage.id are independent sequences, so an
            # assistant ledger row must never suppress a legacy chatbot row
            # (or the reverse).
            ~exists().where(
                LlmUsageEvent.message_id == Message.id,
                LlmUsageEvent.origin == "chatbot",
            ),
        )
        .group_by(message_bucket)
    ).all()
    for key_raw, amount, count in chatbot_rows:
        key = _normalize_bucket_key(key_raw)
        row_bucket = buckets[key]
        row_bucket["chatbot_usd"] = _dec(row_bucket["chatbot_usd"]) + _dec(amount)
        if count:
            has_legacy = True
            has_data = True

    # 2b. Legacy assistant (cost_calls expansion + cost_llm fallback).
    params: dict[str, object] = {"tz": tz_name}
    if start_utc is not None:
        params["start"] = start_utc
    if end_utc is not None:
        params["end"] = end_utc
    if legacy_cutoff_utc is not None:
        params["legacy_cutoff"] = legacy_cutoff_utc
    window_sql = []
    if start_utc is not None:
        window_sql.append("m.created_at >= :start")
    if end_utc is not None:
        window_sql.append("m.created_at < :end")
    if legacy_cutoff_utc is not None:
        window_sql.append("m.created_at < :legacy_cutoff")
    window_where = " AND ".join(window_sql) if window_sql else "true"

    cost_call_rows = session.execute(
        text(
            f"""
            SELECT {_bucket_sql('m.created_at', bucket)} AS bucket,
                   e.v->>'model' AS model,
                   COALESCE(SUM(CASE WHEN vals.cost_numeric > 0 THEN vals.cost_numeric ELSE 0 END), 0) AS registered_amount,
                   COALESCE(SUM(vals.safe_prompt), 0) AS prompt_tokens,
                   COALESCE(SUM(vals.safe_completion), 0) AS completion_tokens,
                   COALESCE(SUM(CASE WHEN vals.cost_numeric = 0 THEN vals.safe_prompt ELSE 0 END), 0) AS rec_prompt,
                   COALESCE(SUM(CASE WHEN vals.cost_numeric = 0 THEN vals.safe_completion ELSE 0 END), 0) AS rec_completion,
                   COUNT(*) FILTER (
                       WHERE COALESCE(vals.cost_numeric, 0) = 0
                         AND vals.has_tokens
                         AND (vals.safe_prompt > 0 OR vals.safe_completion > 0)
                   ) AS rec_count,
                   COUNT(*) FILTER (
                       WHERE COALESCE(vals.cost_numeric, 0) = 0
                         AND NOT vals.has_tokens
                   ) AS unknown_count,
                   COUNT(*) AS entries
            FROM internal_chat_messages m
            CROSS JOIN LATERAL jsonb_each(m.assistant_metadata->'cost_calls') AS e(key, v)
            CROSS JOIN LATERAL (
                SELECT
                    CASE WHEN (e.v->>'cost') ~ '^-?[0-9]+([.][0-9]+)?$'
                         THEN (e.v->>'cost')::numeric ELSE NULL END AS cost_numeric,
                    CASE WHEN (e.v->>'prompt_tokens') ~ '^[0-9]+$'
                         THEN (e.v->>'prompt_tokens')::int ELSE 0 END AS safe_prompt,
                    CASE WHEN (e.v->>'completion_tokens') ~ '^[0-9]+$'
                         THEN (e.v->>'completion_tokens')::int ELSE 0 END AS safe_completion,
                    ((e.v->>'prompt_tokens') ~ '^[0-9]+$'
                     AND (e.v->>'completion_tokens') ~ '^[0-9]+$') AS has_tokens
            ) vals
            WHERE {window_where}
              AND (m.cost_llm IS NOT NULL OR m.assistant_metadata ? 'cost_calls')
              AND jsonb_typeof(m.assistant_metadata->'cost_calls') = 'object'
              AND m.assistant_metadata->'cost_calls' <> '{{}}'::jsonb
              AND jsonb_typeof(e.v) = 'object'
              AND NOT EXISTS (
                  SELECT 1 FROM llm_usage_events ev
                  WHERE ev.message_id = m.id AND ev.origin = 'assistant'
              )
            GROUP BY 1, 2
            """
        ),
        params,
    ).all()
    for (
        key_raw,
        model,
        registered_amount,
        prompt_tokens_row,
        completion_tokens_row,
        rec_prompt,
        rec_completion,
        rec_count,
        unknown_count,
        entries,
    ) in cost_call_rows:
        key = _normalize_bucket_key(key_raw)
        row_bucket = buckets[key]
        if entries:
            has_legacy = True
            has_data = True
        row_bucket["assistant_usd"] = _dec(row_bucket["assistant_usd"]) + _dec(
            registered_amount
        )
        tokens_prompt += int(prompt_tokens_row or 0)
        tokens_completion += int(completion_tokens_row or 0)
        unknown_count_int = int(unknown_count or 0)
        if unknown_count_int:
            row_bucket["unknown_events"] = (
                int(row_bucket["unknown_events"]) + unknown_count_int
            )
        rec_count_int = int(rec_count or 0)
        if rec_count_int:
            resolved = resolve_measurement_rate(session, model, None)
            if resolved is None:
                row_bucket["unknown_events"] = int(row_bucket["unknown_events"]) + rec_count_int
            else:
                in_rate, out_rate, _source, _effective = resolved
                reconstructed_cost = _money(
                    Decimal(int(rec_prompt or 0)) / Decimal(1_000_000) * in_rate
                    + Decimal(int(rec_completion or 0))
                    / Decimal(1_000_000)
                    * out_rate
                )
                row_bucket["assistant_usd"] = _dec(
                    row_bucket["assistant_usd"]
                ) + reconstructed_cost
                reconstructed_events += rec_count_int

    fallback_rows = session.execute(
        text(
            f"""
            SELECT {_bucket_sql('m.created_at', bucket)} AS bucket,
                   COALESCE(SUM(m.cost_llm), 0) AS amount,
                   COUNT(*) AS rows
            FROM internal_chat_messages m
            WHERE {window_where}
              AND m.cost_llm > 0
              AND NOT EXISTS (
                  SELECT 1 FROM llm_usage_events ev
                  WHERE ev.message_id = m.id AND ev.origin = 'assistant'
              )
              AND NOT (
                  jsonb_typeof(m.assistant_metadata->'cost_calls') = 'object'
                  AND EXISTS (
                      SELECT 1
                      FROM jsonb_each(m.assistant_metadata->'cost_calls') x
                      WHERE jsonb_typeof(x.value) = 'object'
                  )
              )
            GROUP BY 1
            """
        ),
        params,
    ).all()
    for key_raw, amount, count in fallback_rows:
        key = _normalize_bucket_key(key_raw)
        row_bucket = buckets[key]
        row_bucket["assistant_usd"] = _dec(row_bucket["assistant_usd"]) + _dec(amount)
        if count:
            has_legacy = True
            has_data = True

    # 3. Meta cost in every period (messages.cost_meta, no ledger cutoff).
    meta_bounds = []
    if start_utc is not None:
        meta_bounds.append(Message.created_at >= start_utc)
    if end_utc is not None:
        meta_bounds.append(Message.created_at < end_utc)
    meta_bucket = _bucket_expr(Message.created_at, bucket, tz_name)
    meta_statement = (
        select(
            meta_bucket.label("bucket"),
            func.coalesce(func.sum(Message.cost_meta), 0).label("amount"),
            func.count(Message.id).label("rows"),
        )
        .where(Message.cost_meta.is_not(None))
        .group_by(meta_bucket)
    )
    if meta_bounds:
        meta_statement = meta_statement.where(*meta_bounds)
    for key_raw, amount, count in session.execute(meta_statement).all():
        key = _normalize_bucket_key(key_raw)
        row_bucket = buckets[key]
        row_bucket["meta_usd"] = _dec(row_bucket["meta_usd"]) + _dec(amount)
        if count:
            has_legacy = True
            has_data = True

    return _Agg(
        buckets=dict(buckets),
        tokens_prompt=tokens_prompt,
        tokens_completion=tokens_completion,
        reconstructed_events=reconstructed_events,
        ledger_unknown_events=ledger_unknown_events,
        has_legacy=has_legacy,
        has_data=has_data,
    )


def _totals_from_buckets(buckets: dict[str, dict[str, object]]) -> dict[str, Decimal | int]:
    """Sum the already-quantized bucket components so totals equal the series."""
    chatbot = assistant = other = meta = Decimal("0")
    unknown = 0
    for row in buckets.values():
        chatbot += _money(_dec(row["chatbot_usd"]))
        assistant += _money(_dec(row["assistant_usd"]))
        other += _money(_dec(row["other_usd"]))
        meta += _money(_dec(row["meta_usd"]))
        unknown += int(row["unknown_events"])
    return {
        "chatbot_usd": chatbot,
        "assistant_usd": assistant,
        "other_usd": other,
        "llm_usd": chatbot + assistant + other,
        "meta_usd": meta,
        "total_usd": chatbot + assistant + other + meta,
        "unknown_events": unknown,
    }


def _money_parts(
    chatbot: Decimal, assistant: Decimal, other: Decimal, meta: Decimal
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Quantize every component first and derive llm/total from them.

    Deriving the subtotal from unrounded parts breaks the additive identity in
    the emitted payload by up to 1e-6 (F4.1 S14/S16).
    """
    chatbot_q = _money(chatbot)
    assistant_q = _money(assistant)
    other_q = _money(other)
    meta_q = _money(meta)
    llm_q = chatbot_q + assistant_q + other_q
    total_q = llm_q + meta_q
    return chatbot_q, assistant_q, other_q, meta_q, llm_q, total_q


def _series_item(start: str, bucket: dict[str, object]) -> dict[str, object]:
    chatbot_q, assistant_q, other_q, meta_q, llm_q, total_q = _money_parts(
        _dec(bucket["chatbot_usd"]),
        _dec(bucket["assistant_usd"]),
        _dec(bucket["other_usd"]),
        _dec(bucket["meta_usd"]),
    )
    return {
        "start": start,
        "chatbot_usd": float(chatbot_q),
        "assistant_usd": float(assistant_q),
        "other_usd": float(other_q),
        "llm_usd": float(llm_q),
        "meta_usd": float(meta_q),
        "total_usd": float(total_q),
        "unknown_events": int(bucket["unknown_events"]),
    }


def _totals_payload(totals: dict[str, Decimal | int]) -> dict[str, object]:
    chatbot_q, assistant_q, other_q, meta_q, llm_q, total_q = _money_parts(
        _dec(totals["chatbot_usd"]),
        _dec(totals["assistant_usd"]),
        _dec(totals["other_usd"]),
        _dec(totals["meta_usd"]),
    )
    return {
        "chatbot_usd": float(chatbot_q),
        "assistant_usd": float(assistant_q),
        "other_usd": float(other_q),
        "llm_usd": float(llm_q),
        "meta_usd": float(meta_q),
        "total_usd": float(total_q),
        "unknown_events": int(totals["unknown_events"]),
    }


def get_cost_history(
    session: Session,
    *,
    range_name: str,
    from_date: object = None,
    to_date: object = None,
    now: datetime | None = None,
) -> dict:
    """Build the `/panel/api/costs/history` payload from read-only aggregation."""
    tz_name = get_hours_timezone(session)
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz_name = "America/Santiago"
        tz = ZoneInfo(tz_name)

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    today = current.astimezone(tz).date()

    start_date, end_date, bucket, prev_start, prev_end = _resolve_window(
        range_name, from_date, to_date, today
    )
    win_start_utc, win_end_utc = _utc_bounds(start_date, end_date, tz)
    prev_start_utc, prev_end_utc = _utc_bounds(prev_start, prev_end, tz)
    ledger_start = session.execute(
        select(func.min(LlmUsageEvent.created_at))
    ).scalar()

    keys = _series_keys(start_date, end_date, bucket, tz)
    selected = _aggregate(
        session,
        tz_name=tz_name,
        bucket=bucket,
        ledger_start=ledger_start,
        start_utc=win_start_utc,
        end_utc=win_end_utc,
        legacy_cutoff_utc=(
            min(win_end_utc, ledger_start) if ledger_start is not None else win_end_utc
        ),
        initial_keys=keys,
    )
    selected_totals = _totals_from_buckets(selected.buckets)

    previous = _aggregate(
        session,
        tz_name=tz_name,
        bucket="month",
        ledger_start=ledger_start,
        start_utc=prev_start_utc,
        end_utc=prev_end_utc,
        legacy_cutoff_utc=(
            min(prev_end_utc, ledger_start)
            if ledger_start is not None
            else prev_end_utc
        ),
    )
    previous_totals = _totals_from_buckets(previous.buckets)

    lifetime = _aggregate(
        session,
        tz_name=tz_name,
        bucket="month",
        ledger_start=ledger_start,
        start_utc=None,
        end_utc=None,
        legacy_cutoff_utc=ledger_start,
    )
    lifetime_totals = _totals_from_buckets(lifetime.buckets)

    history_start = _history_start(session, tz)
    previous_available = bool(
        history_start is not None
        and prev_start >= history_start
        and previous.has_data
    )
    previous_total_raw = _dec(previous_totals["total_usd"])
    delta_percent = None
    if previous_available and previous_total_raw > Decimal("0"):
        current_total_raw = _dec(selected_totals["total_usd"])
        delta_percent = float(
            ((current_total_raw - previous_total_raw) / previous_total_raw * Decimal("100"))
            .quantize(Decimal("0.1"))
        )

    series = [
        _series_item(key, selected.buckets.get(key, _zero_bucket()))
        for key in keys
    ]

    return {
        "range": range_name,
        "timezone": tz_name,
        "from": start_date.isoformat(),
        "to": end_date.isoformat(),
        "bucket": bucket,
        "series": series,
        "totals": _totals_payload(selected_totals),
        "previous": {
            "from": prev_start.isoformat(),
            "to": prev_end.isoformat(),
            "total_usd": _money_out(previous_total_raw),
            "delta_percent": delta_percent,
            "available": previous_available,
        },
        "lifetime": {
            "total_usd": _money_out(_dec(lifetime_totals["total_usd"])),
            "llm_usd": _money_out(_dec(lifetime_totals["llm_usd"])),
            "meta_usd": _money_out(_dec(lifetime_totals["meta_usd"])),
            "first_recorded_date": history_start.isoformat() if history_start else None,
        },
        "tokens": {
            "prompt": selected.tokens_prompt,
            "completion": selected.tokens_completion,
            "partial": True,
        },
        "coverage": {
            "history_start": history_start.isoformat() if history_start else None,
            "partial": bool(history_start is not None and start_date < history_start),
            "unknown_rate_events": selected.ledger_unknown_events,
            "reconstructed_events": selected.reconstructed_events,
            "includes_legacy": selected.has_legacy,
        },
    }
