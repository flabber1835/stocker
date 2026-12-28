"""Synthetic account observations only. No database, broker, or order approvals."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
import json
from uuid import UUID

import pytest

from stocker_batch import aegis_max, aegis_max_execution as bridge, rc1_fractional_sizing
from stocker_batch import paper_coordination, rc1_preview, testudo_execution, testudo_opening, v3_actions
from stocker_batch.planning import PlanningRefused
from test_testudo_execution import inputs
from test_testudo_opening import PRICES, inputs as quotes, previous, sample


def setup(*, initial=False, band=False, exposure=0.375, target=0.375):
    data = inputs(initial=initial, band=band)
    state = data.pop("snapshot")
    reading = aegis_max.Reading(state.signals.session, state.decision.next_open,
                                60, 40, True, True, True, exposure, target, 1.0, 0.20)
    return dict(data, reading=reading, prior=state.portfolio, lineage="a" * 64,
                prior_exposure=None if initial else D(str(exposure)))


def opening(args, account, market=None):
    return bridge.simulate(args["reading"], args["prior"], args["market"], market or quotes(PRICES), account,
                           bill_close=D(100), bill_open=D(100), bill_per_share=D("0.20"), shadow_nav=args["shadow_nav"])


def funded(proposal, after):
    return bridge.funding(proposal, expected_digest=proposal.digest, account=after,
                          multiplier=D(1), buying_power=after.cash)


def test_original_cycle_reconciles_snapshot_and_discrete_target():
    prior, _ = sample()
    before = previous(prior)
    prices = {k: D(v) for k, v in PRICES.items()} | {"BIL": D(100)}
    args = before, prices, D(1000), prices, quotes(PRICES)
    changes, carry, _ = testudo_opening._proposals(prior, *args)
    assert [(k, n < 0) for k, n in changes if n] == [("C", True), ("D", False)] and not carry
    invalid = prior.model_copy(update={"decision": replace(prior.decision, target=D(".375"))})
    with pytest.raises(ValueError):
        testudo_opening._proposals(invalid, *args)
    with pytest.raises(ValueError):
        testudo_opening._scope(prior.portfolio.book, previous(prior, exposure=".375"))


def test_continuous_target_reaches_fractional_proposal_and_simulated_fill():
    args = setup(initial=True, exposure=1.0)
    plan = bridge.prepare(**args)
    assert plan == bridge.prepare(**args)
    assert json.loads(plan.payload)["exposure"] == "0.375"
    assert not plan.plan.exits and list(plan.plan.buys) == ["DDD", "AAA", "BBB", "BIL"]
    assert plan.plan.buys == dict(DDD=D("187.50"), AAA=375, BBB=750, BIL=6250)
    buys = funded(plan, args["account"]).buys
    assert buys == dict(DDD=D("186.50"), AAA=374, BBB=749, BIL=6249)
    result = opening(args, testudo_opening.Account(cash=D(10000)))
    assert result.account.exposure == D("0.375")
    assert result.equity_open + result.fees == 10000
    for fill in result.fills:
        paid = fill.shares * fill.price + fill.fee
        budget = buys[args["marks"][fill.security_id].symbol]
        assert paid <= budget < paid + D("0.000000001001") * fill.price
    assert set(result.account.positions) == {"A", "B", "D", "BIL"}
    assert not result.account.carry


def test_fractional_resize_keeps_target_precision_and_requires_verified_sales():
    args = setup(target=0.19762613109878113)
    plan = bridge.prepare(**args)
    assert json.loads(plan.payload)["exposure"] == "0.19762613109878113"
    assert plan.plan.exits == dict(AAA=D("7.628486427"), BBB=D("7.628486427"), CCC=10)
    assert plan.plan.buys == dict(DDD=D("11.85"), BIL=D("562.84"))
    with pytest.raises(ValueError):
        funded(plan, args["account"])
    before = previous(sample()[0], exposure=".375")
    result = opening(args, before)
    assert result.account.exposure == D("0.19762613109878113")
    assert result.account.receivable == D("0.80")
    assert result.account.positions["A"] == result.account.positions["B"] == D("2.371513573")
    assert [f.security_id for f in result.fills] == ["A", "B", "C", "D", "BIL"]
    balances = dict(AAA=D("2.371513573"), BBB=D("2.371513573"), BIL=D(4))
    after = args["account"].model_copy(update=dict(cash=D(700), balances=balances))
    assert funded(plan, after).buys == dict(DDD=D("10.85"), BIL=D("561.84"))


def test_unchanged_fraction_has_no_resize_and_defensive_zero_sells_all_core():
    args = setup()
    plan = bridge.prepare(**args).plan
    assert plan.exits == {"CCC": 10} and plan.buys == {"DDD": D("22.50")}
    before = previous(sample()[0], exposure=".375")
    result = opening(args, before)
    assert [f.security_id for f in result.fills] == ["C", "D"]
    assert all(result.account.positions[sid] == before.positions[sid] for sid in ("A", "B", "BIL"))
    zero = setup(target=0.0)
    assert bridge.prepare(**zero).plan.buys == {"BIL": D(800)}
    assert set(opening(zero, before).account.positions) == {"BIL"}
    with pytest.raises(ValueError, match="distribution"):
        opening(args, before, quotes(PRICES, events=(v3_actions.Split(security_id="A", ratio=2),)))


def test_rebalance_preserves_old_cash_and_cannot_overlap_a_resize():
    args = setup(band=True)
    preview = bridge.prepare(**args)
    assert set(preview.plan.exits) == {"CCC"} and not preview.plan.buys
    qty = D(10) - preview.plan.exits["CCC"]
    balances = dict(AAA=D(10), BBB=D(10), CCC=qty, BIL=D(4))
    after = args["account"].model_copy(update=dict(cash=D(260), balances=balances))
    assert sum(funded(preview, after).buys.values()) <= 160
    before = previous(sample(band=True)[0], exposure=".375")
    assert opening(args, before).account.cash >= before.cash
    resized = setup(band=True, target=0.42)
    with pytest.raises(ValueError):
        bridge.prepare(**resized)
    with pytest.raises(ValueError, match="pending adjustment"):
        opening(resized, before)


def test_preview_is_not_an_authorization_and_binds_replay_inputs():
    args = setup(initial=True)
    plan = bridge.prepare(**args)
    for edit in (dict(lineage="b" * 64), dict(buying_power=D("9999.99")),
                 dict(reading=replace(args["reading"], affected=41))):
        assert bridge.prepare(**(args | edit)).digest != plan.digest
    proposal = json.loads(plan.payload)
    assert "testudo" not in proposal and "testudo_origin" not in proposal
    assert str(args["expected_account"]) not in repr(plan)
    selected = rc1_preview._compile(proposal, bind_account=False)
    with pytest.raises(PlanningRefused, match="cannot bind"):
        rc1_preview._compile(proposal, bind_account=True)
    with pytest.raises(PlanningRefused, match="supervised"):
        rc1_preview.supervised(selected.saved, args["market"].session)
    # Even a matching synthetic approval record must not promote the preview.
    uid, day, nonce = args["expected_account"], args["account"].session, UUID(int=11)
    pin = paper_coordination.pinned_approval(selected.saved, uid, day, nonce)
    record = paper_coordination.Approval(pin, selected.saved["request_id"], uid, day, nonce)
    assert paper_coordination.approval_matches(record, selected.saved, uid, day)
    assert rc1_preview.approved_legs(record, uid, day, selected) is None
    with pytest.raises(ValueError):
        bridge.funding(plan, expected_digest="f" * 64, account=args["account"],
                       multiplier=D(1), buying_power=D(10000))
    with pytest.raises(ValueError):
        funded(testudo_execution.Proposal(plan.payload), args["account"])


@pytest.mark.parametrize("bad", [
    {"session": date(2026, 11, 24)}, {"next_open": date(2026, 11, 30)}, {"target": True},
    {"target": 1.0001}, {"target": -0.01}, {"target": float("nan")}, {"exposure": 0.374999},
])
def test_reject_stale_or_invalid_decision(bad):
    args = setup()
    args["reading"] = replace(args["reading"], **bad)
    with pytest.raises(ValueError, match="Aegis Max"):
        bridge.prepare(**args)
    with pytest.raises(ValueError, match="Aegis Max"):
        opening(args, previous(sample()[0], exposure=".375"))


def test_reject_unsupported_predecessor_and_incomplete_evidence():
    args = setup()
    account = args["account"]
    for edit in (dict(expected_account=UUID(int=1)), dict(prior_exposure=None), dict(prior_exposure=0.375),
                 dict(multiplier=D(2)), dict(buying_power=D(102)), dict(lineage="bad"), dict(shadow_nav=D(999)),
                 dict(marks={}), dict(account=account.model_copy(update={"fractional_history": {}})),
                 dict(account=account.model_copy(update={"balances": {"BIL": D(3)}})),
                 dict(account=account.model_copy(update={"recover_from": account.price_session}))):
        with pytest.raises(ValueError):
            bridge.prepare(**(args | edit))
    with pytest.raises(ValueError, match="valuation"):
        opening(args | dict(shadow_nav=D(999)), previous(sample()[0], exposure=".375"))


def test_native_paths_still_reject_non_sentinel_exposure():
    state, close = sample()
    before = previous(state, exposure=".375")
    with pytest.raises(ValueError, match="prior simulated opening"):
        testudo_opening.simulate(state, close, quotes(PRICES), before, bill_close=D(100),
                                 bill_open=D(100), bill_per_share=D(0))
    with pytest.raises(ValueError):
        testudo_execution.prepare(**(inputs() | dict(prior_exposure=D("0.375"))))
    prices = {sid: D(price) for sid, price in PRICES.items()} | {"BIL": D(100)}
    with pytest.raises(ValueError, match="invalid allocation"):
        rc1_fractional_sizing.allocate(state.portfolio.book, D(1000), D("0.375"), cash=D(10000),
                                       balances={}, quotes=prices, resize=True, carry={})


def test_underfunded_fractional_admission_continues_only_with_verified_scope():
    args = setup()
    before = previous(sample()[0], exposure=".375", cash="0")
    first = opening(args, before, quotes(PRICES, opens=PRICES | {"C": D("0.01")}))
    assert first.account.carry["D"] > 0 and "D" not in first.account.positions
    prior = args["prior"]
    day = first.account.session
    market = quotes(PRICES, session="2026-11-30")
    a, b, c = prior.book.holdings
    d = c.model_copy(update=dict(security_id="D", issuer_id="D", slot=3, shares=D(5), exit_reason=None))
    history = (*prior.book.history[1:], prior.book.history[-1].model_copy(update={"session": str(day)}))
    book = prior.book.model_copy(update=dict(session=day, holdings=(a, b, d), entries=(), history=history))
    next_args = dict(args, reading=replace(args["reading"], session=day, next_open=market.session),
                     prior=prior.model_copy(update={"book": book}), market=quotes(PRICES), shadow_nav=D(750))
    more = opening(next_args, first.account, market)
    assert not more.fills and more.account.carry == first.account.carry
    with pytest.raises(ValueError, match="unreconciled"):
        opening(next_args, first.account.model_copy(update={"carry": {}}), market)
