"""Historical SIP page failures cannot turn into retained price gaps."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import alpaca_data, alpaca_paper, rc1_formation_inputs, rc1_reference
from stocker_batch.planning import PlanningRefused


DAY = date(2026, 12, 9)
CLOSE = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
BAR = dict(t="2026-12-09T00:00:00-05:00", o=Decimal(3), c=Decimal(3), v=Decimal(2))


def read(market):
    return market.historical_rows({"ABC", "XYZ", "GAP"}, [DAY], "raw", CLOSE)


@pytest.mark.parametrize("change", [
    {"error": "partial"}, {"errors": ["unavailable"]}, {"next_page_token": ""},
    {"next_page_token": " "}, {"next_page_token": "more"}, {"bars": {"ABC": [BAR]}},
    *({"bars": {"XYZ": [dict(BAR, **change)]}} for change in (
        {"c": None}, {"c": Decimal(0)}, {"o": Decimal(-1)}, {"v": Decimal(-1)})),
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


@pytest.mark.parametrize("symbol, adjustment, field, value", [
    ("ABC", "raw", "c", "1.1234567891"), ("ABC", "raw", "o", "1.1234567891"),
    ("ABC", "split", "o", "1.1234567891"), ("BIL", "raw", "c", "1.1234567891"),
    ("ABC", "raw", "v", "1e400"), ("ABC", "split", "c", "1e400"),
    ("ABC", "split", "c", "1e-400"), ("SPY", "all", "c", "1e400"),
])
def test_page_must_fit_consuming_price_domain_before_freeze(tmp_path, symbol, adjustment, field, value):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    source = Mock()
    invalid = BAR | {field: Decimal(value)}
    # Signal closes keep their float precision without the opening-price decimal limit.
    valid = BAR if adjustment == "raw" else BAR | dict(c=Decimal("1.1234567891"))
    source._get_json.side_effect = [dict(bars={symbol: [bar]}, next_page_token=None) for bar in (invalid, valid)]

    def rows(provider):
        market = rc1_formation_inputs.Bars(tmp_path, DAY, provider)
        return market.historical_rows({symbol}, [DAY], adjustment, CLOSE)

    with pytest.raises(PlanningRefused):
        rows(source)
    assert not list(quotes.iterdir())
    assert rows(source) == rows(None) == {symbol: {DAY: valid}}
    assert source._get_json.call_count == 2


@pytest.mark.parametrize("seal", [None, "price-proof", "inputs.sha256", "formation.json"])
def test_bad_row_in_older_unfinished_capture_can_be_corrected_once_without_rewriting(tmp_path, seal):
    quotes = tmp_path / "quotes"
    quotes.mkdir()
    (tmp_path / "request.json").write_text("{}")
    source = Mock()
    source._get_json.return_value = dict(bars={"ABC": [dict(BAR, c=Decimal(0))]}, next_page_token=None)
    market = rc1_formation_inputs.Bars(tmp_path, DAY, source)
    # Emulate an older capture which validated only the page envelope.
    market._bar_page = lambda params, validate: market.reader.read(
        alpaca_data.DATA_ORIGIN, "/v2/stocks/bars", params, validate=validate)
    read(market)
    original, = quotes.iterdir()
    rejected = original.read_bytes()
    source._get_json.return_value = dict(bars={"ABC": [BAR]}, next_page_token=None)
    if seal:
        (tmp_path / seal).write_text("sealed")
        with pytest.raises(PlanningRefused):
            read(rc1_formation_inputs.Bars(tmp_path, DAY, source))
        assert source._get_json.call_count == 1
    else:
        assert read(rc1_formation_inputs.Bars(tmp_path, DAY, source))["ABC"][DAY] == BAR
        assert source._get_json.call_count == 2
        assert read(rc1_formation_inputs.Bars(tmp_path, DAY, None))["ABC"][DAY] == BAR
        corrected, = quotes.glob("corrected-*")
        corrected.write_bytes(b"bad")
        with pytest.raises(PlanningRefused):
            read(rc1_formation_inputs.Bars(tmp_path, DAY, source))
        assert source._get_json.call_count == 2
    assert original.read_bytes() == rejected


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


@pytest.mark.parametrize("bad", [None, {"id": "bad"}, {"status": "active"}, {"strike_price": "20"}])
def test_bad_or_duplicate_option_row_retries_only_the_bad_page(tmp_path, bad):
    from test_rc1_evidence import ASSET, EX, contract

    first = dict(option_contracts=[contract()], next_page_token="more")
    second = contract() | dict(id=str(UUID(int=3)))
    failed = contract() if bad is None else second | bad
    last = dict(option_contracts=[second | dict(underlying_symbol="OTHER")], next_page_token=None)
    source = Mock()
    source._get_json.side_effect = [first, last | dict(option_contracts=[failed]), last]

    def options(provider):
        reader = rc1_reference.Reader(tmp_path, DAY, provider, None)
        return rc1_reference.option_calls(reader, EX, {"ABC": ASSET})

    with pytest.raises(PlanningRefused):
        options(source)
    assert len(list(tmp_path.iterdir())) == 1
    assert options(source) == options(None) == (set(), {"ABC"})
    assert source._get_json.call_count == 3


@pytest.mark.parametrize("prefix", [[], [{"id": "bad"}]])
def test_frozen_option_conflict_never_downloads_a_replacement(tmp_path, prefix):
    from test_rc1_evidence import ASSET, EX, contract

    root = tmp_path / "contracts"
    root.mkdir()
    (tmp_path / "request.json").write_text("{}")
    source = Mock()
    source._get_json.side_effect = [dict(option_contracts=[contract()], next_page_token="more"),
                                    dict(option_contracts=[*prefix, contract()], next_page_token=None)]
    params = dict(status="inactive", expiration_date=str(EX), limit=1000, type="call", show_deliverables="true")
    reader = rc1_reference.Reader(root, DAY, source, None)
    list(reader.pages(alpaca_paper.PAPER_ORIGIN, "/v2/options/contracts", params, "option_contracts", list))
    fresh = Mock()
    fresh._get_json.return_value = dict(option_contracts=[contract() | dict(id=str(UUID(int=3)))],
                                        next_page_token=None)
    for provider in (fresh, None):
        with pytest.raises(PlanningRefused):
            rc1_reference.option_calls(rc1_reference.Reader(root, DAY, provider, None), EX, {"ABC": ASSET})
    fresh._get_json.assert_not_called()
    assert len(list(root.iterdir())) == 2
