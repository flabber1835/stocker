from dataclasses import replace
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_formation as form, rc1_formation_dividends as div
from stocker_batch.planning import PlanningRefused
from test_rc1_formation import DAYS, CASH, D, panel
from test_figi_cache import YES


BEFORE, EX = DAYS[-2:]


def prices(close):
    return dict(o=close, c=close, h=close * D("1.25"), l=close * D(".75"), v=D("1000000"))


@pytest.fixture
def case():
    data = panel()
    key = next(iter(data.stocks))
    stock = data.stocks[key]
    row = dict(id=str(UUID(int=1)), symbol=stock.asset.ticker, cusip="594918104",
               ex_date=str(EX), payable_date=str(EX), rate=D("1"), special=False)
    row["foreign"] = True
    data.events[EX, key] = [("cash_dividends", row, True)]
    data.foreign[EX, key] = div.Prices(stock.asset.ticker,
                                       {BEFORE: prices(D(524)), EX: prices(D(525))},
                                       {BEFORE: prices(D(523)), EX: prices(D(525))})
    return data, key, row, data.foreign[EX, key]


def test_foreign_gross_only_inside_formation_and_only_on_ex_date(case):
    data, key, row, proof = case
    data.classifications[UUID(key)] = YES
    no_event = form.replay(panel(), CASH)["trail"]
    earned = form.replay(data, CASH)["trail"]
    assert earned[:-1] == no_event[:-1] and earned[-1]["foreign"] == 1
    assert earned[-1]["cash"] == no_event[-1]["cash"]
    assert D(earned[-1]["nav"]) > D(no_event[-1]["nav"])
    assert row["foreign"] is True and "currency" not in row
    listing = form.v3_feed.Listing(session=str(EX), asset_id=key, issuer_id="SID:" + key,
                                    ticker=proof.ticker, cusip=row["cusip"])
    with pytest.raises(PlanningRefused):
        form.v3_feed._terms(key, "cash_dividends", row, EX, listing, UUID(row["id"]), None)


def test_formation_still_requires_exact_volume_even_if_both_requests_increased(case):
    data, key, _, proof = case
    proof.raw[EX]["v"] += 1
    proof.adjusted[EX]["v"] += 1
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


def test_later_factors_cancel_and_gross_is_unchanged(case):
    data, key, row, proof = case
    proof.adjusted.update({BEFORE: prices(D("418.4")), EX: prices(D(420))})
    row["currency"] = "USD"
    event, = form._actions(data, EX, key)
    assert event.per_share == row["rate"] and event.source == row["id"]


@pytest.mark.parametrize("change", [
    {"rate": D("1.01")}, {"rate": D(0)}, {"id": str(UUID(int=0))}, {"currency": "CAD"},
    {"special": True}, {"due_bill_on_date": str(EX)}, {"due_bill_redemption_date": str(EX)},
    {"sub_type": "other"}, {"symbol": "SOMETHING"}, {"cusip": "594918100"},
    {"ex_date": str(BEFORE)}, {"payable_date": str(BEFORE)}, {"payable_date": None},
])
def test_reject_ambiguous_or_conflicting_terms(case, change):
    data, key, row, _ = case
    row.update(change)
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


@pytest.mark.parametrize("failure", ["missing", "no_effect", "missing_price", "inconsistent",
                                    "raw", "volume", "unconfirmed", "duplicate", "collision",
                                    "other_ticker", "ambiguous", "tie", "overlap"])
def test_require_corresponding_raw_and_adjusted_evidence(case, failure):
    data, key, row, proof = case
    if failure == "missing":
        data.foreign.clear()
    elif failure == "no_effect":
        proof.adjusted[BEFORE] = proof.raw[BEFORE]
    elif failure == "missing_price":
        del proof.adjusted[EX]["h"]
    elif failure == "inconsistent":
        proof.adjusted[BEFORE]["l"] -= D(".1")
    elif failure == "raw":
        proof.raw[EX]["c"] += D(".001")
    elif failure == "volume":
        proof.adjusted[EX]["v"] += 1
    elif failure == "unconfirmed":
        data.events[EX, key] = [("cash_dividends", row, False)]
        with pytest.raises(PlanningRefused):
            div.review(data, EX, key)
    elif failure == "duplicate":
        data.events[EX, key] *= 2
    elif failure == "collision":
        data.boundaries[proof.ticker] = (form.rc1_history.Boundary(EX, 2.),)
    elif failure == "other_ticker":
        data.foreign[EX, key] = replace(proof, ticker="B")
    elif failure in ("ambiguous", "tie"):
        divisor = 5 if failure == "ambiguous" else 10
        proof.adjusted.update({BEFORE: prices(D(523) / divisor), EX: prices(D(525) / divisor)})
        for bar in proof.adjusted.values():
            for field in "ohlc":
                bar[field] = bar[field].quantize(D(".01"))
    elif failure == "overlap":
        row["rate"] = D(".001")
        proof.adjusted[BEFORE] = dict(proof.raw[BEFORE])
        proof.adjusted[BEFORE]["h"] = D("655.00")
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


def test_capture_binds_two_literal_queries_to_the_same_session(case, tmp_path, monkeypatch):
    data, key, row, proof = case
    market = Mock()
    market.reader.digest.hexdigest.return_value = "a" * 64
    monkeypatch.setattr(div.inputs, "Bars", lambda *args: market)
    market.historical_rows.side_effect = [{proof.ticker: proof.raw}, {proof.ticker: proof.adjusted}] * 2
    deadline = object()
    assert div.capture(tmp_path, DAYS, deadline, data.stocks, data.events, object()) == data.foreign
    assert [c.args for c in market.historical_rows.call_args_list] == [
        ({proof.ticker}, DAYS[299:], kind, deadline) for kind in ("raw", "dividend")]
    market.reader.digest.hexdigest.return_value = "b" * 64
    with pytest.raises(PlanningRefused):
        div.capture(tmp_path, DAYS, deadline, data.stocks, data.events, None)


def test_subcent_mismatch_and_rounding_boundary_are_unproven(case):
    data, key, row, proof = case
    proof.adjusted.update({BEFORE: prices(D("523.0000")), EX: prices(D("525.0000"))})
    row["rate"] = D("1.001")
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)
    adjusted = prices(D("52.3"))
    adjusted.update(h=D("65.38"), l=D("39.22"))
    with pytest.raises(PlanningRefused):
        div._scale(proof.raw[BEFORE], adjusted, data.stocks[key].bars[-2], None)


@pytest.mark.parametrize("foreign", [True, False])
def test_special_entitlement_once_and_only_offline(case, foreign):
    data, key, row, proof = case
    data.classifications[UUID(key)] = YES
    row.update(special=True, record_date=str(EX), declaration_date=str(BEFORE))
    row["foreign"] = foreign
    if not foreign:
        data.domestic_special[EX, key] = data.foreign.pop((EX, key))
    original = dict(row)
    payment, = form._actions(data, EX, key)
    assert payment.per_share == D(1) and payment.source == row["id"]
    baseline = form.replay(panel(), CASH)
    result = form.replay(data, CASH)
    assert baseline["trail"][:-1] == result["trail"][:-1]
    final = result["trail"][-1]
    assert final["special"] == final["actions"] == 1 and final["foreign"] == int(foreign)
    assert final["cash"] == baseline["trail"][-1]["cash"]
    shares = next(h["shares"] for h in result["book"]["holdings"] if h["security_id"] == key)
    assert D(final["nav"]) == D(baseline["trail"][-1]["nav"]) + D(shares)
    assert row == original
    listing = form.v3_feed.Listing(session=str(EX), asset_id=key, issuer_id="SID:" + key,
                                    ticker=proof.ticker, cusip=row["cusip"])
    with pytest.raises(PlanningRefused):
        form.v3_feed._terms(key, "cash_dividends", row, EX, listing, UUID(row["id"]), None)


@pytest.mark.parametrize("change", [
    {"record_date": str(BEFORE)}, {"record_date": None}, {"payable_date": str(BEFORE)},
    {"effective_date": str(BEFORE)}, {"declaration_date": "2026-12-16"},
    {"foreign": 1}, {"special": 1}, {"due_bill_off_date": str(EX)}, {"sub_type": "mixed"},
    {"currency": "EUR"}, {"rate": D("0.99")}, {"symbol": "DIFFERENT"},
])
def test_special_cannot_skip_terms_or_price_checks(case, change):
    data, key, row, _ = case
    row.update(special=True, record_date=str(EX))
    row.update(change)
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


@pytest.mark.parametrize("issue", ["collision", "second", "unconfirmed", "no_prices", "wrong_scope"])
def test_special_requires_separate_matching_evidence(case, issue):
    data, key, row, proof = case
    row.update(special=True, record_date=str(EX))
    if issue == "collision":
        data.boundaries[proof.ticker] = (form.rc1_history.Boundary(EX, 2.),)
    elif issue == "second":
        data.events[EX, key].append(("cash_dividends", dict(row, id=str(UUID(int=2))), True))
        with pytest.raises(PlanningRefused):
            div.review(data, EX, key)
    elif issue == "unconfirmed":
        data.events[EX, key] = [("cash_dividends", row, False)]
    elif issue == "no_prices":
        del proof.adjusted[BEFORE]
    else:
        row["foreign"] = False
    with pytest.raises(PlanningRefused):
        form._actions(data, EX, key)


def test_domestic_capture_is_independent_and_old_receipt_cannot_substitute(case, tmp_path, monkeypatch):
    data, key, row, proof = case
    row.update(special=True, record_date=str(EX))
    row["foreign"] = False
    market = Mock()
    monkeypatch.setattr(div.inputs, "Bars", lambda *args: market)
    market.reader.digest.hexdigest.return_value = "a" * 64
    market.historical_rows.side_effect = [{proof.ticker: proof.raw}, {proof.ticker: proof.adjusted}] * 3
    args = (tmp_path, DAYS, object(), data.stocks, data.events)
    (tmp_path / "dividend-proof").write_text("b" * 64)
    assert not div.capture(*args, None, domestic_special=True)
    assert not div.capture(*args, None)
    market.historical_rows.assert_not_called()
    assert not (tmp_path / "special-proof").exists()
    fresh = div.capture(*args, object(), domestic_special=True)
    assert fresh == {(EX, key): proof} and (tmp_path / "special-proof").read_text() == "a" * 64
    assert (tmp_path / "dividend-proof").read_text() == "b" * 64
    assert div.capture(*args, None, domestic_special=True) == fresh
    market.reader.digest.hexdigest.return_value = "c" * 64
    with pytest.raises(PlanningRefused):
        div.capture(*args, None, domestic_special=True)
