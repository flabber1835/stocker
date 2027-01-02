"""Held comparisons for missing responses on disposable, fenced account journals."""
from datetime import datetime, timedelta
import json
from typing import Callable, Literal

from . import broker, dispatch, execution as ex, guard, guard_journal as journal, guard_recovery
from . import daily_fees, daily_pair, inventory, pacing, recheck, reentry, reentry_orders, reentry_reads
from .guard_journal import _require


def _bound(active, cold, binding, plan, source):
    """Both journals must still match the same independently pinned image."""
    proof = reentry._pinned(active, binding, plan, source, False)
    _require(reentry._pinned(cold, binding, plan, source, True) == proof)
    for ledger in active, cold:
        _require(ex._gate(ledger.db, binding, probe=True) == "lost_receipt")
        _require(not ledger.execute("""
            SELECT 1 FROM roth_execution.incidents
            UNION ALL SELECT 1 FROM roth_execution.confirmed
            WHERE opening=%s AND stage='buy' LIMIT 1
        """, (plan.opening,)).fetchone())
    return proof


def _missing(ledger, binding, plan):
    event, prefix, remaining, last = dispatch._current(ledger, binding, plan)
    command, = remaining
    stage, commands, receipts, issued = ex._opening(ledger, binding, plan)
    _require(stage == command.side == "buy" and tuple(prefix) + (command,) == commands
             and event.evidence.commitments == plan.commitments == 0
             and receipts[command] == ("unknown", None, None, None, None, None))
    if plan.defensive_bill is None:
        _require(any(c.side == "buy" for c in prefix))
    else:
        # Both pinned captures already require the exact rotation confirmation.
        # The only exception to a prior filled purchase is the entire stock-sale
        # prefix followed by its single, independently rederived BIL request.
        _require(binding.defensive_bill == plan.defensive_bill == "posted-v1"
                 and command.symbol == guard.BILL and event.requests == (command.request,)
                 and prefix and all(c.symbol != guard.BILL for c in prefix)
                 and tuple(prefix) == tuple(journal._intents(plan, guard.fingerprint(plan), "sell")))
    delivery = ex._delivery(ledger, command)
    begin, cutoff = guard.opening_window(plan.close, plan.opening)
    _require(delivery.attempted and not delivery.cancel and not delivery.retired
             and delivery.seen is delivery.seen_at is None
             and begin <= issued <= last <= delivery.attempted_at < cutoff)
    return prefix, command, delivery, issued, cutoff


def _possible(ledger, command, delivery, issued, raw, observed):
    """Check a candidate in memory only. An ordinary lookup may never infer this receipt."""
    seen = broker.decode(command, raw)
    sent = delivery.attempted_at
    _require(json.loads(raw)["account_id"] == str(command.account)
             and seen.status == "filled" and seen.created_at and seen.submitted_at
             and seen.within(sent, observed) and seen.quantity * seen.price == command.size)
    ex._order_time(seen, command.opening, issued, sent, observed)
    _require(not ledger.execute("SELECT 1 FROM roth_execution.delivery WHERE broker=%s",
                                (seen.broker,)).fetchone())
    result = guard_recovery._match(command, issued, seen.receipt(command))
    order = inventory.FilledOrder(
        order=seen.broker, client=delivery.client, asset=command.asset, symbol=command.symbol,
        side=command.side, quantity=seen.quantity, price=seen.price, gross=result[3],
        sent=sent, filled=seen.filled, offset_ns=seen.offset_ns, order_times=seen.order_times(),
    )
    return result, order


def _compare(ledger, prefix, command, delivery, issued, plan, pair, snapshot):
    containers = set()
    count = len(prefix) + 1
    history = reentry_orders._history(pair.first_orders.rows, count, containers)
    _require(history == reentry_orders._history(pair.second_orders.rows, count, containers))
    orders, fees = [], {}
    for intent, result in prefix.items():
        raw = history.pop(broker.client_id(intent))
        order = reentry_orders._order(ledger, intent, result, raw, snapshot.observed)
        orders.append(order)
        if result[4]:
            _require(intent.side == "sell" and order.order not in fees)
            fees[order.order] = (order, -result[4])
    result, order = _possible(ledger, command, delivery, issued, history.pop(delivery.client), snapshot.observed)
    reentry_orders._components(snapshot, plan.opening, (*orders, order), fees)
    cash, positions, _, complete = journal._inventory(plan, {**prefix, command: result}, issued)
    _require(complete and cash == snapshot.cash and plan.power + cash - plan.cash == snapshot.power
             and positions == {(p.asset, p.symbol): p.quantity for p in snapshot.positions})


def compare_restore(active, restored, binding: ex.Binding, plan: guard.Plan, source: reentry.Source,
                    read: Callable[[], reentry_reads.Pair], clock: Callable[[], datetime]
                    ) -> Literal["candidate_held", "held"]:
    """Neither result resolves the intent, confirms a stage or releases a stop."""
    try:
        _require(type(source) is reentry.Source and binding.compound is True and binding.order_protocol is None
                 and active.info.dbname != restored.info.dbname)
        plan = guard.Plan.model_validate(plan)
        with (ex._locked(active, binding, fixture=True, readonly=True, probe=True) as origin,
              ex._locked(restored, binding, fixture=True, readonly=True, probe=True) as cold):
            images = tuple((ledger, recheck.snapshot(ledger)) for ledger in (origin, cold))
            anchor, archive = _bound(origin, cold, binding, plan, source)
            prefix, command, delivery, issued, cutoff = _missing(cold, binding, plan)
            reentry._unchanged(source, anchor, archive, images)
            earliest = dispatch._time(clock)
            _require(earliest is not None and earliest >= cutoff)
            pair = read()
            now = dispatch._time(clock)
            snapshot = reentry_reads.verify(pair, plan=plan, number=source.number, bill=source.bill,
                                            earliest=earliest, now=now)
            _compare(cold, prefix, command, delivery, issued, plan, pair, snapshot)
            reentry._unchanged(source, anchor, archive, images)
            reentry._finish(source, anchor, archive, pair, plan, snapshot.observed, now, dispatch._time(clock))
        return "candidate_held"
    except Exception:
        return "held"


def _cold_stage(ledger, binding):
    """Read a possible order sequence without a caller-supplied plan or any original writer."""
    row, = ledger.execute("""
        SELECT body::text FROM roth_execution.openings ORDER BY opening DESC LIMIT 1
    """).fetchone()
    plan = guard.Plan.model_validate_json(row)
    event, prefix, remaining, last = dispatch._current(ledger, binding, plan)
    _require(remaining and not ledger.execute("""
        SELECT 1 FROM roth_execution.incidents UNION ALL
        SELECT 1 FROM roth_execution.confirmed WHERE opening=%s AND stage<>'rotation' LIMIT 1
    """, (plan.opening,)).fetchone())
    formation = pacing.formation_window(plan) if plan.opening == binding.first else None
    if formation is not None:
        _require(event.issued < formation.claim_before)
    elif remaining[0].side == "sell" and dispatch._rotation(plan):
        _require(event.issued < pacing.rotation_cutoff(plan, paired=True))
    start, _ = guard.opening_window(plan.close, plan.opening)
    last = max(last, start + timedelta(minutes=1))
    attempted = False
    for command in remaining:
        delivery = ex._delivery(ledger, command)
        result, issued = ledger.original(command)
        _require(issued == event.issued and result == ("unknown", None, None, None, None, None)
                 and delivery.seen is delivery.seen_at is None and not delivery.cancel and not delivery.retired)
        if delivery.attempted:
            _require(command == remaining[0] and last <= delivery.attempted_at)
            attempted = True
            last = delivery.attempted_at
    _require(ledger.halt_at_entry is None or attempted and ledger.halt_at_entry in ("manual", "lost_receipt"))
    return event, prefix, remaining, last, attempted, formation


def _candidate(command, raw, issued, lower, cutoff, observed, shares, sales, previous):
    """Use the earliest possible send as a bound only. Never create a delivery record."""
    seen = broker.decode(command, raw, require_fee=True)
    _require(json.loads(raw)["account_id"] == str(command.account)
             and seen.status == "filled" and seen.created_at and seen.submitted_at
             and seen.within(lower, observed) and all(t < (cutoff, 0) for t in seen.order_times()))
    ex._order_time(seen, command.opening, issued, lower, observed)
    shares += seen.quantity
    if command.side == "sell":
        sales += seen.quantity * seen.price
    charges = daily_fees.assess(shares, sales)
    hypothetical = seen.model_copy(update={"daily": charges, "fee": charges.total - previous})
    result = guard_recovery._match(command, issued, hypothetical.receipt(command), daily=True)
    order = inventory.FilledOrder(
        order=seen.broker, client=broker.client_id(command), asset=command.asset, symbol=command.symbol,
        side=command.side, quantity=seen.quantity, price=seen.price, gross=result[3],
        sent=lower, filled=seen.filled, offset_ns=seen.offset_ns, order_times=seen.order_times(),
    )
    return order, result, shares, sales, charges.total


def _cold_compare(ledger, binding, stage, pair, snapshot, since, cutoff):
    event, prefix, remaining, lower, attempted, formation = stage
    plan = event.plan
    known, debits = daily_pair._overlap(ledger, binding, plan, prefix, since)
    count = len(pair.first_orders.rows)
    _require(0 < count - len(known) <= len(remaining))
    _require(not attempted or count == len(known) + 1)
    history = daily_pair._history(pair, count)
    orders = list(daily_pair._orders(ledger, known, history, snapshot))
    # Only the current opening contributes to today's cumulative fee basis.
    shares = sales = previous = guard.ZERO
    for command, order in zip(known, orders, strict=True):
        if command in prefix:
            shares += order.quantity
            if command.side == "sell":
                sales += order.quantity * order.price
            previous += prefix[command][4]
    filled = prefix.copy()
    for index, command in enumerate(remaining[:len(history)]):
        if formation is not None:
            _require(lower < formation.handoff_before(len(remaining) - index))
        elif command.side == "sell" and dispatch._rotation(plan):
            _require(lower < pacing.rotation_cutoff(plan, remaining_sales=len(remaining) - index, paired=True))
        raw = history.pop(broker.client_id(command))
        order, result, shares, sales, previous = _candidate(
            command, raw, event.issued, lower, cutoff, snapshot.observed, shares, sales, previous)
        _require(not ledger.execute("SELECT 1 FROM roth_execution.delivery WHERE broker=%s",
                                    (order.order,)).fetchone())
        filled[command] = result
        orders.append(order)
        lower = order.filled
    _require(not history)
    daily_pair._balances(plan, filled, event.issued, snapshot)
    daily_pair._components(ledger, snapshot, tuple(orders), debits)
    return len(filled) - len(prefix)


def compare_cold_stage(restored, binding: ex.Binding, source: reentry.Source,
                       read: Callable[[], reentry_reads.Pair], clock: Callable[[], datetime]
                       ) -> tuple[Literal["held"], int]:
    """Count possible additional complete fills in order. No outcome is a resolution or release."""
    try:
        _require(type(source) is reentry.Source and binding.compound
                 and binding.order_protocol == daily_fees.PROTOCOL and binding.paired_daily == "net-accrual-v1")
        with ex._locked(restored, binding, fixture=True, readonly=True, probe=True) as ledger:
            images = ((ledger, recheck.snapshot(ledger)),)
            stage = _cold_stage(ledger, binding)
            plan = stage[0].plan
            anchor, archive = reentry._pinned(ledger, binding, plan, source, True)
            _, cutoff = guard.opening_window(plan.close, plan.opening)
            earliest = dispatch._time(clock)
            _require(earliest is not None and earliest >= cutoff)
            reentry._unchanged(source, anchor, archive, images)
            pair = read()
            now = dispatch._time(clock)
            snapshot, since = daily_pair._snapshot(binding, plan, pair, number=source.number, bill=source.bill,
                                                   earliest=earliest, now=now, late=True)
            count = _cold_compare(ledger, binding, stage, pair, snapshot, since, cutoff)
            final = dispatch._time(clock)
            reentry_reads.finish(pair, plan, snapshot.observed, now, final)
            _require(final - earliest <= guard.EVIDENCE_AGE)
            reentry._unchanged(source, anchor, archive, images)
        return "held", count
    except Exception:
        return "held", 0
