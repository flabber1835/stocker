"""Protect the fixed calendar when another consumer requests a different range."""

from datetime import date

import numpy as np
import pytest

from stocker_batch import planning


def test_alternate_range_cannot_evict_the_rebuild_calendar():
    from exchange_calendars import get_calendar

    fixed = planning.closing_calendar(date(2026, 12, 9))
    other = get_calendar("XNYS")
    assert other is not fixed
    assert planning.closing_calendar(date(2008, 1, 2)) is fixed
    for day in (planning.CALENDAR_START, planning.CALENDAR_END):
        with pytest.raises(planning.PlanningRefused) as error:
            planning.closing_calendar(day)
        assert error.value.reason == "INVALID_SESSION"


def test_exchange_clock_arrays_match_explicit_utc_conversion():
    calendar = planning.closing_calendar(date(2026, 12, 9))
    for column, nanos in (
        ("open", calendar.opens_nanos), ("break_start", calendar.break_starts_nanos),
        ("break_end", calendar.break_ends_nanos), ("close", calendar.closes_nanos),
    ):
        timestamps = calendar.schedule[column]
        assert str(timestamps.dt.tz) == "UTC"
        utc = timestamps.dt.tz_convert(None).to_numpy(dtype="datetime64[ns]")
        np.testing.assert_array_equal(nanos, utc.astype(np.int64), err_msg=column)
