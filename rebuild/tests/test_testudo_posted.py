"""Offline rebalance through the RC1 journal, including lost confirmation."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal as D
import json

import pytest

from stocker_batch import execution, paper_morning, rc1_approval, rc1_fractional_history, rc1_paper_check
from stocker_batch import rc1_funding, rc1_preview, rc1_supervised, testudo_execution, testudo_posted, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_approval import historical_baseline, journal
from test_testudo_account import Offline
from test_testudo_execution import inputs


def band():
    args = inputs(band=True)
    terms = json.loads(testudo_execution.prepare(**args).payload)
    testudo_posted.attach(terms)
    return args["account"], terms


@pytest.mark.parametrize("fault", ["cap", "shares", "ownership", "strategy", "unfunded", "legacy"])
def test_reject_changed_terms(fault):
    _, proposal = band()
    if fault == "cap":
        proposal["legs"][-1]["notional"] = "250"
    if fault == "shares":
        proposal["legs"][0]["retain"] = "0"
    if fault == "ownership":
        proposal["ownership"]["AAA"]["asset_id"] = proposal["ownership"]["BBB"]["asset_id"]
    if fault == "strategy":
        del proposal["testudo"]
    if fault == "unfunded":
        del proposal["funding"]
    if fault == "legacy":
        proposal["funding"] = rc1_funding.POLICY
    with pytest.raises(PlanningRefused):
        rc1_preview._compile(proposal, bind_account=False)


def test_lower_posted_power_caps_the_split_and_prior_equity_limits_a_windfall():
    _, proposal = band()
    buys = rc1_preview._compile(proposal, bind_account=False).plan.buys
    for cash, power, limit in [(250, 249, 149), (100, 101, 0), (2000, 2000, 1200)]:
        group = testudo_posted.price(proposal, buys, D(cash), D(power))
        assert D(group["band_limit"]) == limit
        assert sum(D(p["notional"]) + 1 for p in group["purchases"] if p["notional"] != "0") <= limit


@pytest.mark.parametrize("fault", [None, "activity", "interrupt", "dust"])
def test_verified_trim_funds_only_this_opening(journal, monkeypatch, fault):
    account, proposal = band()
    day, close = account.session, account.price_session
    proposal["valuation"] = dict(source="prior-close-v1", session=str(close))
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    broker = Offline(day, account.assets, price="0.12" if fault == "dust" else 36,
                     interrupt=2 if fault == "interrupt" else None)
    broker.account_id, broker.last_equity = account.account, str(account.prior_equity)
    broker.held, broker.cash = account.balances.copy(), account.cash
    request = broker.request

    def respond(path, **kwargs):
        try:
            result = request(path, **kwargs)
            if path == "/v2/clock":
                result["next_close"] = f"{day}T13:00:00-05:00"
            return result
        finally:
            broker.cash = round(broker.cash, 2)

    def observe(*args, **kwargs):
        state = broker.snapshot()
        return replace(state, activity=()) if fault == "activity" else state

    historical_baseline(monkeypatch, account)
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *_: saved)
    monkeypatch.setattr(broker, "request", respond)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.fromisoformat(broker.timestamp))
    monkeypatch.setattr(v3_broker, "observe", observe)
    digest = saved["request_id"]
    key = rc1_approval.approve(journal, broker, "planning", close, account, digest)["approval_id"]

    def run(action="open"):
        return rc1_supervised.run(journal, broker, action, day, digest, "planning")

    if fault == "activity":
        with pytest.raises(PaperReadBlocked):
            run()
        assert len(broker.accepted) == 1
        assert not journal.execute(f"SELECT FROM {execution.PREFLIGHT}").fetchall()
        return
    if fault == "interrupt":
        with pytest.raises(SystemExit):
            run()
        assert run("recover")["status"] == "reconciled"
    assert run()["status"] == run("verify")["status"] == "verified"
    if fault == "dust":
        assert len(broker.accepted) == 1 and broker.cash == account.cash + D(".50")
    else:
        sale, first, second = broker.accepted.values()
        assert sale["symbol"] == "CCC" and first["symbol"] == "AAA" and second["symbol"] == "BBB"
        assert first["notional"] == "119" and D("28.99") <= D(second["notional"]) <= 29
        assert broker.cash >= account.cash + 2
    selected = rc1_approval.load(journal, account.account, day, key)
    assert rc1_fractional_history.verified(journal, selected, key) is None
