"""Offline checks for coverage and opening prices in the shared stock panel."""

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

from research.paired_cold_start import acquisition
from stocker_batch import figi, rc1_prices
from stocker_batch.planning import PlanningRefused


DAYS = tuple(date(2026, 12, i) for i in range(14, 18))
ASSET = figi.Identity(asset_id=UUID(int=1), ticker="ABC", exchange="NYSE")


class Market:
    def __init__(self):
        self.rows = {
            kind: {day: dict(o=Decimal(price), c=Decimal(price), v=Decimal(1000)) for day in DAYS[1:]}
            for kind, price in (("raw", 20), ("split", 10))
        }

    def historical_rows(self, symbols, days, adjustment, close):
        assert symbols == {"ABC"} and days == DAYS
        return {"ABC": self.rows[adjustment]}

    def stock(self):
        stocks = dict(acquisition._prices(self, DAYS, None, {"ABC": ASSET}, {"ABC": DAYS[1]}))
        return stocks[str(ASSET.asset_id)]


def test_pre_admission_quotes_are_unused_even_if_only_one_feed_has_them():
    market = Market()
    market.rows["raw"][DAYS[0]] = dict(o=Decimal(-1))
    stock = market.stock()
    assert stock.first == DAYS[1] and stock.bars[0] is None
    assert [bar.session for bar in stock.bars[1:]] == list(DAYS[1:])
    assert stock.opens == {d: (Decimal(20), Decimal(10)) for d in DAYS[1:]}


@pytest.mark.parametrize("missing", [DAYS[1:2], DAYS[2:3], DAYS[-1:], DAYS[1:]])
def test_identical_gaps_fail_even_with_matching_feed_dates(missing):
    market = Market()
    for feed in market.rows.values():
        for day in missing:
            del feed[day]
    with pytest.raises(PlanningRefused) as error:
        market.stock()
    assert error.value.reason == "RC1_PRICE_CAPTURE_INVALID"


@pytest.mark.parametrize("kind", ["raw", "split"])
@pytest.mark.parametrize("value", [None, Decimal(0), Decimal(-1), Decimal("NaN")])
def test_each_admitted_open_must_be_positive_and_finite(kind, value):
    market = Market()
    market.rows[kind][DAYS[1]]["o"] = value
    with pytest.raises(PlanningRefused) as error:
        market.stock()
    assert error.value.reason == "ALPACA_DATA_INVALID_RESPONSE"


def test_adjustment_check_uses_the_relevant_session():
    market = Market()
    market.rows["split"][DAYS[2]]["o"] = Decimal(12)
    stock = market.stock()
    # The adapters validate an older opening if their own book requires it.
    with pytest.raises(PlanningRefused) as error:
        rc1_prices.check_opening(*stock.opens[DAYS[2]], stock.bars[2])
    assert error.value.reason == "RC1_PRICE_BASIS_CONFLICT"
    market.rows["split"][DAYS[-1]]["o"] = Decimal(12)
    with pytest.raises(PlanningRefused) as error:
        market.stock()
    assert error.value.reason == "RC1_PRICE_BASIS_CONFLICT"
