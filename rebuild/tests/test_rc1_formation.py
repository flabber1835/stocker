from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import figi, rc1_backtest, rc1_formation as form
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.postgres import canonical_json
from test_figi import asset
from test_figi_cache import YES


CASH = D("125000")
DAYS = tuple(closing_calendar(date(2026, 12, 15)).sessions_window("2026-12-15", -426).date)


def panel(*, crash=0):
    def price(i):
        return D(100 + i) * (D("0.8") if crash and i >= 426 - crash else D(1))

    stocks = {}
    bars = tuple(form.Observation(session=str(d), signal_close=float(price(i)),
                                  raw_close=str(price(i)), volume=1e6)
                 for i, d in enumerate(DAYS))
    for i in range(1, 31):
        item, = figi.inventory([asset(f"A{i}", i)])
        opens = {d: (price(j), price(j)) for j, d in enumerate(DAYS) if j >= 300}
        stocks[str(item.asset_id)] = form.Stock(item, DAYS[0], bars, opens)
    spy = {d: 300. + j + j % 7 for j, d in enumerate(DAYS)}
    return form.Panel(DAYS, spy, stocks, {}, {})


def test_warm_up_builds_ownership_and_carries_controller_memory():
    data = panel(crash=6)
    result = form.replay(data, CASH)
    assert canonical_json(result) == canonical_json(form.replay(data, CASH))
    trail = result["trail"]
    assert len(trail) == 127
    assert [t["session"] for t in trail] == list(map(str, DAYS[299:]))
    assert trail[0]["entries"] == 20 and not trail[0]["holdings"]
    assert trail[1]["buys"] == 20 and trail[1]["holdings"] == 20
    assert trail[-1]["opening"] == "2026-12-16"
    assert result["controller"]["closes"] == 127
    assert result["controller"]["owned_cap"] and D(trail[-1]["exposure"]) < 1
    assert result["book"]["initialized"] and len(result["measurements"]["navs"]) == 40
    assert all(lot["age"] == 125 for lot in result["book"]["holdings"])


def test_no_future_mark_in_any_earlier_decision():
    base = form.replay(panel(), CASH)
    shock = form.replay(panel(crash=1), CASH)
    assert base["trail"][:-1] == shock["trail"][:-1]
    assert base["trail"][-1]["nav"] != shock["trail"][-1]["nav"]


def test_saturday_rights_cut_history_and_cannot_bridge_a_friday_leader_return():
    data = panel()
    friday, monday = DAYS[-3:-1]
    assert friday.weekday() == 4 and monday.weekday() == 0

    def rights(number):
        row = dict(id=str(UUID(int=100 + number)), source_symbol=f"A{number}", new_symbol=f"RT{number}",
                   process_date=str(monday), effective_date=str(friday + timedelta(days=1)))
        data.boundaries.update(form.rc1_history.action_index({"rights_distributions": [row]}))

    # An unrelated candidate may start a new history on Monday.
    rights(30)
    frames = rc1_backtest.sessions(data, CASH)
    prior = next(frame for frame in frames if frame.market.session == friday)
    key = str(UUID(int=21))
    assert key in prior.state.prices and str(UUID(int=30)) not in prior.state.prices
    assert key not in {lot.security_id for lot in (*prior.current.book.holdings, *prior.current.book.entries)}
    assert [frame.market.session for frame in frames] == [monday, DAYS[-1]]

    rights(21)
    row = data.histories(len(DAYS) - 2)[key]
    assert row.first == monday and row.bars[-1].volume and not row.bars[-2]
    with pytest.raises(PlanningRefused) as blocked:
        form.replay(data, CASH)
    assert blocked.value.reason == "RC1_ACTION_DATE_INVALID"


def test_missing_open_or_broken_axis_stops_the_run():
    data = panel()
    with pytest.raises(PlanningRefused):
        form.replay(replace(data, days=DAYS[:-1]), CASH)
    data = panel()
    for stock in data.stocks.values():
        del stock.opens[DAYS[300]]
    with pytest.raises(PlanningRefused) as blocked:
        form.replay(data, CASH)
    assert blocked.value.reason == "RC1_FORMATION_MARK_REQUIRED"


def test_dividends_require_confirmation_and_cannot_fund_a_prior_opening():
    data = panel()
    baseline = form.replay(data, CASH)
    key = baseline["book"]["holdings"][0]["security_id"]
    data.classifications[UUID(key)] = YES
    ex = DAYS[-2]
    row = dict(id=str(UUID(int=99)), symbol=data.stocks[key].asset.ticker, cusip="594918104",
               ex_date=str(ex), payable_date=str(DAYS[-1]), rate=D(1), special=False,
               currency="USD", **{"foreign": False})
    data.events[(ex, key)] = [("cash_dividends", row, False)]
    with pytest.raises(PlanningRefused) as blocked:
        form.replay(data, CASH)
    assert blocked.value.reason == "RC1_FORMATION_ACTION_UNRESOLVED"
    data.events[(ex, key)] = [("cash_dividends", row, True)]
    paid = form.replay(data, CASH)
    old, new = baseline["trail"], paid["trail"]
    assert old[:-2] == new[:-2] and old[-2]["cash"] == new[-2]["cash"]
    assert D(new[-2]["nav"]) > D(old[-2]["nav"])
    assert D(new[-1]["cash"]) > D(old[-1]["cash"])


def test_never_accept_empty_formation():
    data = panel()
    data.stocks.clear()
    with pytest.raises(ValueError, match="insufficient ranked"):
        form.replay(data, CASH)


def test_no_price_or_controller_on_a_skipped_session():
    data = panel()
    with pytest.raises(PlanningRefused):
        form.replay(replace(data, days=(*DAYS[:340], DAYS[339], *DAYS[341:])), CASH)
    with pytest.raises(PlanningRefused):
        form.replay(data, D(0))


def test_proven_split_changes_shares_on_effective_open_only():
    data = panel()
    baseline = form.replay(data, CASH)
    first_lot = baseline["book"]["holdings"][0]
    key = first_lot["security_id"]
    stock = data.stocks[key]
    last = stock.bars[-1]
    bars = (*stock.bars[:-1], last.model_copy(update={"raw_close": last.raw_close / 2}))
    data.stocks[key] = replace(stock, bars=bars)
    data.stocks[key].opens[DAYS[-1]] = (last.raw_close / 2, last.raw_close)
    row = dict(id=str(UUID(int=99)), symbol=stock.asset.ticker, cusip="594918104",
               ex_date=str(DAYS[-1]), old_rate=D(1), new_rate=D(2))
    data.boundaries[stock.asset.ticker] = (form.rc1_history.Boundary(DAYS[-1], 2.),)
    data.events[(DAYS[-1], key)] = [("forward_splits", row, True)]
    result = form.replay(data, CASH)
    assert result["trail"][:-1] == baseline["trail"][:-1]
    assert D(result["book"]["holdings"][0]["shares"]) == 2 * D(first_lot["shares"])
    assert D(result["trail"][-1]["nav"]) == D(baseline["trail"][-1]["nav"])


def test_no_sale_or_payment_from_duplicate_actions():
    data = panel()
    key = next(iter(data.stocks))
    ex = DAYS[-2]
    row = dict(id=str(UUID(int=99)), symbol=data.stocks[key].asset.ticker, cusip="594918104",
               ex_date=str(ex), payable_date=str(DAYS[-1]), rate=D(1), special=False,
               currency="USD", **{"foreign": False})
    data.events[ex, key] = [("cash_dividends", row, True)] * 2
    with pytest.raises(PlanningRefused):
        form._actions(data, ex, key)


def test_split_with_cash_on_the_same_ex_date_cannot_supply_a_leadership_mark():
    data = panel()
    key = str(UUID(int=21))
    stock = data.stocks[key]
    last = stock.bars[-1]
    adjusted = last.model_copy(update={"raw_close": last.raw_close / 2})
    data.stocks[key] = replace(stock, bars=(*stock.bars[:-1], adjusted))
    split = dict(id=str(UUID(int=91)), symbol="A21", ex_date=str(DAYS[-1]), old_rate=1, new_rate=2)
    payment = dict(id=str(UUID(int=92)), symbol="A21", ex_date=str(DAYS[-2]))
    actions = dict(forward_splits=[split], cash_dividends=[payment])
    data.boundaries.update(form.rc1_history.action_index(actions))
    assert all(data.histories(len(DAYS) - 1)[key].bars)
    payment["ex_date"] = split["ex_date"]
    data.boundaries.update(form.rc1_history.action_index(actions))
    with pytest.raises(PlanningRefused) as blocked:
        form.replay(data, CASH)
    assert blocked.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
    assert not any(data.histories(len(DAYS) - 1)[key].bars)
