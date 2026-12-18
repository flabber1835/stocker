"""Exercise the actual V3 ownership transition, including the post-break opening."""

from dataclasses import replace
from datetime import date
from decimal import localcontext
from types import SimpleNamespace

import pytest

from stocker_batch import rc1_breadth, rc1_formation as formation, rc1_history, wealth_v3
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.v3_entries import Holding
from test_review_spin import DAY, PARENT, CHILD, case
from test_rc1_formation import D, DAYS
from tools import review_spin, spin_replay


def prior(day, lots=("1", "2"), exit=False):
    holdings = tuple(Holding(slot=i, security_id=PARENT, issuer_id="SID:" + PARENT,
                             shares=D(shares), entry_signal=D(500), peak=D(525), age=8,
                             exit_reason="stop" if exit else None) for i, shares in enumerate(lots))
    return wealth_v3.Book(session=day, cash=D(0), holdings=holdings,
                          initialized=True, formation_started=True)


def make(data, plan, book, end, prices):
    state = SimpleNamespace(session=book.session, prices=prices)
    return spin_replay.market(data, end, data.histories(end), book, state, plan)


@pytest.mark.parametrize("lots", [("1", "1"), ("1", "2"), ("1.5", "0.75")])
@pytest.mark.parametrize("exit", [False, True])
def test_verified_entitlement_before_sale_and_unchanged_rank(case, lots, exit):
    plan, data = review_spin.prepare(**case), case["panel"]
    book = prior(DAYS[-3], lots, exit)
    end = len(DAYS) - 2
    with pytest.raises(PlanningRefused):
        formation._market(data, end, data.histories(end), book)
    market, marks = make(data, plan, book, end, {PARENT: 523.})
    assert marks.prices[PARENT] == 524. and marks.owned[PARENT].closes[-2:] == (523., 524.)
    assert CHILD not in market.securities and CHILD not in marks.prices
    assert market.securities[PARENT].signals is None and not data.histories(end)[PARENT].bars[-1]
    result = wealth_v3.advance(book, market)
    with localcontext() as ctx:
        ctx.prec = 64
        shares = sum(map(D, lots))
        delivered = shares / 2
        cash = int(delivered) * D("27") * D("0.999") + delivered % 1 * D("26.973")
        assert result.book.cash == cash + (shares * 524 * D("0.999") if exit else 0)
        scale = D(524) / D("537.5")
        for i, lot in enumerate(result.sold if exit else result.book.holdings):
            assert (lot.slot, lot.shares, lot.entry_signal) == (i, D(lots[i]), 500 * scale)
        assert len(result.sold if exit else result.book.holdings) == len(lots)
    assert PARENT not in result.book.history[-1].order
    if not exit:
        restored = wealth_v3.Book.model_validate_json(result.book.model_dump_json())
        following = make(data, plan, result.book, end + 1, {})
        assert following == make(data, plan, restored, end + 1, {})
        after, window = following
        assert after.events == () and CHILD not in after.quotes
        assert window.owned[PARENT].closes[-2:] == (524., 525.)
        assert after.securities[PARENT].signals is None
        assert wealth_v3.advance(restored, after) == wealth_v3.advance(result.book, after)


@pytest.mark.parametrize("change", ["empty", "other", "price", "child", "wrong_day", "cut", "next_cut"])
def test_no_unapproved_mark(case, change):
    plan, data = review_spin.prepare(**case), case["panel"]
    end = len(DAYS) - 2
    book = prior(DAYS[-3])
    prices = {PARENT: 523.}
    if change == "empty":
        book = prior(DAYS[-3], ())
    elif change == "other":
        data.continuing.clear()
    elif change == "price":
        prices[PARENT] = 522.
    elif change == "child":
        prices[CHILD] = 523.
    elif change == "wrong_day":
        book = prior(DAYS[-4])
    elif change == "cut":
        data.boundaries["A1"] = ()
    elif change == "next_cut":
        end += 1
        book = prior(DAY)
        prices = {}
        data.boundaries["A1"] += (rc1_history.Boundary(DAYS[-1]),)
    with pytest.raises(PlanningRefused):
        make(data, plan, book, end, prices)


@pytest.mark.parametrize("delta", [2, 20, 21, 63, 126, 127])
def test_held_track_restarts_without_restoring_a_ranking_day(case, delta):
    plan, data = review_spin.prepare(**case), case["panel"]
    extra = tuple(closing_calendar(date(2027, 8, 1)).sessions_window(DAYS[-1], delta).date)[1:]
    days = DAYS + extra
    stocks = {}
    for key, stock in data.stocks.items():
        bars = tuple(formation.Observation(session=str(d), signal_close=float(i), raw_close=str(i), volume=1e6)
                     for i, d in enumerate(extra, 526))
        opens = {d: (D(i), D(i)) for i, d in enumerate(extra, 526)}
        stocks[key] = replace(stock, bars=stock.bars + bars, opens=stock.opens | opens)
    data = replace(data, days=days, stocks=stocks, spy=data.spy | {d: 100. + i for i, d in enumerate(extra)})
    end = days.index(DAY) + delta
    book = prior(days[end - 1])
    base, _ = formation._market(data, end, data.histories(end), book)
    market, window = make(data, plan, book, end, {})
    assert market == base
    assert (market.securities[PARENT].signals is None) == (delta <= 126)
    track = window.owned[PARENT]
    assert track.first == DAY and track.closes[-delta - 1] == 524.
    assert all(price is None for price in track.closes[:-delta - 1])
    member = rc1_breadth.Member(0, ("A1", str(DAY), PARENT), track.closes[-1], 8, track.closes)
    assert rc1_breadth.measure((member,), (0.,) * 252).green == float(delta >= 21)
