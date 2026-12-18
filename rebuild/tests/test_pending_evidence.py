"""The payment record is evidence. No cash is granted here."""

from datetime import date, timedelta
from decimal import Decimal as D
from fractions import Fraction as F
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import v3_pending as pending
from stocker_batch.planning import PlanningRefused

DAY = date(2025, 10, 8)
LISTING = SimpleNamespace(session=DAY, asset_id=UUID(int=4), ticker="X4", cusip="594918104")


def row(i=1, value="1.00"):
    return dict(id=str(UUID(int=i)), rate=D(value), symbol=LISTING.ticker, cusip=LISTING.cusip,
                special=False, ex_date=str(DAY), record_date=str(DAY), process_date=str(DAY),
                payable_date=str(DAY + timedelta(days=45)), **{"foreign": True})


def notice(*rows, scale=F(99, 100)):
    half = F(1, 1000000)
    return pending.notice("security", LISTING.asset_id, LISTING.cusip, LISTING.ticker, DAY, rows,
                          D("100"), (scale - half, scale + half), (1 - half, 1 + half), "a" * 64)


def test_sorted_terms_rebind_after_serialization():
    a, b = row(1, ".75"), row(2, ".25")
    observed = notice(b, a)
    restored = pending.Notice.model_validate_json(observed.model_dump_json())
    assert restored == observed == notice(a, b)
    assert restored.total() == 1 and restored.confirmed_price
    assert restored.digest() == observed.digest()
    assert len(restored.sources) == 2
    pending.match(restored, DAY, LISTING, [a, b])
    for changed in ([a], [b, b], [dict(a, rate=D(".750")), b], [a, dict(b, currency="USD")]):
        with pytest.raises(PlanningRefused):
            pending.match(restored, DAY, LISTING, changed)


def test_no_approval_from_duplicate_rounded_sources_or_net_rates():
    a, b = row(1, ".50"), row(2, ".49999999")
    assert not notice(a, b).confirmed_price
    assert not notice(row(value=".98")).confirmed_price
    assert not notice(row(value=".7"), dict(row(2, ".3"), **{"foreign": False})).confirmed_price
    assert notice(row()).confirmed_price
    with pytest.raises(PlanningRefused):
        notice(row(), scale=F(11, 10))


@pytest.mark.parametrize("change", [
    {"foreign": False}, {"special": True}, {"currency": "EUR"}, {"sub_type": "other"},
    {"rate": D(0)}, {"rate": D("NaN")}, {"rate": D("1e-99")}, {"rate": True},
    {"id": str(UUID(int=0))}, {"cusip": "037833100"}, {"record_date": None},
    {"symbol": "X5"}, {"ex_date": str(DAY - timedelta(days=1))},
    {"due_bill_on_date": str(DAY)}, {"declaration_date": str(DAY + timedelta(days=1))},
    {"payable_date": str(DAY - timedelta(days=1))}, {"additional_terms": 1},
])
def test_uncertain_entitlement_never_becomes_pending(change):
    with pytest.raises((PlanningRefused, ValueError)):
        notice({**row(), **change})


def test_no_double_source_or_empty_notice():
    for rows in ((), (row(), row()), (row(), row(1, "2"))):
        with pytest.raises(ValueError):
            notice(*rows)
