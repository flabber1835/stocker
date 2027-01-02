"""Reconcile fresh synthetic inventories with the sealed daily-fee journal."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from stocker_batch.planning import closing_calendar
from . import acquisition, broker, daily_fees, guard, guard_journal as journal, inventory, pacing
from . import reentry_orders, reentry_reads
from .guard_journal import _require


@dataclass(frozen=True, repr=False)
class Reader:
    number: str
    bill: guard.Asset
    fetch: Callable[[], tuple[reentry_reads.Pair, guard.Evidence]]


class TransferReview(ValueError):
    pass


class TransferUnknown(ValueError):
    pass


def _transfers(snapshot):
    status = snapshot.transfers
    if status in ("pending", "review"):
        raise TransferReview
    if status != "clear":
        raise TransferUnknown


def _inventory(pair, plan, number, bill, earliest, now, late):
    _require(type(pair) is reentry_reads.Pair and guard._utc(earliest) and guard._utc(now)
             and earliest <= now <= earliest + guard.EVIDENCE_AGE)
    bill = guard.Asset.model_validate(bill)
    _require(bill.symbol == guard.BILL and all(l.asset == bill.asset for l in plan.lines if l.symbol == guard.BILL))
    assets = tuple(line for line in plan.lines if line.symbol != guard.BILL) + (bill,)
    begin, cutoff = guard.opening_window(plan.close, plan.opening)
    window, clock = pair.window, pair.clock
    _require(type(window) is pacing.Window and window.bulk is True and window.assets == len(assets)
             and type(window.calls) is int and window.pages <= 2
             and pacing.read_cost(window.assets, window.pages, bulk=True) + 2 <= window.calls <= pacing._LIMIT
             and guard._utc(window.start) and guard._utc(window.end) and window.start <= now <= window.end)
    acquisition._timed(clock)
    _require(clock.kind == "clock" and clock.received <= now)
    calendar = closing_calendar(plan.close)
    if late:
        _require(cutoff <= earliest)
    else:
        _require(begin <= earliest and begin + timedelta(minutes=1) <= window.start and window.end < cutoff)
        acquisition._clock(clock, plan.close, plan.opening)
    # The prior session's statement can be timestamped exactly at its closing bell.
    since = calendar.session_close(plan.close).to_pydatetime() - timedelta(seconds=1)
    first = reentry_reads._batch(pair.first, pair.first_orders, window, assets, since,
                                 max(earliest, window.start), clock.sent, since)
    second = reentry_reads._batch(pair.second, pair.second_orders, window, assets, since,
                                  first.received, clock.sent, since)
    reentry_reads._independent(pair)
    if late:
        reentry_reads._clock(clock, calendar, plan.opening, first.started, now)
    snapshot = inventory.compare(first, second, account=plan.account, number=number, assets=assets,
                                 now=now, since=since, transfer_planned=pair.transfer_planned)
    _transfers(snapshot)
    _require(not snapshot.orders and all(p.quantity == p.available for p in snapshot.positions))
    return snapshot


def _components(ledger, plan, snapshot, orders):
    # ex._opening checked the first claim, even when the latest stage is a purchase.
    raw, = ledger.execute("""
        SELECT event::text FROM roth_execution.history
        WHERE account=%s AND event->>'kind'='stage' AND event->'plan'->>'opening'=%s
        ORDER BY sequence LIMIT 1
    """, (plan.account, plan.opening.isoformat())).fetchone()
    stage = journal.Stage.model_validate_json(raw)
    _require(stage.plan == plan)
    statement = stage.statement
    if statement is not None:
        _require(statement.complete and statement.account == plan.account and statement.effective == plan.close)
    debits = {d.key: d for d in statement.debits} if statement else {}
    fills = []
    for item in snapshot.activities:
        if type(item) is inventory.Fill:
            fills.append(item)
            continue
        debit = debits.pop(item.key)
        _require(type(item) is inventory.Posting and item.kind == debit.kind and item.effective == plan.close
                 and item.order is item.asset is item.symbol is None and item.created_offset_ns == 0
                 and item.created == debit.created <= snapshot.observed
                 and item.subtype == debit.subtype and item.net == debit.net)
    _require(not debits)
    inventory.verify_fills(snapshot.model_copy(update={"activities": tuple(fills)}), orders)


def verify(ledger, binding, plan, filled, pair, *, number, bill, earliest, now, late):
    """Use only after the sealed journal has authenticated all receipts and daily accruals."""
    _require(binding.compound and binding.order_protocol == daily_fees.PROTOCOL
             and binding.paired_daily == "net-accrual-v1" and plan.commitments == 0)
    snapshot = _inventory(pair, plan, number, bill, earliest, now, late)
    cash, balances, _, complete = journal._inventory(plan, filled, earliest)
    _require(complete and cash == snapshot.cash and plan.power + cash - plan.cash == snapshot.power
             and balances == {(p.asset, p.symbol): p.quantity for p in snapshot.positions}
             and snapshot.pending_reg_taf_fees == snapshot.intraday_adjustments == 0
             and snapshot.accrued_fees == sum((row[4] for row in filled.values()), guard.ZERO))
    seen = set()
    history = reentry_orders._history(pair.first_orders.rows, len(filled), seen)
    _require(history == reentry_orders._history(pair.second_orders.rows, len(filled), seen))
    orders = tuple(reentry_orders._order(ledger, command, result, history.pop(broker.client_id(command)),
                                         snapshot.observed, daily=True) for command, result in filled.items())
    _components(ledger, plan, snapshot, orders)
    return snapshot


def check_transfer(binding, plan, evidence, now, *, earliest=None):
    """Bind a positive observation without requiring complete or unchanged funding."""
    from . import execution as ex

    ex._bound(binding, plan)
    _require(evidence.pending_transfer and evidence.account == plan.account
             and evidence.plan_hash == guard.fingerprint(plan)
             and evidence.approved_cap == plan.capital and evidence.held and not evidence.trading
             and evidence.independent_close and int(plan.lineage, 16)
             and evidence.restored_lineage == evidence.lineage == plan.lineage)
    try:
        begin = guard._window(plan, evidence, now)
        ex._after_observation(begin if earliest is None else max(begin, earliest), evidence, now)
    except guard._Hold:
        raise ValueError("Invalid transfer observation") from None


def acquire(ledger, binding, plan, filled, reader, earliest, clock):
    """Return the separate authority evidence, aged from before any acquisition."""
    _require(type(reader) is Reader)
    start = clock()
    _require(guard._utc(start) and earliest <= start)
    pair, original = reader.fetch()
    now = clock()
    try:
        verify(ledger, binding, plan, filled, pair, number=reader.number, bill=reader.bill,
               earliest=start, now=now, late=False)
    except TransferUnknown:
        # A second source can strengthen this stop, never clear it.
        try:
            check_transfer(binding, plan, guard.Evidence.model_validate(original), now, earliest=start)
        except (ValueError, TypeError, ArithmeticError):
            raise TransferUnknown from None
        raise TransferReview from None
    evidence = guard.Evidence.model_validate(original)
    if evidence.pending_transfer:
        check_transfer(binding, plan, evidence, now, earliest=start)
        raise TransferReview
    guard._window(plan, evidence, now)
    _require(start <= evidence.observed and all(start <= q.observed <= evidence.observed for q in evidence.inventory))
    holdings = tuple(q.model_copy(update={"observed": start}) for q in evidence.inventory)
    return evidence.model_copy(update={"observed": start, "inventory": holdings}), now, pair.window.end
