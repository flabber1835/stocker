"""Content-addressed checkpoint drill. Disposable PostgreSQL and synthetic stores only."""
from hashlib import sha256
from typing import Protocol

from stocker_batch.postgres import canonical_json

from . import execution as ex, execution_recovery, recheck, vault
from .guard_journal import _require


class Objects(Protocol):
    def put_if_absent(self, digest: str, data: bytes) -> None:
        """Create immutable bytes at this address or leave an existing object untouched."""
        ...

    def get(self, digest: str) -> bytes: ...


class Pins(Protocol):
    def latest(self) -> vault.Anchor | None: ...

    def compare_and_swap(self, expected: vault.Anchor | None, new: vault.Anchor) -> bool: ...


def _latest(objects, pins, expected):
    _require(objects is not pins)
    anchor = pins.latest()
    if expected is None:
        _require(anchor is None)
        return None
    _require(type(anchor) is type(expected) is vault.Anchor)
    trusted = vault.Anchor.model_validate(expected)
    _require(vault.Anchor.model_validate(anchor) == trusted)
    return trusted


def _read(objects, anchor):
    data = objects.get(anchor.digest)
    _require(type(data) is bytes and 0 < len(data) <= vault.LIMIT)
    return data


def _blank(target, binding):
    with ex._locked(target, binding, fixture=True, sending=True) as ledger:
        _require(not ledger.execute("""
            SELECT 1 FROM roth_execution.openings
            UNION ALL SELECT 1 FROM roth_execution.history
        """).fetchone())


class StageLost(Exception):
    """Abort the current transaction and preserve an independent checkpoint hold."""


def _stage_prefix(ledger, binding, event, remaining, original, expected_raw):
    """Only this claim's ordered terminal fills may postdate its cold readback."""
    _require(original.history.history[-1] == event and original.halt is None and not original.incidents)
    group = event.requests
    ready = tuple(c.request for c in remaining)
    _require(len(ready) <= len(group) and group[len(group) - len(ready):] == ready)
    if not group:
        _require(event.quiet is None and not any(line.sell or line.buy for line in event.plan.lines))
    filled = group[:len(group) - len(ready)]
    untouched = {row.request: row for row in original.delivery if row.request in group}
    _require(untouched.keys() == set(group))
    for row in untouched.values():
        _require(not (row.attempted or row.retired or row.cancel) and row.seen is None
                 and row.seen_at is None and row.attempted_at is None)

    # Project only the digest. The builder validates all current entries,
    # including the receipts and deliveries we check below.
    live, raw = execution_recovery._build(ledger, binding, before_fills=filled)
    if not filled:
        _require(raw == expected_raw)
        return
    old = original.history.history
    events = live.history.history
    additions = events[len(old):]
    _require(all(e.kind == "receipt" and e.outcome == "filled" for e in additions)
             and tuple(e.request for e in additions) == filled)
    projected = []
    for now in live.delivery:
        if now.request in filled:
            prior = untouched[now.request]
            _require(now.client == prior.client and now.attempted and now.seen and now.seen.status == "filled"
                     and not now.retired and not now.cancel)
            projected.append(prior)
        else:
            projected.append(now)
    history = live.history.model_copy(update={"history": events[:len(old)]})
    earlier = live.model_copy(update={"history": history, "delivery": tuple(projected)})
    _require(canonical_json(earlier.model_dump(mode="json")) == expected_raw)


def stage_guard(ledger, binding, event, remaining, source, reader):
    """Bind one fresh dispatch to an independently retained, verified stage."""
    from . import daily_pair, reentry

    try:
        _require(type(source) is reentry.Source)
        before = set(recheck.snapshot(ledger))
        anchor = _latest(source.objects, source.pins, source.expected)
        _require(anchor is not None)
        data = _read(source.objects, anchor)
        original, raw = vault._open(binding, anchor, data)
        _stage_prefix(ledger, binding, event, remaining, original, raw)
    except Exception:
        raise StageLost from None

    def check(current, *, marker=None, confirmation=None):
        try:
            reentry._archive(source, anchor, data)
            if type(reader) is daily_pair.Reader:
                _require(source.number == reader.number and source.bill == reader.bill)
            after = set(recheck.snapshot(current))
            if marker is not None:
                # The committed attempt is the only permitted row change.
                # The final send proof independently checks that exact marker.
                removed, = before - after
                added, = after - before
                _require(removed[0] == "delivery" and added == ("delivery", *marker))
            elif confirmation is not None:
                phase, proof = confirmation
                added, = after - before
                _require(not remaining and before < after and added[0] == "confirmed")
                _require(current.execute("""
                    SELECT proof FROM roth_execution.confirmed
                    WHERE account=%s AND opening=%s AND stage=%s
                """, (binding.account, event.plan.opening, phase)).fetchall() == [(proof,)])
            else:
                _require(before == after)
        except Exception:
            raise StageLost from None

    check(ledger)
    return check


def _verified_target(target, binding, anchor):
    # Storage callbacks can outlive the initial cold readback. Verify again under the gate lock.
    with ex._locked(target, binding, fixture=True, readonly=True) as ledger:
        _require(ledger.execute("SELECT account,digest FROM roth_execution.fence").fetchall()
                 == [(binding.account, anchor.tip.journal)])
        _require(sha256(execution_recovery._capture(ledger, binding)).hexdigest() == anchor.tip.journal)


def recover(target, binding: ex.Binding, market: vault.Market, *, objects: Objects,
            pins: Pins, expected: vault.Anchor):
    """Only the independently matched latest generation may be restored. Leave the fence in place."""
    _blank(target, binding)
    anchor = _latest(objects, pins, expected)
    _require(anchor is not None)
    data = _read(objects, anchor)
    result = vault.recover(target, binding, market, anchor, data)
    _verified_target(target, binding, anchor)
    _require(_read(objects, anchor) == data)
    _latest(objects, pins, anchor)
    _verified_target(target, binding, anchor)
    return result


def _publish(source, target, binding, market, objects, pins, expected):
    _require(source.info.dbname != target.info.dbname)
    _blank(target, binding)
    prior = _latest(objects, pins, expected)
    previous = None if prior is None else (prior, _read(objects, prior))
    anchor, data = vault.seal(source, binding, market, previous=previous)
    if prior != anchor:
        objects.put_if_absent(anchor.digest, data)
    stored = _read(objects, anchor)
    _require(stored == data)
    vault.recover(target, binding, market, anchor, stored)
    # Evidence may change during replay, including a manual hold or an additional fill.
    _require(sha256(ex.capture(source, binding)).hexdigest() == anchor.tip.journal)
    _latest(objects, pins, prior)
    _verified_target(target, binding, anchor)
    if prior != anchor:
        _require(pins.compare_and_swap(prior, anchor) is True)
    # Never undo a swap, even when a competing writer or lost acknowledgment makes it ambiguous.
    _require(_read(objects, anchor) == stored)
    if prior is not None:
        _require(_read(objects, prior) == previous[1])
    _latest(objects, pins, anchor)
    _verified_target(target, binding, anchor)
    _require(sha256(ex.capture(source, binding)).hexdigest() == anchor.tip.journal)
    return anchor


def publish(source, target, binding: ex.Binding, market: vault.Market, *, objects: Objects,
            pins: Pins, expected: vault.Anchor | None) -> vault.Anchor:
    """Advance the pin only after a cold replay. A failed publication latches the fixture stop."""
    with ex._writer(source, binding) as acquired:
        _require(acquired)
        try:
            return _publish(source, target, binding, market, objects, pins, expected)
        except BaseException:
            with ex._transaction(source, binding, fixture=True) as ledger:
                ex._stop(ledger, "checkpoint")
            raise
