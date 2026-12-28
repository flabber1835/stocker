"""Synthetic closing evidence only. Exercise real rankings, books and settlements."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_books as books, aegis_market, aegis_max, aegis_panel as panel
from stocker_batch import ranking, ranking_window, rc1_actions, rc1_prices, testudo, v3_entries, wealth_v3
from stocker_batch.planning import closing_calendar

PRIOR = date(2026, 12, 24)
DAY = date(2026, 12, 28)
KEY = UUID(int=12)
CODE = "037833100"


def asset(i=0):
    closes = [100. + i + j * .25 + j % 3 for j in range(254)]
    return dict(sid=f"S{i}", ticker=f"T{i}", issuer=f"I{i}", figi=["composite", "class"],
                raw=closes[-1], scale=1., closes=closes, dollars=[20e6] * 20, cusip=CODE)


def test_rank_requires_liquidity_complete_window_and_resolved_issuer():
    universe = {i: asset(i) for i in range(25)}
    excluded = [dict(asset(25), raw=.99), dict(asset(26), dollars=[30e6] * 19 + [4999999.]),
                dict(asset(27), dollars=[19999999.] * 20), dict(asset(28), closes=[None] * 254)]
    rows = books.ranked({**universe, **dict(enumerate(excluded, 25))}, DAY)
    assert set(rows) == {f"S{i}" for i in range(25)}
    assert rows["S0"].issuer_id == "I0" and rows["S0"].signals.momentum > 0
    with pytest.raises(ValueError):
        books.ranked({**universe, 25: dict(asset(25), issuer="UNRESOLVED:25")}, DAY)
    with pytest.raises(ValueError):
        books.ranked({**universe, 25: dict(asset(25), sid="S0")}, DAY)
    with pytest.raises(ValueError):
        books.ranked(dict(list(universe.items())[:-1]), DAY)


def test_monthly_formation_has_independent_cash_and_four_prior_ranks():
    day, prior = date(2027, 1, 4), date(2026, 12, 31)
    items = {str(i): asset(i) for i in range(25)}
    order = ranking.durable_leadership(books.ranked(items, prior))
    history = tuple(ranking.RankDay(session=str(d.date()), order=order)
                    for d in closing_calendar(day).sessions_window(prior, -4))
    book = wealth_v3.Book(session=prior, initialized=False, formation_started=False,
                          cash=Decimal(75000), history=history)
    main = testudo.Portfolio(profile="testudo/1", book=book, groups=(), band=None)
    prices = {x["sid"]: x["raw"] for x in items.values()}
    seed = dict(books={books.MAIN: main}, prices=prices, delayed={}, levels=[1.] * 41,
                stops=[2] + [0] * 18, spy=[1.] * 253)
    controller = NS(expected=lambda d: (aegis_max.Helper(d),))
    state = aegis_market.State(session=day, spy_close=100., bil_close=90., levels=(1.,) * 20)
    context = NS(state=state, gap=1., safe=1., spy=0., vol=0., spy_index=1., rates=False)
    updated, close = books.advance(seed, controller, books.CrossSection(items, {}, {}, {}), context)
    assert close.op == close.nav == 75000 and close.helpers[day].nav == 50000
    assert close.stops == 2 and updated["stops"] == [0] * 19
    assert close.l20 == close.l40 == 0.
    new = updated["books"][str(day)].book
    assert new.cash == 50000 and not new.holdings and len(new.entries) == 20
    assert new.history[:-1] == history[1:] and new.history[-1].session == str(day)
    assert seed["books"] == {books.MAIN: main} and not main.book.entries
    after = NS(native=NS(session=day), navs=[close.nav], helpers=[aegis_max.Helper(day, 1)])
    assert set(books.validate(updated, after)) == set(prices)
    after.navs = [close.nav + .01]
    with pytest.raises(ValueError):
        books.validate(updated, after)


def capture(**groups):
    return rc1_actions.Capture(date(2026, 11, 1), date(2027, 2, 1), groups)


def frame(owned=True):
    lot = v3_entries.Holding(slot=0, security_id="S0", issuer_id="I0", shares=Decimal("2.5"),
                             entry_signal=100)
    book = wealth_v3.Book(session=PRIOR, cash=10, initialized=True, formation_started=True,
                          holdings=(lot,) if owned else ())
    seed = dict(session=str(PRIOR), books={books.MAIN: NS(book=book)}, prices={}, assets={str(KEY): asset()})
    row = NS(asset=NS(asset_id=KEY, ticker="T0"), decision=NS(composite="composite", share_class="class",
             status="eligible", kind="Common Stock", broad="Common Stock"))
    bar = ranking_window.Observation(session=str(DAY), raw_close="50", signal_close=50., volume=400000.)
    quote = rc1_prices.Quotes(bars=(bar,), raw_open="49", signal_open="49")
    obs = NS(receipt=NS(session=DAY, version="rc1-daily-1"), catalog=NS(session=DAY, missing=()),
             eligible={KEY: row}, prices=rc1_prices.Prices((DAY,), {"T0": quote}, {}), actions=capture())
    return seed, obs


def terms(**updates):
    base = dict(id=str(UUID(int=151)), symbol="T0", cusip=CODE, ex_date=str(DAY), process_date=str(DAY))
    if "rate" in updates:  # The shared Alpaca reader parses JSON numbers as Decimal.
        updates["rate"] = Decimal(str(updates["rate"]))
    return {**base, **updates}


def test_split_keeps_raw_liquidity_and_rebases_both_marks_and_shares():
    seed, obs = frame()
    obs.actions = capture(forward_splits=[terms(old_rate=1, new_rate=2)])
    cross = panel.roll(seed, obs, capture())
    item = cross.assets[str(KEY)]
    assert item["raw"] == 50. and item["closes"][-1] == 100. and item["dollars"][-1] == 20e6
    assert item["closes"][:-1] == seed["assets"][str(KEY)]["closes"][1:]
    assert cross.quotes["S0"] == v3_entries.Quote(raw_open=49, signal_open=98)
    market = NS(session=DAY, events=cross.events["S0"], quotes=cross.quotes)
    settled = books.delayed_settlement(seed["books"][books.MAIN].book, market, {})
    assert settled.holdings[0].shares == 5 and not settled.claims


def test_ex_date_dividend_stays_in_nav_after_sale_until_payable():
    seed, obs = frame()
    obs.actions = capture(cash_dividends=[terms(rate=.4, foreign=False, special=False,
                                                 payable_date="2026-12-30", process_date="2026-12-30")])
    cross = panel.roll(seed, obs, capture())
    book = seed["books"][books.MAIN].book
    settled = books.delayed_settlement(book, NS(session=DAY, events=cross.events["S0"], quotes=cross.quotes),
                                       cross.payments)
    assert settled.open_credit == 0 and settled.claims[0].amount == 1
    sold = book.model_copy(update=dict(holdings=(), claims=settled.claims))
    assert books.value(sold, {}) == 11
    market = NS(session=date(2026, 12, 29), events=(), quotes={})
    assert books.delayed_settlement(sold, market, cross.payments).claims == settled.claims
    market.session = date(2026, 12, 30)
    paid = books.delayed_settlement(sold, market, cross.payments)
    assert paid.open_credit == 1 and not paid.claims


def test_reject_identity_drift_missing_required_asset_and_disappearing_terms():
    seed, obs = frame()
    obs.eligible[KEY].decision.share_class = "other"
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())
    obs.eligible.clear()
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())
    seed, obs = frame()
    obs.actions = capture(forward_splits=[])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(forward_splits=[terms(old_rate=1, new_rate=2)]))


def test_late_split_cannot_rewrite_unheld_rank_history():
    seed, obs = frame(owned=False)
    obs.actions = capture(forward_splits=[terms(ex_date=str(PRIOR), old_rate=1, new_rate=2)])
    cross = panel.roll(seed, obs, capture())
    assert not cross.events and not cross.quotes
    assert cross.assets[str(KEY)]["closes"] == [None] * 253 + [50.]
    assert cross.assets[str(KEY)]["dollars"] == [0.] * 19 + [20e6]
    # A prior leader's return is required even if no book holds it.
    seed["prices"] = {"S0": 100.}
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())


def test_cusip_resolves_conflicting_symbol_and_duplicate_associations_block():
    seed, obs = frame()
    obs.actions = capture(forward_splits=[terms(symbol="OLD", old_rate=1, new_rate=2)])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())
    obs.actions = capture()
    seed["assets"]["other"] = asset(1)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())


@pytest.mark.parametrize("kind,record", [
    ("forward_splits", terms(cusip="BAD", old_rate=1, new_rate=2)),
    ("forward_splits", terms(old_rate=2, new_rate=1)),
    ("cash_dividends", terms(cusip="BAD", rate=.4, foreign=False, special=False, payable_date="2026-12-30")),
    ("cash_dividends", terms(rate=.4, foreign=False, special=True, payable_date="2026-12-30")),
    ("cash_dividends", terms(rate=.4, foreign=False, special=False, payable_date=str(DAY))),
])
def test_reject_ambiguous_held_actions(kind, record):
    seed, obs = frame()
    obs.actions = capture(**{kind: [record]})
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture())
