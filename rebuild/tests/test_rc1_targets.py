from decimal import Decimal as D
import json
from uuid import UUID

import pytest

from stocker_batch import rc1_targets as targets
from stocker_batch.planning import PlanningRefused
from test_v3_allocation import book
from v3_cycle_case import OPEN

A, N, BILL, ACCOUNT = [UUID(int=n) for n in range(1, 5)]
SYMBOLS = {str(A): "A", str(N): "N"}


def account(**changes):
    return targets.Account.model_validate(dict(
        account=ACCOUNT, session=str(OPEN), prior_equity="2000", cash="400",
        assets={"A": A, "N": N, "BIL": BILL}, balances={"A": "16"},
        quotes={"A": "100", "N": "80", "BIL": "100"},
    ) | changes)


def projection(target, prior="1", *, exit_reason=None):
    base = book()
    lot = base.holdings[0].model_copy(update=dict(security_id=str(A), exit_reason=exit_reason))
    entry = base.entries[0].model_copy(update=dict(security_id=str(N)))
    shadow = book(holdings=[lot], entries=[entry])
    frozen = json.dumps(dict(market=dict(securities={str(A): dict(raw_close="100")})))
    return dict(shadow_book=shadow.model_dump(mode="json"), target_session=str(OPEN),
                target_core_exposure=target, prior_exposure=D(prior), action_tickers=SYMBOLS,
                shadow_nav="1000", resize_snapshot=frozen if D(prior) != D(target) else None)


def test_resize_and_return_to_risk_and_defense_use_the_account_balance():
    legs = targets._size(projection(".55"), account())
    assert legs == [
        dict(symbol="A", asset_id=str(A), starting_shares="16", shares="7.2", retain="8.8"),
        dict(symbol="N", asset_id=str(N), starting_shares="0", notional="55"),
        dict(symbol="BIL", asset_id=str(BILL), starting_shares="0", notional="900"),
    ]
    parked = account(cash="0", balances={"BIL": "20"})
    assert targets._size(projection("0", "0"), parked) == []
    bill, *rest = targets._size(projection("1", "0"), parked)
    assert bill["shares"] == "20" and bill["retain"] == "0"
    assert [x["notional"] for x in rest] == ["1600", "100"]
    sell, bill = targets._size(projection("0"), account())
    assert sell["shares"] == "16" and bill["notional"] == "2000"


def test_steady_target_never_resizes_and_entry_uses_previous_account_equity():
    case = projection(".55", ".55")
    holding = account(balances={"A": "1.123456789", "BIL": "9"}, quotes={})
    assert targets._size(case, holding) == [
        dict(symbol="N", asset_id=str(N), starting_shares="0", notional="55")]
    sale, _ = targets._size(projection(".55", ".55", exit_reason="stop"), holding)
    assert sale["shares"] == "1.123456789" and sale["retain"] == "0"


def test_missing_held_balance_wrong_asset_or_deferral_never_produce_an_order():
    for bad in (account(assets={"A": ACCOUNT, "N": N, "BIL": BILL}),
                account(balances={}), account(balances={"A": "2", "OTHER": "1"})):
        with pytest.raises(PlanningRefused):
            targets._size(projection(".55"), bad)
    with pytest.raises(PlanningRefused):
        targets._size(projection("1") | dict(deferred=[{}]), account())
