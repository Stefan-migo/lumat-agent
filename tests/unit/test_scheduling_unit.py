from datetime import date, datetime, time, timedelta, timezone

import pytest

import app.services.scheduling as scheduling
from app.services.scheduling import (
    AmbiguousLocalTime,
    InvalidRange,
    NonexistentLocalTime,
    _candidate_starts,
    local_interval,
    open_slots,
)
from app.services.automation import ALLOWED_EVENTS
from app.services.settings import SETTINGS_DEFAULTS


def test_followup_defaults_and_events_are_registered():
    assert SETTINGS_DEFAULTS["notify.followup_template_name"] == "appointment_followup"
    assert SETTINGS_DEFAULTS["notify.followup_no_show_template_name"] == "appointment_followup_no_show"
    assert {"appointment.completed", "appointment.no_show"} <= ALLOWED_EVENTS
    assert {"appointment.review_due", "customer.maintenance_due"} <= ALLOWED_EVENTS


def test_local_interval_preserves_chile_dst_and_returns_utc_range():
    starts_at, ends_at = local_interval(
        date(2026, 7, 15), time(10, 0), "America/Santiago", 90
    )

    assert starts_at.isoformat() == "2026-07-15T14:00:00+00:00"
    assert ends_at.isoformat() == "2026-07-15T15:30:00+00:00"


@pytest.mark.parametrize(
    "day,clock,error",
    [
        (date(2026, 9, 6), time(0, 30), NonexistentLocalTime),
        (date(2026, 4, 4), time(23, 30), AmbiguousLocalTime),
    ],
)
def test_local_interval_rejects_nonexistent_and_ambiguous_times(day, clock, error):
    with pytest.raises(error):
        local_interval(day, clock, "America/Santiago", 60)


def test_local_interval_rejects_unknown_timezone_and_non_positive_duration():
    with pytest.raises(ValueError, match="unknown timezone"):
        local_interval(date(2026, 7, 15), time(10), "not/a-zone", 60)
    with pytest.raises(ValueError, match="duration"):
        local_interval(date(2026, 7, 15), time(10), "UTC", 0)


def test_candidate_starts_steps_caps_at_window_and_skips_past():
    start = datetime(2026, 7, 15, 14, tzinfo=timezone.utc)
    assert list(_candidate_starts(
        start, start + timedelta(hours=3), 60, 30,
        start + timedelta(minutes=45),
    )) == [start + timedelta(minutes=60), start + timedelta(minutes=90), start + timedelta(minutes=120)]


@pytest.mark.parametrize(
    "start,end",
    [
        (datetime(2026, 7, 15, 14), datetime(2026, 7, 15, 15, tzinfo=timezone.utc)),
        (datetime(2026, 7, 15, 15, tzinfo=timezone.utc), datetime(2026, 7, 15, 14, tzinfo=timezone.utc)),
    ],
)
def test_open_slots_rejects_naive_or_reversed_window(start, end):
    with pytest.raises(InvalidRange):
        open_slots(None, technician_id=1, window_start=start, window_end=end,
                   duration_minutes=30, timezone_name="UTC")


def test_open_slots_defaults_the_step_to_the_grid_and_respects_limit(monkeypatch):
    """S1: the default step is the 30-minute grid, no longer the service duration."""
    class EmptySession:
        def scalar(self, statement):
            # F3 U5: zero availability rows is no longer "always available"; a
            # truthy availability/config row models a configured technician whose
            # block covers the slot, while the appointments overlap query is empty.
            return None if "FROM appointments" in str(statement) else 1

    monkeypatch.setattr("app.services.scheduling.datetime", _FixedDateTime)
    start = datetime(2026, 4, 1, 1, tzinfo=timezone.utc)
    assert open_slots(
        EmptySession(), technician_id=1, window_start=start,
        window_end=start + timedelta(hours=2), duration_minutes=30,
        timezone_name="UTC", limit=1,
    ) == [(start.date(), start.time())]


def test_open_slots_skips_ambiguous_local_time(monkeypatch):
    class EmptySession:
        def scalar(self, statement):
            return None if "FROM appointments" in str(statement) else 1

    monkeypatch.setattr("app.services.scheduling.datetime", _FixedDateTime)
    assert open_slots(
        EmptySession(), technician_id=1,
        window_start=datetime(2026, 4, 5, 2, 30, tzinfo=timezone.utc),
        window_end=datetime(2026, 4, 5, 3, tzinfo=timezone.utc),
        duration_minutes=30, timezone_name="America/Santiago",
    ) == []


def test_open_slots_steps_across_dst_gap_without_emitting_missing_local_time(monkeypatch):
    class EmptySession:
        def scalar(self, statement):
            return None if "FROM appointments" in str(statement) else 1

    monkeypatch.setattr("app.services.scheduling.datetime", _FixedDateTime)
    slots = open_slots(
        EmptySession(), technician_id=1,
        window_start=datetime(2026, 9, 6, 3, tzinfo=timezone.utc),
        window_end=datetime(2026, 9, 6, 6, tzinfo=timezone.utc),
        duration_minutes=30, timezone_name="America/Santiago",
    )
    assert (date(2026, 9, 6), time(0)) not in slots


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 4, 1, 0, 0, tzinfo=timezone.utc)

class _NowAtNoonish(datetime):
    """`now` pinned at 12:04:29 UTC — the minute/second offset that used to leak."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 4, 1, 12, 4, 29, tzinfo=timezone.utc)


class _EmptySession:
    def scalar(self, statement):
        # F3 U5: a configured technician available for the requested interval.
        return None if "FROM appointments" in str(statement) else 1


def test_open_slots_aligns_candidates_to_the_half_hour_grid(monkeypatch):
    """The offered slot inherited `now`'s minutes and seconds (10:04, 11:04, 12:04).

    A visit is offered on a grid, so a technician and a customer can read the same
    time and the appointment is not stored at 10:04:32.
    """
    monkeypatch.setattr("app.services.scheduling.datetime", _NowAtNoonish)
    window_start = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)

    slots = open_slots(
        _EmptySession(), technician_id=1, window_start=window_start,
        window_end=window_start + timedelta(hours=6), duration_minutes=60,
        timezone_name="UTC", limit=3,
    )

    assert slots == [
        (date(2026, 4, 1), time(12, 30)),
        (date(2026, 4, 1), time(13, 0)),
        (date(2026, 4, 1), time(13, 30)),
    ]


def test_open_slots_honours_the_lead_time(monkeypatch):
    """Two hours of lead: the team has to be told and the technician has to arrive."""
    monkeypatch.setattr("app.services.scheduling.datetime", _NowAtNoonish)
    window_start = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)

    slots = open_slots(
        _EmptySession(), technician_id=1, window_start=window_start,
        window_end=window_start + timedelta(hours=8), duration_minutes=60,
        timezone_name="UTC", limit=2, lead_minutes=120,
    )

    assert slots == [
        (date(2026, 4, 1), time(14, 30)),
        (date(2026, 4, 1), time(15, 0)),
    ]


def test_the_booking_lead_defaults_to_two_hours():
    """`booking.lead_minutes` is registered with the decided default (120)."""
    assert SETTINGS_DEFAULTS["booking.lead_minutes"] == 120


# --- business window (S1, agenda-config-fuente) -----------------------------


def test_business_window_is_unrestricted_when_the_schedule_is_empty():
    assert scheduling.business_window([]) == []
    assert scheduling.fits_business_window((date(2026, 11, 1), time(3, 0)), 60, []) is True


def test_business_window_fails_open_on_malformed_entries():
    """Unreadable legacy rows must not empty the calendar (same rule as is_open_at)."""
    malformed = [{"days": [1], "open": "nueve", "close": "18:00"}]

    assert scheduling.business_window(malformed) == []


def test_business_window_requires_the_whole_visit_to_fit():
    entries = scheduling.business_window([{"days": [1], "open": "09:00", "close": "18:00"}])
    monday = date(2026, 10, 26)

    assert scheduling.fits_business_window((monday, time(9, 0)), 60, entries) is True
    assert scheduling.fits_business_window((monday, time(17, 0)), 60, entries) is True
    # 17:30 + 60 minutes ends at 18:30, past closing: the offer nobody can honour.
    assert scheduling.fits_business_window((monday, time(17, 30)), 60, entries) is False
    assert scheduling.fits_business_window((monday, time(8, 30)), 60, entries) is False


def test_business_window_does_not_wrap_past_midnight():
    """A late start plus a duration must never 'fit' by wrapping to 00:xx."""
    entries = scheduling.business_window([{"days": [1], "open": "09:00", "close": "23:59"}])

    assert scheduling.fits_business_window((date(2026, 10, 26), time(23, 30)), 60, entries) is False


def test_business_window_excludes_days_outside_the_window():
    entries = scheduling.business_window(
        [{"days": [1, 2, 3, 4, 5, 6], "open": "09:00", "close": "18:00"}]
    )

    assert scheduling.fits_business_window((date(2026, 10, 31), time(10, 0)), 60, entries) is True
    assert scheduling.fits_business_window((date(2026, 11, 1), time(10, 0)), 60, entries) is False
