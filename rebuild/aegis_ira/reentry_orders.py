"""Compare two complete order histories with an already filled synthetic journal."""

from stocker_batch.postgres import canonical_json

from . import broker, execution as ex, guard, guard_journal as journal, inventory
from .guard_journal import _require


def _independent(value, containers):
    """Neither sweep may share mutable evidence with the other."""
    if value is None or type(value) in (str, bool, int, float):
        return
    _require(type(value) in (list, dict) and id(value) not in containers)
    containers.add(id(value))
    if type(value) is dict:
        _require(all(type(key) is str for key in value))
        value = value.values()
    for child in value:
        _independent(child, containers)


def _history(rows, count, containers):
    _require(type(rows) is list and len(rows) == count < 500)
    _independent(rows, containers)
    history = {}
    for row in rows:
        _require(type(row) is dict and type(row.get("client_order_id")) is str
                 and row.get("currency", "USD") == "USD")
        client = row["client_order_id"]
        _require(client not in history and all(row.get(k) is None for k in
                 ("canceled_at", "expired_at", "failed_at", "replaced_at")))
        raw = canonical_json(row)
        _require(len(raw) <= 65536)
        history[client] = raw
    return history


def _order(ledger, command, result, raw, observed, *, daily=False):
    delivery = ex._delivery(ledger, command)
    sent, received, saved = delivery.attempted_at, delivery.seen_at, delivery.seen
    _require(delivery.attempted and not delivery.retired and not delivery.cancel and saved
             and saved.status == result[0] == "filled" and saved.fee == result[4]
             and sent and received and sent <= received <= observed)
    if daily:
        # Daily totals come from the independently verified prefix and paired account.
        fresh = broker.decode(command, raw, require_fee=True)
        _require(saved.daily is not None and saved.broker == fresh.broker)
        fresh = fresh.model_copy(update={"daily": saved.daily, "fee": saved.fee})
    else:
        fresh = broker.decode(command, raw, fees={saved.broker: saved.fee})
    combined = ex._carry(delivery, fresh, received)
    _require(fresh.instant and ex._consistent(saved, combined))
    if fresh.updated_at:
        # A later sweep can report a new update. Verify it against this
        # sweep, then apply the original clock bounds to the saved evidence.
        ex._update_time(combined, sent, observed)
        combined = combined.model_copy(update={"first_update": saved.first_update, "updated_at": saved.updated_at})
    # The actual handoff is the stronger lower bound. A later read cannot extend
    # the original acknowledgment time or move an earlier partial execution.
    ex._observation(command, delivery.model_copy(update={"seen": combined}), result, sent, daily=daily)
    return inventory.FilledOrder(
        order=combined.broker, client=delivery.client, asset=command.asset, symbol=command.symbol,
        side=command.side, quantity=combined.quantity, price=combined.price, gross=result[3],
        sent=sent, filled=combined.filled, offset_ns=combined.offset_ns,
        order_times=combined.order_times(), first_fill_by=combined.first_fill_by, partials=combined.partials,
    )


def _components(snapshot, day, expected, fees):
    fills = []
    keys = set()
    for row in snapshot.activities:
        _require(row.key not in keys)
        keys.add(row.key)
        if type(row) is inventory.Fill:
            fills.append(row)
        else:
            # inventory._activity has already required an executed USD debit.
            _require(type(row) is inventory.Posting and row.kind == "FEE" and row.effective == day)
            sale, debit = fees.pop(row.order)
            _require((row.asset, row.symbol, row.net) == (sale.asset, sale.symbol, debit))
            if row.created is not None:
                created = inventory._utc(row.created), row.created_offset_ns
                _require((sale.sent, 0) <= created <= (snapshot.observed, 0))
    _require(not fees)
    inventory.verify_fills(snapshot.model_copy(update={"activities": tuple(fills)}), tuple(expected))


def verify(ledger: ex._Ledger, plan: guard.Plan, filled: dict, snapshot: inventory.Snapshot,
           first: list[dict], second: list[dict]) -> None:
    """Check the entire session, including earlier sales and previously observed fills."""
    try:
        _require(type(snapshot) is inventory.Snapshot and snapshot.account == plan.account)
        digest = guard.fingerprint(plan)
        _require(type(filled) is dict)
        commands = journal._commands(plan, digest, filled)
        _require(filled.keys() == set(commands))
        containers = set()
        history = _history(first, len(commands), containers)
        _require(history == _history(second, len(commands), containers))
        expected, fees = [], {}
        for command in commands:
            result = filled[command]
            raw = history.pop(broker.client_id(command))
            order = _order(ledger, command, result, raw, snapshot.observed)
            expected.append(order)
            if result[4]:
                _require(command.side == "sell" and order.order not in fees)
                fees[order.order] = (order, -result[4])
        _components(snapshot, plan.opening, expected, fees)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, ArithmeticError, RecursionError):
        raise ValueError("Unverified Roth order history") from None
