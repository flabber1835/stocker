"""Synthetic Alpaca Trading API v2 contract. No network or account."""

from dataclasses import replace
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira import broker, guard_journal as journal
from aegis_ira.guard import fingerprint
from aegis_ira.guard_exercise import sample
from stocker_batch.postgres import canonical_json
import json


PLAN, _, NOW = sample("formation")
LEG = next(journal._intents(PLAN, fingerprint(PLAN), "buy"))
WIRE = dict(json.loads(broker.payload(LEG)), asset_class="us_equity", id=str(UUID(int=21)),
            asset_id=str(LEG.asset), status="filled", order_class="simple", filled_qty="54.99",
            filled_avg_price="100", filled_at=NOW.isoformat())


def test_fixed_identity_and_order_size():
    assert len(WIRE["client_order_id"]) == 48
    assert broker.client_id(LEG) == broker.client_id(replace(LEG, size=D("100"), request="f" * 64))
    assert broker.client_id(LEG) != broker.client_id(replace(LEG, account=UUID(int=900)))
    assert broker.decode(LEG, canonical_json(WIRE)).receipt(LEG).gross == LEG.size == D("5499")
    sell = json.loads(broker.payload(replace(LEG, side="sell", size=D(".001"))))
    assert sell["qty"] == "0.001000000" and "notional" not in sell
    assert "qty" not in WIRE and WIRE["notional"] == "5499.00"


@pytest.mark.parametrize("change", [
    {"id": "invalid"}, {"asset_id": str(UUID(int=777))}, {"symbol": "BBB"}, {"asset_class": "crypto"},
    {"client_order_id": "another"}, {"side": "sell"}, {"time_in_force": "gtc"}, {"qty": "0"},
    {"notional": "5499.01"}, {"extended_hours": True}, {"extended_hours": 0}, {"order_type": "limit"},
    {"legs": [{}]}, {"replaced_by": "child"}, {"order_class": "bracket"}, {"status": "replaced"},
    {"filled_at": "2026-12-31"}, {"filled_qty": 54.99}, {"filled_qty": "NaN"}, {"filled_qty": "54.9900000001"},
    {"filled_avg_price": "1e2"}, {"filled_avg_price": "99.99"}, {"status": "partially_filled"},
    {"filled_at": None, "status": "new"}, {"filled_qty": "0", "filled_avg_price": None, "filled_at": None},
])
def test_reject_wrong_order_or_ambiguous_amounts(change):
    with pytest.raises(ValueError, match="Unverified Roth order"):
        broker.decode(LEG, canonical_json({**WIRE, **change}))


def test_duplicate_json_keys_and_framing():
    raw = canonical_json(WIRE)
    for data in (b'{"type":"market",' + raw[1:], b" " * 65536 + raw, raw + b"[]",
                 b'{"unused":NaN,' + raw[1:], raw + b"\xff"):
        with pytest.raises(ValueError):
            broker.decode(LEG, data)
    for response in ((302, raw), (400, raw), (404, b'{"error": "ambiguous"}'), (500, b"")):
        adapter = broker.synthetic(LEG.account, lambda *args: response)
        with pytest.raises(ValueError):
            adapter._read(LEG, "GET")


def test_zero_fill_cancel_cannot_invent_position_or_fee():
    row = dict(WIRE, status="expired", filled_qty="0", filled_avg_price=None, filled_at=None)
    report = broker.decode(LEG, canonical_json(row)).receipt(LEG)
    assert report.outcome == "canceled" and report.quantity is None and report.fee is None
    with pytest.raises(ValueError):
        broker.decode(LEG, canonical_json(WIRE), fees={UUID(WIRE["id"]): D("0.01")})
