from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from stocker_batch import rc1_signals, testudo_daily, testudo_opening as opening, v3_actions
from stocker_batch.testudo_band import Band
from test_testudo import inputs, position
from test_testudo_scaling import example

PRICES = dict(A=10, B=20, C=40, D=30)


def sample(*, target=D(".55"), band=False):
    portfolio, decision, _ = example()
    nav = D(1000)
    if band:
        portfolio = position(band=Band(order=("A", "B", "C"), weights=(1/7, 2/7, 4/7)))
        nav = D(700)
    book = portfolio.book
    leaders = tuple(f"S{i}" for i in range(25))
    history = tuple(row.model_copy(update={"order": leaders}) for row in book.history)
    portfolio = portfolio.model_copy(update={"book": book.model_copy(update={"history": history})})
    ck = replace(decision.checkpoint, recovering=target == 0, divergence=target == D(".55"))
    decision = replace(decision, checkpoint=ck, target=target)
    state = rc1_signals.State(session=str(book.session), levels=(1.,) * 41, navs=(float(nav),) * 40,
                              prices=dict.fromkeys(leaders, 1.), stops=(0,) * 19,
                              peers={k: (k, "2005-01-03", k) for k in "ABC"})
    prior = testudo_daily.Snapshot(portfolio=portfolio, signals=state, peak=nav, decision=decision)
    return prior, inputs(PRICES, session=str(book.session))


def previous(prior, cash="100", exposure=".55"):
    return opening.Account(cash=D(cash), session=prior.signals.session, exposure=D(exposure),
                           positions=dict.fromkeys("ABC", D(10)) | {"BIL": D(4)})


def run(prior, close, account, market=None, bill_per_share=D(0)):
    return opening.simulate(prior, close, market or inputs(PRICES), account,
                            bill_close=D(100), bill_open=D(100), bill_per_share=bill_per_share)


def test_first_fractional_open_uses_close_and_ignores_next_close():
    prior, close = sample()
    cash = opening.Account(cash=D(10000))
    result = run(prior, close, cash)
    altered = inputs(dict.fromkeys("ABCD", 7), opens=PRICES)
    assert result == run(prior, close, cash, altered)
    assert not cash.positions and not result.account.carry
    assert [f.security_id for f in result.fills] == ["D", "A", "B", "BIL"]
    for f in result.fills:
        principal = {"A": 549, "B": 1099, "D": 274, "BIL": 4499}[f.security_id]
        paid = f.shares * f.price + f.fee
        assert paid <= principal < paid + f.price * D(".000000001001")
    assert result.equity_open == cash.cash - result.fees
    assert opening.Result.model_validate_json(result.model_dump_json()) == result


def test_sale_before_entry_and_only_old_holdings_accrue_income():
    prior, close = sample()
    before = previous(prior)
    plain = run(prior, close, before)
    dividends = tuple(v3_actions.Dividend(security_id=s, per_share=1, source=s) for s in "CD")
    paid = run(prior, close, before, inputs(PRICES, events=dividends), bill_per_share=D(".318763"))
    assert [f.security_id for f in paid.fills] == ["C", "D"]
    assert paid.fills[0].shares == -10 and paid.fills[0].fee == D(".4")
    assert paid.account.receivable == 10 + 4 * D(".318763")
    assert paid.fills == plain.fills and paid.account.cash == plain.account.cash
    assert "C" not in paid.account.positions
    assert all(paid.account.positions[s] == before.positions[s] for s in ("A", "B", "BIL"))
    with pytest.raises(ValueError, match="prior simulated opening"):
        run(prior, close, paid.account)


def test_defensive_resize_and_unfunded_entry():
    prior, close = sample(target=D(0))
    result = run(prior, close, previous(prior))
    assert set(result.account.positions) == {"BIL"}
    assert all(f.shares < 0 for f in result.fills[:-1]) and result.fills[-1].shares > 0
    prior, close = sample()
    tiny = inputs(PRICES, opens=PRICES | {"C": D(".01")})
    shortfall = run(prior, close, previous(prior, cash="0"), tiny)
    assert shortfall.account.carry["D"] > 0 and "D" not in shortfall.account.positions
    assert shortfall.account.cash == D(".0999")


@pytest.mark.parametrize("exit_reason", [None, "stop"])
def test_no_room_for_admission_survives_next_open_without_a_top_up_or_phantom_sale(exit_reason):
    prior, close = sample()
    rich = previous(prior, cash="0").model_copy(update={
        "positions": {"A": D(100), "B": D(50), "C": D(1), "BIL": D(1)}})
    first = run(prior, close, rich)
    assert [f.security_id for f in first.fills] == ["C"]
    assert first.account.carry == {"D": 0}

    # The independent shadow bought D, while the account has no such shares.
    day = first.account.session
    book = prior.portfolio.book
    a, b, c = book.holdings
    # Keep this continuation inside the band so it tests ordinary carry alone.
    d = c.model_copy(update=dict(security_id="D", issuer_id="D", slot=3, shares=D(5), exit_reason=exit_reason))
    history = (*book.history[1:], book.history[-1].model_copy(update={"session": str(day)}))
    new = book.model_copy(update=dict(session=day, holdings=(a, b, d), entries=(), history=history))
    portfolio = prior.portfolio.model_copy(update={"book": new})
    signals = prior.signals
    state = signals.model_copy(update=dict(session=day, navs=(*signals.navs[1:], 750.),
                                            peers=signals.peers | {"D": ("D", str(day), "D")}))
    ck = replace(prior.decision.checkpoint, session=day, closes=portfolio.elapsed + 1)
    decision = replace(prior.decision, checkpoint=ck, next_open=date(2026, 11, 30))
    second = testudo_daily.Snapshot(portfolio=portfolio, decision=decision, signals=state, peak=D(1000))
    done = run(second, inputs(PRICES), first.account, inputs(PRICES, session="2026-11-30"))
    assert not done.fills and done.account.positions == first.account.positions
    assert done.account.carry == ({} if exit_reason else {"D": 0})


def test_bill_evidence_is_explicit_and_unowned_stock_does_not_accrue():
    prior, close = sample(target=D(0))
    bills = opening.Account(cash=D(0), positions={"BIL": D(3)}, session=close.session, exposure=D(0))
    market = inputs(PRICES, events=(v3_actions.Dividend(security_id="A", source="A", per_share=1),))
    with pytest.raises(TypeError, match="bill_per_share"):
        opening.simulate(prior, close, market, bills, bill_close=D(100), bill_open=D(100))
    unpaid = run(prior, close, bills, market, bill_per_share=D(".1"))
    assert not unpaid.fills and unpaid.account.receivable == D(".3") and unpaid.account.cash == 0

    tiny = run(prior, close, opening.Account(cash=D(".00000001")))
    assert not tiny.fills and tiny.account.carry == {"BIL": 0}


def test_band_only_recycles_its_own_proceeds():
    prior, close = sample(band=True)
    result = run(prior, close, previous(prior))
    assert [f.security_id for f in result.fills] == ["C", "A", "B"]
    assert result.account.cash >= 100 and result.account.positions["BIL"] == 4
    paid = sum(f.price * f.shares + f.fee for f in result.fills if f.shares > 0)
    assert D("164.4799999") < paid <= D("164.48")
    assert result.account.cash > D(102)
    with pytest.raises(ValueError, match="pending adjustment"):
        run(prior, close, opening.Account(cash=D(5000)))


def test_adjustment_must_match_the_prior_close_before_simulating():
    prior, close = sample(band=True)
    for wrong in (None, Band(order=("A", "B", "C"), weights=(4/7, 2/7, 1/7))):
        changed = prior.model_copy(update={"portfolio": prior.portfolio.model_copy(update={"band": wrong})})
        with pytest.raises(ValueError, match="adjustment evidence"):
            run(changed, close, previous(prior))
    prior, close = sample(band=True, target=D(0))
    defensive = run(prior, close, opening.Account(cash=D(10000)))
    assert [fill.security_id for fill in defensive.fills] == ["BIL"]


def test_missing_evidence_blocks_without_partial_result():
    prior, close = sample()
    before = previous(prior)
    with pytest.raises(ValueError, match="missing simulated open"):
        run(prior, close, before, inputs({"A": 10, "B": 20, "C": 40}))
    with pytest.raises(ValueError, match="distribution"):
        run(prior, close, before, inputs(PRICES, events=(v3_actions.Split(security_id="A", ratio=2),)))
    with pytest.raises(ValueError, match="opening"):
        run(prior, close, before, close)
    with pytest.raises(ValueError, match="valuation"):
        run(prior, inputs(PRICES | {"A": 11}, session=str(close.session)), before)
    with pytest.raises(ValueError, match="unreconciled"):
        run(prior, close, before.model_copy(update={"positions": {}}))
    assert before == previous(prior)
