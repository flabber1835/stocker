"""Only an unambiguous stock distribution can be submitted for re-screening."""

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_prior_distribution as late
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused


PRIOR = date(2024, 4, 3)
DAY = date(2024, 4, 4)
BASE = dict(symbol="FUND", cusip="037833100", ex_date=str(PRIOR), record_date="2024-03-20")
CASH = BASE | dict(id=str(UUID(int=71)), rate=Decimal("2.50"), due_bill_off_date=str(PRIOR),
                   payable_date=str(DAY), process_date=str(DAY))
STOCK = BASE | dict(id=str(UUID(int=72)), rate=Decimal("1.25"), additional_rate=Decimal(".25"),
                    payable_date="2024-04-02", process_date="2024-04-02")


def check(stock=STOCK, *, before=CASH, current=CASH, earlier=None, extra=None):
    previous = {"cash_dividends": [before] if before else []} | (earlier or {})
    revised = {"stock_dividends": [stock], "cash_dividends": [current] if current else []} | (extra or {})
    late._terms(stock, rc1_actions.Capture(*action_window(PRIOR, PRIOR), previous),
                rc1_actions.Capture(*action_window(DAY, DAY), revised), PRIOR)


def test_record_date_update_preserves_companion_economics():
    check()
    check(current=CASH | dict(record_date=str(PRIOR)))


@pytest.mark.parametrize("change", [
    dict(rate=Decimal("1.25000000000000000000000000001")),
    dict(rate=Decimal("1"), additional_rate=Decimal("1e-90000")),
    dict(rate=Decimal("0.8"), additional_rate=Decimal("-0.2")),
    dict(rate=True), dict(new_symbol="OTHER"), dict(cusip="594918104"), dict(cusip="037833101"),
    dict(id=CASH["id"]), dict(ex_date=str(DAY)), dict(record_date="2024-03-19"),
    dict(process_date="2024-03-26"), dict(payable_date="2024-03-01"),
])
def test_rejects_ambiguous_stock_terms(change):
    with pytest.raises(PlanningRefused):
        check(STOCK | change)


@pytest.mark.parametrize("changes", [
    dict(before=None, current=None), dict(before=None), dict(current=None),
    dict(current=CASH | dict(rate=3)), dict(current=CASH | dict(id=str(UUID(int=81)))),
    dict(current=CASH | dict(record_date="2024-03-25")),
    dict(earlier={"stock_dividends": [STOCK]}),
    dict(earlier={"stock_dividends": [STOCK | dict(symbol="OTHER", cusip="594918104")]}),
    dict(extra={"reorganizations": [dict(id=str(UUID(int=91)), symbol="OTHER",
                                         stock_movements=[dict(cusip=STOCK["cusip"])])]}),
])
def test_rejects_missing_or_conflicting_receipts(changes):
    with pytest.raises(PlanningRefused):
        check(**changes)
