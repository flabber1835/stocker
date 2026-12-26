"""Testudo enters only through the explicit offline profile."""
from datetime import date
from decimal import Decimal as D

import pytest

from stocker_batch import rc1_backtest, testudo as t, wealth_v3
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.ranking import RankDay
from stocker_batch.testudo_band import Band
from stocker_batch.testudo_stops import Group
from stocker_batch.v3_distributions import Conversion, Spin
from stocker_batch.v3_entries import Holding, Quote
import test_rc1_formation as formation
from test_wealth_v3 import row


def epoch_panel(monkeypatch):
    cal = closing_calendar(t.ORIGIN)
    days = tuple(cal.sessions_window(t.ORIGIN, -300).date) + tuple(cal.sessions_window(t.ORIGIN, 127).date)[1:]
    assert len(days) == 426
    monkeypatch.setattr(formation, "DAYS", days)
    return formation.panel()


def test_epoch_restarts_and_default_path_is_unchanged(monkeypatch):
    with pytest.raises(ValueError, match="origin"):
        next(t.sessions(formation.panel()))
    panel = epoch_panel(monkeypatch)
    default = list(rc1_backtest.sessions(panel, t.CASH))
    series = list(t.sessions(panel))
    assert series == list(t.sessions(panel, restart=True))
    assert len(series) == 127
    assert series[0].close.prior.cash == D(50000)
    assert series[0].portfolio.book.session == t.ORIGIN
    assert series[-1].portfolio.elapsed == 126 and series[-1].close.decision.checkpoint.closes == 127
    assert series[-1].portfolio.groups
    assert all(f.close == normal for f, normal in zip(series, default, strict=True))
    assert default == list(rc1_backtest.sessions(panel, t.CASH))
    first = series[0].close.prior
    with pytest.raises(ValueError, match="origin"):
        t.Portfolio.seed(first.model_copy(update={"cash": D(125000)}))
    with pytest.raises(ValueError, match="epoch"):
        t.Portfolio.seed(series[0].portfolio.book)
    window = series[-1].close.measurements
    with pytest.raises(ValueError, match="misaligned"):
        t.tracks(window.model_copy(update={"dates": window.dates[::-1]}))


def position(names="ABC", *, groups=(), band=None, review=False):
    today = date(2026, 11, 25)
    days = closing_calendar(today).sessions_window(today, -4).date
    lots = tuple(Holding(security_id=s, issuer_id=s, shares=10, entry_signal=100, peak=100,
                         reviewed=False, age=130, slot=i, exit_reason="review" if review and not i else None)
                 for i, s in enumerate(names))
    book = wealth_v3.Book(session=today, cash=0, initialized=True, formation_started=True, holdings=lots,
                          history=tuple(RankDay(session=str(d), order=tuple(names)) for d in days))
    return t.Portfolio(profile="testudo/1", book=book, groups=groups, band=band)


def inputs(prices, *, opens=None, session="2026-11-27", events=()):
    opens = opens if opens is not None else prices
    return wealth_v3.Market(session=session, securities={s: row(s, 1, raw=p) for s, p in prices.items()},
                            quotes={s: Quote(raw_open=p, signal_open=p) for s, p in opens.items()},
                            signals=prices, events=events)


def test_prior_shared_stop_queues_then_exits_once_after_restart():
    group = Group(members=tuple("ABC"), floor=.90, values=(1000.,) * 3, prices=(100.,) * 3)
    prior = position(groups=(group,))
    market = inputs(dict.fromkeys("ABC", 88))
    normal = wealth_v3.advance(prior.book, market)
    assert not any(h.exit_reason for h in normal.book.holdings)
    result = t.advance(prior, market, {})
    assert result.hits == set("ABC") and not result.day.sold
    assert all(h.exit_reason == "stop" for h in result.day.book.holdings)
    assert not result.portfolio.groups and not result.portfolio.band
    restored = t.Portfolio.model_validate_json(result.portfolio.model_dump_json())
    sold = t.advance(restored, inputs(dict.fromkeys("ABC", 110), session="2026-11-30"), {})
    assert len(sold.day.sold) == len(sold.day.book.cooling) == 3
    assert not sold.day.book.holdings and not sold.portfolio.groups
    assert not t.advance(sold.portfolio, inputs({}, session="2026-12-01"), {}).day.sold
    with pytest.raises(PlanningRefused):
        t.advance(restored, market, {})


def test_adjustment_uses_only_the_next_open_without_stop_or_slot_side_effects():
    prior = position("AB")
    first = t.advance(prior, inputs({"A": 300, "B": 100}), {})
    assert first.portfolio.band and first.portfolio.band.weights == (.75, .25)
    assert [lot.shares for lot in first.day.book.holdings] == [10, 10]
    saved = t.Portfolio.model_validate_json(first.portfolio.model_dump_json())
    opens = {"A": 300, "B": 100}

    def after(prices):
        return t.advance(saved, inputs(prices, opens=opens, session="2026-11-30"), {})

    result = after(opens)
    assert not result.portfolio.band
    assert not (result.day.sold or result.day.bought or result.day.book.cooling)
    assert result.day.nav < D(4000) and result.day.book.cash >= 0
    shares = [lot.shares for lot in result.day.book.holdings]
    assert shares[0] < 10 < shares[1]
    assert shares == [lot.shares for lot in after({"A": 350, "B": 125}).day.book.holdings]
    assert [(lot.slot, lot.age) for lot in result.day.book.holdings] == [(0, 132), (1, 132)]
    with pytest.raises(ValueError, match="rebalance"):
        position("AB", band=Band(order=("B", "A"), weights=(.25, .75)))


def test_conversions_merge_old_signal_units_and_spin_adjusts_prices():
    prior = position()
    lots = prior.book.holdings
    renamed = lots[0].model_copy(update={"security_id": "B", "entry_signal": D(50)})
    rebased = lots[2].model_copy(update={"entry_signal": D(80)})
    now = prior.book.model_copy(update={"holdings": (renamed, lots[1], rebased)})
    group = Group(members=tuple("ABC"), floor=.9, values=(100., 100., 300.), prices=(100., 100., 50.))
    events = (Conversion(security_id="A", delivered="B", issuer_id="B", ratio=2, source_scale=1),
              Spin(security_id="C", child="D", ratio=1))
    unchanged, (adjusted,) = t._rebase((group,), prior.book, now, events)
    assert not unchanged
    assert adjusted.members == ("B", "C") and adjusted.values == (200., 300.)
    assert adjusted.prices == pytest.approx((200 / 3, 40))


def test_conversion_tests_both_prior_groups_without_transferring_floor_or_duplicate_sales():
    def basket(names, floor):
        return Group(members=tuple(names), floor=floor, values=(1000.,) * 3, prices=(100.,) * 3)

    first, second = basket("ABC", .90), basket("DEF", .75)
    prior = position("ABCDEF", groups=(first, second))
    event = Conversion(security_id="A", delivered="D", issuer_id="D", ratio=1, source_scale=1)
    prices = dict.fromkeys("BCDEF", 88)
    result = t.advance(prior, inputs(prices, events=(event,)), {})
    assert result.hits == set("BCD")
    assert sum(lot.exit_reason == "stop" for lot in result.day.book.holdings) == 4
    assert not result.portfolio.groups
    saved = t.Portfolio.model_validate_json(result.portfolio.model_dump_json())
    opening = t.advance(saved, inputs(prices, session="2026-11-30"), {})
    assert len(opening.day.sold) == 4
    assert {lot.security_id for lot in opening.day.sold} == set("BCD")


def test_two_legs_become_one_and_the_remaining_pair_cannot_inherit_a_floor():
    group = Group(members=tuple("ABC"), floor=.9, values=(1000.,) * 3, prices=(100.,) * 3)
    prior = position(groups=(group,))
    event = Conversion(security_id="A", delivered="B", issuer_id="B", ratio=1, source_scale=1)
    histories = {s: (100., 101.) * 32 for s in "BC"}
    result = t.advance(prior, inputs(dict.fromkeys("BC", 101), events=(event,)), histories)
    assert not result.hits and not result.portfolio.groups
