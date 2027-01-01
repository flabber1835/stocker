"""A final defensive BIL purchase can be compared, never adopted or retried."""
from copy import deepcopy
from decimal import Decimal as D

import pytest

from aegis_ira import broker, execution as ex
from test_ira_defensive import _cold, claim_bill, defensive_account
from test_ira_inventory import MS
from test_ira_reentry import forbidden, observations, run, state
from test_ira_roundtrip import PRICE, READ, READ_COST, account, invested
from test_ira_uncertain import _check


def _lose_response(r, sales, buy):
    assert len(sales) == 20 and buy.symbol == "BIL" and buy.side == "buy"
    r.command = buy
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 2, READ) + READ

    def wire(method, path, body):
        reply = r.wire(method, path, body)
        if method == "POST":
            r.orders[broker.client_id(buy)].update(
                account_id=str(r.binding.account), created_at=r.now.isoformat(), submitted_at=r.now.isoformat(),
                status="filled", filled_at=(r.now + 30 * MS).isoformat(),
                filled_qty=format(buy.size / PRICE, "f"), filled_avg_price="100")
            raise TimeoutError("simulated lost BIL reply")
        return reply

    r.peer = broker.synthetic(r.binding.account, wire)
    before = len(r.calls)
    assert r.step(r.cutoff) == "unknown" and r.calls[before:] == ["GET", "POST"]
    assert state(r.db) == ("lost_receipt", False, 2)
    r.pair = _reads(r, sales, buy)


def _reads(r, sales, buy, amount=None):
    rows = [deepcopy(r.orders[broker.client_id(cmd)]) for cmd in (*sales, buy)]
    if amount is None:
        amount = buy.size
    else:
        rows[-1].update(notional=format(amount, "f"), filled_qty=format(amount / PRICE, "f"))
    held = {(line.asset, line.symbol): r.positions[line.symbol]
            for line in r.plan.lines if line.symbol in r.positions}
    held[buy.asset, buy.symbol] = held.get((buy.asset, buy.symbol), D(0)) + amount / PRICE
    return observations(r.plan, rows, held, str(r.cash - amount))


def test_lost_defensive_bill_requires_the_effective_amount_and_every_sale(defensive_account):
    r = defensive_account
    sales, buy = claim_bill(r)
    assert r.plan.defensive_bill == r.binding.defensive_bill == "posted-v1"
    assert buy.size == r.cash - 1 < next(line.buy for line in r.plan.lines if line.symbol == "BIL") - 1
    _lose_response(r, sales, buy)
    with _cold(r) as (cold, source):
        r.cold, r.source = cold, source
        saved, calls = ex.capture(r.db, r.binding), r.calls.copy()
        assert run(r, restored=True, read=forbidden) == "held"
        assert _check(r) == _check(r) == "candidate_held"
        # A smaller order agrees with both sweeps, all fills, holdings and
        # cash but contradicts the committed request.
        assert _check(r, pair=_reads(r, sales, buy, buy.size - D("0.01"))) == "held"
        assert _check(r, pair=_reads(r, sales[1:], buy)) == "held"
        for db in r.db, cold:
            assert state(db) == ("lost_receipt", False, 2)
            assert ex.capture(db, r.binding) == saved
            assert ex.status(db, r.binding, buy) == "unknown"
            with pytest.raises(ValueError):
                ex.previous(db, r.binding)
        assert cold.execute("SELECT account,digest FROM roth_execution.fence").fetchall() == [
            (r.binding.account, r.source.expected.tip.journal)]
        assert r.calls == calls


def test_legacy_sale_only_prefix_still_refuses_before_read(invested):
    r = invested
    r.opening(1)
    sales = r.stage("sell", 20)
    buy, = r.claim()
    assert r.plan.defensive_bill is r.binding.defensive_bill is None
    _lose_response(r, sales, buy)
    with _cold(r) as (cold, source):
        r.cold, r.source = cold, source
        assert _check(r, read=forbidden) == "held"
        assert ex.status(cold, r.binding, buy) == "unknown"


def test_unknown_bill_preserves_existing_sleeve_after_total_stock_exit(defensive_account):
    r = defensive_account
    sales, buy = claim_bill(r, previous="0.55", target="0")
    assert set(r.positions) == {"BIL"} and r.positions["BIL"] > 0
    _lose_response(r, sales, buy)
    with _cold(r) as (cold, source):
        r.cold, r.source = cold, source
        assert _check(r) == "candidate_held"
        r.positions.clear()
        assert _check(r, pair=_reads(r, sales, buy)) == "held"
        assert ex.status(cold, r.binding, buy) == "unknown"
