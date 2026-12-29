"""Simulated slow acknowledgements and capital limits for the Max PAPER route."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

from stocker_batch import aegis_paper as engine, paper_orders, rc1_fractional_sizing, rc1_posted
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_paper import case
from test_rc1_approval import journal


def recurring(monkeypatch):
    broker, mandate, close = case(monkeypatch)
    mandate = replace(mandate, recurring=True, last=mandate.first + timedelta(days=14))
    return broker, mandate, lambda _: mandate, close, "planning"


@pytest.mark.parametrize("permanent", [True, False])
def test_wait_for_original_order_without_replacing_it(journal, monkeypatch, permanent):
    args = recurring(monkeypatch)
    broker = args[0]
    request = broker.request
    waits = []
    monkeypatch.setattr(paper_orders, "sleep", waits.append)

    def slow(path, **options):
        reply = request(path, **options)
        if len(broker.accepted) == 1 and path.startswith("/v2/orders") and reply:
            if not permanent and 30 <= sum(waits) < 62:
                # The broker may supply a timestamp on a still-partial response.
                return dict(reply, status="partially_filled", filled_qty="1")
            if permanent or sum(waits) < 62:
                return dict(reply, status="new", filled_at=None, filled_qty="0", filled_avg_price=None)
        return reply

    monkeypatch.setattr(broker, "request", slow)
    outcome = engine.opening(journal, *args)
    assert sum(waits) >= 62
    assert len(set(broker.lookups)) == 1
    if permanent:
        assert len(broker.accepted) == 1 and outcome["status"] == "unknown"
        assert engine.recover(journal, *args)["status"] == "unknown"
        assert len(broker.accepted) == 1
    else:
        assert outcome["status"] == "verified" and len(broker.accepted) == 4


@pytest.mark.parametrize("permanent", [True, False])
def test_retry_only_clean_inventory(journal, monkeypatch, permanent):
    args = recurring(monkeypatch)
    original = engine.testudo_inventory.observe
    attempts = []

    def interrupted(*a, **kw):
        attempts.append(1)
        if permanent or len(attempts) == 1:
            raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE")
        return original(*a, **kw)

    monkeypatch.setattr(engine.testudo_inventory, "observe", interrupted)
    monkeypatch.setattr(engine, "sleep", lambda _: None)
    if permanent:
        with pytest.raises(PaperReadBlocked, match="PAPER_BROKER_UNAVAILABLE"):
            engine.opening(journal, *args)
        assert not args[0].accepted
    else:
        assert engine.opening(journal, *args)["filled"] == 4
    assert len(attempts) == 2


def test_transport_failure_after_approval_cannot_restart(journal, monkeypatch):
    args = recurring(monkeypatch)
    calls = []

    def unavailable(*a, **kw):
        calls.append(1)
        raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE")

    monkeypatch.setattr(engine.rc1_supervised, "run", unavailable)
    monkeypatch.setattr(engine, "sleep", lambda _: pytest.fail("no retry after approval"))
    with pytest.raises(PaperReadBlocked, match="PAPER_BROKER_UNAVAILABLE"):
        engine.opening(journal, *args)
    assert calls == [1] and not args[0].accepted


@pytest.mark.parametrize("n", [2, 3, 20])
def test_cent_reserve_under_cash_or_power_limit(n):
    budgets = {f"stock{i:02}": D("100") for i in range(n)}
    assets = {k: str(i) for i, k in enumerate(budgets)}
    owners = {k: dict(security_id=k, asset_id=assets[k]) for k in assets}
    proposal = dict(account=dict(assets=assets), ownership=owners, entry_slots={},
                    aegis_series="a"*64, aegis_paper="continuation/1")
    limit = D(100 * n)
    for cash, power in ((limit, limit+1), (limit+1, limit)):
        old = rc1_posted._decisions(proposal, budgets, cash, power)
        priced = rc1_posted._decisions(dict(proposal, aegis_rounding="gross/1"), budgets, cash, power)
        assert all(r["notional"] == "99" for r in old)
        assert priced[:-1] == old[:-1]
        assert D(priced[-1]["notional"]) == D(99) - D(n // 2) / 100
        assert sum(D(r["notional"]) + 1 for r in priced) + D(".005") * (n - 1) <= limit


def test_unreachable_legs_cannot_displace_minimum_purchase():
    budgets = {f"stock{i:02}": D("100") for i in range(20)}
    assert rc1_posted.rounding_buffer(budgets, D("102.02")) == D(".01")
    assert rc1_posted.rounding_buffer(budgets, D("101.99")) == 0
    assert rc1_posted.rounding_buffer({"tiny": D("1.99"), **budgets}, D("102.02")) == D(".01")


def test_power_can_fall_between_approval_and_funding():
    terms = dict(legs=[dict(symbol=s, notional="100") for s in ("AAA", "BBB")])
    engine._rounding(terms, D("201.25"), D("201.25"))
    assert "aegis_rounding" not in terms
    engine._rounding(terms, D("200.05"), D("200.05"))
    assert terms["aegis_rounding"] == "gross/1"
    assets = dict(AAA="1", BBB="2")
    owners = {k: dict(security_id=k, asset_id=assets[k]) for k in assets}
    terms.update(account=dict(assets=assets), ownership=owners, entry_slots={},
                 aegis_series="a"*64, aegis_paper="continuation/1")
    rows = rc1_posted._decisions(terms, dict.fromkeys(assets, D(100)), D("200.05"), D(200))
    assert [row["notional"] for row in rows] == ["99", "98.99"]


def test_defensive_obligation_is_outside_stock_cap():
    book = NS(holdings=[NS(security_id="a", shares=D(90), exit_reason=None)],
              entries=[NS(security_id="b", intended=D(500), slot=1)])
    args = dict(cash=D(1050), balances={"a": D("49.5"), "BIL": D(40)},
                quotes={"a": D(100), "b": D(100), "BIL": D(100)}, resize=False, carry={"BIL": D(500)})
    original = rc1_fractional_sizing.allocate(book, D(10000), D(".55"), **args)
    actual = rc1_fractional_sizing._allocate(book, D(10000), D(".55"), **args, max_episodes=True)
    assert original.budgets == {"b": D(50), "BIL": D(500)}
    assert actual.budgets == {"b": D(275), "BIL": D(500)}
