"""Deterministic local schedule time resolution across DST transitions."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _to_microseconds(value: datetime) -> int:
    delta = value - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _from_microseconds(microseconds: int) -> datetime:
    return _EPOCH + timedelta(microseconds=microseconds)


def _first_valid_after_gap(
    naive: datetime,
    tz: ZoneInfo,
    before_gap: datetime,
    after_gap: datetime,
) -> datetime:
    """Return the earliest UTC instant whose local wall time is at/after ``naive``."""
    low = _to_microseconds(before_gap)
    high = _to_microseconds(after_gap)
    while low < high:
        mid = (low + high) // 2
        local_mid = _from_microseconds(mid).astimezone(tz).replace(tzinfo=None)
        if local_mid >= naive:
            high = mid
        else:
            low = mid + 1
    return _from_microseconds(low)


def resolve_local_instant(local_date: date, local_time: time, tz: ZoneInfo) -> datetime:
    """Resolve a local date/time in ``tz`` to an aware UTC ``datetime``.

    Rules:
    - Unique local time: the matching UTC instant.
    - Ambiguous local time (fall-back fold): the earlier occurrence (``fold=0``).
    - Nonexistent local time (spring-forward gap): the first valid local instant
      after the gap.

    America/Santiago examples:
    - Gap: on 2026-09-06 the clock jumps from 00:00 to 01:00, so local 00:30
      does not exist. It resolves to the first valid local instant after the
      gap: 2026-09-06 01:00 local = 2026-09-06 04:00 UTC.
    - Fold: on 2026-04-04 local 23:30 occurs twice (UTC-3 then UTC-4). It
      resolves to the earlier occurrence: 2026-04-04 23:30 UTC-3 =
      2026-04-05 02:30 UTC.
    """
    naive = datetime.combine(local_date, local_time)
    fold_zero_utc = naive.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
    fold_one_utc = naive.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)

    # PEP 495: for a nonexistent time, fold=0 carries the pre-transition offset,
    # so its round-trip lands on a different wall clock.
    round_trip = fold_zero_utc.astimezone(tz).replace(tzinfo=None)
    if round_trip != naive:
        # Fold=1 carries the post-transition offset (before the gap) and fold=0
        # carries the pre-transition offset (after the gap).
        return _first_valid_after_gap(naive, tz, fold_one_utc, fold_zero_utc)

    if fold_zero_utc != fold_one_utc:
        # Ambiguous local time: fold=0 is the earlier occurrence.
        return min(fold_zero_utc, fold_one_utc)
    return fold_zero_utc
