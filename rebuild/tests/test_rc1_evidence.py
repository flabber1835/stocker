from datetime import date
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import rc1_evidence as ev
from stocker_batch.figi import Identity
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.rc1_history import Boundary
from test_rc1_history import DAYS, sample


ASSET = Identity(asset_id=UUID(int=1), ticker="ABC", exchange="NASDAQ")
EX = date(2026, 4, 17)


def contract():
    equity = dict(asset_id=str(ASSET.asset_id), type="equity", amount="100", symbol="ABC")
    return dict(id=str(UUID(int=2)), symbol="ABC260417C00015000", underlying_symbol="ABC",
                underlying_asset_id=equity["asset_id"], root_symbol="ABC", size="100", strike_price="15",
                expiration_date=str(EX), close_price="1.25", close_price_date=str(EX),
                deliverables=[equity], type="call", status="inactive")


def test_month_and_early_cutoff():
    cal = closing_calendar(EX)
    assert ev.monthly_expiry(cal, date(2026, 4, 20)) == EX
    assert ev.monthly_expiry(cal, date(2026, 4, 16)) == date(2026, 3, 20)


def test_expired_record_links_underlying_and_deliverable():
    row = contract()
    read = lambda *rows: ev.contract_ids(rows, EX, {"ABC": ASSET})
    assert read(row) == ({"ABC"}, set())
    for change in (dict(close_price_date=None), dict(close_price="0"), dict(size="10"),
                   dict(deliverables=[]), dict(root_symbol="XYZ")):
        assert not read(row | change)[0]
    for change in (dict(expiration_date="2026-04-16"), dict(status="active"),
                   dict(symbol="ABC260417C00015001"), dict(strike_price=None)):
        with pytest.raises(PlanningRefused):
            read(row | change)
    with pytest.raises(PlanningRefused):
        read(row, row)
    for change in (dict(underlying_asset_id=str(UUID(int=5))), dict(underlying_symbol="NEW"),
                   dict(deliverables=[row["deliverables"][0] | dict(amount="5")])):
        bad = dict(row, id=str(UUID(int=4))) | change
        assert read(row, bad) == (set(), {"ABC"})


def test_dividend_requires_unique_dated_identifier_and_current_match():
    record = dict(cusip="111111118", symbol="ABC", ex_date=str(DAYS[0]))
    read = lambda *rows: ev.dividend_ids(rows, DAYS, DAYS[2])
    assert read(record) == ({"ABC": (record["cusip"], DAYS[0])}, set())
    assert not read(dict(record, ex_date=str(DAYS[-1])))[0]
    assert not read(dict(record, cusip="111111110"))[0]
    assert not read(record, dict(record, symbol="NEW"))[0]
    assert not read(record, dict(record, cusip="222222226"))[0]
    stock = dict(id=str(ASSET.asset_id), symbol="ABC", exchange="NASDAQ", status="active", **{"class": "us_equity"})
    assert ev.matches(stock, ASSET, record["cusip"])
    for missing in stock:
        assert not ev.matches({k: v for k, v in stock.items() if k != missing}, ASSET, record["cusip"])
    for change in (dict(id="different"), dict(symbol="NEW"), dict(exchange="NYSE"),
                   dict(status="inactive"), dict(cusip="different"), dict(error=None), dict(errors=[])):
        assert not ev.matches(stock | change, ASSET, record["cusip"])


def test_auction_and_price_history_are_both_required():
    rows = [dict(d=str(d), c=[dict(c="M", x="Q", t=f"{d}T21:00:00Z", p=10)]) for d in DAYS]
    assert ev.auctions(rows, ASSET, DAYS)
    assert not ev.auctions(rows[1:], ASSET, DAYS)
    for change in (dict(x="N"), dict(c="6"), dict(p=0), dict(t=f"{DAYS[1]}T21:00:00Z")):
        head = dict(rows[0], c=[rows[0]["c"][0] | change])
        assert not ev.auctions([head] + rows[1:], ASSET, DAYS)
    with pytest.raises(PlanningRefused):
        ev.auctions(rows + rows[:1], ASSET, DAYS)

    def check(prices, index=None):
        source = SimpleNamespace(sessions=DAYS, equities={"ABC": sample(*prices)})
        return ev.continuous(ASSET, DAYS[0], source, index or {})

    assert check([10] * 5)
    assert not check([10, 10, None, 10, 10])
    assert not check([10, 10, 20, 20, 20])
    assert check([10, 10, 20, 20, 20], {"ABC": (Boundary(DAYS[2], 2.),)})
    assert not check([10] * 5, {"ABC": (Boundary(DAYS[2]),)})
