from datetime import date
from decimal import Decimal as D
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch.alpaca_data import DATA_ORIGIN, MarketData
from stocker_batch.planning import PlanningRefused
from stocker_batch.v3_actions import Dividend, settle
from stocker_batch.v3_entries import Holding
from stocker_batch.v3_feed import Listing, observe


DAY = date(2026, 11, 24)
ID = str(UUID(int=7))
CASH = dict(id=ID, symbol="XY", cusip="123456789", ex_date=str(DAY), payable_date="2026-12-29",
            process_date="2026-12-29", rate=D("0.57"), foreign=False, special=False)


def listing(day=DAY, **kwargs):
    return Listing(**(dict(session=str(day), ticker="XY", asset_id=UUID(int=1), issuer_id="issuer",
                           cusip="123456789") | kwargs))


def feed(**actions):
    market = MarketData.__new__(MarketData)
    market._get_json = Mock(return_value=dict(corporate_actions=actions, next_page_token=None))
    return market


def test_earned_before_payment_and_post_sale_claim():
    future = dict(CASH, ex_date="2026-12-01", id=str(UUID(int=5)))
    market = feed(cash_dividends=[future, CASH])
    evidence, = observe(market, DAY, {"stable": listing()})
    market._get_json.assert_called_once_with(DATA_ORIGIN, "/v1/corporate-actions", {
        "symbols": "XY", "start": "2026-11-17", "end": "2027-02-22", "data_quality": "all", "limit": 1000,
    })
    assert evidence.event == Dividend(security_id="stable", source=ID, per_share="0.57")
    assert evidence.payable == date(2026, 12, 29)
    sold = Holding(security_id="stable", slot=0, issuer_id="issuer", shares="2.5", entry_signal="80",
                   exit_reason="stop")
    result = settle((sold,), (), (evidence.event,))
    assert result.claims[0].amount == D("1.425")
    assert result.open_credit == result.close_credit == 0
    assert not settle((), (), (evidence.event,)).claims


@pytest.mark.parametrize("patch", [
    {"id": str(UUID(int=0))}, {"symbol": "OTHER"}, {"cusip": "987654321"}, {"rate": D("NaN")},
    {"ex_date": None, "effective_date": str(DAY)}, {"payable_date": "2026-11-23"}, {"payable_date": None},
    {"foreign": True}, {"special": True}, {"due_bill_on_date": str(DAY)}, {"currency": "CAD"},
])
def test_unresolved_dividend_stops(patch):
    with pytest.raises(PlanningRefused):
        observe(feed(cash_dividends=[CASH | patch]), DAY, {"s": listing()})


def test_duplicate_component_structural_overlap_and_missing_pages_block():
    for market in (feed(cash_dividends=[CASH, dict(CASH, id=str(UUID(int=8)))]),
                   feed(cash_dividends=[CASH], stock_dividends=[dict(CASH, id=str(UUID(int=9)))]),
                   feed(cash_dividends=[CASH, CASH])):
        with pytest.raises(PlanningRefused):
            observe(market, DAY, {"s": listing()})
    market = feed()
    market._get_json.return_value["next_page_token"] = "truncated"
    with pytest.raises(PlanningRefused, match="pages"):
        observe(market, DAY, {"s": listing()})


def test_ambiguous_directory_rejected_before_network():
    market = feed()
    for bad in ({"s": listing(day=date(2026, 11, 23))},
                {"a": listing(), "b": listing(ticker="ZZ", asset_id=UUID(int=2))},
                {"a": listing(), "b": listing(ticker="ZZ", cusip="555555555")}):
        with pytest.raises(PlanningRefused):
            observe(market, DAY, bad)
    market._get_json.assert_not_called()
