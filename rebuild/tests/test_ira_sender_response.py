"""Offline response checks for the isolated sender candidate."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D, localcontext
import json
from uuid import UUID

import pytest

from aegis_ira import broker
from aegis_sender.response import decode
from stocker_batch.postgres import canonical_json
from test_ira_broker import LEG, NOW, WIRE


JSON = "application/json"
ACK = dict(WIRE, status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
PARTIAL = dict(WIRE, status="partially_filled", filled_qty="1.5")
EARLY = (NOW - timedelta(seconds=1)).isoformat()
LATER = (NOW + timedelta(seconds=1)).isoformat()


def _read(row, prior=None, **bounds):
    return decode(LEG, 200, JSON, canonical_json(row), prior=prior, **bounds)


def _deny(row, prior=None, **bounds):
    with pytest.raises(ValueError, match="^Unverified order response$") as exc:
        _read(row, prior, **bounds)
    assert exc.value.__context__ is exc.value.__cause__ is None


def test_fractional_order_observations_never_supply_fees_or_cash_receipts():
    purchase = _read(WIRE)
    assert purchase == broker.decode(LEG, canonical_json(WIRE), require_fee=True)
    assert purchase.quantity == D("54.99") and purchase.price == D(100)
    assert purchase.fee is purchase.daily is purchase.receipt(LEG) is None
    command = replace(LEG, side="sell", size=D("1.234567891"))
    row = dict(WIRE, **json.loads(broker.payload(command)))
    row.update(notional=None, position_intent="sell_to_close", origin="client", broker_reason=None,
               order_class="", order_id=row["id"], account_id=str(command.account),
               filled_qty=row["qty"], currency="USD", legs=None, order_type="market")
    sale = decode(command, 200, "Application/JSON; charset=UTF-8", canonical_json(row))
    assert sale.quantity == command.size and sale.instant == (NOW, 0)
    assert sale.fee is sale.daily is sale.receipt(command) is None
    with pytest.raises(ValueError):
        decode(command, 200, JSON, canonical_json(dict(row, position_intent="sell_to_open")))


@pytest.mark.parametrize("status,content_type,body", [
    (404, JSON, b"{}"), (404, JSON, canonical_json(WIRE)), (403, JSON, b"private response"),
    (422, JSON, canonical_json(WIRE)), (429, JSON, canonical_json(WIRE)), (503, JSON, canonical_json(WIRE)),
    (302, JSON, canonical_json(WIRE)), (201, JSON, canonical_json(WIRE)), (200.0, JSON, canonical_json(WIRE)),
    (200, "text/html", canonical_json(WIRE)), (200, "application/json; charset=utf-16", canonical_json(WIRE)),
    (200, "application/json\r\nX-Invalid: private", canonical_json(WIRE)), (200, None, canonical_json(WIRE)),
    (200, JSON, b""), (200, JSON, b" " * 65536 + canonical_json(WIRE)), (200, JSON, b"\xff"),
    (200, JSON, b'{"id":"private",' + canonical_json(WIRE)[1:]), (200, JSON, canonical_json(WIRE) + b"{}"),
    (200, JSON, b'{"message":"private"}'), (200, JSON, b'{"message":"private"'),
], ids=lambda value: "body" if type(value) is bytes else None)
def test_errors_and_ambiguous_bodies_disclose_no_diagnostics(status, content_type, body):
    with pytest.raises(ValueError) as exc:
        decode(LEG, status, content_type, body)
    assert type(exc.value) is ValueError and exc.value.args == ("Unverified order response",)
    assert exc.value.__context__ is exc.value.__cause__ is None


@pytest.mark.parametrize("change", [
    {"position_intent": "buy_to_close"}, {"position_intent": None}, {"origin": "broker"},
    {"origin": "partner"}, {"broker_reason": "liquidation"}, {"group_id": str(UUID(int=302))},
    {"group_role": "entry"}, {"ratio_qty": "1"}, {"hwm": "100"}, {"event_outcome": "yes"},
    {"account_id": None}, {"account_id": str(UUID(int=234))}, {"order_id": str(UUID(int=23))},
    {"id": str(LEG.account)}, {"id": str(LEG.asset)}, {"client_order_id": "other"},
    {"asset_id": str(UUID(int=9))}, {"symbol": "ZZZ"}, {"side": "sell"}, {"notional": "5499.01"},
    {"qty": "54.99"}, {"type": "limit"}, {"extended_hours": True}, {"time_in_force": "gtc"},
    {"order_class": "bracket"}, {"replaced_by": str(UUID(int=2))}, {"filled_at": None},
    {"status": "pending_review"}, {"status": "done_for_day"}, {"error": "private"}, {"fee": "0"},
])
def test_conflicting_or_unsupported_order_evidence_is_unusable(change):
    _deny(WIRE | change)


def test_order_timestamps_need_no_assumed_sequence_and_survive_lookup():
    ack = _read(dict(ACK, created_at=NOW.isoformat(), submitted_at=EARLY, updated_at=NOW.isoformat(),
                     expires_at="2026-12-31T21:00:00Z"))
    seen = _read(dict(WIRE, position_intent="buy_to_open", updated_at=LATER), ack)
    assert seen.order_times() == ack.order_times() == ((NOW, 0), (NOW - timedelta(seconds=1), 0))
    _deny(dict(WIRE, created_at=EARLY), ack)
    _deny(dict(WIRE, submitted_at=NOW.isoformat()), ack)
    _deny(dict(WIRE, filled_at=EARLY), ack)
    _deny(dict(ACK, status="rejected", failed_at=EARLY), ack)


@pytest.mark.parametrize("change", [
    {"updated_at": EARLY}, {"expires_at": EARLY}, {"updated_at": "not-a-time"},
    {"expires_at": "2026-12-31T21:00:00"}, {"created_at": "2026-12-31T14:00:00Z"},
    {"submitted_at": "2026-12-31T14:35:00.000000001Z"}, {"filled_at": "2027-01-04T14:35:00Z"},
    {"filled_at": "2026-12-31T14:35:00-05:00"}, {"failed_at": LATER},
])
def test_invalid_utc_or_lifecycle_chronology(change):
    _deny(WIRE | change)


def test_early_close_preserves_exact_nanosecond_boundary():
    command = replace(LEG, opening=date(2026, 11, 27))
    row = dict(WIRE, client_order_id=broker.client_id(command), filled_at="2026-11-27T18:00:00Z")
    assert decode(command, 200, JSON, canonical_json(row)).instant[1] == 0
    with pytest.raises(ValueError):
        decode(command, 200, JSON, canonical_json(dict(row, filled_at="2026-11-27T18:00:00.000000001Z")))


def test_cumulative_evidence_survives_partial_updates_and_missing_fill_time():
    first = _read(PARTIAL, _read(dict(ACK, status="new")))
    later = _read(dict(PARTIAL, filled_qty="2", filled_at=None), first)
    assert later.instant is None and later.last_known == later.first_fill_by == first.instant
    _deny(dict(WIRE, filled_at=EARLY), later)
    _deny(dict(WIRE, created_at=LATER, filled_at=LATER), later)
    final = _read(dict(WIRE, filled_at=LATER), later)
    assert final.terminal and final.first_fill_by == first.instant and final.receipt(LEG) is None
    _deny(dict(WIRE, filled_at=NOW.isoformat()), final)
    _deny(PARTIAL, final)


def test_cumulative_conflicts_and_other_order_ids_remain_unknown():
    accepted = _read(ACK)
    _deny(dict(ACK, id=str(UUID(int=22))), accepted)
    _deny(ACK, _read(dict(ACK, status="new")))
    first = _read(PARTIAL)
    _deny(dict(PARTIAL, filled_qty="1"), first)
    _deny(dict(PARTIAL, filled_avg_price="99"), first)
    _deny(dict(PARTIAL, filled_qty="3", filled_avg_price="50"), first)
    _deny(dict(PARTIAL, filled_at=LATER), first)
    _deny(WIRE, first.model_copy(update={"fee": D("0")}))
    _deny(WIRE, first.model_copy(update={"first_fill_by": (NOW + timedelta(seconds=1), 0)}))
    with localcontext() as ctx:
        ctx.prec = 2
        later = _read(dict(PARTIAL, filled_qty="3", filled_avg_price="50.000000000000000001"), first)
        assert later.quantity == D("3")


@pytest.mark.parametrize("status,key", [("canceled", "canceled_at"), ("expired", "expired_at"),
                                         ("rejected", "failed_at")])
def test_terminal_status_cannot_change_or_precede_execution(status, key):
    row = dict(ACK, status=status, created_at=EARLY, updated_at=LATER) | {key: NOW.isoformat()}
    prior = _read(row)
    assert prior.terminal and _read(row, prior) == prior
    _deny(WIRE, prior)
    _deny(dict(row, updated_at=EARLY))
    if status != "rejected":
        partial = _read(dict(PARTIAL, status=status) | {key: LATER}, _read(PARTIAL))
        assert partial.terminal and partial.quantity == D("1.5") and partial.receipt(LEG) is None
        _deny(dict(PARTIAL, status=status) | {key: EARLY})


@pytest.mark.parametrize("bounds", [
    dict(marked_at=NOW), dict(observed_at=NOW), dict(marked_at=NOW, observed_at=NOW - timedelta(microseconds=1)),
    dict(marked_at=NOW.replace(tzinfo=None), observed_at=NOW),
    dict(marked_at=NOW, observed_at=NOW.replace(tzinfo=None)),
])
def test_local_bounds_must_be_ordered_paired_utc_readings(bounds):
    _deny(ACK, **bounds)


@pytest.mark.parametrize("field,row", [
    ("created_at", ACK), ("submitted_at", ACK), ("filled_at", WIRE), ("updated_at", ACK),
    ("failed_at", dict(ACK, status="rejected")), ("expired_at", dict(ACK, status="expired")),
    ("canceled_at", dict(ACK, status="canceled")),
])
def test_broker_clock_tolerance_is_inclusive_for_every_actual_event(field, row):
    bounds = dict(marked_at=NOW, observed_at=NOW + timedelta(seconds=1))
    for stamp in ("14:34:58Z", "14:35:03Z"):
        observed = _read(row | {field: "2026-12-31T" + stamp}, **bounds)
        assert observed.acknowledged_by == bounds["observed_at"]
    for stamp in ("14:34:57.999999999Z", "14:35:03.000000001Z"):
        _deny(row | {field: "2026-12-31T" + stamp}, **bounds)
    # Scheduled expiration is not an actual lifecycle event.
    _read(dict(row, expires_at="2026-12-31T21:00:00Z"), **bounds)


@pytest.mark.parametrize("field", ["created_at", "submitted_at"])
def test_lookup_cannot_move_an_earlier_acknowledgement_bound(field):
    ack = _read(ACK, marked_at=NOW, observed_at=NOW)
    later = dict(marked_at=NOW, observed_at=NOW + timedelta(minutes=1))
    prior = _read(dict(ACK, status="new"), ack, **later)
    assert prior.acknowledged_by == NOW
    prior = broker.Observation.model_validate_json(prior.model_dump_json())
    wire = dict(WIRE, filled_at="2026-12-31T14:35:15Z")
    seen = _read(wire | {field: "2026-12-31T14:35:02Z"}, prior, **later)
    assert seen.acknowledged_by == NOW and seen.quantity_by == later["observed_at"]
    _deny(wire | {field: "2026-12-31T14:35:02.000000001Z"}, prior, **later)


def test_untimed_partial_retains_earliest_observation_across_lookup_and_quantity_change():
    partial = dict(PARTIAL, filled_at=None)
    initial = _read(partial, marked_at=NOW, observed_at=NOW)
    assert initial.instant is initial.last_known is initial.receipt(LEG) is None
    assert initial.acknowledged_by == initial.quantity_by == NOW
    assert initial.first_fill_by == (NOW + timedelta(seconds=2), 0)
    later = dict(marked_at=NOW, observed_at=NOW + timedelta(minutes=1))
    repeat = _read(partial, initial, **later)
    assert repeat == initial
    earlier = _read(dict(PARTIAL, filled_at=LATER), repeat, **later)
    assert earlier.first_fill_by == earlier.instant == (NOW + timedelta(seconds=1), 0)
    _read(dict(PARTIAL, filled_at="2026-12-31T14:35:02Z"), repeat, **later)
    _deny(dict(PARTIAL, filled_at="2026-12-31T14:35:02.000000001Z"), repeat, **later)
    advanced = _read(dict(partial, filled_qty="2"), repeat, **later)
    assert advanced.first_fill_by == initial.first_fill_by and advanced.instant is None
    assert advanced.quantity_by == later["observed_at"]
    _deny(dict(partial, filled_qty="2"), advanced, marked_at=NOW, observed_at=NOW + timedelta(seconds=59))
    final = _read(dict(WIRE, filled_at="2026-12-31T14:35:58Z"), advanced, **later)
    assert final.first_fill_by == initial.first_fill_by and final.fee is final.receipt(LEG) is None
