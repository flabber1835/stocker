"""Only supervised recovery and proportional reductions need this extra SIP check."""

from datetime import timedelta
from decimal import Decimal

import pytest

from stocker_batch import alpaca_data, paper_morning, paper_orders, rc1_recovery_prices as prices
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_paper_inputs import broker, market
from test_rc1_targets import account
from v3_cycle_case import OPEN, PRIOR


@pytest.fixture
def sip(monkeypatch):
    client, rows, opened = broker(monkeypatch, OPEN, account().assets)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: opened + timedelta(minutes=1))
    fetch, payload = market(monkeypatch, account().assets, opened)
    payload["bars"]["N"][0]["o"] = Decimal("80.00")
    return client, rows["/v2/clock"], fetch, payload["bars"]


@pytest.mark.parametrize("options, proposal", [
    (dict(recover_from=str(PRIOR)), dict(exposure="1", legs=[])),
    (dict(recover_from=str(PRIOR)), dict(exposure="0", legs=[dict(retain="0")])),
    (dict(reduce_only=True), dict(exposure="0.550", basis=dict(exposure="1"), legs=[dict(retain="8.8")])),
    (dict(reduce_only=True), dict(exposure="0.55", basis=dict(exposure="1"), legs=[dict(retain="0")])),
])
def test_fresh_first_minute_for_each_check(sip, options, proposal):
    client, _, fetch, bars = sip
    opening = account(**options)
    prices.verify(opening, proposal, client)
    fetch.assert_called_once_with(alpaca_data.DATA_ORIGIN, "/v2/stocks/bars", dict(
        symbols="A,BIL,N", feed="sip", adjustment="raw", asof="-", timeframe="1Min",
        start="2026-07-21T13:30:00+00:00", end="2026-07-21T13:30:59+00:00"))
    bars["BIL"][0]["o"] += Decimal("0.00001")
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_PRICES_CHANGED"):
        prices.verify(opening, proposal, client)
    assert fetch.call_count == 2
    assert client.request.call_count == 2


@pytest.mark.parametrize("fault", ["early", "closed", "wrong_close", "skew"])
def test_broker_must_confirm_completed_first_minute_before_sip(sip, monkeypatch, fault):
    client, clock, fetch, _ = sip
    opened = closing_calendar(OPEN).session_open(OPEN).to_pydatetime()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: opened + timedelta(seconds=61))
    if fault == "early":
        clock["timestamp"] = (opened + timedelta(seconds=20)).isoformat()
    elif fault == "closed":
        clock["is_open"] = False
    elif fault == "wrong_close":
        clock["next_close"] = (opened + timedelta(hours=3)).isoformat()
    else:
        clock["timestamp"] = (opened + timedelta(minutes=4)).isoformat()
    with pytest.raises(PaperReadBlocked, match="PAPER_MARKET_NOT_OPEN_FOR_SESSION"):
        prices.verify(account(recover_from=str(PRIOR)), dict(exposure="0", legs=[]), client)
    fetch.assert_not_called()


@pytest.mark.parametrize("fault", ["missing", "later", "volume", "quote", "early", "expired"])
def test_require_complete_marks_in_time(sip, monkeypatch, fault):
    client, _, fetch, bars = sip
    opening = account(recover_from=str(PRIOR))
    opened = closing_calendar(OPEN).session_open(OPEN).to_pydatetime()
    if fault == "missing":
        del bars["N"]
    elif fault == "later":
        bars["A"][0]["t"] = (opened + timedelta(minutes=1)).isoformat()
    elif fault == "volume":
        bars["A"][0]["v"] = Decimal(0)
    elif fault == "quote":
        del opening.quotes["N"]
    elif fault == "early":
        monkeypatch.setattr(paper_morning, "utcnow", lambda: opened + timedelta(seconds=59))
    else:
        monkeypatch.setattr(paper_orders, "past_deadline", lambda deadline: True)
    with pytest.raises(PaperReadBlocked):
        prices.verify(opening, dict(exposure="0", legs=[]), client)
    assert fetch.call_count == (0 if fault == "early" else 1)


def test_unknown_prior_is_not_a_quiet_day():
    with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_UNPROVEN"):
        prices.verify(account(reduce_only=True), dict(exposure="0.55", legs=[dict(retain="0")]), None)


@pytest.mark.parametrize("options", [dict(recover_from=str(PRIOR)), dict(reduce_only=True)])
def test_manual_repair_cannot_select_prior_close(sip, options):
    client, _, fetch, _ = sip
    with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_UNPROVEN"):
        prices.verify(account(price_session=str(PRIOR), **options), dict(exposure="0.55"), client)
    fetch.assert_not_called()


@pytest.mark.parametrize("reduction, prior, exposure, retain", [
    (True, "1", "0", "0"), (True, "0.55", "0", "0"), (True, "0.55", "0.55", "0"),
    (True, "1", "1", "0"), (False, "1", "0.55", "8.8"),
])
def test_complete_sales_and_ordinary_inputs_need_no_extra_marks(monkeypatch, reduction, prior, exposure, retain):
    monkeypatch.setattr(alpaca_data, "MarketData", lambda: pytest.fail("unexpected price request"))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: pytest.fail("unexpected clock check"))
    proposal = dict(exposure=exposure, basis=dict(exposure=prior), legs=[dict(retain=retain)])
    prices.verify(account(reduce_only=reduction, quotes={}), proposal, None)
