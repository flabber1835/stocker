"""Held first-opening illustration from an account-independent close."""

from dataclasses import replace
from decimal import Decimal as D, localcontext
import json
from types import SimpleNamespace

import pytest

from aegis_ira import projection, sizing
from stocker_batch.aegis_max import Reading
from test_testudo_scaling import example


def model(target=.375, *, full=False, swap=False):
    portfolio, decision, marks = example()
    book = portfolio.book
    if swap:
        # Reverse stock symbol order and put one stock alphabetically after BIL.
        marks["A"] = marks["A"].model_copy(update=dict(symbol="ZZZ"))
        marks["B"] = marks["B"].model_copy(update=dict(symbol="AAA"))
    if full:
        book = book.model_copy(update=dict(cash=D(0), holdings=book.holdings[:2], claims=(), entries=()))
        portfolio = portfolio.model_copy(update=dict(book=book))
        marks = {sid: marks[sid] for sid in ("A", "B", "BIL")}
    reading = Reading(book.session, decision.next_open, 60, 40, True, True, True, 1., target, 1., .2)
    close = SimpleNamespace(reading=reading, portfolio=portfolio, marks=marks, nav=D(300 if full else 1000),
                            lineage="a" * 64, receipt="b" * 64, notices=(), quarantined=())
    return json.loads(json.dumps(projection._model(close, "c" * 64)))


def result(status, equities=0, sleeve=False):
    return dict(funding=status, equities=equities, sleeve=sleeve)


def test_continuous_target_includes_entry_leaves_exits_claims_and_unused_core_as_cash(monkeypatch):
    value = model()
    before = json.dumps(value)
    assert [m["symbol"] for m in value["assets"]] == ["AAA", "BBB", "DDD", "BIL"]
    assert value["nav"] == "1000" and value["target"] == "0.375"
    allocate = sizing.funding.allocate
    observed = []

    def inspect(buys, slots, **kw):
        assert list(buys.items()) == [("D", D("187.50")), ("A", 375), ("B", 750), ("SENTINEL:BIL", 6250)]
        assert slots == {"D": 3}
        assert kw == dict(account_cash=10000, buying_power=10000, pending_credit=0, reserved_debit=D(".02"))
        group = allocate(buys, slots, **kw)
        observed.append([p.notional for p in group])
        return group

    monkeypatch.setattr(sizing.funding, "allocate", inspect)
    with localcontext() as ctx:
        ctx.prec = 4
        assert sizing.rehearse(value, D(10000)) == result("illustrated", 3, True)
    assert observed == [[D("186.50"), 374, 749, 6249]]
    assert json.dumps(value) == before


def test_exposure_endpoints_and_cash_minimum():
    defensive = model(0.)
    assert [m["symbol"] for m in defensive["assets"]] == ["BIL"]
    assert sizing.rehearse(defensive, D("1.99")) == result("insufficient")
    assert sizing.rehearse(defensive, D(2)) == result("illustrated", 0, True)
    full = model(1.)
    assert full["assets"][-1]["symbol"] == "BIL"
    # A native decimal can retain more trailing zeros than the shadow mark.
    full["marks"]["A"]["raw_close"] = "10.0000"
    assert sizing.rehearse(full, D(0)) == result("unfunded")
    assert sizing.rehearse(full, D(10000)) == result("illustrated", 3)


def test_full_group_reserves_one_cent_only_when_the_last_symbol_can_afford_it():
    assert sizing.rehearse(model(1., full=True), D(300)) == result("illustrated", 2)
    # At $6 the gross budgets are $2 and $4. Only the last symbol can be trimmed.
    assert sizing.rehearse(model(1., full=True), D(6)) == result("illustrated", 2)
    assert sizing.rehearse(model(1., full=True, swap=True), D(6)) == result("insufficient")


def test_group_cannot_skip_a_small_entry_or_sleeve():
    value = model()
    value["portfolio"]["book"]["entries"][0]["intended"] = "0.0001"
    assert sizing.rehearse(value, D(10000)) == result("insufficient")
    assert sizing.rehearse(model(.999999999999), D(10000)) == result("insufficient")


@pytest.mark.parametrize("change", [dict(status="clipped"), dict(notional=D("187.50")),
                                     dict(obligation_if_filled=D(2))])
def test_refuse_partial_missing_or_overcommitted_group(monkeypatch, change):
    allocate = sizing.funding.allocate

    def partial(*a, **kw):
        first, *rest = allocate(*a, **kw)
        return (replace(first, **change), *rest)

    monkeypatch.setattr(sizing.funding, "allocate", partial)
    assert sizing.rehearse(model(), D(10000)) == result("insufficient")


@pytest.mark.parametrize("amount", [D("-1"), D("NaN"), D("Infinity"), D("123.001"), 1000.0])
def test_capacity_must_be_nonnegative_exact_cents(amount):
    assert sizing.rehearse(model(), amount) == result("model_blocked")


@pytest.mark.parametrize("fault", ["nav", "target", "date", "deadline", "missing", "alias", "undated",
                                   "unpriced", "unverified", "blocked", "issuer", "partial"])
def test_reject_incomplete_or_inconsistent_projection(fault, monkeypatch):
    value = model()
    marks = value["marks"]
    if fault == "nav":
        value["nav"] = "950"
    elif fault == "target":
        value["target"] = "1.01"
    elif fault == "date":
        value["next"] = "2026-11-26"
    elif fault == "deadline":
        value["deadline"] += 1
    elif fault == "missing":
        del marks["C"]
    elif fault == "alias":
        marks["C"]["asset_id"] = marks["A"]["asset_id"]
    elif fault == "undated":
        marks["BIL"]["session"] = value["next"]
    elif fault == "unpriced":
        marks["D"]["raw_close"] = "0"
    elif fault == "unverified":
        value["assets"].pop()
    elif fault == "blocked":
        value["blocked"] = True
    elif fault == "issuer":
        value["portfolio"]["book"]["holdings"][0]["issuer_id"] = "B"
    elif fault == "partial":
        allocate = sizing.funding.allocate
        monkeypatch.setattr(sizing.funding, "allocate", lambda *a, **kw: allocate(*a, **kw)[1:])
    assert sizing.rehearse(value, D(10000)) == result("model_blocked")
