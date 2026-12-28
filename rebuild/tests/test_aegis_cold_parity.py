"""Offline parity checks on two separately constructed synthetic Aegis Max books."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from uuid import UUID

import pytest

from deploy import aegis_cold_parity as parity
from stocker_batch import aegis_books as books, aegis_journal as ledger, aegis_max as am
from stocker_batch.testudo_stops import Group
from test_testudo_execution import inputs

CASH = Decimal("10000")
BILL = UUID(int=5)


def sample():
    case = inputs(initial=True)
    snap = case["snapshot"]
    day = snap.signals.session
    assets = {str(m.asset_id): dict(sid=k, ticker=m.symbol, issuer=k, raw=float(m.raw_close))
              for k, m in case["marks"].items() if k != "BIL"}
    main = snap.portfolio
    claim, = main.book.claims
    claim = claim.model_copy(update=dict(kind="dividend", source="cash-1"))
    main = main.model_copy(update=dict(book=main.book.model_copy(update={"claims": (claim,)})))
    controller = am.Controller([1.] * 251)
    controller.native = snap.decision.checkpoint
    controller.navs = (1000.,)
    controller.target = .55
    controller.helpers = tuple(am.Helper(day - timedelta(days=i), i, 1000., (-.03 if i == 120 else .0,) * 5)
                               for i in [*range(120, 60, -1), 30, 10])
    reading = am.Reading(day, snap.decision.next_open, 60, 1, False, False, False, 1., .55, 1., .0)
    portfolios = {books.MAIN: main, **{str(h.start): deepcopy(main) for h in controller.helpers}}
    state = dict(books=portfolios, assets=assets, session=str(day), spy=[1.] * 253,
                 delayed={"cash-1": "2026-12-01"}, prices={}, context=dict(session=str(day), bil_close=100.))
    return ledger.Verified(state, reading, "a" * 64), controller


def compare(a, b, **overrides):
    return parity.compare(a[0], b[0], old_controller=a[1], new_controller=b[1],
                          **(dict(cash=CASH, bill=BILL) | overrides))


def test_same_result_from_independent_replays():
    old, new = sample(), sample()
    prior = ledger.serialize(old[0].state)
    result = compare(old, new)
    assert result == compare(new, old)
    assert result["books"] == 63 and result["warming"] == 2 and result["claims"] == 63
    assert result["holdings"] == 3 and result["entries"] == 1 and result["lots"] == 252
    assert result["voters"] == 60 and result["affected"] == 1 and result["target"] == .55
    simulation = result["simulation"]
    assert simulation["legs"] == 4 and Decimal(simulation["bill_budget"]) == 4499
    assert Decimal(simulation["total_budget"]) == 6421 and Decimal(simulation["unallocated"]) == 3579
    assert all(str(value) not in json.dumps(result) for value in (BILL, parity._SIMULATED))
    assert prior == ledger.serialize(old[0].state) == ledger.serialize(new[0].state)
    with pytest.raises(ValueError):
        compare(old, old)
    with pytest.raises(ValueError):
        compare(old, (new[0], old[1]))


@pytest.mark.parametrize("change", ["claim", "cash_date", "quantity", "group", "asset", "lineage",
                                    "recovery", "warning", "votes", "warming", "target"])
def test_equal_aggregate_nav_and_vote_count_are_insufficient(change):
    old = sample()
    tip, c = sample()
    first, second, *rest = c.helpers
    key = str(first.start)
    helper = tip.state["books"][key]
    book = helper.book
    if change == "claim":
        claim = book.claims[0].model_copy(update={"security_id": "OTHER"})
        book = book.model_copy(update={"claims": (claim,)})
    if change == "cash_date":
        tip.state["delayed"]["cash-1"] = "2026-12-02"
    if change == "quantity":
        a, b, other = book.holdings
        a = a.model_copy(update={"shares": a.shares + Decimal(2)})
        b = b.model_copy(update={"shares": b.shares - Decimal(1)})
        book = book.model_copy(update={"holdings": (a, b, other)})
    if change == "group":
        group = Group(members=("A", "B"), values=(100., 200.), prices=(10., 20.), floor=.9)
        helper = helper.model_copy(update={"groups": (group,)})
    if change == "asset":
        tip.state["assets"][str(UUID(int=1))]["figi"] = ["new", "id"]
    if change == "lineage":
        tip = replace(tip, lineage="b" * 64)
    if change == "recovery":
        c.recovery.blocked = True
    if change == "warning":
        tip = replace(tip, reading=replace(tip.reading, warned=True))
    if change == "votes":
        c.helpers = (replace(first, gaps=second.gaps), replace(second, gaps=first.gaps), *rest)
    if change == "warming":
        c.helpers = (*c.helpers[:-1], replace(c.helpers[-1], prior=11))
    if change == "target":
        c.target = .54
        tip = replace(tip, reading=replace(tip.reading, target=c.target))
    tip.state["books"][key] = helper.model_copy(update={"book": book})
    books.validate(tip.state, c)
    with pytest.raises(ValueError):
        compare(old, (tip, c))


@pytest.mark.parametrize("change", ["preview", "funded"])
def test_same_books_cannot_mask_changed_purchase_amounts(monkeypatch, change):
    old, new = sample(), sample()
    original = parity.aegis_max_execution.funding
    preview = ledger.Verified.preview

    def changed_preview(tip, *args, **kw):
        value = preview(tip, *args, **kw)
        if tip is new[0] and change == "preview":
            # Same plan and budgets, different evidence bytes.
            return replace(value, payload=value.payload + b" ")
        return value

    calls = []

    def changed_funding(*args, **kw):
        plan = original(*args, **kw)
        calls.append(plan)
        if len(calls) == 2 and change == "funded":
            # Same funded total, different allocation across stocks.
            plan.buys["AAA"] += Decimal(".01")
            plan.buys["BBB"] -= Decimal(".01")
        return plan

    monkeypatch.setattr(ledger.Verified, "preview", changed_preview)
    monkeypatch.setattr(parity.aegis_max_execution, "funding", changed_funding)
    with pytest.raises(ValueError):
        compare(old, new)
    assert len(calls) == 2
