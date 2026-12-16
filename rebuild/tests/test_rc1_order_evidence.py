from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import paper_orders, rc1_reconcile
from stocker_batch.alpaca_paper import PaperReadBlocked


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
