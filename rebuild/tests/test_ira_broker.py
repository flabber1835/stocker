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


@pytest.mark.parametrize("currency", [None, "EUR", "usd", "", 0])
def test_explicit_order_currency_must_be_usd(currency):
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(dict(WIRE, currency=currency)))


@pytest.mark.parametrize("change", [
    {"origin": "broker"}, {"origin": "external"}, {"position_intent": "buy_to_close"},
    {"position_intent": None}, {"unknown": None}, {"broker_reason": "liquidation"},
    {"source": "another"}, {"group_id": "other"}, {"id": str(LEG.asset)}, {"id": str(LEG.account)},
    {"updated_at": "invalid"}, {"expires_at": None}, {"expires_at": "2026-12-31T14:35:00"},
])
def test_unsupported_metadata_cannot_supply_a_receipt(change):
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(WIRE | change))


@pytest.mark.parametrize("field", ["updated_at", "expires_at"])
def test_exact_order_bounds_apply_to_supplied_and_reported_execution_times(field):
    at = "2026-12-31T14:35:00.000000002Z"
    before = "2026-12-31T14:35:00.000000001Z"
    row = dict(WIRE, position_intent="buy_to_open", origin="client", source=None, filled_at=at,
               created_at=at, submitted_at=before)
    seen = broker.decode(LEG, canonical_json(row | {field: at}))
    assert seen.instant == (NOW.replace(microsecond=1), -998)
    for reported, supplement in ((at, None), (None, {seen.broker: seen.instant})):
        fill = dict(row, filled_at=reported, created_at=None)
        with pytest.raises(broker.Malformed):
            broker.decode(LEG, canonical_json(fill | {field: before}), timestamps=supplement)
    for name in ("created_at", "submitted_at"):
        ack = dict(WIRE, origin=None, status="accepted", filled_at=None, filled_qty="0", filled_avg_price=None)
        with pytest.raises(broker.Malformed):
            broker.decode(LEG, canonical_json(ack | {name: at, field: before}))


def test_expiry_is_separate_from_the_later_expiration_report():
    at = NOW.isoformat()
    later = NOW.replace(microsecond=1).isoformat()
    row = dict(WIRE, status="expired", filled_at=None, filled_qty="0", filled_avg_price=None,
               created_at=at, updated_at=later, expired_at=later, expires_at=at)
    assert broker.decode(LEG, canonical_json(row)).terminal
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(dict(row, updated_at=at)))


@pytest.mark.parametrize("status,field", [
    ("canceled", "canceled_at"), ("expired", "expired_at"), ("rejected", "failed_at"),
])
def test_terminal_fields_cannot_substitute_for_execution(status, field):
    ack = dict(WIRE, status=status, currency="USD", filled_at=None, filled_qty="0",
               filled_avg_price=None, created_at=NOW.isoformat(), submitted_at=NOW.isoformat())
    row = dict(ack, canceled_at=None, expired_at=None, failed_at=None, replaced_at=None)
    actual = broker.decode(LEG, canonical_json(ack))
    assert actual == broker.decode(LEG, canonical_json(row))
    assert actual == broker.decode(LEG, canonical_json(row | {field: NOW.isoformat()}))
    for bad in ("", 0, False, "not-a-date", "2000-01-01T00:00:00Z"):
        with pytest.raises(broker.Malformed):
            broker.decode(LEG, canonical_json(row | {field: bad}))
    for wrong in ("new", "pending_cancel", "expired", "canceled", "rejected"):
        if status != wrong:
            with pytest.raises(broker.Malformed):
                broker.decode(LEG, canonical_json(dict(row, status=wrong) | {field: NOW.isoformat()}))


@pytest.mark.parametrize("status", ["expired", "canceled"])
def test_terminal_partial_has_independent_last_fill(status):
    row = dict(WIRE, status=status, filled_qty="1", filled_at=None)
    raw = canonical_json(row | {status + "_at": NOW.isoformat()})
    evidence = broker.decode(LEG, raw)
    assert evidence.terminal and evidence.receipt(LEG) is None
    assert broker.decode(LEG, raw, timestamps={evidence.broker: NOW}).receipt(LEG).outcome == "canceled"
    later = (NOW.replace(microsecond=1), -999)
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, raw, timestamps={evidence.broker: later})


@pytest.mark.parametrize("key", ["account_id", "order_id"])
@pytest.mark.parametrize("conflict", [None, "", str(UUID(int=777)), 21])
def test_optional_identity_must_match_even_on_an_unfilled_ack(key, conflict):
    ack = dict(WIRE, status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None,
               account_id=str(LEG.account), order_id=WIRE["id"])
    assert broker.decode(LEG, canonical_json(ack)).broker == UUID(WIRE["id"])
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(ack | {key: conflict}))


def test_absent_or_null_order_times_keep_the_original_image():
    old = broker.decode(LEG, canonical_json(WIRE))
    empty = broker.decode(LEG, canonical_json(dict(WIRE, created_at=None, submitted_at=None)))
    assert not old.order_times() and old == empty
    assert {"created_at", "submitted_at"}.isdisjoint(empty.model_dump())
    assert broker.Observation.model_validate_json(old.model_dump_json()) == old


def test_creation_and_submission_are_independent_and_keep_nanoseconds():
    row = dict(WIRE, created_at="2026-12-31T14:35:00.000000002Z", submitted_at=NOW.isoformat(),
               filled_at="2026-12-31T14:35:00.000000002+00:00")
    order = broker.decode(LEG, canonical_json(row))
    assert order.created_at == order.instant == (NOW.replace(microsecond=1), -998)
    assert order.submitted_at == (NOW, 0)
    assert order.order_times() == (order.created_at, order.submitted_at)
    assert broker.Observation.model_validate_json(order.model_dump_json()) == order


@pytest.mark.parametrize("key", ["created_at", "submitted_at"])
def test_one_order_time_binds_direct_and_supplemental_fills(key):
    stamp = "2026-12-31T14:35:00.000000002Z"
    raw = canonical_json(dict(WIRE, filled_at=None) | {key: stamp})
    order = broker.decode(LEG, raw)
    assert order.order_times() == ((NOW.replace(microsecond=1), -998),)
    assert order.receipt(LEG) is None
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, raw, timestamps={order.broker: (NOW.replace(microsecond=1), -999)})
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(dict(WIRE, filled_at="2026-12-31T14:35:00.000000001Z") | {key: stamp}))


@pytest.mark.parametrize("key", ["created_at", "submitted_at"])
@pytest.mark.parametrize("bad", ["", False, "2026-12-31T14:34:00", "2026-12-31T14:34:00.0000000001Z"])
def test_malformed_optional_order_times_are_not_missing(key, bad):
    with pytest.raises(broker.Malformed):
        broker.decode(LEG, canonical_json(WIRE | {key: bad}))


@pytest.mark.parametrize("bad", [(NOW.replace(tzinfo=None), 0), (NOW, -1000), (NOW, False)])
def test_noncanonical_stored_order_time_cannot_supply_a_receipt(bad):
    order = broker.decode(LEG, canonical_json(WIRE))
    with pytest.raises(ValueError):
        broker.Observation.model_validate(order.model_dump() | {"created_at": bad})
    with pytest.raises(ValueError):
        order.model_copy(update={"submitted_at": bad}).receipt(LEG)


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
