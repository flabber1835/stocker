"""Synthetic Alpaca Trading API v2 contract. No network or account."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import UUID

import pytest

from aegis_ira import broker, guard_journal as journal, inventory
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
    order = broker.decode(LEG, canonical_json(row))
    assert order.instant is None and order.offset_ns == 0 and "offset_ns" not in order.model_dump()
    report = order.receipt(LEG)
    assert report.outcome == "canceled" and report.quantity is None and report.fee is None
    with pytest.raises(ValueError):
        order.model_copy(update={"offset_ns": -1}).receipt(LEG)
    with pytest.raises(ValueError):
        broker.decode(LEG, canonical_json(WIRE), fees={UUID(WIRE["id"]): D("0.01")})


def _activity(stamp):
    row = dict(id="trade::1", activity_type="FILL", order_id=WIRE["id"], asset_id=str(LEG.asset),
               symbol=LEG.symbol, side="buy", type="fill", qty=WIRE["filled_qty"], cum_qty=WIRE["filled_qty"],
               leaves_qty="0", price=WIRE["filled_avg_price"], transaction_time=stamp)
    return inventory._activity(row, LEG.account, SimpleNamespace(received=datetime(2027, 1, 2, tzinfo=UTC)))


@pytest.mark.parametrize(("stamp", "ceiling", "offset"), [
    ("2026-12-31T14:35:00Z", NOW, 0),
    ("2026-12-31T14:35:00.123456000+00:00", NOW.replace(microsecond=123456), 0),
    ("2026-12-31T14:35:00.1234567Z", NOW.replace(microsecond=123457), -300),
    ("2026-12-31T14:35:00.12345678Z", NOW.replace(microsecond=123457), -220),
    ("2026-12-31T14:35:00.123456789Z", NOW.replace(microsecond=123457), -211),
    ("2026-12-31T23:59:59.999999999Z", datetime(2027, 1, 1, tzinfo=UTC), -1),
    ("2027-01-01T00:00:00.000000001+00:00", datetime(2027, 1, 1, microsecond=1, tzinfo=UTC), -999),
])
def test_order_and_activity_preserve_same_exact_fill_time(stamp, ceiling, offset):
    order = broker.decode(LEG, canonical_json(dict(WIRE, filled_at=stamp)))
    fill = _activity(stamp)
    assert order.filled == fill.executed == order.receipt(LEG).filled == ceiling
    assert order.instant == fill.instant == (ceiling, offset)
    for record in (order, fill):
        assert record.offset_ns == offset
        assert ("offset_ns" in record.model_dump()) is bool(offset)
        assert type(record).model_validate_json(record.model_dump_json()).instant == record.instant


def test_adjacent_nanoseconds_do_not_collapse_or_match_a_microsecond_supplement():
    stamp = "2026-12-31T14:35:00.000000001Z"
    raw = canonical_json(dict(WIRE, filled_at=stamp))
    order = broker.decode(LEG, raw)
    fill = _activity("2026-12-31T14:35:00.000000002Z")
    assert order.filled == fill.executed and order.instant < fill.instant
    pending = canonical_json(dict(WIRE, filled_at=None))
    assert broker.decode(LEG, pending, timestamps={order.broker: fill.instant}).instant == fill.instant
    assert broker.decode(LEG, raw, timestamps={order.broker: order.instant}) == order
    for other in (NOW, NOW.replace(microsecond=1), fill.instant, (NOW, True), (NOW, -1000)):
        with pytest.raises(broker.Malformed):
            broker.decode(LEG, raw, timestamps={order.broker: other})
    for malformed in ((NOW, True), (NOW, -1000), (NOW, 1), (None, 0), (NOW,), [NOW, 0]):
        with pytest.raises(broker.Malformed):
            broker.decode(LEG, pending, timestamps={order.broker: malformed})
    assert broker.decode(LEG, canonical_json(WIRE), timestamps={order.broker: NOW}).instant == (NOW, 0)


@pytest.mark.parametrize("stamp", ["2026-12-31T14:35:00.1234567890Z", "2026-12-31T14:35:00.1",
                                    "2026-12-31T14:35:00.1+01:00", "2026-12-31T14:35:60Z",
                                    "9999-12-31T23:59:59.999999999Z"])
def test_order_and_activity_reject_invalid_fill_times(stamp):
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(dict(WIRE, filled_at=stamp)))
    with pytest.raises(ValueError):
        _activity(stamp)


@pytest.mark.parametrize("offset", [-1000, 1, False])
def test_reject_noncanonical_archived_offsets(offset):
    for record in (broker.decode(LEG, canonical_json(WIRE)), _activity(WIRE["filled_at"])):
        with pytest.raises(ValueError):
            type(record).model_validate(record.model_dump() | {"offset_ns": offset})
