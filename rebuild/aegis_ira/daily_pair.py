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
    # Both activity batches and both order sweeps must use the bound checked in verify.
    since = pair.first.since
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


def _first_claim(ledger, plan):
    # ex._opening checked the first claim, even when the latest stage is a purchase.
    index, raw = ledger.execute("""
        SELECT sequence, event::text FROM roth_execution.history
        WHERE account=%s AND event->>'kind'='stage' AND event->'plan'->>'opening'=%s
        ORDER BY sequence LIMIT 1
    """, (plan.account, plan.opening.isoformat())).fetchone()
    stage = journal.Stage.model_validate_json(raw)
    _require(stage.plan == plan)
    statement = stage.statement
    if statement is not None:
        _require(statement.complete and statement.account == plan.account and statement.effective == plan.close)
    return index, stage


def _previous_events(ledger, plan, stage, commands, receipts, issued, before, current):
    """Check the bounded prior history, including the final leg missing from a sale-only check."""
    from . import execution as ex

    first_index, first = _first_claim(ledger, plan)
    rows = ledger.execute("""
        SELECT event::text FROM roth_execution.history
        WHERE account=%s AND sequence > %s AND sequence < %s ORDER BY sequence LIMIT %s
    """, (plan.account, first_index, before, len(commands) + 2)).fetchall()
    timing = ledger.execute("""
        SELECT request, issued, attempted_at, seen_at
        FROM roth_execution.intents JOIN roth_execution.delivery USING (request)
        WHERE account=%s AND opening=%s
    """, (plan.account, plan.opening)).fetchall()
    times = {request: (claim, sent, seen) for request, claim, sent, seen in timing}
    _require(first_index < before and len(times) == len(commands))
    _, end = guard.opening_window(plan.close, plan.opening)
    events = iter(raw for raw, in rows)
    claim, last = first, None
    for side in ("sell", "buy", "idle"):
        group = [c for c in commands if c.side == side]
        if not group and side != stage:
            continue
        if last is not None:
            claim = journal.Stage.model_validate_json(next(events, ""))
            _require(claim.statement is None)
            ex._after_observation(last, claim.evidence, claim.issued)
        _require(claim.plan == plan and claim.quiet is claim.recovery is None
                 and claim.requests == tuple(c.request for c in group)
                 and guard.evaluate(plan, claim.evidence, claim.issued).stage == side)
        last = claim.issued
        for command in group:
            original, sent, seen = times[command.request]
            _require(original == claim.issued and last <= sent < end and sent <= seen)
            _require(journal.Receipt.model_validate_json(next(events, "")) ==
                     journal._record(command.request, receipts[command]))
            last = seen
    _require(claim.issued == issued and next(events, None) is None)
    ex._after_observation(last, current.evidence, current.issued)
    return first.statement


class _IncomeOverlap(dict):
    """Expected postings by ID, plus the preceding session's exact fill components."""

    def __init__(self, statement, receipts):
        super().__init__()
        self.day = statement.effective
        self.orders = {result[1] for result in receipts.values()}
        stamps = statement.income.fills
        self.fills = {stamp.key: (stamp.order, stamp.digest) for stamp in stamps}
        _require(len(self.fills) == len(stamps) and {stamp.order for stamp in stamps} == self.orders)

    def verify_fills(self, ledger, account, fills):
        # A different split into partials could reconcile to the same order totals.
        _require({row.key: (row.order, row.digest) for row in fills if row.order in self.orders} == self.fills)
        if not fills:
            return
        keys = [row.key for row in fills]
        # Only the exact fills above may recur. All dividend IDs remain consumed.
        _require(not ledger.execute("""
            SELECT 1 FROM roth_execution.history h
            WHERE h.account=%s AND h.event->'statement' ? 'income' AND (
                EXISTS (
                    SELECT 1 FROM jsonb_array_elements_text(h.event->'statement'->'income'->'first') AS d(raw)
                    WHERE d.raw::jsonb->>'id' = ANY(%s)
                ) OR (h.event->'statement'->>'effective' <> %s AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(h.event->'statement'->'income'->'fills') AS f(stamp)
                    WHERE f.stamp->>'key' = ANY(%s)
                ))
            ) LIMIT 1
        """, (account, keys, self.day.isoformat(), keys)).fetchone())


def _overlap(ledger, binding, plan, filled, since):
    """Extend order and posting evidence without adding yesterday's flows to today's ledger."""
    from . import execution as ex

    before, current = _first_claim(ledger, plan)
    statement = current.statement
    if plan.opening == binding.first:
        _require(statement is None)
        return filled, {}
    raw, = ledger.execute("""
        SELECT body::text FROM roth_execution.openings WHERE account=%s AND opening=%s
    """, (binding.account, plan.close)).fetchone()
    prior = guard.Plan.model_validate_json(raw)
    _require(prior.opening == plan.close and statement is not None
             and statement.plan_hash == guard.fingerprint(prior))
    stage, commands, receipts, issued = ex._opening(ledger, binding, prior)
    _require(stage != "rotation" and all(row[0] == "filled" for row in receipts.values()))
    ex._check_confirmation(ledger, prior, stage, receipts, issued)
    older = _previous_events(ledger, prior, stage, commands, receipts, issued, before, current)
    _require((older is None) == (prior.opening == binding.first))
    enabled = binding.income_policy == "verified-div-v1"
    proofs = (statement,) if older is None else (older, statement)
    _require(all((proof.income is not None) == enabled for proof in proofs))
    debits = _IncomeOverlap(statement, receipts) if enabled else {}
    for proof in proofs:
        rows = proof.debits
        if enabled:
            from . import income_carry

            rows += income_carry.postings(proof)
        for posting in rows:
            if proof is older and posting.created <= since:
                continue
            _require(posting.key not in debits)
            debits[posting.key] = proof.effective, posting
    return receipts | filled, debits


def _components(ledger, snapshot, orders, debits):
    fills = []
    for item in snapshot.activities:
        if type(item) is inventory.Fill:
            fills.append(item)
            continue
        day, debit = debits.pop(item.key)
        if type(debit) is inventory.Posting:
            _require(type(item) is inventory.Posting and item.kind == "DIV" and item.effective == day
                     and item == debit and item.created <= snapshot.observed)
            continue
        _require(type(item) is inventory.Posting and item.kind == debit.kind and item.effective == day
                 and item.order is item.asset is item.symbol is None and item.created_offset_ns == 0
                 and item.created == debit.created <= snapshot.observed
                 and item.subtype == debit.subtype and item.net == debit.net)
    _require(not debits)
    if isinstance(debits, _IncomeOverlap):
        debits.verify_fills(ledger, snapshot.account, fills)
    if fills:
        # A fee remains identified after its posting falls outside the current sweep.
        _require(not ledger.execute("""
            SELECT 1 FROM roth_execution.history h
            CROSS JOIN LATERAL jsonb_array_elements(h.event->'statement'->'debits') AS d(debit)
            WHERE h.account=%s AND h.event ? 'statement' AND d.debit->>'key' = ANY(%s) LIMIT 1
        """, (snapshot.account, [row.key for row in fills])).fetchone())
    inventory.verify_fills(snapshot.model_copy(update={"activities": tuple(fills)}), orders)


def _snapshot(binding, plan, pair, *, number, bill, earliest, now, late):
    _require(binding.compound and binding.order_protocol == daily_fees.PROTOCOL
             and binding.paired_daily == "net-accrual-v1" and plan.commitments == 0)
    calendar = closing_calendar(plan.close)
    bell = calendar.session_close if plan.opening == binding.first else calendar.session_open
    since = bell(plan.close).to_pydatetime() - timedelta(seconds=1)
    _require(type(pair) is reentry_reads.Pair and pair.first.since == since)
    return _inventory(pair, plan, number, bill, earliest, now, late), since


def _balances(plan, filled, earliest, snapshot):
    cash, balances, _, complete = journal._inventory(plan, filled, earliest)
    _require(complete)
    _compare_balances(plan, snapshot, cash, balances, sum((row[4] for row in filled.values()), guard.ZERO))


def _compare_balances(plan, snapshot, cash, balances, accrued):
    _require(cash == snapshot.cash and plan.power + cash - plan.cash == snapshot.power
             and balances == {(p.asset, p.symbol): p.quantity for p in snapshot.positions}
             and snapshot.pending_reg_taf_fees == snapshot.intraday_adjustments == 0
             and snapshot.accrued_fees == accrued)


def _history(pair, count):
    seen = set()
    history = reentry_orders._history(pair.first_orders.rows, count, seen)
    _require(history == reentry_orders._history(pair.second_orders.rows, count, seen))
    return history


def _orders(ledger, expected, history, snapshot):
    return tuple(reentry_orders._order(ledger, command, result, history.pop(broker.client_id(command)),
                                       snapshot.observed, daily=True) for command, result in expected.items())


def verify(ledger, binding, plan, filled, pair, *, number, bill, earliest, now, late):
    """Use only after the sealed journal has authenticated all receipts and daily accruals."""
    snapshot, since = _snapshot(binding, plan, pair, number=number, bill=bill, earliest=earliest, now=now, late=late)
    _balances(plan, filled, earliest, snapshot)
    expected, debits = _overlap(ledger, binding, plan, filled, since)
    orders = _orders(ledger, expected, _history(pair, len(expected)), snapshot)
    _components(ledger, snapshot, orders, debits)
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
