"""The same retained close feeds both simulated sleeves, with no trading authority."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID

import psycopg
import pytest

from stocker_batch import figi_cache, rc1_actions, rc1_collect, rc1_daily, rc1_panel, rc1_prices
from stocker_batch import testudo, testudo_batch as batch, testudo_collection as source
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar
import test_rc1_formation as formation
from test_figi_cache import YES
from test_testudo_cycle import start
from test_testudo_daily import snapshot

CUSIP = "000000001"


def test_automatic_cycle_uses_retained_prices_and_separate_connections(monkeypatch, disposable_database):
    cal = closing_calendar(testudo.ORIGIN)
    days = tuple(cal.sessions_window(testudo.ORIGIN, -300).date) + tuple(cal.sessions_window(testudo.ORIGIN, 129).date)[1:]
    monkeypatch.setattr(formation, "DAYS", days)
    data = formation.panel()
    initial, first, second = list(testudo.sessions(data))[-3:]
    prev = days[-3]
    links, rows, inventory, prices = {}, {}, {}, {}
    for sid, stock in data.stocks.items():
        asset = stock.asset
        key = asset.asset_id
        links[key] = source.Link(asset=asset, security_id=sid, issuer_id="SID:" + sid)
        rows[key] = rc1_panel.Series(asset, days[0], prev, stock.bars[-302:-2])
    previous = rc1_panel.History(None, rows, {d: data.spy[d] for d in days[-302:-2]})
    for i in (-2, -1):
        day = days[i]
        inventory[day] = figi_cache.Catalog(day, {k: figi_cache.Entry(v.asset, days[-2], YES, days[-2])
                                                 for k, v in links.items()})
        quotes = {}
        for stock in data.stocks.values():
            op = str(stock.opens[day][0])
            quotes[stock.asset.ticker] = rc1_prices.Quotes(bars=(stock.bars[i],), raw_open=op, signal_open=op)
        bar = rc1_prices.Observation(session=str(day), raw_close="101", signal_close=101., volume=1e5)
        quotes["BIL"] = rc1_prices.Quotes(bars=(bar,), raw_open="100", signal_open="100")
        prices[day] = rc1_prices.Prices((day,), quotes, {d: data.spy[d] for d in (days[i-1], day)})

    def read(conn, root, day, **kwargs):
        assert conn is collector and conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return (prices[day], rc1_actions.Capture(*action_window(day, day), {})), bytes([day.day]) * 32

    monkeypatch.setattr(rc1_daily, "verified_receipt", read)
    monkeypatch.setattr(rc1_collect, "inventory", lambda db, d: (inventory[d], None))
    boundary = rc1_actions.Capture(*action_window(prev, prev), {})
    with psycopg.connect(disposable_database) as db, psycopg.connect(disposable_database) as collector:
        seed = start(db, initial)
        args = dict(origin=seed.key, predecessor=seed.key, history_sha256=batch.history_digest(previous),
                    pinned=source.link_digest(links), receipt=bytes([days[-2].day])*32, announcement=None,
                    boundary=boundary, boundary_sha256=source.boundary_digest(prev, boundary), bill_cusip=CUSIP)
        for bad in (dict(history_sha256="0"*64), dict(receipt=bytes(32)), dict(predecessor="stale")):
            with pytest.raises(PlanningRefused):
                batch.append(collector, db, None, previous, links, **(args | bad))
        q = prices[days[-2]].equities
        original = q.pop("BIL")
        with pytest.raises(PlanningRefused):
            batch.append(collector, db, None, previous, links, **args)
        q["BIL"] = original
        assert batch.cycle.resume(db, origin=seed.key) == seed
        panel, saved = batch.append(collector, db, None, previous, links, **args)
        assert saved.shadow.state == snapshot(first) and saved.opening.fills and saved.bill_close == 101
        reset = replace(panel, catalog=None)
        with pytest.raises(PlanningRefused, match="previous panel"):
            batch.append(collector, db, None, reset, links, **(args | dict(
                predecessor=saved.key, history_sha256=batch.history_digest(reset))))
        with pytest.raises(PlanningRefused):
            batch.append(collector, db, None, previous, links, **args)
        _, end = batch.append(collector, db, None, panel, links, origin=seed.key, predecessor=saved.key,
                              history_sha256=batch.history_digest(panel), pinned=args["pinned"], bill_cusip=CUSIP,
                              prior_receipt=args["receipt"], receipt=bytes([days[-1].day])*32, announcement=None)
        assert end.shadow.state == snapshot(second)


def test_bill_announcement_must_match_and_terms_cannot_disappear():
    day = date(2026, 12, 22)
    prev = day - timedelta(days=1)
    terms = dict(ex_date=str(day), payable_date="2026-12-28", id=str(UUID(int=2)))
    announcement = dict(ca_type="dividend", ca_sub_type="cash", old_rate="1", new_rate="1",
                        initiating_symbol="BIL", target_symbol="BIL", initiating_original_cusip=CUSIP,
                        target_original_cusip=CUSIP, cash="0.12", **terms)
    payment = dict(symbol="BIL", cusip=CUSIP, rate=D(".12"), process_date="2026-12-28", **terms)
    empty = rc1_actions.Capture(*action_window(prev, prev), {})
    data = source.Retained(None, None, rc1_actions.Capture(*action_window(day, day),
                                                         {"cash_dividends": [payment]}), empty)
    assert batch._income(data, prev, day, CUSIP, announcement) == D(".12")
    for processing in ("2026-12-28", "2026-12-14"):
        earlier = replace(empty, groups={"cash_dividends": [dict(payment, process_date=processing)]})
        with pytest.raises(PlanningRefused, match="announced terms"):
            batch._income(replace(data, actions=empty, earlier=earlier), prev, day, CUSIP, None)
    for change in (None, dict(announcement, cash=".13"), dict(announcement, ex_date=str(prev))):
        with pytest.raises(PlanningRefused):
            batch._income(data, prev, day, CUSIP, change)
    for rows in ([], [payment, payment], [dict(payment, special=True)], [dict(payment, cusip="000000002")]):
        changed = replace(data, actions=replace(data.actions, groups={"cash_dividends": rows}))
        with pytest.raises(PlanningRefused):
            batch._income(changed, prev, day, CUSIP, announcement)
    with pytest.raises(PlanningRefused, match="earlier terms"):
        batch._income(replace(data, actions=empty, earlier=data.actions), day, day + timedelta(days=1), CUSIP, None)
