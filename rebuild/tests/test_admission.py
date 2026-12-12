from decimal import Decimal
import hashlib
import json
from pathlib import Path

import pytest

from stocker_batch.planning import CloseInput, decimal_text, intended_admission, plan_close, shadow_admission


FIXTURES = Path(__file__).with_name("fixtures")


def test_replay_retained_v5_admission_through_following_close():
    raw = (FIXTURES / "v5-admission.json").read_bytes()
    fixture = json.loads(raw)
    expected = json.loads((FIXTURES / "v5-admission.expected.json").read_bytes())
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    assert expected["fixture_sha256"] == hashlib.sha256(raw).hexdigest()

    symbol = fixture["candidate"]
    cash = Decimal(fixture["starting_cash"])
    decision, entry, following = (fixture[key] for key in ("decision", "entry", "following"))
    intended = intended_admission(cash, cash, Decimal(decision["raw"]))
    assert intended is not None
    assert {
        "session": decision["session"], "cash": decimal_text(cash), "nav": decimal_text(cash), "holdings": {},
        "buy": {"security_id": symbol, "intended_dollars": decimal_text(intended)},
    } == expected["decision"]

    filled = shadow_admission(cash, intended, Decimal(entry["raw_open"]), Decimal(entry["signal"]))
    assert filled is not None
    entry_nav = filled.cash + filled.position.shares * Decimal(entry["raw"])
    assert {
        "session": entry["session"], "cash": decimal_text(filled.cash), "nav": decimal_text(entry_nav),
        "holdings": {symbol: filled.position.model_dump(mode="json")},
    } == expected["entry"]

    closed = plan_close(CloseInput.model_validate({
        "schema": "stocker.offline-close/1",
        "prior": {"session": entry["session"], "cash": decimal_text(filled.cash), "receivables": "0",
                  "peak_nav": decimal_text(max(cash, entry_nav)), "positions": {symbol: filled.position.model_dump(mode="json")},
                  "controller_mode": "full-risk-no-episode", "pending_intents": []},
        "snapshot": {"session": following["session"], "source": "synthetic", "corporate_actions": [],
                     "closes": {symbol: {"raw": following["raw"], "signal": following["signal"]}}},
    }))
    assert {
        "session": closed["close_session"], "cash": closed["shadow_cash"], "nav": closed["shadow_nav"],
        "holdings": {symbol: {**closed["holdings"][symbol], "review_completed": filled.position.review_completed}},
    } == expected["following"]
    assert closed["exits"] == {}


@pytest.mark.parametrize(("cash", "price", "intent"), [
    ("232.45", "166.92", "10723"), ("232.45", "1000", None),
])
def test_retained_close_feasibility_uses_total_settled_cash(cash, price, intent):
    result = intended_admission(Decimal("214460"), Decimal(cash), Decimal(price))
    assert result == (Decimal(intent) if intent is not None else None)


def test_opening_whole_share_budget_uses_cost_and_settled_cash():
    filled = shadow_admission(Decimal("232.45"), Decimal("10723"), Decimal("166.92"), Decimal("168"))
    assert filled is not None
    assert filled.position.shares == 1 and filled.cash == Decimal("65.36308")
    assert shadow_admission(Decimal("232.45"), Decimal("10723"), Decimal("240"), Decimal("242")) is None
