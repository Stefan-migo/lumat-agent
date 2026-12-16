"""Unit tests for deterministic local schedule time resolution."""

from datetime import date, datetime, time, timedelta, timezone

import pytest
from zoneinfo import ZoneInfo

from app.services.schedule_time import resolve_local_instant

SANTIAGO = ZoneInfo("America/Santiago")


def test_unique_local_time_round_trips_to_expected_utc_instant():
    instant = resolve_local_instant(date(2026, 6, 15), time(11, 0), SANTIAGO)

    assert instant == datetime(2026, 6, 15, 15, 0, tzinfo=timezone.utc)
    local = instant.astimezone(SANTIAGO)
    assert local.replace(tzinfo=None) == datetime(2026, 6, 15, 11, 0)
    assert local.fold == 0


def test_ambiguous_fold_chooses_earlier_occurrence():
    # Santiago falls back at 2026-04-05 00:00, so 2026-04-04 23:30 occurs twice:
    # 02:30 UTC (UTC-3, fold=0) and 03:30 UTC (UTC-4, fold=1).
    instant = resolve_local_instant(date(2026, 4, 4), time(23, 30), SANTIAGO)

    assert instant == datetime(2026, 4, 5, 2, 30, tzinfo=timezone.utc)
    assert instant < datetime(2026, 4, 5, 3, 30, tzinfo=timezone.utc)
    local = instant.astimezone(SANTIAGO)
    assert local.replace(tzinfo=None) == datetime(2026, 4, 4, 23, 30)
    assert local.fold == 0


def test_nonexistent_gap_resolves_to_first_valid_local_instant_after_gap():
    # Santiago jumps 2026-09-06 00:00 -> 01:00; 00:30 does not exist.
    instant = resolve_local_instant(date(2026, 9, 6), time(0, 30), SANTIAGO)

    assert instant == datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)
    local = instant.astimezone(SANTIAGO)
    assert local.replace(tzinfo=None) == datetime(2026, 9, 6, 1, 0)
    assert local.fold == 0
    assert local.utcoffset() == timedelta(hours=-3)


@pytest.mark.parametrize(
    "local_time",
    [time(0, 0), time(0, 15), time(0, 30), time(0, 59, 59)],
)
def test_every_nonexistent_gap_time_resolves_to_gap_end(local_time):
    instant = resolve_local_instant(date(2026, 9, 6), local_time, SANTIAGO)
    assert instant == datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)


def test_local_times_adjacent_to_gap_are_unique():
    before = resolve_local_instant(date(2026, 9, 5), time(23, 59, 59), SANTIAGO)
    after = resolve_local_instant(date(2026, 9, 6), time(1, 0), SANTIAGO)

    assert before == datetime(2026, 9, 6, 3, 59, 59, tzinfo=timezone.utc)
    assert after == datetime(2026, 9, 6, 4, 0, tzinfo=timezone.utc)
