from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import paper_buy, paper_orders, paper_sell, rc1_reconcile
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked


ASSET = str(UUID(int=1))
OTHER = str(UUID(int=2))


@pytest.mark.parametrize("time", ["09:29:59", "09:45:00", "09:45:20"])
def test_broker_clock_can_veto_new_leg(time):
    client = Mock()
    client.request.side_effect = responses(time)
    with pytest.raises(PaperReadBlocked, match="PAPER_MARKET_WINDOW_ELAPSED"):
        paper_orders.check_market_and_asset(client, date(2026, 12, 16), "ABC", ASSET)
    assert client.request.call_count == 1


def responses(time):
    return [dict(timestamp=f"2026-12-16T{time}-05:00", is_open=True,
                 next_close="2026-12-16T16:00:00-05:00"),
            {"class": "us_equity", "status": "active", "id": ASSET, "symbol": "ABC",
             "fractionable": True, "tradable": True}]


def test_broker_remaining_seconds_cap_deadline(monkeypatch):
    client = Mock()
    client.request.side_effect = responses("09:44:58")
    monkeypatch.setattr(paper_orders, "monotonic", lambda: 100)
    assert paper_orders.check_market_and_asset(client, date(2026, 12, 16), "ABC", ASSET) == 102


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_provider_identity_cannot_be_replaced_by_expected_id(side):
    pending = dict(client_order_id="order", security_id="ABC", asset_id=ASSET)
    raw = dict(id=UUID(int=3), client_order_id="order", side=side, symbol="ABC", status="filled",
               type="market", time_in_force="day", filled_qty="1", filled_avg_price="20")
    for fields in ({}, dict(asset_id=ASSET)):
        assert paper_orders.MarketOrder(**raw, **fields).matches(pending, side)
    for value in (OTHER, None):
        assert not paper_orders.MarketOrder(**raw, asset_id=value).matches(pending, side)


def test_conflicting_fill_id_on_complete_sale():
    leg = dict(symbol="ABC", starting_shares="1", shares="1", retain="0", asset_id=ASSET)
    receipt = dict(shares="1", remaining_shares="0", filled_shares="1", fill_price="20", asset_id=ASSET)
    row = dict(side="sell", symbol="ABC", qty="1", price="20", asset_id=OTHER)
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, receipt, [row], {"ABC": Decimal(1)})


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_authorization_consumes_broker_deadline(monkeypatch, side):
    client = Mock()
    clock = Mock(return_value=100)
    monkeypatch.setattr(paper_orders, "monotonic", clock)

    def authorize():
        clock.return_value = 101

    guarded = paper_orders.GuardedClient(client, authorize)
    pending = dict(status="unknown", client_order_id="test", security_id="A", shares="1", notional="10")
    settle = paper_buy.settle if side == "buy" else paper_sell.settle
    assert settle(None, guarded, pending, deadline=101) == dict(pending, reason="PAPER_MARKET_WINDOW_ELAPSED")
    client.request.assert_not_called()
    assert clock.return_value == 101


@pytest.mark.parametrize("held", [None, OTHER])
def test_position_check_uses_identity_even_when_directory_matches(held):
    client = PaperClient("test", "test", UUID(int=3))
    row = dict(symbol="ABC", side="long", qty="2")
    if held:
        row["asset_id"] = held
    client.request = Mock(side_effect=[*responses("09:32:00"), [row], [row]])
    with pytest.raises(PaperReadBlocked, match="ASSET_ID_MISMATCH"):
        paper_buy.check_new_order(client, Mock(cash=Decimal(100), trading_blocked=False, account_blocked=False),
                                  date(2026, 12, 16), "ABC", Decimal(10), starting="2", asset_id=ASSET)
    with pytest.raises(PaperReadBlocked, match="ASSET_ID_MISMATCH"):
        paper_sell.position_shares(client, "ABC", ASSET)


@pytest.mark.parametrize("duplicate", [False, True])
def test_approved_asset_under_another_ticker_is_never_absent(duplicate):
    client = PaperClient("test", "test", UUID(int=3))
    rows = [dict(symbol="OLD", side="long", qty="2", asset_id=ASSET)]
    if duplicate:
        rows.append(dict(rows[0], symbol="ABC"))
    client.request = Mock(side_effect=[*responses("09:32:00"), rows, rows])
    with pytest.raises(PaperReadBlocked, match="ASSET_ID_MISMATCH"):
        paper_buy.check_new_order(client, Mock(cash=Decimal(100), trading_blocked=False, account_blocked=False),
                                  date(2026, 12, 16), "ABC", Decimal(10),
                                  starting="2" if duplicate else "0", asset_id=ASSET)
    with pytest.raises(PaperReadBlocked, match="ASSET_ID_MISMATCH"):
        paper_sell.position_shares(client, "ABC", ASSET)


@pytest.mark.parametrize("conflict", ["price", "timestamp"])
def test_lookup_cannot_rewrite_recorded_fill(conflict):
    stamp = "2026-12-16T09:32:00-05:00"
    pending = dict(status="unknown", client_order_id="order", security_id="ABC", filled_shares="1",
                   fill_price="20", shares="1", target_session="2026-12-16")
    report = dict(id=UUID(int=3), client_order_id="order", side="sell", symbol="ABC", status="filled",
                  type="market", time_in_force="day", qty="1", filled_qty="1", filled_avg_price="20", filled_at=stamp)
    if conflict == "price":
        report["filled_avg_price"] = "19.99"
    else:
        pending["filled_at"] = stamp
        report["filled_at"] = "2026-12-16T09:32:05-05:00"
    db = Mock()
    result = paper_sell.reconcile(db, Mock(), pending, report)
    assert result == dict(pending, reason="PAPER_ORDER_EVIDENCE_MISMATCH")
    db.execute.assert_not_called()
