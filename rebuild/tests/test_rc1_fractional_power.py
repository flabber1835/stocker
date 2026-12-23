"""Bound account evidence only. No order transport is available."""

from datetime import date
from decimal import Decimal as D, localcontext
from unittest.mock import Mock, call
from uuid import UUID

import pytest

from stocker_batch import paper_buy, rc1_fractional_power as power
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked


DAY = date(2026, 12, 16)


def broker(**changes):
    client = PaperClient("test", "test", UUID(int=7))
    data = dict(id=str(client.account_id), currency="USD", status="ACTIVE", cash="100",
                buying_power="100", multiplier="1", trading_blocked=False, account_blocked=False, trade_suspended_by_user=False,
                last_equity="2000") | changes

    def response(path, *, allow_missing=False):
        if path == "/v2/account":
            return data
        assert path == "/v2/orders:by_client_order_id?client_order_id=known" and allow_missing

    client.request = Mock(side_effect=response)
    return client


def test_equity_precision_does_not_change_purchase_checks():
    value = "99999999999.999999999999999999"
    client = broker(last_equity=value)
    assert power.read(client, D(value), D(100)) == 100
    with pytest.raises(PaperReadBlocked, match="RC1_EQUITY_DISCREPANCY"):
        power.read(client, D("99999999999.999999999999999998"), D(100))
    with localcontext() as ctx:
        ctx.prec = 5
        assert power.read(broker(last_equity=value + "00"), D(value), D(100)) == 100


@pytest.mark.parametrize("invalid", [
    "0", "-1", "NaN", "Infinity", "100000000000", "1.0000000000000000001",
    "12345678901.1234567890123456789", "1.000000000000000000000000000001", 100, 1.5, None,
])
def test_invalid_closing_equity_is_blocked(invalid):
    with pytest.raises(PaperReadBlocked, match="RC1_BROKER_EVIDENCE_INVALID"):
        power.read(broker(last_equity=invalid), D(100), D(100))


@pytest.mark.parametrize("available", ["99", "100", "101"])
def test_preserves_native_power_for_group_allocation(available):
    client = broker(buying_power=available)
    assert power.read(client, D(2000), D(100)) == D(available)
    client.request.assert_called_once_with("/v2/account")


@pytest.mark.parametrize("changes", [
    {"id": str(UUID(int=8))}, {"currency": "EUR"}, {"trading_blocked": True}, {"account_blocked": True},
    {"status": "INACTIVE"}, {"last_equity": "1999"}, {"multiplier": "2"}, {"multiplier": 1},
    {"buying_power": "98.999999999"}, {"buying_power": "101.000000001"}, {"buying_power": None},
    {"buying_power": "NaN"}, {"cash": "99.99"}, {"cash": "0", "buying_power": "-0.01"},
    {"cash": "-0.01", "buying_power": "0"},
])
def test_binds_account_and_requires_posted_cash_and_one_times_power(changes):
    expected = D(changes["cash"]) if changes.get("cash") in ("0", "-0.01") else D(100)
    with pytest.raises(PaperReadBlocked):
        power.read(broker(**changes), D(2000), expected)


def execute(monkeypatch, client, *, cash="100", limit=None, principal="99", fractional=True, prior=None):
    intent = dict(plan_request_id="plan", client_order_id="known", security_id="BIL",
                  asset_id=str(UUID(int=9)), starting_shares="1", notional=principal)
    db = Mock()
    stored = ("known", "BIL", D(principal), intent | prior) if prior else None
    db.execute.return_value.fetchone.return_value = stored
    monkeypatch.setattr(paper_buy.disputes, "paper_held", lambda *args: False)
    monkeypatch.setattr(paper_buy, "prepare_submission", Mock(side_effect=AssertionError))
    monkeypatch.setattr(paper_buy, "check_new_order", Mock(side_effect=PaperReadBlocked("PASSED_POWER_CHECK")))
    result = paper_buy.execute_planned_buy(
        db, client, DAY, intent, Mock(), bind_account=False, submission_deadline=None, prior_equity=D(2000),
        expected_cash=D(cash), cash_limit=D(limit) if limit is not None else None, fractional=fractional)
    paper_buy.prepare_submission.assert_not_called()
    return result["reason"]


@pytest.mark.parametrize("cash,buying_power,limit,principal,expected", [
    ("100", "100", None, "99", "PASSED_POWER_CHECK"),
    ("100", "99.999", None, "99", "INSUFFICIENT_CASH"),
    ("99.999", "100", None, "99", "INSUFFICIENT_CASH"),
    ("100", "100", "99.999", "99", "INSUFFICIENT_CASH"),
    ("100", "100", "100", "99", "PASSED_POWER_CHECK"),
    ("2", "2", None, "1", "PASSED_POWER_CHECK"),
    ("2", "2", None, ".99", "INSUFFICIENT_CASH"),
    ("100", "100", None, "1.001", "INSUFFICIENT_CASH"),
])
def test_held_bill_rechecks_principal_and_headroom(monkeypatch, cash, buying_power, limit, principal, expected):
    client = broker(cash=cash, buying_power=buying_power)
    with localcontext() as ctx:
        ctx.prec = 3
        assert execute(monkeypatch, client, cash=cash, limit=limit, principal=principal) == expected
    assert client.request.call_args_list.count(call("/v2/account")) == 1


def test_recheck_on_new_submission_only(monkeypatch):
    client = broker(multiplier="2")
    assert power.read(broker(), D(2000), D(100)) == 100
    assert execute(monkeypatch, client) == "RC1_BUYING_POWER_INVALID"
    assert execute(monkeypatch, client, principal="100", fractional=False) == "PASSED_POWER_CHECK"
    client.request.reset_mock()
    assert execute(monkeypatch, client, prior=dict(status="unknown")) == "PAPER_ORDER_NOT_FOUND"
    assert client.request.call_args_list == [
        call("/v2/account"), call("/v2/orders:by_client_order_id?client_order_id=known", allow_missing=True)]
