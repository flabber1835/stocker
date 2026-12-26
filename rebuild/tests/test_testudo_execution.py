"""No broker calls or account permissions in the Testudo-to-RC1 bridge."""

import json
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import rc1_targets, testudo_execution as bridge
from stocker_batch.planning import PlanningRefused
from test_testudo_opening import sample
from test_testudo_scaling import example

ACCOUNT = UUID(int=91)


def inputs(*, initial=False, band=False, target=D(".55")):
    state, market = sample(target=target, band=band)
    _, _, marks = example()
    if band:
        marks.pop("D")
    market = market.model_copy(update={"securities": {
        k: market.securities[k].model_copy(update={"ticker": m.symbol})
        for k, m in marks.items() if k != "BIL"}})
    cash = "10000" if initial else "100"
    account = rc1_targets.Account(
        account=ACCOUNT, session=str(state.decision.next_open), price_session=str(market.session),
        cash=cash, prior_equity=cash if initial else "1200",
        assets={m.symbol: m.asset_id for m in marks.values()},
        quotes={m.symbol: str(m.raw_close) for m in marks.values()},
        balances={} if initial else dict(AAA="10", BBB="10", CCC="10", BIL="4"))
    return dict(snapshot=state, market=market, marks=marks, account=account, expected_account=ACCOUNT,
                shadow_nav=state.peak, prior_exposure=None if initial else D(".55"), multiplier=D(1),
                buying_power=D(cash))


def fund(proposal, account, **overrides):
    args = dict(expected_digest=proposal.digest, account=account, multiplier=D(1), buying_power=account.cash)
    return bridge.funding(proposal, **(args | overrides))


def test_first_account_uses_actual_funding_order_and_distinct_identity():
    args = inputs(initial=True)
    p = bridge.prepare(**args)
    assert str(ACCOUNT) not in repr(p)
    assert not p.plan.exits and list(p.plan.buys) == ["DDD", "AAA", "BBB", "BIL"]
    assert p.plan.buys == dict(DDD=275, AAA=550, BBB=1100, BIL=4500)
    data = json.loads(p.payload)
    assert len(data["testudo"]) == 64 and "status" not in data and data["funding"] == "fractional-posted-v2"
    assert fund(p, args["account"]).buys == dict(DDD=274, AAA=549, BBB=1099, BIL=4499)
    assert p == bridge.prepare(**args)
    assert p.digest != bridge.prepare(**(args | dict(buying_power=D("9999.99")))).digest
    with pytest.raises(ValueError):
        fund(p, args["account"], expected_digest="0"*64)
    with pytest.raises(ValueError):
        fund(p, args["account"].model_copy(update=dict(cash=D("10010"))))


def test_sale_precedes_purchase_and_defensive_resize_reuses_bill_funding():
    args = inputs()
    p = bridge.prepare(**args)
    assert p.plan.exits == dict(CCC=10) and p.plan.buys == dict(DDD=33)
    before = args["account"]
    with pytest.raises(ValueError):
        fund(p, before)
    after = before.model_copy(update=dict(cash=D(500), balances=dict(AAA=D(10), BBB=D(10), BIL=D(4))))
    assert fund(p, after).buys == dict(DDD=32)
    for changed in (dict(reduce_only=True), dict(quotes=after.quotes | {"AAA": D("10.01")}),
                    dict(recover_from=before.price_session)):
        with pytest.raises(ValueError):
            fund(p, after.model_copy(update=changed))
    defensive = bridge.prepare(**inputs(target=D(0)))
    assert defensive.plan.exits == dict(AAA=10, BBB=10, CCC=10)
    assert defensive.plan.buys == dict(BIL=800)
    reduced = before.model_copy(update=dict(cash=D(750), balances=dict(BIL=D(4))))
    assert fund(defensive, reduced).buys == dict(BIL=749)


def test_zero_exposure_takes_precedence_at_initial_funding():
    args = inputs(initial=True, band=True, target=D(0))
    proposed = bridge.prepare(**args)
    assert not proposed.plan.exits and proposed.plan.buys == dict(BIL=D(10000))
    assert fund(proposed, args["account"]).buys == dict(BIL=D(9999))


def test_quiet_session_and_recovery_scope():
    args = inputs(target=D(0))
    account = args["account"]
    cash_only = account.model_copy(update=dict(balances={"BIL": D(4)}, prior_equity=D(500)))
    args.update(account=cash_only, prior_exposure=D(0))
    quiet = bridge.prepare(**args)
    assert not quiet.plan.buys and not quiet.plan.exits and not fund(quiet, cash_only).buys
    recovered = cash_only.model_copy(update=dict(recover_from=account.price_session))
    with pytest.raises(ValueError):
        bridge.prepare(**(args | dict(account=recovered)))


def test_band_uses_only_verified_sale_receipts_and_preserves_old_cash():
    args = inputs(band=True)
    p = bridge.prepare(**args)
    assert not p.plan.buys and p.plan.exits == dict(CCC=D("4.166666666"))
    before = args["account"]
    after = before.model_copy(update=dict(cash=D(250), balances=before.balances | dict(CCC=D("5.833333334"))))
    buys = fund(p, after).buys
    assert set(buys) == {"AAA", "BBB"} and D("147.98") <= sum(buys.values()) <= 148
    # At a one-third mean the deficits are 4/21 and 1/21. Reserve $1 per purchase.
    assert buys["AAA"] == 119 and D("28.99") <= buys["BBB"] <= 29
    assert not fund(p, after.model_copy(update=dict(cash=D("100.01")))).buys
    with pytest.raises(ValueError):
        fund(p, after.model_copy(update=dict(balances=before.balances)))
    with pytest.raises((ValueError, PlanningRefused)):
        bridge.prepare(**inputs(band=True, initial=True))


@pytest.mark.parametrize("field", ["account", "session", "quote", "asset", "issuer", "nav", "margin", "power",
                                   "position", "prior", "band"])
def test_inconsistent_authority_or_market_evidence_is_refused(field):
    args = inputs(band=field == "band")
    account, market = args["account"], args["market"]
    if field == "account":
        args.update(expected_account=UUID(int=123))
    if field == "session":
        args["account"] = account.model_copy(update=dict(price_session=account.session))
    if field == "quote":
        account.quotes["BIL"] = D(99)
    if field == "asset":
        account.assets["AAA"], account.assets["BBB"] = account.assets["BBB"], account.assets["AAA"]
    if field == "issuer":
        market.securities["A"] = market.securities["A"].model_copy(update=dict(issuer_id="B"))
    if field == "nav":
        args.update(shadow_nav=D("1000.00000000000000000001"))
    if field == "margin":
        args.update(multiplier=D(2))
    if field == "power":
        args.update(buying_power=D("101.01"))
    if field == "position":
        del account.balances["CCC"]
    if field == "prior":
        args.update(prior_exposure=None)
    if field == "band":
        state = args["snapshot"]
        args["snapshot"] = state.model_copy(update={"portfolio": state.portfolio.model_copy(update={"band": None})})
    with pytest.raises((ValueError, PlanningRefused)):
        bridge.prepare(**args)
