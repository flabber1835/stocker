"""Compare an invested synthetic account after the placement window. No order transport."""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from . import daily_fees, checkpoint, dispatch, execution as ex, execution_recovery, guard, guard_journal as journal
from . import daily_pair, recheck, reentry_orders, reentry_reads, vault
from .guard_journal import _require


@dataclass(frozen=True, repr=False)
class Source:
    market: vault.Market
    expected: vault.Anchor
    objects: checkpoint.Objects
    pins: checkpoint.Pins
    number: str
    bill: guard.Asset


def _pinned(ledger, binding, plan, source, restored):
    """Require the complete current local image, including confirmations and holds."""
    anchor = checkpoint._latest(source.objects, source.pins, source.expected)
    _require(anchor is not None and vault.Market.model_validate(source.market) == anchor.tip.market
             and source.market.close == plan.close and source.market.lineage == plan.lineage)
    archive = checkpoint._read(source.objects, anchor)
    _, raw = vault._open(binding, anchor, archive)
    _require(execution_recovery._capture(ledger, binding) == raw)
    fence = ledger.execute("SELECT account,digest FROM roth_execution.fence").fetchall()
    _require(fence == ([(binding.account, anchor.tip.journal)] if restored else []))
    _require(checkpoint._latest(source.objects, source.pins, anchor) == anchor)
    return anchor, archive


def _archive(source, anchor, archive):
    _require(vault.Market.model_validate(source.market) == anchor.tip.market
             and vault.Anchor.model_validate(source.expected) == anchor
             and checkpoint._read(source.objects, anchor) == archive)
    _require(checkpoint._latest(source.objects, source.pins, anchor) == anchor)


def _unchanged(source, anchor, archive, images):
    """Only a transaction-local comparison. Never reuse one across transactions."""
    _archive(source, anchor, archive)
    for ledger, before in images:
        _require(recheck.snapshot(ledger) == before)


def _finish(source, anchor, archive, pair, plan, observed, now, end):
    reentry_reads.finish(pair, plan, observed, now, end)
    _archive(source, anchor, archive)


def _compare(ledger, binding, plan, source, read, clock, *, restored):
    _require(binding.compound is True and type(source) is Source
             and (binding.order_protocol != daily_fees.PROTOCOL or binding.paired_daily is not None))
    plan = guard.Plan.model_validate(plan)
    images = ((ledger, recheck.snapshot(ledger)),)
    event, receipts, remaining, last = dispatch._current(ledger, binding, plan)
    stage, commands, _, issued = ex._opening(ledger, binding, plan)
    _require(not remaining and tuple(receipts) == commands and stage in ("sell", "buy", "idle"))
    cash, positions, filled, complete = journal._inventory(plan, receipts, issued)
    _require(complete and event.evidence.commitments == plan.commitments == 0)
    anchor, archive = _pinned(ledger, binding, plan, source, restored)
    confirmed = ledger.execute("""
        SELECT proof FROM roth_execution.confirmed WHERE account=%s AND opening=%s AND stage=%s
    """, (binding.account, plan.opening, stage)).fetchone()
    if confirmed:
        _require(ex._previous(ledger, binding) == plan)
    _unchanged(source, anchor, archive, images)
    earliest = dispatch._time(clock)
    _require(earliest is not None and max(filled, last, guard.opening_window(plan.close, plan.opening)[1]) <= earliest)
    pair = read()
    now = dispatch._time(clock)
    if binding.paired_daily is not None:
        snapshot = daily_pair.verify(ledger, binding, plan, receipts, pair, number=source.number,
                                     bill=source.bill, earliest=earliest, now=now, late=True)
    else:
        snapshot = reentry_reads.verify(pair, plan=plan, number=source.number, bill=source.bill,
                                        earliest=earliest, now=now)
        _require(snapshot.cash == cash and snapshot.power == plan.power + cash - plan.cash
                 and positions == {(p.asset, p.symbol): p.quantity for p in snapshot.positions})
        reentry_orders.verify(ledger, plan, receipts, snapshot, pair.first_orders.rows, pair.second_orders.rows)

    # A writer locks the stop after acquisition. A fenced, read-only
    # inspection always returns held and cannot lock a row for update.
    halt = ex._gate(ledger.db, binding, probe=restored)
    _unchanged(source, anchor, archive, images)
    if not (restored or halt or confirmed):
        ex._confirm(ledger, plan, stage, cash, positions, ())
    # A long proof, or crossing a bell while checking it, rolls the transaction back.
    final = dispatch._time(clock)
    _finish(source, anchor, archive, pair, plan, snapshot.observed, now, final)
    if binding.paired_daily is not None:
        _require(final - earliest <= guard.EVIDENCE_AGE)
    if restored or halt:
        return "matched_held"
    return "matched" if confirmed else "confirmed"


def reconcile(db, binding: ex.Binding, plan: guard.Plan, source: Source,
              read: Callable[[], reentry_reads.Pair], clock: Callable[[], datetime]) -> str:
    """Verify a completed stage on the unfenced exercise ledger. Never release a stop."""
    return _guarded(db, binding, "reentry",
                    lambda ledger: _compare(ledger, binding, plan, source, read, clock, restored=False))


def _guarded(db, binding, reason, verify):
    """Serialize no-send checks and preserve the first stop across transaction rollback."""
    with ex._writer(db, binding) as owned:
        if not owned:
            return "busy"
        try:
            with ex._locked(db, binding, fixture=True, probe=True) as ledger:
                return verify(ledger)
        except BaseException as exc:
            # Roll back any provisional confirmation first. Never return private reader errors.
            with ex._transaction(db, binding, fixture=True) as ledger:
                if isinstance(exc, daily_pair.TransferReview):
                    reason = "transfer_review"
                elif isinstance(exc, daily_pair.TransferUnknown):
                    reason = "transfer_unknown"
                ex._stop(ledger, reason)
            if not isinstance(exc, Exception):
                raise
            return "held"


def compare_restore(db, binding: ex.Binding, plan: guard.Plan, source: Source,
                    read: Callable[[], reentry_reads.Pair], clock: Callable[[], datetime]) -> str:
    """Only compare an already fenced, independently pinned restore. Never attest or modify it."""
    try:
        with ex._locked(db, binding, fixture=True, readonly=True, probe=True) as ledger:
            return _compare(ledger, binding, plan, source, read, clock, restored=True)
    except Exception:
        return "held"
