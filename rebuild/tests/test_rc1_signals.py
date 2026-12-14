from dataclasses import replace
from decimal import Decimal as D

import pytest

from stocker_batch import rc1_signals as native, v3_cycle, wealth_v3 as core
from stocker_batch.planning import closing_calendar
from test_v3_history import formation
from v3_cycle_case import CLOSE, OPEN


def inputs():
    seed = v3_cycle.Seed.model_validate(formation())
    origin = core.advance(seed.prior, seed.market)
    prices = {k: 100. for k in seed.market.securities}
    levels = tuple(1. + i / 1000 for i in range(41))
    spy = tuple(300. + i + i % 3 for i in range(255))
    start = native.Start(session=str(CLOSE), levels=levels, prices=prices, spy=spy[-22:-1])
    axis = tuple(str(x) for x in closing_calendar(OPEN).sessions_window(OPEN, -254).date)
    market = core.Market(session=OPEN, securities=seed.market.securities, signals={k: "100" for k in prices},
                         quotes={k: dict(raw_open="100", signal_open="100") for k in prices})
    tracks = {sid: native.Track(ticker=row.ticker, issuer=row.issuer_id, first=axis[0],
                                closes=(90.,) * 253 + (100.,)) for sid, row in market.securities.items()}
    window = native.Window(session=str(OPEN), dates=axis, spy=spy[1:], owned=tracks, prices=prices)
    return seed, origin, start, market, window


def test_post_open_ownership_and_prices_drive_same_day_measurements():
    seed, origin, start, market, window = inputs()
    initial, state = native.measure(origin, seed.market, start, None)
    assert initial.green_breadth == 0 and initial.shadow_r5 is None
    day = core.advance(origin.book, market)
    signals, carry = native.measure(day, market, window, state)
    assert len(day.book.holdings) == len(carry.peers) == 20
    assert signals.green_breadth == 1. and signals.damaged_breadth == 0.
    assert signals.recent_r20 == pytest.approx(start.levels[-1] / start.levels[-20] - 1)
    assert signals.spy_r20 == window.spy[-1] / window.spy[-21] - 1
    assert carry.navs == (float(origin.nav), float(day.nav))


def test_rolling_returns_and_stops_at_the_exact_window_edges():
    seed, origin, start, market, window = inputs()
    _, old = native.measure(origin, seed.market, start, None)
    navs = tuple(101. + i for i in range(40))
    previous = old.model_copy(update={"navs": navs, "stops": (2,) + (0,) * 18})
    day = core.advance(origin.book, market)
    a, b = day.book.holdings[:2]
    sold = (a.model_copy(update={"exit_reason": "stop"}), b.model_copy(update={"exit_reason": "review"}))
    signals, state = native.measure(replace(day, nav=D(150), sold=sold), market, window, previous)
    for n in (5, 10, 20, 40):
        assert getattr(signals, f"shadow_r{n}") == 150. / navs[-n] - 1
    assert signals.stops20 == 3 and state.stops == (0,) * 18 + (1,)
    assert state.navs == (*navs[1:], 150.)


def test_wrong_day_leader_or_held_security_blocks_the_measurement():
    seed, origin, start, market, window = inputs()
    _, state = native.measure(origin, seed.market, start, None)
    day = core.advance(origin.book, market)
    sid = day.book.holdings[0].security_id
    original = window.owned[sid]
    for change in (dict(ticker="BAD"), dict(issuer="BAD"), dict(closes=(90.,) * 254)):
        altered = window.owned | {sid: original.model_copy(update=change)}
        with pytest.raises(ValueError, match="held"):
            native.measure(day, market, window.model_copy(update={"owned": altered}), state)
    for update in [dict(dates=window.dates[::-1]), dict(prices={}), dict(owned={})]:
        with pytest.raises(ValueError):
            native.measure(day, market, window.model_copy(update=update), state)
    with pytest.raises(ValueError, match="consecutive"):
        native.measure(day, market, window, state.model_copy(update={"session": OPEN}))


def test_capture_reuses_the_ranked_prices_and_rejects_misaligned_series():
    from stocker_batch.v3_warmup import History, Observation

    _, _, _, market, window = inputs()
    spy = dict(zip(window.dates, window.spy))
    bars = tuple(Observation(session=str(d), signal_close=p, raw_close="100", volume=1e6)
                 for d, p in zip(window.dates, window.owned["N00"].closes))
    data = {k: History(v.ticker, v.issuer, "Common Stock", v.first, bars) for k, v in window.owned.items()}
    assert native.capture(market, spy, data, window.prices) == window
    with pytest.raises(ValueError, match="SPY"):
        native.capture(market, {}, data, window.prices)
    data["N00"] = replace(data["N00"], bars=bars[::-1])
    with pytest.raises(ValueError, match="misaligned"):
        native.capture(market, spy, data, window.prices)
