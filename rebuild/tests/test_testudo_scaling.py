"""Isolated projection from an established Testudo decision onto cash."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D, localcontext
from uuid import UUID

import pytest

from stocker_batch import testudo_scaling as sizing
from stocker_batch.sentinel_replay import Checkpoint, Decision, Stress
from stocker_batch.testudo_band import Band
from stocker_batch.v3_actions import Claim
from stocker_batch.v3_choice import Cooldown
from stocker_batch.v3_entries import Entry
from test_testudo import position

OPEN = date(2026, 11, 27)


def example():
    prior = position()
    a, b, c = prior.book.holdings
    book = prior.book.model_copy(update=dict(
        cash=D(250), holdings=(a, b, c.model_copy(update=dict(exit_reason="stop"))),
        cooling=(Cooldown(slot=4, security_id="OLD"),),
        claims=(Claim(kind="deal", security_id="OLD", remaining=1, amount=50),),
        entries=(Entry(slot=3, security_id="D", issuer_id="D", intended=50),)))
    p = prior.model_copy(update={"book": book})
    ck = Checkpoint(book.session, p.elapsed + 1, (0.,) * 5, Stress(), False, False, 0, 0, True, False, 0)
    marks = {sid: sizing.Mark(session=book.session, symbol=symbol, asset_id=UUID(int=i), raw_close=D(price))
             for i, (sid, symbol, price) in enumerate((
                 ("A", "AAA", 10), ("B", "BBB", 20), ("C", "CCC", 40), ("D", "DDD", 30),
                 ("BIL", "BIL", 100)), 1)}
    return p, Decision(ck, OPEN, D("0.55")), marks


def test_priced_claim_cash_exit_and_cooldown_preserve_relative_continuing_weights():
    p, decision, marks = example()
    before = p.model_dump_json()
    with localcontext() as ctx:
        ctx.prec = 4
        result = sizing.scale(p, decision, cash=D(10000), marks=marks)
    assert result.shadow_nav == 1000
    assert result.budgets == {"AAA": 550, "BBB": 1100, "DDD": 275, "BIL": 4500}
    assert result.entry_slots == {"DDD": 3}
    assert (result.stocks, result.bills, result.unallocated) == (1925, 4500, 3575)
    assert sizing.scale(p, decision, cash=D(20000), marks=marks).stocks == 3850
    assert p.model_dump_json() == before


def test_zero_and_full_exposure_preserve_fractional_floor_and_residual():
    p, decision, marks = example()
    marks["BIL"] = marks["BIL"].model_copy(update={"raw_close": D(3)})
    state = replace(decision.checkpoint, recovering=True)
    defensive = Decision(state, OPEN, D(0))
    result = sizing.scale(p, defensive, cash=D(100), marks=marks)
    assert result.budgets == {"BIL": D("99.99")} and result.unallocated == D(".01")
    assert not result.entry_slots
    full = Decision(replace(state, recovering=False, divergence=False), OPEN, D(1))
    assert sizing.scale(p, full, cash=D(100), marks=marks).budgets == {"AAA": 10, "BBB": 20, "DDD": 5}


def test_reject_wrong_session_history_exposure_or_pending_adjustment():
    p, decision, marks = example()
    ck = decision.checkpoint
    for changed in (replace(decision, next_open=date(2026, 11, 26)), replace(decision, target=D(1)),
                    replace(decision, checkpoint=replace(ck, closes=ck.closes - 1)),
                    replace(decision, checkpoint=replace(ck, session=date(2026, 11, 24)))):
        with pytest.raises(ValueError, match="decision"):
            sizing.scale(p, changed, cash=D(100), marks=marks)
    band = Band(order=("A", "B", "C"), weights=(.1, .2, .7))
    with pytest.raises(ValueError, match="opening adjustment"):
        sizing.scale(position(band=band), decision, cash=D(100), marks=marks)


def test_reject_missing_duplicate_undated_or_unpriced_assets_and_inexact_cash():
    p, decision, marks = example()
    for field, value in (("asset_id", marks["A"].asset_id), ("asset_id", UUID(int=0)),
                         ("symbol", "AAA"), ("symbol", "bad"), ("session", OPEN),
                         ("raw_close", D("NaN")), ("raw_close", 20.0)):
        updated = marks["B"].model_copy(update={field: value})
        with pytest.raises(ValueError):
            sizing.scale(p, decision, cash=D(100), marks=marks | {"B": updated})
    for sid in ("BIL", "D", "C"):
        with pytest.raises(ValueError, match="valuation"):
            sizing.scale(p, decision, cash=D(100), marks={k: v for k, v in marks.items() if k != sid})
    precise = D("100.000000000000000001")
    scaled = sizing.scale(p, decision, cash=precise, marks=marks)
    assert scaled.stocks + scaled.bills + scaled.unallocated == precise
    for cash in (100.0, D(0), D("-1"), D("Infinity"), D("100.0000000000000000001")):
        with pytest.raises(ValueError):
            sizing.scale(p, decision, cash=cash, marks=marks)
    a, b, c = p.book.holdings
    book = p.book.model_copy(update={"holdings": (a, b.model_copy(update={"issuer_id": a.issuer_id}), c)})
    with pytest.raises(ValueError, match="ambiguous"):
        sizing.scale(p.model_copy(update={"book": book}), decision, cash=D(100), marks=marks)
