"""Simulated January 4 opening. Each group reserves all of its calls before reading."""

from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira.guard import Line
from aegis_ira.guard_exercise import sample
from aegis_ira.pacing import Pacer, Window, read_cost, schedule


CLOSE = date(2026, 12, 31)
OPENING = date(2027, 1, 4)
BEGIN = datetime(2027, 1, 4, 14, 32, tzinfo=UTC)
END = BEGIN + timedelta(minutes=13)
SECOND = timedelta(seconds=1)
US = timedelta(microseconds=1)


@pytest.mark.parametrize("assets,pages,bulk", [
    (0, 1, True), (42, 1, True), (True, 1, True), (1, 0, False), (41, 17, False),
    (1, True, False), (1, 1, 1),
])
def test_invalid_request_counts(assets, pages, bulk):
    with pytest.raises(ValueError):
        read_cost(assets, pages, bulk=bulk)


def test_nonconsecutive_session_or_nondate():
    for close, opening in [(date(2026, 12, 30), OPENING), (CLOSE, date(2027, 1, 5)), (CLOSE, BEGIN)]:
        with pytest.raises(ValueError):
            Pacer(close, opening)


@pytest.mark.parametrize("when,calls,duration", [
    (BEGIN - US, 1, SECOND), (BEGIN.replace(tzinfo=None), 1, SECOND), (END, 1, SECOND),
    (BEGIN, 0, SECOND), (BEGIN, 151, SECOND), (BEGIN, True, SECOND), (BEGIN, 1.5, SECOND),
    (BEGIN, 1, 0 * SECOND), (BEGIN, 1, -SECOND), (BEGIN, 1, timedelta.max),
])
def test_invalid_reservations(when, calls, duration):
    with pytest.raises(ValueError):
        Pacer(CLOSE, OPENING).reserve(when, calls, duration)


def test_prior_traffic_and_no_credit_for_early_completion_or_rejected_future_group():
    pacer = Pacer(CLOSE, OPENING)
    start = pacer.reserve(BEGIN, 150, 2 * SECOND)
    assert start == BEGIN + 60 * SECOND
    with pytest.raises(ValueError):
        pacer.reserve(start + 2 * SECOND - US, 1, SECOND)
    with pytest.raises(ValueError):
        pacer.reserve(END - SECOND, 1, SECOND)
    assert pacer.reserve(start + 2 * SECOND, 1, SECOND) == start + 62 * SECOND


@pytest.mark.parametrize("calls,delay", [(1, 62), (80, 62), (81, 64), (150, 64)])
def test_release_only_whole_groups_in_rolling_window(calls, delay):
    pacer = Pacer(CLOSE, OPENING)
    start = BEGIN + 90 * SECOND
    assert pacer.reserve(start, 80, 2 * SECOND) == start
    assert pacer.reserve(start + 2 * SECOND, 70, 2 * SECOND) == start + 2 * SECOND
    assert pacer.reserve(start + 4 * SECOND, calls, SECOND) == start + delay * SECOND


def test_wait_and_work_must_both_fit_before_cutoff():
    pacer = Pacer(CLOSE, OPENING)
    start = END - 62 * SECOND
    assert pacer.reserve(start, 150, SECOND) == start
    with pytest.raises(ValueError, match="Insufficient opening time"):
        pacer.reserve(start + SECOND, 1, SECOND)
    assert pacer.reserve(start + SECOND, 1, SECOND - US) == END - SECOND


def _plan(rotate):
    base, _, _ = sample("formation")
    lines = [Line(asset=UUID(int=200+i), symbol=f"NEW{i:02}", start=D(0), sell=D(0), buy=D(275),
                  raw_close=D(100)) for i in range(20)]
    lines.append(base.lines[-1])  # BIL
    if rotate:
        lines.extend(Line(asset=UUID(int=300+i), symbol=f"OLD{i:02}", start=D(5), sell=D(5), buy=D(0),
                          raw_close=D(100)) for i in range(20))
    cash = D("0.10") if rotate else base.cash
    return base.model_copy(update=dict(lines=tuple(lines), close=CLOSE, opening=OPENING,
                                       cash=cash, power=cash, settled=cash))


@pytest.mark.parametrize("stages,assets,pages,bulk,total,elapsed", [
    ((21,), 21, 1, True, 362, 194),       # Form 20 stocks plus BIL.
    ((21,), 21, 1, False, 1282, 744),
    ((20, 21), 41, 1, True, 708, 326),   # Replace all stocks and adjust BIL.
    ((20, 21), 41, 1, False, 4308, None),
    ((20, 21), 41, 16, True, 2058, None),
    ((20, 21), 41, 16, False, 5658, None),
])
def test_full_opening_capacity(stages, assets, pages, bulk, total, elapsed):
    plan = _plan(len(stages) == 2)
    options = dict(assets=assets, pages=pages, bulk=bulk, duration=2 * SECOND)
    cost = read_cost(assets, pages, bulk=bulk)
    # Begin and confirm each stage. Every leg includes a fresh read, lookup, POST and one fill poll.
    groups = []
    for legs in stages:
        groups.extend([cost] + [cost + 3] * legs + [cost])
    assert sum(groups) == total
    if elapsed is None:
        with pytest.raises(ValueError, match="Insufficient opening time"):
            schedule(plan, BEGIN, **options)
    else:
        windows = schedule(plan, BEGIN, **options)
        assert type(windows) is tuple and [w.calls for w in windows] == groups
        assert all(w == Window(w.start, w.start + 2 * SECOND, pages, assets, bulk, w.calls) for w in windows)
        assert all(a.end <= b.start for a, b in zip(windows, windows[1:]))
        assert windows[-1].end == BEGIN + elapsed * SECOND


def test_late_rotation_refused_before_sales_if_only_last_confirmation_would_miss():
    plan, _, _ = sample("sale")  # One sale followed by two buys, seven windows in all.
    plan = plan.model_copy(update=dict(close=CLOSE, opening=OPENING))
    options = dict(assets=3, pages=1, bulk=True, duration=2 * SECOND)
    last = END - 14 * SECOND
    windows = schedule(plan, last - US, **options)
    assert [w.calls for w in windows] == [13, 16, 13, 13, 16, 16, 13]
    assert windows[-1].end == END - US
    with pytest.raises(ValueError, match="Insufficient opening time"):
        schedule(plan, last, **options)


def test_idle_still_reserves_two_complete_reads_and_includes_unheld_bill():
    base = _plan(False)
    lines = tuple(line.model_copy(update=dict(start=D(1), buy=D(0))) for line in base.lines[:-1])
    plan = base.model_copy(update=dict(lines=lines, exposure=D(1)))
    options = dict(pages=1, bulk=False, duration=SECOND)
    windows = schedule(plan, BEGIN, assets=21, **options)
    assert [w.calls for w in windows] == [53, 53]
    with pytest.raises(FrozenInstanceError):
        windows[0].calls = 1
    for assets in (20, 22):
        with pytest.raises(ValueError):
            schedule(plan, BEGIN, assets=assets, **options)


@pytest.mark.parametrize("change", [
    dict(asset=UUID(int=201)), dict(symbol="NEW01"), dict(start=D(1), sell=D(1)),
    dict(buy=D(0), sell=D(1)), dict(buy=D(-1)),
])
def test_invalid_plan_cannot_reserve_capacity(change):
    plan = _plan(False)
    lines = (plan.lines[0].model_copy(update=change), *plan.lines[1:])
    with pytest.raises(ValueError):
        schedule(plan.model_copy(update=dict(lines=lines)), BEGIN, assets=21, pages=1, bulk=True, duration=SECOND)
