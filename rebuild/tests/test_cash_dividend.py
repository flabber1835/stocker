from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import psycopg
from pydantic import ValidationError
import pytest

from cli_helpers import run
from stocker_batch import paper_open, postgres
from stocker_batch.planning import CloseInput, PlanningRefused, plan_close


FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture
def dividend():
    raw = (FIXTURES / "cash-dividend.json").read_bytes()
    case = json.loads(raw)
    witness = json.loads((FIXTURES / "cash-dividend.expected.json").read_bytes())
    assert witness["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    assert witness["fixture_sha256"] == hashlib.sha256(raw).hexdigest()
    symbol = case["symbol"]
    payload = {
        "schema": "stocker.offline-close/1",
        "prior": {"session": case["prior_session"], "cash": case["starting_cash"], "receivables": "0",
                  "peak_nav": "260", "controller_mode": "full-risk-no-episode", "pending_intents": [],
                  "positions": {symbol: {"shares": case["shares"], "peak_signal_close": case["prior_close"],
                                         "sessions_held": 0, "review_completed": False}}},
        "snapshot": {"session": case["ex_date"], "source": "synthetic",
                     "closes": {symbol: {"raw": case["ex_date_close"], "signal": case["ex_date_close"]}},
                     "corporate_actions": [{"kind": "cash_dividend", "security_id": symbol,
                                            "cash_per_share": case["cash_per_share"]}]},
    }
    return case, witness, payload


def following(payload, first):
    positions = {symbol: {**holding, "review_completed": False} for symbol, holding in first["holdings"].items()}
    prior = {**payload["prior"], "session": first["close_session"], "cash": first["shadow_cash"],
             "receivables": first["shadow_receivables"], "pending_dividends": first["pending_dividends"],
             "positions": positions}
    snapshot = {**payload["snapshot"], "session": first["target_session"], "corporate_actions": [],
                "closes": {symbol: payload["snapshot"]["closes"][symbol] for symbol in positions}}
    return {"schema": payload["schema"], "prior": prior, "snapshot": snapshot}


def check_amounts(plan, expected):
    assert plan["close_session"] == expected["session"]
    for field, key in (("shadow_cash", "cash"), ("shadow_nav", "nav"), ("shadow_receivables", "receivable")):
        assert Decimal(plan[field]) == Decimal(expected[key])


def test_dividend_is_in_nav_and_funds_admission_only_after_settlement(dividend):
    case, witness, payload = dividend
    ex_date = plan_close(CloseInput.model_validate(payload))
    check_amounts(ex_date, witness["ex_date"])
    assert ex_date["target_session"] == case["next_session"]
    assert ex_date["pending_dividends"] == {case["symbol"]: "12.5"}

    def with_candidate(data):
        price = case["candidate_price"]
        return CloseInput.model_validate({**data, "admission_candidate": "BRAVO", "snapshot": {**data["snapshot"],
                                         "closes": {**data["snapshot"]["closes"], "BRAVO": {"raw": price, "signal": price}}}})

    with pytest.raises(PlanningRefused) as refused:
        plan_close(with_candidate(payload))
    assert refused.value.reason == "ADMISSION_UNAFFORDABLE"
    assert witness["ex_date"]["candidate_intent"] is None
    paid = plan_close(with_candidate(following(payload, ex_date)))
    check_amounts(paid, witness["payment"])
    assert paid["pending_dividends"] == {}
    assert paid["buys"] == {"BRAVO": witness["payment"]["candidate_intent"]}


def test_ex_date_sale_keeps_claim_and_ex_date_purchase_gets_none(dividend):
    case, _, payload = dividend
    symbol = case["symbol"]
    prior_plan_id = "1" * 64
    sale = {**payload, "prior_plan_id": prior_plan_id,
            "opening_exit": {"security_id": symbol, "raw_open": case["ex_date_close"]}}
    sold = plan_close(CloseInput.model_validate(sale))
    assert sold["holdings"] == {} and sold["pending_dividends"] == {symbol: "12.5"}

    pay_day = following(payload, sold)
    pay_day["prior_plan_id"] = "2" * 64
    pay_day["opening_buy"] = {"security_id": "BRAVO", "intended_dollars": "13", "raw_open": "12"}
    pay_day["snapshot"]["closes"] = {"BRAVO": {"raw": "12", "signal": "12"}}
    pay_day["snapshot"]["corporate_actions"] = [{"kind": "cash_dividend", "security_id": "BRAVO", "cash_per_share": "3"}]
    paid = plan_close(CloseInput.model_validate(pay_day))
    assert paid["holdings"]["BRAVO"]["shares"] == "1" and paid["pending_dividends"] == {}
    assert Decimal(paid["shadow_cash"]) == Decimal(sold["shadow_cash"]) + Decimal("12.5") - Decimal("12.012")


def test_due_dividend_is_available_at_open(dividend):
    _, _, payload = dividend
    ex_date = plan_close(CloseInput.model_validate(payload))
    pay_day = following(payload, ex_date)
    pay_day["prior_plan_id"] = "1" * 64
    pay_day["opening_buy"] = {"security_id": "BRAVO", "intended_dollars": "13", "raw_open": "12"}
    pay_day["snapshot"]["closes"]["BRAVO"] = {"raw": "12", "signal": "12"}
    paid = plan_close(CloseInput.model_validate(pay_day))
    assert paid["holdings"]["BRAVO"]["shares"] == "1"
    assert paid["shadow_cash"] == "10.488" and paid["pending_dividends"] == {}


def test_dividend_inputs_refuse_duplicates_and_unbound_cash(dividend):
    _, _, payload = dividend
    event = payload["snapshot"]["corporate_actions"][0]
    invalid = {**payload, "snapshot": {**payload["snapshot"], "corporate_actions": [event, event]}}
    with pytest.raises(ValidationError, match="one offline dividend per marked security"):
        CloseInput.model_validate(invalid)
    with pytest.raises(ValidationError, match="one offline dividend per marked security"):
        CloseInput.model_validate({**payload, "snapshot": {**payload["snapshot"], "source": "alpaca-sip-close-v2"}})

    ex_date = plan_close(CloseInput.model_validate(payload))
    invalid = following(payload, ex_date)
    invalid["prior"]["receivables"] = "13"
    with pytest.raises(ValidationError, match="claims do not match"):
        CloseInput.model_validate(invalid)
    invalid["prior"].pop("pending_dividends")
    with pytest.raises(PlanningRefused) as unbound:
        plan_close(CloseInput.model_validate(invalid))
    assert unbound.value.reason == "UNSUPPORTED_RECEIVABLE"

    gap = following(payload, ex_date)
    gap["snapshot"]["session"] = "2026-12-01"
    with pytest.raises(PlanningRefused) as missed:
        plan_close(CloseInput.model_validate(gap))
    assert missed.value.reason == "SESSION_GAP"


def test_saved_dividend_reruns_do_not_credit_twice_or_authorize_paper(disposable_database, dividend, monkeypatch):
    _, witness, payload = dividend
    run(disposable_database, "init-db")
    with psycopg.connect(disposable_database) as connection:
        accrue = json.dumps(payload).encode()
        ex_date = postgres.run_close(connection, accrue)
        settle = json.dumps(following(payload, ex_date["plan"])).encode()
        paid = postgres.run_close(connection, settle)
        check_amounts(paid["plan"], witness["payment"])
    with psycopg.connect(disposable_database) as connection:
        monkeypatch.setattr(postgres, "plan_close", Mock(side_effect=AssertionError("A saved close was recalculated")))
        assert postgres.run_close(connection, accrue) == ex_date
        assert postgres.run_close(connection, settle) == paid
        assert connection.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (2,)
        result = paper_open.load_plan(connection, Mock(), date.fromisoformat(ex_date["plan"]["target_session"]),
                                      ex_date["request_id"])
        assert result["reason"] == "OFFLINE_DIVIDEND_PLAN"
