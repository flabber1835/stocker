"""Content-addressed checkpoint drill. Disposable PostgreSQL and synthetic stores only."""
from hashlib import sha256
from typing import Protocol

from . import execution as ex, execution_recovery, vault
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
