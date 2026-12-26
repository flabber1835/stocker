"""PAPER reads only. No credentials, submission calls or journal."""

from collections import Counter
from datetime import datetime
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import testudo_rehearsal as check
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from stocker_batch.ranking import RankedSecurity
from stocker_batch.wealth_v3 import Market
from test_testudo_scaling import example


PAPER = UUID(int=42)
NOW = "2026-11-26T15:00:00+00:00"  # Thanksgiving, followed by an early close.
ACCOUNT = "/v2/account"
CLOCK = "/v2/clock"
OPEN_ORDERS = "/v2/orders?status=open&limit=500"


@pytest.fixture
def setup(monkeypatch):
    portfolio, decision, marks = example()
    client = PaperClient("unused", "unused", PAPER)
    rows = {
        ACCOUNT: dict(id=str(PAPER), cash="10000", currency="USD", status="ACTIVE",
                      last_equity="10000", equity="10000", buying_power="10000", multiplier="1",
                      trading_blocked=False, account_blocked=False, trade_suspended_by_user=False),
        CLOCK: dict(timestamp=NOW, is_open=False, next_open="2026-11-27T14:30:00Z",
                    next_close="2026-11-27T18:00:00Z"),
        "/v2/positions": [], OPEN_ORDERS: [],
    }
    for m in marks.values():
        rows["/v2/assets/" + m.symbol] = {
            "id": str(m.asset_id), "symbol": m.symbol, "class": "us_equity",
            "status": "active", "fractionable": True, "tradable": True}
    calls, changes = Counter(), {}

    def get(path):
        calls[path] += 1
        if calls[path] == 2 and path in changes:
            rows[path].update(changes[path])
        return rows[path]

    monkeypatch.setattr(client, "request", get)
    monkeypatch.setattr(check.paper_morning, "utcnow", lambda: datetime.fromisoformat(NOW))

    market = Market(session=portfolio.book.session, securities={
        key: RankedSecurity(ticker=symbol, issuer_id=key, raw_close=price)
        for key, symbol, price in (("A", "AAA", 10), ("B", "BBB", 20), ("C", "CCC", 40), ("D", "DDD", 30))})

    def run(pin=PAPER, *, swap=False, nav=D(1000), change=None, shadow=None):
        inputs = marks | {"A": marks["B"], "B": marks["A"]} if swap else marks
        if change:
            market.securities["D"] = market.securities["D"].model_copy(update=change)
        if shadow is not None:
            inputs = {key: mark for key, mark in inputs.items() if key != "D"}
            return check.rehearse(client, shadow.portfolio, shadow.decision, expected_account=pin,
                                  marks=inputs, close_market=market, shadow_nav=shadow.peak)
        return check.rehearse(client, portfolio, decision, expected_account=pin, marks=inputs,
                              close_market=market, shadow_nav=nav)

    return run, rows, calls, changes


def test_holiday_rehearsal_pins_assets_and_repeats_reads_with_no_post(setup):
    run, rows, calls, _ = setup
    result = run()
    assert calls == dict.fromkeys(rows, 2)
    assert result.cash == result.buying_power == 10000 and result.power_compatible
    assert (result.scale.stocks, result.scale.bills, result.scale.unallocated) == (1925, 4500, 3575)
    assert [(p.security_id, p.notional) for p in result.purchases] == [
        ("D", 274), ("A", 549), ("B", 1099), ("SENTINEL:BIL", 4499)]
    assert all(p.status == "funded" for p in result.purchases)
    assert str(PAPER) not in repr(result)


def test_defensive_projection_does_not_need_stock_opening_weights(setup):
    from test_testudo_opening import sample

    run, *_ = setup
    prior, _ = sample(target=D(0), band=True)
    report = run(shadow=prior)
    assert report.scale.budgets == {"BIL": D(10000)}
    assert [(p.security_id, p.notional) for p in report.purchases] == [("SENTINEL:BIL", D(9999))]
    with pytest.raises(PaperReadBlocked):
        run(shadow=sample(band=True)[0])
    altered = prior.portfolio.model_copy(update={"band": None})
    with pytest.raises(PaperReadBlocked):
        run(shadow=prior.model_copy(update={"portfolio": altered}))


def test_margin_observation_can_only_illustrate_cash_and_fails_power_check(setup):
    run, rows, _, _ = setup
    cash = "10000.00000000001"
    rows[ACCOUNT].update(cash=cash, equity=cash, last_equity=cash, buying_power="40000", multiplier="4")
    report = run()
    assert not report.power_compatible and report.multiplier == 4
    assert report.cash == D(cash) and report.buying_power == 40000
    assert sum(p.budget for p in report.purchases) == 6425


def test_identity_failure_precedes_any_other_evidence(setup):
    run, rows, calls, _ = setup
    with pytest.raises(PaperReadBlocked, match="PAPER_ACCOUNT_MISMATCH"):
        run(UUID(int=99))
    assert not calls
    rows[ACCOUNT]["id"] = str(UUID(int=1))
    with pytest.raises(PaperReadBlocked, match="PAPER_ACCOUNT_MISMATCH"):
        run()
    assert calls == {ACCOUNT: 1}


def test_whole_mark_swap_preserves_nav_and_broker_symbols_but_fails_archive_identity(setup):
    # A and B each have ten shares. Exchanging complete marks preserves total NAV.
    run, _, calls, _ = setup
    with pytest.raises(PaperReadBlocked, match="TESTUDO_MARKET_MISMATCH"):
        run(swap=True)
    assert not calls


@pytest.mark.parametrize("change", [{"ticker": "OTHER"}, {"issuer_id": "OTHER"}, {"raw_close": D("30.01")}])
def test_pending_entry_must_match_close_even_when_it_does_not_contribute_to_nav(setup, change):
    run, _, calls, _ = setup
    with pytest.raises(PaperReadBlocked, match="TESTUDO_MARKET_MISMATCH"):
        run(change=change)
    assert not calls


def test_saved_nav_must_match_exactly(setup):
    run, _, calls, _ = setup
    with pytest.raises(PaperReadBlocked, match="TESTUDO_NAV_MISMATCH"):
        run(nav=D("1000.00000000001"))
    assert CLOCK not in calls


@pytest.mark.parametrize("path,change", [
    (ACCOUNT, {"trading_blocked": True}), (ACCOUNT, {"account_blocked": True}),
    (ACCOUNT, {"trade_suspended_by_user": True}), (ACCOUNT, {"last_equity": "9999.99999999999"}),
    (ACCOUNT, {"equity": "9999.99"}), (ACCOUNT, {"buying_power": "40000"}),
    (ACCOUNT, {"multiplier": "4", "buying_power": "9000"}),
    (CLOCK, {"is_open": True}), (CLOCK, {"timestamp": "2026-11-26T14:57:59Z"}),
    (CLOCK, {"next_open": "2026-11-26T14:30:00Z"}), (CLOCK, {"next_close": "2026-11-27T21:00:00Z"}),
    ("/v2/assets/BIL", {"id": str(UUID(int=91))}),
    ("/v2/assets/AAA", {"id": str(UUID(int=2))}),
    ("/v2/assets/BBB", {"fractionable": False}), ("/v2/assets/DDD", {"tradable": False}),
    ("/v2/assets/CCC", {"status": "inactive"}),
])
def test_invalid_second_observation_blocks(setup, path, change):
    run, _, _, changes = setup
    changes[path] = change
    with pytest.raises(PaperReadBlocked):
        run()


def test_consistent_new_balance_still_blocks(setup):
    run, _, _, changes = setup
    changes[ACCOUNT] = dict.fromkeys(["cash", "last_equity", "equity", "buying_power"], "10001")
    with pytest.raises(PaperReadBlocked, match="TESTUDO_ACCOUNT_CHANGED"):
        run()


@pytest.mark.parametrize("path,record", [
    ("/v2/positions", dict(symbol="AAA", qty="1", side="long")),
    (OPEN_ORDERS, dict(symbol="AAA", id=str(UUID(int=11)), client_order_id="a", side="buy", status="new")),
])
def test_first_allocation_requires_an_empty_account(setup, path, record):
    run, rows, _, _ = setup
    rows[path].append(record)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_ACCOUNT_NOT_EMPTY"):
        run()


@pytest.mark.parametrize("stamp", ["2026-11-25T20:59:59Z", "2026-11-27T14:30:00Z"])
def test_even_synchronized_clocks_cannot_reuse_a_future_or_old_close(setup, monkeypatch, stamp):
    run, rows, _, _ = setup
    rows[CLOCK]["timestamp"] = stamp
    monkeypatch.setattr(check.paper_morning, "utcnow", lambda: datetime.fromisoformat(stamp))
    with pytest.raises(PaperReadBlocked, match="TESTUDO_REHEARSAL_CLOCK_INVALID"):
        run()
