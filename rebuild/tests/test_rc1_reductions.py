"""The sales-only mode must neither resize quiet holdings nor enable automation."""

from uuid import UUID

import pytest

from stocker_batch import rc1_approval, rc1_auto_open, rc1_paper_check, rc1_reductions, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import MANDATE, TODAY, continuation
from test_rc1_handoff import Broker
from test_rc1_targets import A, BILL, N, account, projection


IDENTITIES = {str(k): str(k) for k in (A, N)}


@pytest.mark.parametrize("prior", ["1", "0.55"])
def test_zero_target_has_exact_sales_even_without_marks(prior):
    positions = {"A": "8.123456789"}
    if prior != "1":
        positions["BIL"] = "9"
    plan = projection("0", prior)
    without_prices = account(reduce_only=True, quotes={}, balances=positions)
    legs, rejected = rc1_reductions.sales(plan, without_prices, IDENTITIES)
    assert legs == [dict(symbol="A", asset_id=str(A), starting_shares=positions["A"], shares=positions["A"],
                         retain="0")]
    assert rejected == [dict(symbol="BIL", starting_shares=positions.get("BIL", "0"), asset_id=str(BILL),
                             reason="supervised_reductions_only")]
    priced = account(reduce_only=True, balances=positions)
    sales, deferred = rc1_reductions.sales(plan, priced, IDENTITIES)
    original = rc1_targets._size(plan, priced)
    assert sales == legs == [original[0]]
    assert deferred == [dict(original[1], reason="supervised_reductions_only")]


def test_rejected_defensive_sales_leave_the_previously_proven_holdings_untouched(monkeypatch):
    from test_rc1_catchup import context, preview
    from v3_cycle_case import CLOSE

    db, basis, plans, records = context(monkeypatch)
    records.pop(0)
    basis.update(request_id="1", exposure="0", interrupted=True, reduced=True, no_fills=True,
                 exits={str(A): "A"})
    for plan in plans:
        plan["shadow_book"]["entries"] = []
        plan["action_tickers"] = {str(A): "A"}
    fields = dict(recover_from=str(CLOSE), assets={"A": A, "BIL": BILL}, quotes={"A": "80", "BIL": "100"})
    assert preview(db, **fields)["legs"] == []
    basis.update(no_fills=False)
    assert preview(db, **fields)["recovery_resize"]


def test_unchanged_exposure_keeps_winners_and_defers_new_purchases():
    a = account(reduce_only=True, quotes={}, balances={"A": "1.125", "BIL": "7"})
    plan = projection(".55", ".55", exit_reason="stop")
    sales, purchases = rc1_reductions.sales(plan, a, IDENTITIES)
    assert sales == [dict(symbol="A", asset_id=str(A), starting_shares="1.125", shares="1.125", retain="0")]
    assert purchases == [dict(symbol="N", asset_id=str(N), starting_shares="0", notional="55",
                              reason="supervised_reductions_only")]
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(projection(".55", ".55"), a, IDENTITIES)
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(projection("1", ".55"), a, IDENTITIES)


def test_downshift_keeps_ordinary_retain_and_only_complete_valuation():
    a = account(reduce_only=True)
    sales, deferred = rc1_reductions.sales(projection(".55"), a, IDENTITIES)
    assert sales == [dict(symbol="A", asset_id=str(A), starting_shares="16", shares="7.2", retain="8.8")]
    assert [(row["symbol"], row["notional"]) for row in deferred] == [("N", "55"), ("BIL", "900")]
    for missing in a.quotes:
        partial = a.model_copy(update={"quotes": {k: v for k, v in a.quotes.items() if k != missing}})
        with pytest.raises(PlanningRefused):
            rc1_reductions.sales(projection(".55"), partial, IDENTITIES)


def test_unproven_inventory_and_mixed_lots_refuse_before_sizing():
    original = account()
    assert "reduce_only" not in original.model_dump(mode="json")
    plan = projection("0")
    for bad in (original, account(reduce_only=True, balances={}), account(reduce_only=True, balances={"N": "1"}),
                account(reduce_only=True, balances={"A": "1", "BIL": "2"}),
                account(reduce_only=True, assets={"A": UUID(int=77), "N": N, "BIL": BILL})):
        with pytest.raises(PlanningRefused):
            rc1_reductions.sales(plan, bad, IDENTITIES)
    a = account(reduce_only=True)
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(plan, a, IDENTITIES | {str(A): str(UUID(int=77))})
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(plan | dict(deferred=[{}]), a, IDENTITIES)
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(plan | dict(formation={}), a, IDENTITIES)
    holdings = plan["shadow_book"]["holdings"]
    holdings.append(dict(holdings[0], slot=2, exit_reason="stop"))
    with pytest.raises(PlanningRefused):
        rc1_reductions.sales(plan, a, IDENTITIES)


def test_verified_sales_only_predecessor_cannot_restart_automation(journal, monkeypatch):
    client, run = continuation(journal, monkeypatch)
    load = rc1_approval.load

    def reduced(*args):
        selected = load(*args)
        selected.saved["proposal"]["account"]["reduce_only"] = True
        return selected

    monkeypatch.setattr(rc1_approval, "load", reduced)
    with pytest.raises(PaperReadBlocked, match="RC1_SUPERVISED_START_REQUIRED"):
        run()
    assert len(client.accepted) == 2


@pytest.mark.parametrize("flag", [dict(reduce_only=True), dict(recover_from=str(OPEN))])
def test_timer_cannot_select_supervised_exception(journal, monkeypatch, flag):
    client, _ = continuation(journal, monkeypatch)
    injected = account(account=client.account_id, session=str(TODAY), cash=str(client.cash), assets=client.assets,
                       quotes={}, balances={s: str(q) for s, q in client.held.items()}, **flag)
    with pytest.raises(PaperReadBlocked, match="RC1_SUPERVISED_START_REQUIRED"):
        rc1_auto_open.opening(journal, client, "planning", MANDATE, lambda _: MANDATE,
                              lambda *a, **kw: (injected, "a" * 64))
    assert len(client.accepted) == 2
    assert not rc1_auto_open.coord.find_session_approval(journal, client.account_id, TODAY)


def test_only_pending_sales_need_tradability_but_every_holding_needs_identity(monkeypatch):
    a = account(reduce_only=True, balances={"A": "16", "BIL": "2"})
    legs, _ = rc1_reductions.sales(projection(".55", ".55", exit_reason="stop"), a, IDENTITIES)
    proposal = dict(legs=legs)
    broker = Broker(a.session, a.assets)
    stock, bill = (broker.request(f"/v2/assets/{s}") for s in ("A", "BIL"))
    bill.update(tradable=False, fractionable=False)
    rows = {"/v2/assets/A": stock, "/v2/assets/BIL": bill}
    monkeypatch.setattr(broker, "request", rows.__getitem__)
    rc1_paper_check.verify_assets(broker, a, proposal)
    for row, key, changed in ((stock, "tradable", False), (stock, "fractionable", False),
                              (bill, "id", str(N)), (bill, "symbol", "N")):
        with monkeypatch.context() as patch:
            patch.setitem(row, key, changed)
            with pytest.raises(PaperReadBlocked, match="RC1_ASSET_DISCREPANCY"):
                rc1_paper_check.verify_assets(broker, a, proposal)
    for bad in (None, dict(legs=[]), dict(legs=[dict(symbol="N", notional="10")])):
        with pytest.raises(PaperReadBlocked, match="RC1_ASSET_DISCREPANCY"):
            rc1_paper_check.verify_assets(broker, a, bad)


def test_completed_reduction_retains_identity_check_without_requiring_tradability(monkeypatch):
    a = account(reduce_only=True)
    legs, _ = rc1_reductions.sales(projection(".55"), a, IDENTITIES)
    broker = Broker(a.session, a.assets)
    stock = dict(broker.request("/v2/assets/A"), tradable=False)
    monkeypatch.setattr(broker, "request", {"/v2/assets/A": stock}.__getitem__)
    broker.held = {"A": legs[0]["retain"]}
    progress = (1, broker.snapshot())
    rc1_paper_check.verify_assets(broker, a, dict(legs=legs), progress)
    stock.update(id=str(BILL))
    with pytest.raises(PaperReadBlocked, match="RC1_ASSET_DISCREPANCY"):
        rc1_paper_check.verify_assets(broker, a, dict(legs=legs), progress)
