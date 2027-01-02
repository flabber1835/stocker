"""Offline terminal order proof with a two-component sale followed by two buys."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from aegis_ira import broker, execution as ex, guard, guard_journal as journal, reentry_orders
from aegis_ira.guard_exercise import sample
from test_ira_execution import Fixture, NOW
from test_ira_inventory import pair, read


def _component(order, key, quantity, price, leaves, instant):
    """Build an independent activity row with native execution and cumulative fields."""
    return dict(id=f"fill::{key}", activity_type="FILL", type="partial_fill" if leaves else "fill",
                asset_id=order["asset_id"], symbol=order["symbol"], side=order["side"],
                order_id=order["id"], client_order_id=order["client_order_id"], transaction_time=instant,
                qty=quantity, cum_qty=str(D(order["filled_qty"]) - leaves), price=price, leaves_qty=str(leaves))


@pytest.fixture
def rotation(monkeypatch):
    """Use the normal codec and synthetic peer. Replace only the PostgreSQL delivery fetch."""
    plan, _, start = sample("sale")
    peer = Fixture()
    ledger, filled = {}, {}
    digest = guard.fingerprint(plan)
    sale, = journal._intents(plan, digest, "sell")
    orders, rows = [], []
    for command in (sale, *journal._intents(plan, digest, "buy")):
        _, raw = peer("POST", "/v2/orders", broker.payload(command))
        order = json.loads(raw)
        orders.append(order)
        first = order["filled_at"]
        sent = NOW
        if command == sale:
            sent = start
            first = start.strftime("%Y-%m-%dT%H:%M:%S.500000001Z")
            rows.extend((
                _component(order, "sale1", "50", "100.002", 50, first),
                _component(order, "sale2", "50", "100.004", 0, order["filled_at"]),
                dict(id="charge::1", activity_type="FEE", status="executed", currency="USD",
                     asset_id=order["asset_id"], symbol=order["symbol"], order_id=order["id"],
                     net_amount="-0.20", date=str(plan.opening)),
            ))
        else:
            rows.append(_component(order, command.symbol, order["filled_qty"], "100", 0, first))
        seen = broker.decode(command, raw, fees={UUID(int=9801): D("0.20")})
        seen = seen.model_copy(update=dict(first_fill_by=guard.fill_time(first), acknowledged_by=sent))
        ledger[command] = ex._Delivery(
            request=command.request, client=broker.client_id(command), attempted=True, retired=False,
            cancel=False, seen=seen, attempted_at=sent, seen_at=seen.filled)
        receipt = seen.receipt(command)
        filled[command] = ("filled", seen.broker, seen.quantity, receipt.gross, seen.fee, seen.filled)
    monkeypatch.setattr(ex, "_delivery", lambda db, cmd: db[cmd])
    return SimpleNamespace(plan=plan, filled=filled, ledger=ledger, sale=sale, orders=orders, rows=rows, start=start)


def check(case, other=None):
    """Parse complete activities, including fees, through the ordinary paired inventory reader."""
    plan = case.plan
    assets = tuple(guard.Asset(asset=line.asset, symbol=line.symbol) for line in plan.lines)
    base = read(NOW + timedelta(hours=1), since=NOW - timedelta(days=1), rows=case.rows)
    batch = replace(base, account=dict(base.account, id=str(plan.account), long_market_value="0", equity="100"),
                    positions=[], assets=[dict(base.assets[0], id=str(a.asset), symbol=a.symbol) for a in assets])
    snapshot = pair(batch, assets=assets, account=plan.account)
    if other is None:
        other = deepcopy(case.orders[::-1])
    return reentry_orders.verify(case.ledger, plan, case.filled, snapshot, case.orders, other)


def blocked(case, other=None):
    with pytest.raises(ValueError, match="Unverified Roth order history"):
        check(case, other)


def test_all_stages_and_unchanged_fee_do_not_mutate_journal_or_sweeps(rotation):
    original = deepcopy(vars(rotation))
    assert check(rotation) is None
    assert vars(rotation) == original
    del rotation.filled[rotation.sale]
    rotation.orders.pop(0)
    del rotation.rows[:3]
    blocked(rotation)  # A complete buy group cannot hide a missing earlier sale.


def test_idle_has_no_orders_or_activities(rotation):
    idle = tuple(line.model_copy(update=dict(buy=D(0), sell=D(0))) for line in rotation.plan.lines)
    rotation.plan = rotation.plan.model_copy(update=dict(lines=idle))
    rotation.filled.clear()
    rows, rotation.rows = rotation.rows, []
    blocked(rotation)
    rotation.orders.clear()
    assert check(rotation) is None
    rotation.rows.append(rows[2])
    blocked(rotation)
    rotation.rows[:] = rows[:1]
    blocked(rotation)


@pytest.mark.parametrize("change", [
    dict(account_id=None), dict(order_id=str(UUID(int=301))), dict(id=str(UUID(int=301))),
    dict(client_order_id="foreign"), dict(side="buy"), dict(asset_class="crypto"), dict(type="limit"),
    dict(qty="99"), dict(filled_qty="99"), dict(status="canceled"), dict(canceled_at=NOW.isoformat()),
    dict(legs=()), {1: "not a JSON key"},
    dict(filled_at=None), dict(filled_at="2026-12-31T14:34:58.999999999Z"),
    dict(filled_avg_price="100.003000001"),
])
def test_even_two_identical_histories_cannot_change_the_journal(rotation, change):
    rotation.orders[0].update(change)
    blocked(rotation)


@pytest.mark.parametrize("index", [0, 1])
def test_explicit_currency_binds_both_sale_and_purchase(rotation, index):
    order = rotation.orders[index]
    order["currency"] = "USD"
    assert check(rotation) is None
    for currency in ("EUR", None):
        order["currency"] = currency
        blocked(rotation)


def test_each_history_is_complete_and_independent(rotation):
    rows = rotation.orders
    replacement = dict(rows[1], status="canceled")
    for other in (rows, rows.copy(), deepcopy(rows[:-1]), deepcopy(rows + [replacement]),
                  [deepcopy(rows[0]), deepcopy(rows[0]), deepcopy(rows[-1])]):
        blocked(rotation, other)
    second = deepcopy(rows)
    second[0]["order_id"] = second[0]["id"]  # Each alone is valid, but one omits evidence.
    blocked(rotation, second)
    rows[0]["order_id"] = rows[0]["id"]
    assert check(rotation, second) is None
    rows[0]["legs"] = second[0]["legs"] = []
    blocked(rotation, second)


def test_new_order_times_cannot_postdate_acknowledgment_or_first_execution(rotation):
    stamp = rotation.start.strftime("%Y-%m-%dT%H:%M:%S.")
    row = rotation.orders[0]
    row.update(created_at=rotation.start.isoformat(), submitted_at=stamp + "500000001Z")
    assert check(rotation) is None
    row["created_at"] = stamp + "000000001Z"
    blocked(rotation)
    del row["created_at"]
    row["submitted_at"] = stamp + "500000002Z"
    blocked(rotation)
    row["submitted_at"] = (rotation.start - timedelta(microseconds=1)).isoformat()
    blocked(rotation)


def test_earlier_order_times_survive_omissions_and_cannot_be_replaced(rotation):
    row = rotation.orders[0]
    delivery = rotation.ledger[rotation.sale]
    supplied = guard.fill_time(rotation.rows[0]["transaction_time"])
    saved = delivery.seen.model_copy(update=dict(submitted_at=supplied))
    rotation.ledger[rotation.sale] = delivery.model_copy(update=dict(seen=saved))
    assert check(rotation) is None
    row["submitted_at"] = rotation.start.isoformat()
    blocked(rotation)
    del row["submitted_at"]
    rotation.rows[0]["transaction_time"] = rotation.start.isoformat()
    blocked(rotation)


def test_sweep_update_cannot_roll_back_or_advance_the_saved_order(rotation):
    delivery = rotation.ledger[rotation.sale]
    stamp = delivery.seen_at.strftime("%Y-%m-%dT%H:%M:%S.")
    latest = guard.fill_time(stamp + "000000002Z")
    saved = delivery.seen.model_copy(update=dict(first_update=delivery.seen.instant, updated_at=latest))
    rotation.ledger[rotation.sale] = delivery.model_copy(update=dict(seen=saved))
    original = deepcopy(rotation.ledger)
    assert check(rotation) is None  # The sweep may omit the update.
    row = rotation.orders[0]
    row["updated_at"] = (NOW + timedelta(hours=1)).isoformat()
    assert check(rotation) is None
    assert rotation.ledger == original
    row["updated_at"] = stamp + "000000001Z"  # After the fill, before the latest update.
    blocked(rotation)


def test_sweep_clock_tolerance_applies_only_to_the_update(rotation):
    row = rotation.orders[0]
    limit = NOW + timedelta(hours=1, seconds=2)
    row["updated_at"] = limit.isoformat()
    assert check(rotation) is None
    row["created_at"] = rotation.start.strftime("%Y-%m-%dT%H:%M:%S.000000001Z")
    blocked(rotation)
    del row["created_at"]
    original_fill = row["filled_at"]
    row["filled_at"] = NOW.isoformat()
    blocked(rotation)
    row["filled_at"] = original_fill
    row["updated_at"] = limit.strftime("%Y-%m-%dT%H:%M:%S.000000001Z")
    blocked(rotation)


@pytest.mark.parametrize("change", [
    dict(client_order_id="foreign"), dict(transaction_time="2026-12-31T14:34:58.500000002Z"),
    dict(cum_qty="51"), dict(price="100.00201"), dict(order_id=str(UUID(int=202))),
])
def test_complete_split_history_must_match_saved_sale(rotation, change):
    rotation.rows[0].update(change)
    blocked(rotation)


@pytest.mark.parametrize("change", [
    dict(activity_type="DIVFEE"), dict(date="2027-01-01"), dict(net_amount="-0.19"),
    dict(order_id=None), dict(asset_id=None), dict(symbol=None), dict(order_id=str(UUID(int=201))),
    dict(asset_id=str(UUID(int=701)), symbol="OTHER"),
])
def test_fee_must_bind_to_the_exact_sale(rotation, change):
    rotation.rows[2].update(change)
    blocked(rotation)


def test_fee_created_between_sale_handoff_and_first_read_inclusive(rotation):
    fee = rotation.rows[2]
    observed = NOW + timedelta(hours=1)
    for stamp in (rotation.start, observed):
        fee["created_at"] = stamp.isoformat()
        assert check(rotation) is None
    fee["created_at"] = (rotation.start - timedelta(microseconds=1)).isoformat()
    blocked(rotation)
    prior = rotation.start - timedelta(microseconds=1)
    fee["created_at"] = prior.strftime("%Y-%m-%dT%H:%M:%S.%f999Z")
    blocked(rotation)
    # Still inside the first batch's read interval, after the snapshot's observation.
    fee["created_at"] = observed.strftime("%Y-%m-%dT%H:%M:%S.000000001Z")
    blocked(rotation)


def test_duplicate_missing_or_unrelated_fee_cannot_be_net_reconciled(rotation):
    fee = rotation.rows.pop(2)
    blocked(rotation)
    rotation.rows.extend([fee, dict(fee, id="charge::2")])
    blocked(rotation)
    rotation.rows[-1].update(order_id=rotation.orders[1]["id"], asset_id=rotation.orders[1]["asset_id"],
                             symbol=rotation.orders[1]["symbol"])
    blocked(rotation)


@pytest.mark.parametrize("change", [dict(currency="EUR"), dict(status="pending")])
def test_invalid_fee_is_rejected_before_conversion(rotation, change):
    rotation.rows[2].update(change)
    with pytest.raises(ValueError, match="Unverified Roth inventory"):
        check(rotation)
