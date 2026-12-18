"""Same-day distributions in shadow formation. No account or execution access."""

from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_formation as form, rc1_formation_dividends as div
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_actions import settle
from stocker_batch.v3_entries import Holding
from test_rc1_formation import CASH, DAYS, D, panel
from test_figi_cache import YES
from test_rc1_formation_dividends import BEFORE, EX, prices


def history(proof, factor):
    for offset in range(2, 6):
        day = DAYS[-1 - offset]
        bar = prices(D(525 - offset))
        proof.raw[day] = bar
        proof.adjusted[day] = dict(bar)
        for field in "ohlc":
            proof.adjusted[day][field] = (bar[field] * factor).quantize(D(".000001"))


@pytest.fixture
def group():
    data = panel()
    key, stock = next(iter(data.stocks.items()))
    ticker = stock.asset.ticker
    first = dict(id=str(UUID(int=1)), symbol=ticker, cusip="594918104", special=False,
                 ex_date=str(EX), payable_date=str(EX), rate=D("0.25"), **{"foreign": False})
    second = dict(first, id=str(UUID(int=2)), rate=D("0.75"))
    data.events[EX, key] = [("cash_dividends", second, True), ("cash_dividends", first, True)]
    proof = div.Prices(ticker, {BEFORE: prices(D(524)), EX: prices(D(525))},
                       {BEFORE: prices(D(523)), EX: prices(D(525))})
    history(proof, D(523) / D(524))
    data.grouped[EX, key] = proof
    return data, key, first, second, proof


def test_all_ordinary_components_have_independent_sources_and_settle_once(group):
    data, key, first, second, _ = group
    events = form._actions(data, EX, key)
    assert [(e.source, e.per_share) for e in events] == [(r["id"], r["rate"]) for r in (first, second)]
    data.events[EX, key].reverse()
    assert form._actions(data, EX, key) == events
    with pytest.raises(PlanningRefused):
        div.review(data, EX, key)
    lot = Holding(slot=0, security_id=key, issuer_id=key, shares="2.4", entry_signal="20")
    earned = settle((lot,), (), tuple(events))
    assert not earned.open_credit and not earned.close_credit
    assert [(c.source, c.amount) for c in earned.claims] == [(first["id"], D(".6")), (second["id"], D("1.8"))]
    paid = settle((), earned.claims, ())
    assert not paid.claims and paid.open_credit == D("2.4")
    assert not settle((), paid.claims, ()).open_credit
    assert not settle((), (), tuple(events)).claims


def test_mixed_components_count_flags_once_and_preserve_each_claim(group):
    data, key, first, second, proof = group
    data.classifications[UUID(key)] = YES
    del data.grouped[EX, key]
    data.foreign[EX, key] = proof
    second.update(payable_date=str(EX + timedelta(days=30)), special=True, record_date=str(EX))
    second["foreign"] = True
    first.update(currency="USD")
    baseline = form.replay(panel(), CASH)
    run = form.replay(data, CASH)
    today = run["trail"][-1]
    assert (today["actions"], today["special"], today["foreign"]) == (2, 1, 1)
    assert today["cash"] == baseline["trail"][-1]["cash"]
    shares = D(next(lot["shares"] for lot in run["book"]["holdings"] if lot["security_id"] == key))
    assert D(today["nav"]) - D(baseline["trail"][-1]["nav"]) == shares
    assert {c["source"]: D(c["amount"]) for c in run["book"]["claims"]} == {
        row["id"]: shares * row["rate"] for row in (first, second)}


def test_foreign_and_domestic_special_must_both_match(group):
    data, key, first, second, proof = group
    first["foreign"] = True
    second.update(special=True, record_date=str(EX))
    data.foreign[EX, key] = proof
    # The unrelated ordinary proof cannot stand in for a missing special proof.
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)
    data.domestic_special[EX, key] = replace(proof, ticker="OTHER")
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)
    data.domestic_special[EX, key] = proof
    assert len(form._actions(data, EX, key)) == 2


@pytest.mark.parametrize("change", [
    {"id": str(UUID(int=0))}, {"id": UUID(int=1).hex}, {"symbol": "OTHER"}, {"cusip": "037833100"},
    {"currency": "EUR"}, {"ex_date": str(BEFORE)}, {"payable_date": str(BEFORE)},
    {"effective_date": str(BEFORE)}, {"record_date": str(BEFORE)},
    {"declaration_date": str(EX + timedelta(days=1))}, {"record_date": str(EX + timedelta(days=1))},
    {"due_bill_on_date": str(EX)}, {"rate": D("0.7500000000000000000001")},
    {"special": True}, {"foreign": 0}, {"sub_type": "other"}, {"rate": D("0.76")},
    {"rate": D(0)}, {"rate": D("NaN")}, {"rate": "0.75"},
])
def test_one_bad_component_refuses_the_entire_group(group, change):
    data, key, _, second, _ = group
    second.update(change)
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


@pytest.mark.parametrize("failure", ["duplicate_terms", "ambiguous_total", "no_prices",
                                     "unmatched", "structural", "mixed", "subset_only"])
def test_ambiguous_payments_never_create_a_claim(group, failure):
    data, key, first, second, proof = group
    if failure == "duplicate_terms":
        first.update(rate=D("0.5"), currency="USD")
        second.update(rate=D("0.50"))
    elif failure == "ambiguous_total":
        # The aggregate and a proper subset are both inside the adjustment interval.
        first.update(rate=D("0.000000000001"))
        second.update(rate=D("0.999999999999"))
    elif failure == "no_prices":
        data.grouped.clear()
    elif failure == "unmatched":
        data.events[EX, key][0] = ("cash_dividends", second, False)
    elif failure == "structural":
        data.boundaries[proof.ticker] = (form.rc1_history.Boundary(EX, 2.),)
    elif failure == "mixed":
        data.events[EX, key].append(("forward_splits", {}, True))
    else:
        # The observed price scale supports only one component.
        second.update(rate=D(1))
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


def rounded_prices(proof):
    # One rounded pre-event day alone spans more than one cent of possible rates.
    proof.adjusted[BEFORE] = {k: v.quantize(D(".01")) for k, v in prices(D("104.6")).items()}
    proof.adjusted[EX] = prices(D("105.0000"))
    history(proof, D("104.6") / D(524))


def test_group_narrows_prior_scale_without_changing_the_denominator(group):
    data, key, _, _, proof = group
    rounded_prices(proof)
    stock = data.stocks[key]
    bounds = [div._scale(proof.raw[d], proof.adjusted[d], stock.bars[i], stock.opens[d])
              for i, d in ((-2, BEFORE), (-1, EX))]
    with pytest.raises(PlanningRefused):
        div.confirm_gross(D(524), D(1), *bounds)
    assert len(form._actions(data, EX, key)) == 2


def test_each_price_witness_must_pass_at_its_own_reported_precision(group):
    data, key, first, second, proof = group
    rounded_prices(proof)
    first["foreign"] = True
    second.update(special=True, record_date=str(EX))
    data.foreign[EX, key] = proof
    # The two witnesses have equal numeric prices but only the first proves the amount.
    changed = {**proof.adjusted, EX: prices(D(105))}
    data.domestic_special[EX, key] = replace(proof, adjusted=changed)
    assert data.domestic_special[EX, key] == proof
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


@pytest.mark.parametrize("barrier", ["dividend", "split", "unverified_listing"])
def test_group_cannot_borrow_prices_across_a_break(group, barrier):
    data, key, first, _, proof = group
    rounded_prices(proof)
    if barrier == "dividend":
        data.events[BEFORE, key] = [("cash_dividends", dict(first, ex_date=str(BEFORE)), True)]
    elif barrier == "split":
        data.boundaries[proof.ticker] = (form.rc1_history.Boundary(BEFORE, 2.),)
    else:
        data.stocks[key] = replace(data.stocks[key], first=BEFORE)
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


@pytest.mark.parametrize("fault", ["contradiction", "missing"])
def test_all_usable_prior_days_must_agree_even_if_the_last_one_alone_passes(group, fault):
    data, key, _, _, proof = group
    if fault == "contradiction":
        proof.adjusted[DAYS[-6]] = proof.raw[DAYS[-6]]
    else:
        del proof.raw[DAYS[-4]]
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


def test_no_use_of_future_prices_or_a_sixth_pre_event_day(group):
    data, key, _, _, proof = group
    tomorrow = EX + timedelta(days=1)
    extended = replace(data, days=(*DAYS, tomorrow))
    proof.adjusted[tomorrow] = proof.adjusted[DAYS[-7]] = {}
    proof.raw[tomorrow] = proof.raw[DAYS[-7]] = {}
    assert len(form._actions(extended, EX, key)) == 2


def test_ordinary_receipt_is_distinct_and_not_backfilled_offline(group, tmp_path, monkeypatch):
    data, key, first, second, proof = group
    market = Mock()
    monkeypatch.setattr(div.inputs, "Bars", lambda *args: market)
    market.reader.digest.hexdigest.return_value = "c" * 64
    market.historical_rows.side_effect = [{proof.ticker: proof.raw}, {proof.ticker: proof.adjusted}] * 3
    args = (tmp_path, DAYS, object(), data.stocks, data.events)
    for name in ("dividend-proof", "special-proof"):
        (tmp_path / name).write_text("d" * 64)
    assert not div.capture(*args, None, ordinary_groups=True)
    market.historical_rows.assert_not_called()
    assert not (tmp_path / "group-proof").exists()
    assert div.capture(*args, object(), ordinary_groups=True) == data.grouped
    assert [c.args for c in market.historical_rows.call_args_list] == [
        ({proof.ticker}, DAYS[299:], kind, args[2]) for kind in ("raw", "dividend")]
    assert (tmp_path / "group-proof").read_text() == "c" * 64
    for name in ("dividend-proof", "special-proof"):
        assert (tmp_path / name).read_text() == "d" * 64
    assert div.capture(*args, None, ordinary_groups=True) == data.grouped
    market.reader.digest.hexdigest.return_value = "e" * 64
    with pytest.raises(PlanningRefused):
        div.capture(*args, None, ordinary_groups=True)
