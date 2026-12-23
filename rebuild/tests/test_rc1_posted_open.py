"""Offline opening across two disposable databases, including an interrupted submit."""

from decimal import Decimal as D

import pytest
from psycopg.types.json import Jsonb

from stocker_batch import alpaca_paper, execution, rc1_posted, rc1_reconcile, rc1_supervised
from test_rc1_approval import OPEN, journal
from test_rc1_funding import approve
from test_rc1_handoff import Broker
from test_rc1_paper_state import planning, snapshot_reader
from test_rc1_targets import account


class CashBroker(Broker):
    multiplier = "1"

    def account(self, model=alpaca_paper.PaperAccount):
        return model.model_validate(dict(id=self.account_id, currency="USD", cash=str(self.cash),
                                         status=self.status, last_equity=self.last_equity,
                                         buying_power=str(self.cash), multiplier=self.multiplier,
                                         trading_blocked=False, account_blocked=False, trade_suspended_by_user=False))


@pytest.mark.parametrize("fault", [None, "interim", "interrupt", "cash", "shares", "activity", "overspend", "two_cents"])
def test_one_cent_under_requires_exact_independent_prefix(monkeypatch, journal, planning, fault):
    from dataclasses import replace
    from stocker_batch import paper_buy, paper_orders, rc1_budget

    broker, digest = prepare(monkeypatch, journal, "202", "101", "101")
    request, snapshot = broker.request, broker.snapshot
    waits, posts = [], []
    difference = D({"overspend": "-0.01", "two_cents": "0.02"}.get(fault, "0.01"))

    def fill(path, **kwargs):
        response = request(path, **kwargs)
        if kwargs.get("order"):
            posts.append(kwargs["order"]["client_order_id"])
        if fault == "interim" and path.startswith("/v2/orders:by_client_order_id?") and response and len(waits) == 1:
            return dict(response, status="partially_filled", filled_qty="10")
        if path == "/v2/orders" and response["symbol"] == "N":
            response["filled_qty"] = str(D(response["filled_qty"]) - difference / broker.price)
            if fault != "cash":
                broker.cash += difference
            if fault != "shares":
                broker.held["N"] -= difference / broker.price
            if fault == "activity":
                monkeypatch.setattr(broker, "snapshot", lambda: replace(snapshot(), activity=()))
            if fault == "interrupt":
                raise SystemExit
            if fault == "interim":
                return dict(response, status="pending_new", filled_qty="0", filled_at=None, filled_avg_price=None)
        return response

    monkeypatch.setattr(broker, "request", fill)

    def opening():
        if fault == "interim":
            monkeypatch.setattr(paper_orders, "sleep", waits.append)
            with rc1_budget.limited(broker):
                guarded = paper_orders.GuardedClient(broker, lambda: None)
                return rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")
        return rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")

    if fault == "interrupt":
        with pytest.raises(SystemExit):
            opening()
        assert rc1_supervised.run(journal, broker, "recover", OPEN, digest)["status"] == "reconciled"
        assert len(broker.accepted) == 1
        assert snapshot_reader(journal, planning, broker.account_id)().tables[execution.INTENTS].rows == 1
    result = opening()
    if fault in ("cash", "shares", "activity", "overspend", "two_cents"):
        assert result["status"] == "unknown"
        assert journal.execute(f"SELECT result->>'status' FROM {execution.INTENTS}").fetchall() == [("unknown",)]
        assert len(broker.accepted) == 1
        return
    assert result["status"] == "verified" and broker.cash == D("2.01")
    if fault == "interim":
        assert waits == [4, 3] and len(set(posts)) == len(posts) == 2
    assert [o["notional"] for o in broker.accepted.values()] == ["100", "100"]
    assert not paper_buy.buy_cost_matches(D(100), D("99.99"), "filled", funded=True)
    assert snapshot_reader(journal, planning, broker.account_id)().tables[execution.INTENTS].rows == 2


def prepare(monkeypatch, journal, cash, first, second, *, sell=False):
    balances = {"N": "18", "BIL": "1"}
    if sell:
        balances["A"] = "2"
    a = account(account=Broker.account_id, session=str(OPEN), cash=cash, balances=balances)
    owners = {name: dict(security_id=name if name == "BIL" else str(a.assets[name]),
                         asset_id=str(a.assets[name])) for name in ("N", "BIL")}
    legs = [dict(symbol="A", asset_id=str(a.assets["A"]), starting_shares="2", shares="2", retain="0")] if sell else []
    for name, amount in (("N", first), ("BIL", second)):
        legs.append(dict(symbol=name, asset_id=str(a.assets[name]), starting_shares=balances[name], notional=amount))
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs, funding=rc1_posted.POLICY,
                    ownership=owners, entry_slots={})
    return approve(monkeypatch, journal, a, proposal, CashBroker(OPEN, a.assets, price=5, interrupt=2 if sell else None))


def two_sales(monkeypatch, journal, *, interrupt=None, mixed=True):
    a = account(account=Broker.account_id, session=str(OPEN), cash="1", balances={"A": "2", "N": "3", "BIL": "1"})
    legs = [dict(symbol=s, asset_id=str(a.assets[s]), starting_shares=q, shares=q, retain="0")
            for s, q in (("A", "2"), ("N", "3"))]
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs,
                    ownership={"BIL": dict(security_id="BIL", asset_id=str(a.assets["BIL"]))}, entry_slots={})
    if mixed:
        legs.append(dict(symbol="BIL", asset_id=str(a.assets["BIL"]), starting_shares="1", notional="20"))
        proposal["funding"] = rc1_posted.POLICY
    return approve(monkeypatch, journal, a, proposal, CashBroker(OPEN, a.assets, price=5, interrupt=interrupt))


@pytest.mark.parametrize("drift,reason", [
    ({}, None), ({"multiplier": "2"}, "RC1_BUYING_POWER_INVALID"),
    ({"buying_power": "12.01"}, "RC1_BUYING_POWER_INVALID"),
    ({"cash": "10"}, None),  # The last dollar of the $11 balance has yet to post.
])
def test_mixed_opening_rechecks_before_second_sale(monkeypatch, journal, drift, reason):
    broker, digest = two_sales(monkeypatch, journal)
    account = broker.account
    reads = []

    def observe(model=alpaca_paper.PaperAccount):
        result = account(model)
        if len(broker.accepted) == 1:
            reads.append(model)
            return model.model_validate(result.model_dump(mode="json") | drift)
        return result

    def opening():
        return rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")

    with monkeypatch.context() as changed:
        changed.setattr(broker, "account", observe)
        result = opening()
    assert len(reads) == 1
    if reason:
        assert result["status"] == "blocked" and result["reason"] == reason
        assert set(broker.held) == {"N", "BIL"} and broker.cash == 11
        assert journal.execute(f"SELECT security_id FROM {execution.INTENTS}").fetchall() == [("A",)]
        result = opening()
    assert result["status"] == "verified"
    assert [order["symbol"] for order in broker.accepted.values()] == ["A", "N", "BIL"]


def test_sales_only_do_not_require_purchase_eligibility(monkeypatch, journal):
    broker, digest = two_sales(monkeypatch, journal, mixed=False)
    broker.multiplier = "2"
    assert rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")["status"] == "verified"
    assert [order["symbol"] for order in broker.accepted.values()] == ["A", "N"]


def test_recheck_before_first_unfinished_sale(monkeypatch, journal):
    broker, digest = two_sales(monkeypatch, journal, interrupt=1)

    def opening():
        return rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")

    with pytest.raises(SystemExit):
        opening()
    broker.multiplier = "2"
    assert rc1_supervised.run(journal, broker, "recover", OPEN, digest)["status"] == "reconciled"
    assert opening()["reason"] == "RC1_BUYING_POWER_INVALID"
    assert len(broker.accepted) == 1 and "N" in broker.held
    broker.multiplier = "1"
    assert opening()["status"] == "verified"
    assert len(broker.accepted) == 3


def test_recover_partial_budget_without_a_second_buy(monkeypatch, journal, planning):
    broker, digest = prepare(monkeypatch, journal, "1", "30", "50", sell=True)
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    sale, buy = broker.accepted.values()
    assert sale["qty"] == "2" and buy["notional"] == "10" and buy["symbol"] == "N"
    snapshot = snapshot_reader(journal, planning, broker.account_id)
    assert snapshot().tables[execution.INTENTS].rows == 2
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result || %s", (Jsonb({"cash": "12"}),))
        with pytest.raises(alpaca_paper.PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            rc1_supervised.run(journal, broker, "recover", OPEN, digest)
    assert rc1_supervised.run(journal, broker, "recover", OPEN, digest)["status"] == "reconciled"
    assert rc1_supervised.run(journal, broker, "verify", OPEN, digest)["status"] == "verified"
    assert broker.lookups == [buy["client_order_id"]] and broker.cash == 1
    assert snapshot().tables[execution.INTENTS].rows == len(broker.accepted) == 2


@pytest.mark.parametrize("cash,first,second,purchases,left", [
    ("1050", "900", "100", [("N", "899"), ("BIL", "99")], 52),
    ("45", "1.99", "50", [("BIL", "44")], 1),
    ("1.99", "30", "50", [], "1.99"),
])
def test_only_submit_affordable_purchases(monkeypatch, journal, planning, cash, first, second, purchases, left):
    broker, digest = prepare(monkeypatch, journal, cash, first, second)
    opened = rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    assert opened["status"] == "verified", opened
    assert [(o["symbol"], o["notional"]) for o in broker.accepted.values()] == purchases
    assert broker.cash == D(left)
    assert rc1_supervised.run(journal, broker, "verify", OPEN, digest)["status"] == "verified"
    snap = snapshot_reader(journal, planning, broker.account_id)()
    assert snap.tables[execution.PREFLIGHT].rows == 1
    assert snap.tables[execution.INTENTS].rows == len(purchases)


@pytest.mark.parametrize("cash,stop,remaining", [("1.99", "verify", 0), ("45", "buy", 1), ("45", "verify", 0)])
def test_guarded_restart_only_reserves_funded_work(monkeypatch, journal, cash, stop, remaining):
    from stocker_batch import paper_open, paper_orders, rc1_budget

    broker, digest = prepare(monkeypatch, journal, cash, "1.99", "50")

    def interrupt(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as crash:
        if stop == "buy":
            crash.setattr(paper_open, "execute_planned_buy", interrupt)
        else:
            crash.setattr(rc1_supervised, "_verify", interrupt)
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    assert journal.execute(f"SELECT count(*) FROM {execution.PREFLIGHT}").fetchone() == (1,)
    before = len(broker.accepted)

    def resume(limit):
        monkeypatch.setattr(rc1_budget, "LIMIT", limit)
        with rc1_budget.limited(broker):
            guarded = paper_orders.GuardedClient(broker, lambda: None)
            return rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")

    with pytest.raises(alpaca_paper.PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        resume(6 + 15 * remaining - 1)
    assert len(broker.accepted) == before
    assert resume(6 + 15 * remaining)["status"] == "verified"
    assert len(broker.accepted) == before + remaining
    assert all(order["symbol"] == "BIL" for order in broker.accepted.values())


def test_reported_average_cannot_change_remaining_cents():
    leg = dict(symbol="A", asset_id="asset", notional="5", starting_shares="0", approved_notional="9")
    receipt = dict(leg, cash_before="10", filled_shares="3", fill_price="1.666667")
    rows = [dict(symbol="A", side="buy", qty="1", price=p) for p in ("1", "2", "2")]
    assert rc1_reconcile._match(leg, receipt, rows, {}) == -5
    with pytest.raises(alpaca_paper.PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
        rc1_reconcile._match(dict(leg, group_limit="10"), receipt, rows, {})


def test_missing_completed_decision_never_refreshes_buying_power(monkeypatch, journal, planning):
    from stocker_batch import rc1_fractional_power

    broker, digest = prepare(monkeypatch, journal, "2", "30", "50")
    with monkeypatch.context() as short:
        short.setattr(rc1_fractional_power, "read", lambda *args: D("1.99"))
        assert rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")["status"] == "verified"
    assert not broker.accepted
    journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    for action in ("verify", "open", "open"):
        with pytest.raises(alpaca_paper.PaperReadBlocked):
            rc1_supervised.run(journal, broker, action, OPEN, digest, "planning")
    assert not broker.accepted
