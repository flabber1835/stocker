"""Historical SIP page failures cannot turn into retained price gaps."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import alpaca_data, rc1_formation_inputs
from stocker_batch.planning import PlanningRefused


DAY = date(2026, 12, 9)
CLOSE = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
BAR = dict(t="2026-12-09T00:00:00-05:00", o=Decimal(3), c=Decimal(3), v=Decimal(2))


def read(market):
    return market.historical_rows({"ABC", "XYZ", "GAP"}, [DAY], "raw", CLOSE)


@pytest.mark.parametrize("change", [
    {"error": "partial"}, {"errors": ["unavailable"]}, {"next_page_token": ""},
    {"next_page_token": " "}, {"next_page_token": "more"}, {"bars": {"ABC": [BAR]}},
])
def test_invalid_later_page_cannot_be_frozen_as_missing_quotes(tmp_path, change):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    first = dict(bars={"ABC": [BAR]}, next_page_token="more")
    last = dict(bars={"XYZ": [BAR]}, next_page_token=None)
    source = Mock()
    source._get_json.side_effect = [first, last | change, last]
    with pytest.raises(PlanningRefused):
        read(rc1_formation_inputs.Bars(tmp_path, DAY, source))
    assert len(list(quotes.iterdir())) == 1
    expected = {"ABC": {DAY: BAR}, "XYZ": {DAY: BAR}, "GAP": {}}
    assert read(rc1_formation_inputs.Bars(tmp_path, DAY, source)) == expected
    assert source._get_json.call_count == 3
    assert read(rc1_formation_inputs.Bars(tmp_path, DAY, None)) == expected


def test_error_page_cannot_satisfy_daily_or_historical_requests():
    market = alpaca_data.MarketData.__new__(alpaca_data.MarketData)
    market._bars = {}
    market._get_json = Mock(return_value=dict(error="partial", bars={"ABC": [BAR]}, next_page_token=None))
    with pytest.raises(PlanningRefused):
        read(market)
    with pytest.raises(PlanningRefused):
        market.daily_rows({"ABC"}, DAY, "raw", CLOSE)
    assert not any(market._bars.values())
