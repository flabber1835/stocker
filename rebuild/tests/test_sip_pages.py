"""Historical SIP page failures cannot turn into retained price gaps."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from stocker_batch import alpaca_data, rc1_formation_inputs, rc1_reference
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


def auction_history(root, source):
    reader = rc1_reference.Reader(root, DAY, source, None)
    assets = {name: Mock(exchange="NYSE") for name in ("ABC", "XYZ", "GAP")}
    return rc1_reference.confirmed(reader, (DAY,), assets, dict.fromkeys(assets, DAY), CLOSE)


PRINT = dict(d=str(DAY), c=[dict(x="N", c="M", p=Decimal(3), t=CLOSE.isoformat())])


@pytest.mark.parametrize("invalid", [
    dict(error="partial"), dict(errors=["partial"]), dict(next_page_token=""),
    dict(next_page_token=" "), dict(next_page_token=7), dict(next_page_token="more"),
    dict(auctions={"ABC": [PRINT]}), dict(auctions={"OTHER": [PRINT]}),
    dict(auctions={"XYZ": [dict(d="invalid")]}), dict(auctions={"XYZ": [PRINT, PRINT]}),
    dict(auctions={}, next_page_token="another"),
])
def test_auction_retry_reuses_only_valid_pages(tmp_path, invalid):
    first = dict(auctions={"ABC": [PRINT]}, next_page_token="more")
    last = dict(auctions={"XYZ": [PRINT]}, next_page_token=None)
    source = Mock()
    source._get_json.side_effect = [first, last | invalid, last]
    with pytest.raises(PlanningRefused):
        auction_history(tmp_path, source)
    assert len(list(tmp_path.iterdir())) == 1
    assert auction_history(tmp_path, source) == {"ABC": DAY, "XYZ": DAY}
    assert source._get_json.call_count == 3
    assert auction_history(tmp_path, None) == {"ABC": DAY, "XYZ": DAY}


@pytest.mark.parametrize("metadata", [
    {}, dict(next_page_token=""), dict(next_page_token=None, error="partial"),
    dict(next_page_token=None, errors=["partial"]),
])
def test_reference_pager_refuses_invalid_contract_pages_on_download_and_replay(tmp_path, metadata):
    source = Mock()
    source._get_json.return_value = dict(option_contracts=[{}], **metadata)
    args = ("origin", "/v2/options/contracts", {})
    reader = rc1_reference.Reader(tmp_path, DAY, source, None)
    with pytest.raises(PlanningRefused):
        list(reader.pages(*args, "option_contracts", list))
    assert not list(tmp_path.iterdir())

    # A checksum alone cannot establish that an older retained response was valid.
    reader.read(*args)
    offline = rc1_reference.Reader(tmp_path, DAY, None, None)
    with pytest.raises(PlanningRefused):
        list(offline.pages(*args, "option_contracts", list))
