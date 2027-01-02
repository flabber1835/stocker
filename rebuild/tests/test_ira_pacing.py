"""Simulated January 4 opening. Each group reserves all of its calls before reading."""

from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira import guard
from aegis_ira.guard import Line
from aegis_ira.guard_exercise import sample
from aegis_ira.pacing import Pacer, Window, formation_window, read_cost, replacement_window, rotation_cutoff, schedule
from aegis_timing import EMPIRICAL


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


@pytest.mark.parametrize("restart", [
    BEGIN - US, END, END + US, BEGIN.replace(tzinfo=None),
    BEGIN.astimezone(timezone(timedelta(hours=1))), False, CLOSE,
])
def test_invalid_restart(restart):
    with pytest.raises(ValueError):
        Pacer(CLOSE, OPENING, restart_at=restart)


def test_restart_anchors_a_full_quiet_minute_and_preserves_rolling_cost():
    restart = BEGIN + 381 * SECOND
    assert Pacer(CLOSE, OPENING).reserve(restart, 1, SECOND) == restart
    pacer = Pacer(CLOSE, OPENING, restart_at=restart)
    with pytest.raises(ValueError):
        pacer.reserve(restart - US, 1, SECOND)
    first = pacer.reserve(restart + 10 * SECOND, 150, 2 * SECOND)
    assert first == restart + 60 * SECOND
    assert pacer.reserve(first + 2 * SECOND, 1, SECOND) == first + 62 * SECOND


def test_restart_wait_cannot_extend_exclusive_cutoff():
    restart = END - 62 * SECOND
    pacer = Pacer(CLOSE, OPENING, restart_at=restart)
    with pytest.raises(ValueError, match="Insufficient opening time"):
        pacer.reserve(restart, 1, 2 * SECOND)
    assert pacer.reserve(restart, 1, 2 * SECOND - US) == END - 2 * SECOND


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


def test_rotation_veto_counts_both_confirmations_and_only_drops_completed_work():
    plan = sample("sale")[0].model_copy(update=dict(close=CLOSE, opening=OPENING))
    # One sale and two buys. All seven groups fit in one burst after the quiet minute.
    assert rotation_cutoff(plan) == END - (60 + 7 * 7) * SECOND
    assert rotation_cutoff(plan, remaining_sales=1) == END - (60 + 6 * 7) * SECOND
    # A positive amount of opening time alone cannot justify the first sale.
    assert rotation_cutoff(plan, remaining_sales=1) < END - SECOND


@pytest.mark.parametrize("sales,buys,claim_ms", [
    (1, 1, 111917), (3, 1, 207235), (7, 4, 296811), (1, 20, 375978),
    (20, 1, 428960), (20, 20, 683198), (20, 21, 713236),
])
def test_paired_claim_leaves_room_at_every_sale_and_final_confirmation(sales, buys, claim_ms):
    plan = _plan(True)
    plan = plan.model_copy(update=dict(lines=plan.lines[:buys] + plan.lines[-sales:]))
    limit = rotation_cutoff(plan, paired=True)
    assert limit == END - timedelta(milliseconds=claim_ms)
    read = timedelta(milliseconds=1500)
    pacer = Pacer(CLOSE, OPENING)
    # Replay one microsecond inside the claim limit. The real pacing ledger
    # carries over into the next stage, even across the two publication delays.
    now = pacer.reserve(limit - US - read, 17, read) + read
    assert now == limit - US
    purchases = replacement_window(plan)
    last_fill = BEGIN
    delays = iter(EMPIRICAL * 3)
    for stage, count in enumerate((sales, buys)):
        if stage:
            now = pacer.reserve(now, 17, read) + read
            claimed = now
            submitted = []
        now += 7 * SECOND
        for remaining in range(count, 0, -1):
            now = max(now, last_fill + timedelta(milliseconds=10409) - read)
            delay = timedelta(seconds=next(delays))
            send = pacer.reserve(now + SECOND / 2, 23, read + delay + 4 * SECOND) + read
            if stage == 0:
                stop = rotation_cutoff(plan, remaining_sales=remaining, paired=True)
                assert send < stop
                # An independently restarted seven-second forecast still fits.
                floor = Pacer(CLOSE, OPENING, restart_at=stop - US)
                finish = stop - US
                for calls in [23] * remaining + [17, 17] + [23] * buys + [17]:
                    finish = floor.reserve(finish, calls, 7 * SECOND) + 7 * SECOND
                assert finish < END
            else:
                submitted.append(send)
            last_fill = send + delay
            now = last_fill + 4 * SECOND
        now = pacer.reserve(now, 17, read) + read
    assert now < END
    # Reuse the measured sequence across both stages, including the publication after the claim.
    assert purchases.claim_before == END - (now - claimed)
    for remaining, at in enumerate(reversed(submitted), 1):
        assert purchases.handoff_before(remaining) == END - (now - at)


@pytest.mark.parametrize("remaining,seconds", [(None, 483), (20, 476), (19, 469), (11, 377), (1, 289)])
def test_rotation_veto_matches_exclusive_restart_boundary(remaining, seconds):
    plan = _plan(True)
    cutoff = rotation_cutoff(plan, remaining_sales=remaining)
    assert cutoff == END - seconds * SECOND
    # Independent call sequence. Sales and buys share one rolling budget, even at a restart.
    calls = ([15] + [21] * 20 if remaining is None else [21] * remaining) + [15, 15] + [21] * 21 + [15]

    def finish(start):
        pacer = Pacer(CLOSE, OPENING, restart_at=start)
        for count in calls:
            start = pacer.reserve(start, count, 7 * SECOND) + 7 * SECOND
        return start

    assert finish(cutoff - US) == END - US
    with pytest.raises(ValueError, match="Insufficient opening time"):
        finish(cutoff)


@pytest.mark.parametrize("remaining", [True, False, 1.0, "1", 0, -1, 21])
def test_rotation_veto_rejects_invalid_suffix(remaining):
    with pytest.raises(ValueError, match="Invalid remaining sales"):
        rotation_cutoff(_plan(True), remaining_sales=remaining)


@pytest.mark.parametrize("remaining", [None, 1])
def test_rotation_veto_rejects_nonrotation(remaining):
    plan = _plan(True)
    sale_only = tuple(line for line in plan.lines if line.sell)
    idle = tuple(line.model_copy(update=dict(sell=D(0))) for line in sale_only)
    for candidate in (_plan(False), plan.model_copy(update=dict(lines=sale_only)),
                      plan.model_copy(update=dict(lines=idle))):
        with pytest.raises(ValueError, match="Expected a rotation"):
            rotation_cutoff(candidate, remaining_sales=remaining)
        with pytest.raises(ValueError, match="Expected a rotation"):
            replacement_window(candidate)


@pytest.mark.parametrize("buys,start_ms", [(1, 144500), (2, 174538), (20, 469329), (21, 481758)])
def test_cash_basket_carries_every_later_veto_into_the_start(buys, start_ms):
    plan = _plan(False)
    limits = formation_window(plan.model_copy(update={"lines": plan.lines[-buys:]}))
    assert limits.start_before == END - timedelta(milliseconds=start_ms)
    read = 1.5 * SECOND
    pacer = Pacer(CLOSE, OPENING, restart_at=limits.start_before - US)
    now = pacer.reserve(limits.start_before - US, 17, read) + read
    assert now == limits.claim_before - US
    now += 7 * SECOND
    earliest = now
    for index in range(buys):
        fill = timedelta(seconds=EMPIRICAL[index % len(EMPIRICAL)])
        send = pacer.reserve(max(now, earliest) + SECOND / 2, 23, read + fill + 4 * SECOND) + read
        remaining = buys - index
        assert send < limits.handoff_before(remaining)
        # Restart the independent seven-second request test at this exact handoff.
        retry = Pacer(CLOSE, OPENING, restart_at=send)
        finish = send
        for calls in [23] * remaining + [17]:
            finish = retry.reserve(finish, calls, 7 * SECOND) + 7 * SECOND
        assert finish < END
        earliest = send + fill + timedelta(milliseconds=10409) - read
        now = send + fill + 4 * SECOND
    assert finish == END - US
    assert pacer.reserve(now, 17, read) + read < END
    assert limits.handoff_before(1) == END - 74 * SECOND


@pytest.mark.parametrize("remaining", [None, False, True, 0, -1, 22, 1.0])
def test_formation_requires_the_exact_unfinished_suffix(remaining):
    with pytest.raises(ValueError, match="formation suffix"):
        formation_window(_plan(False)).handoff_before(remaining)


def test_formation_cannot_reclassify_an_invested_account_or_a_rotation():
    plan = _plan(False)
    for change in ({"start": D(1)}, {"buy": D(0)}):
        with pytest.raises(ValueError, match="initial purchases"):
            formation_window(plan.model_copy(update={"lines": (plan.lines[0].model_copy(update=change),)}))
    with pytest.raises(ValueError, match="initial purchases"):
        formation_window(_plan(True))


def test_rotation_veto_rejects_bad_universe_or_invalid_calendar():
    plan = _plan(True)
    invalid = (plan.lines[0], *plan.lines[:-1])
    no_bill = tuple(line.model_copy(update=dict(symbol="NEW20")) if line.symbol == "BIL" else line
                    for line in plan.lines)
    for candidate in (plan.model_copy(update=dict(lines=invalid)), plan.model_copy(update=dict(lines=no_bill)),
                      plan.model_copy(update=dict(opening=date(2027, 1, 5)))):
        with pytest.raises(ValueError):
            rotation_cutoff(candidate)


@pytest.mark.parametrize("remaining,seconds", [(None, 109), (1, 102)])
def test_rotation_veto_refuses_impossible_schedule_even_at_open(monkeypatch, remaining, seconds):
    plan = sample("sale")[0].model_copy(update=dict(close=CLOSE, opening=OPENING))
    monkeypatch.setattr(guard, "opening_window", lambda *_: (BEGIN, BEGIN + seconds * SECOND))
    with pytest.raises(ValueError, match="Insufficient opening time"):
        rotation_cutoff(plan, remaining_sales=remaining)


@pytest.mark.parametrize("polls", [None, False, True, -1, 0, 1.0, 136, 10**100])
def test_invalid_or_oversized_fill_poll_budget(polls):
    with pytest.raises(ValueError):
        schedule(_plan(False), BEGIN, assets=21, pages=1, bulk=True, duration=SECOND, fill_polls=polls)


def test_poll_limit_includes_lookup_send_and_all_read_pages():
    plan = sample("formation")[0].model_copy(update=dict(close=CLOSE, opening=OPENING))
    options = dict(assets=2, pages=2, bulk=True, duration=2 * SECOND)
    windows = schedule(plan, BEGIN, fill_polls=133, **options)
    assert [w.calls for w in windows] == [15, 150, 150, 15]
    with pytest.raises(ValueError):
        schedule(plan, BEGIN, fill_polls=134, **options)


def test_unused_polls_stay_reserved_across_rotation_and_can_veto_sales():
    plan = _plan(True)
    options = dict(assets=41, pages=1, bulk=True, duration=3 * SECOND)
    default = schedule(plan, BEGIN, **options)
    assert default == schedule(plan, BEGIN, fill_polls=1, **options)
    windows = schedule(plan, BEGIN, fill_polls=3, **options)
    assert [w.calls for w in windows] == [13] + [18] * 20 + [13, 13] + [18] * 21 + [13]
    assert all(w.end - w.start == 3 * SECOND for w in windows)
    # Even if every first poll succeeds, the eighth order must wait for the claim to expire.
    assert default[8].start == default[7].end
    assert windows[8].start == windows[0].end + 60 * SECOND
    for current in windows:
        assert sum(w.calls for w in windows if w.start <= current.start < w.end + 60 * SECOND) <= 150
    last = END - (windows[-1].end - windows[0].start)
    assert schedule(plan, last, **options)[-1].end < END
    assert schedule(plan, last - US, fill_polls=3, **options)[-1].end == END - US
    with pytest.raises(ValueError, match="Insufficient opening time"):
        schedule(plan, last, fill_polls=3, **options)


def test_idle_still_reserves_two_complete_reads_and_includes_unheld_bill():
    base = _plan(False)
    lines = tuple(line.model_copy(update=dict(start=D(1), buy=D(0))) for line in base.lines[:-1])
    plan = base.model_copy(update=dict(lines=lines, exposure=D(1)))
    options = dict(pages=1, bulk=False, duration=SECOND)
    windows = schedule(plan, BEGIN, assets=21, **options)
    assert [w.calls for w in windows] == [53, 53]
    assert schedule(plan, BEGIN, assets=21, fill_polls=3, **options) == windows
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
