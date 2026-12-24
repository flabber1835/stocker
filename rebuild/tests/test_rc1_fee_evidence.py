"""Verify the narrow delayed fee exception before any approval is possible."""

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from stocker_batch import paper_morning, rc1_budget, rc1_fees, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked

DAY = date(2026, 1, 6)


def row(**changes):
    return dict(dict(activity_type="FEE", activity_sub_type="CAT", status="executed", currency="USD",
                     date="2026-01-05", created_at="2026-01-06T02:00:00Z", net_amount="-0.01", id="charge"),
                **changes)


@pytest.mark.parametrize("invalid", [
    dict(activity_sub_type="OTHER"), dict(activity_type="DIV"), dict(currency="EUR"), dict(status="pending"),
    dict(created_at="2026-01-05T23:00:00Z"), dict(created_at="2026-01-06T23:00:00Z"),
    dict(created_at="2026-01-06T02:00:00"), dict(created_at=None), dict(date="2026-01-06"),
    dict(id=" "), dict(net_amount="0.01"), dict(net_amount="-0.001"), dict(net_amount="-0.00"),
    dict(net_amount=-0.01), dict(net_amount="-Infinity"),
])
def test_delayed_charge_fields(monkeypatch, invalid):
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 1, 6, 14, tzinfo=timezone.utc))
    assert rc1_fees.parse(DAY, row()).trade == date(2026, 1, 5)
    with pytest.raises(PaperReadBlocked):
        rc1_fees.parse(DAY, row(**invalid))


def test_date_and_unique_subtype_are_required(monkeypatch):
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 1, 6, 14, tzinfo=timezone.utc))
    fees = rc1_fees.read(DAY, v3_broker.capture(DAY, [row(), row(id="other")]))
    with pytest.raises(PaperReadBlocked):
        rc1_fees.total(fees, date(2026, 1, 5), DAY)
    with pytest.raises(PaperReadBlocked):
        rc1_fees.total(fees[:1], date(2026, 1, 2), DAY)


@pytest.mark.parametrize("fractional", [False, True])
def test_fee_verification_reserved_before_order(fractional):
    budget = rc1_budget.OpeningBudget()
    budget.calls = rc1_budget.LIMIT - (15 if fractional else 13)
    check = (lambda: budget.before_fractional_buy(float("inf"))) if fractional else (
        lambda: budget.check(SimpleNamespace(exits=[], buys=["A"]), float("inf")))
    check()
    budget.history_reads = 1
    with pytest.raises(PaperReadBlocked, match="BUDGET_EXHAUSTED"):
        check()
