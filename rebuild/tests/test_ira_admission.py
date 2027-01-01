"""A later compound claim needs a fresh read inside one verified writer operation."""
from decimal import Decimal
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from aegis_ira import dispatch, execution as ex, execution_recovery, guard, vault
from test_ira_acquisition import US
from test_ira_capital import following, formation
from test_ira_checkpoint import MARKET
from test_ira_inventory import MS
from test_ira_reentry import exercise, forbidden, observations, pin, run, state


@pytest.fixture
def opening(exercise):
    x = exercise(2)
    calls = x.peer.calls.copy()
    assert run(x) == "confirmed"
    pin(x, MARKET)
    x.before = ex.capture(x.db, x.binding)
    assert ex.capture(x.cold, x.binding) == x.before
    x.next, x.current, stamp = following(x.plan, x.evidence, Decimal("2.10"))
    x.start = stamp - 1500 * MS
    yield x
    assert x.peer.calls == calls


def _times(start):
    return start, start + 1500 * MS, start + 1700 * MS, start + 2000 * MS


def _begin(x, read, clock):
    return dispatch.begin_next(x.db, x.binding, x.next, read, clock, checkpoint_source=x.source)


def test_full_capture_before_read_and_exact_two_second_admission(opening, monkeypatch):
    x = opening
    with pytest.raises(ValueError):
        dispatch.begin(x.db, x.binding, x.next, x.current, x.current.observed)
    assert ex.capture(x.db, x.binding) == x.before
    replay = execution_recovery._capture
    events = []
    ticks = iter(_times(x.start))

    def capture(ledger, binding):
        image = replay(ledger, binding)
        events.append("capture")
        return image

    def read():
        events.append("read")
        return x.current

    def clock():
        events.append("clock")
        return next(ticks)

    with monkeypatch.context() as patch:
        patch.setattr(execution_recovery, "_capture", capture)
        assert _begin(x, read, clock) == ()
    assert events == ["capture", "clock", "read", "clock", "clock", "clock"]
    assert x.db.execute("SELECT issued FROM roth_execution.openings WHERE opening=%s",
                        (x.next.opening,)).fetchone() == (_times(x.start)[2],)
    x.plan = x.next
    x.pair = observations(x.plan, [])
    pin(x, vault.Market(close=x.plan.close, lineage=x.plan.lineage, shared_sha256="e" * 64))
    assert run(x, restored=True) == "matched_held" and run(x) == "confirmed"


def _observed(evidence, when):
    holdings = tuple(item.model_copy(update=dict(observed=when)) for item in evidence.inventory)
    return evidence.model_copy(update=dict(observed=when, inventory=holdings))


def _transfer(evidence):
    # A positive transfer can itself make the other funding data unusable.
    return evidence.model_copy(update=dict(pending_transfer=True, commitments=None, settled=None,
                                           cash=evidence.cash + 1, reconciled=False))


def test_transfer_before_formation_survives_clean_restart_and_cold_restore(disposable_databases):
    binding, plan, clean = formation()
    now, pending = clean.observed, _transfer(clean)
    original = disposable_databases()
    with psycopg.connect(original, autocommit=True) as db:
        ex.initialize(db, binding)
        before = ex.capture(db, binding)
        for bad in (dict(account=UUID(int=99)), dict(plan_hash="b" * 64), dict(approved_cap=plan.capital + 1),
                    dict(restored_lineage="b" * 64), dict(pending_transfer=1), dict(trading=True),
                    dict(market_open=False), dict(observed=now + US),
                    dict(observed=now - guard.EVIDENCE_AGE - US)):
            with pytest.raises(ValueError):
                dispatch.begin(db, binding, plan, pending.model_copy(update=bad), now)
            assert ex.capture(db, binding) == before
        assert dispatch.begin(db, binding, plan, pending, now) is None
        assert state(db) == ("transfer_review", False, 0)
        assert db.execute("SELECT count(*) FROM roth_execution.openings").fetchone() == (0,)
        sealed = ex.capture(db, binding)
    with psycopg.connect(original, autocommit=True) as restarted:
        with pytest.raises(ValueError):
            dispatch.begin(restarted, binding, plan, clean, now)
        assert ex.capture(restarted, binding) == sealed
    with psycopg.connect(disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, binding)
        ex.restore(cold, binding, sealed, sha256(sealed).hexdigest())
        assert ex.halted(cold, binding) == "transfer_review"
        assert ex.capture(cold, binding) == sealed


def test_transfer_on_repeat_formation_preserves_pending_commands(exercise):
    x = exercise(0)
    commands = ex.lookup(x.db, x.binding, x.plan)
    assert len(commands) == 2
    assert dispatch.begin(x.db, x.binding, x.plan, _transfer(x.evidence), x.evidence.observed) is None
    pin(x, MARKET)
    for db in (x.db, x.cold):
        assert ex.halted(db, x.binding) == "transfer_review"
        assert ex.lookup(db, x.binding, x.plan) == commands
        assert all(ex.status(db, x.binding, c) == "ready" for c in commands)
    assert x.peer.calls == []


def test_transfer_before_idle_claim_stops_without_advancing_checkpoint_history(opening):
    x = opening
    times = _times(x.start)
    assert guard.evaluate(x.next, x.current, times[2]).stage == "idle"
    pending = _transfer(x.current)
    for bad in (_observed(pending, x.start - US), pending.model_copy(update=dict(account=UUID(int=99))),
                pending.model_copy(update=dict(plan_hash="b" * 64)), pending.model_copy(update=dict(pending_transfer=1))):
        with pytest.raises(ValueError):
            _begin(x, lambda: bad, iter(times).__next__)
        assert ex.capture(x.db, x.binding) == x.before
    # Even without missing funding fields, a positive flag alone must be durable.
    positive = x.current.model_copy(update=dict(pending_transfer=True))
    assert _begin(x, lambda: positive, iter(times).__next__) is None
    assert state(x.other()) == ("transfer_review", False, 1)
    with pytest.raises(ValueError):
        _begin(x, lambda: x.current, iter(times).__next__)
    pin(x, MARKET)
    for db in (x.db, x.cold):
        assert ex.halted(db, x.binding) == "transfer_review"
        assert ex.previous(db, x.binding) == x.plan
        assert db.execute("SELECT count(*) FROM roth_execution.openings").fetchone() == (1,)


def test_transfer_preempts_rotation_permission_and_funding_review(opening):
    x = opening
    stock, bill = x.next.lines
    lines = (stock.model_copy(update=dict(sell=stock.start)), bill.model_copy(update=dict(buy=Decimal("5500"))))
    plan = x.next.model_copy(update=dict(lines=lines, exposure=Decimal(0)))
    evidence = x.current.model_copy(update=dict(plan_hash=guard.fingerprint(plan)))
    assert guard.evaluate(plan, evidence, evidence.observed).stage == "sell"
    assert dispatch.begin_next(x.db, x.binding, plan, lambda: _transfer(evidence), iter(_times(x.start)).__next__,
                               checkpoint_source=x.source, eligible=forbidden) is None
    assert state(x.other()) == ("transfer_review", False, 1)
    assert ex.previous(x.db, x.binding) == x.plan


def test_old_formation_cannot_stop_a_later_opening(opening):
    x = opening
    assert _begin(x, lambda: x.current, iter(_times(x.start)).__next__) == ()
    before = ex.capture(x.db, x.binding)
    with pytest.raises(ValueError):
        dispatch.begin(x.db, x.binding, x.plan, _transfer(x.evidence), x.evidence.observed)
    assert ex.capture(x.db, x.binding) == before


def test_account_and_holding_bounds_clock_reversal_and_final_cutoff(opening):
    x = opening
    start, received, issued, end = _times(x.start)

    def refuse(times, evidence):
        # Ordinary evidence freshness at issue is insufficient for a timed acquisition.
        assert guard.evaluate(x.next, evidence, times[2]).stage == "idle"
        read = Mock(return_value=evidence)
        with pytest.raises(ValueError):
            _begin(x, read, iter(times).__next__)
        read.assert_called_once_with()
        assert ex.capture(x.db, x.binding) == x.before

    early = _observed(x.current, start - US)
    mixed = x.current.model_copy(update=dict(inventory=(*x.current.inventory[:-1], early.inventory[-1])))
    for evidence in (early, mixed):
        refuse((start, received, issued, issued), evidence)
    refuse((start, received + MS, received, end), x.current)
    refuse((start, received, issued, issued - US), x.current)
    refuse((start, received, issued, end + US), x.current)
    _, cutoff = guard.opening_window(x.next.close, x.next.opening)
    times = _times(cutoff - 2000 * MS)
    refuse(times, _observed(x.current, times[1]))


@pytest.mark.parametrize("phase", ["read", "final"])
@pytest.mark.parametrize("fault", ["pin", "bytes"])
def test_checkpoint_change_aborts_before_commit(opening, phase, fault):
    x = opening
    ticks = iter(_times(x.start))
    changed = []

    def change():
        if fault == "pin":
            x.source.pins.anchor = None
        else:
            x.source.objects.data[x.source.expected.digest] = b"changed"
        changed.append(x.db.execute("SELECT count(*) FROM roth_execution.openings").fetchone()[0])

    def read():
        if phase == "read":
            change()
        return x.current

    def clock():
        stamp = next(ticks)
        if phase == "final" and stamp == _times(x.start)[-1]:
            change()
        return stamp

    with pytest.raises(ValueError):
        _begin(x, read, clock)
    assert changed == [1 if phase == "read" else 2]
    assert ex.capture(x.db, x.binding) == x.before


def test_final_clock_cannot_rewrite_a_provisional_row_in_place(opening):
    x = opening
    ticks = iter(_times(x.start))
    touched = []

    def clock():
        stamp = next(ticks)
        if stamp == _times(x.start)[-1]:
            touched.append(x.db.execute("""
                UPDATE roth_execution.history SET event='{}'
                WHERE sequence=(SELECT max(sequence) FROM roth_execution.history)
                AND event->'plan'->>'opening'=%s
            """, (x.next.opening.isoformat(),)).rowcount)
        return stamp

    with pytest.raises(ValueError):
        _begin(x, lambda: x.current, clock)
    assert touched == [1]
    assert ex.capture(x.db, x.binding) == x.before


def test_final_readback_time_cannot_extend_the_two_second_budget(opening, monkeypatch):
    x = opening
    elapsed = 0
    get = x.source.objects.get
    ticks = iter(_times(x.start))
    measured = []
    last = False

    def clock():
        nonlocal last
        stamp = next(ticks)
        last = stamp == _times(x.start)[-1]
        return stamp

    def delayed(digest):
        nonlocal elapsed
        if last:
            elapsed = 2_000_000_001
        return get(digest)

    def monotonic():
        measured.append(elapsed)
        return elapsed

    monkeypatch.setattr(x.source.objects, "get", delayed)
    monkeypatch.setattr(dispatch, "monotonic_ns", monotonic)
    with pytest.raises(ValueError):
        _begin(x, lambda: x.current, clock)
    assert measured == [0, 2_000_000_001]
    assert ex.capture(x.db, x.binding) == x.before


@pytest.mark.parametrize("pending", [False, True])
def test_manual_halt_wins_while_single_writer_reads(opening, pending):
    x = opening
    other = x.other()
    other.execute("SET lock_timeout = '1s'")
    with ex._writer(other, x.binding) as owned:
        assert owned
        with pytest.raises(ValueError):
            _begin(x, forbidden, forbidden)

    def interrupt():
        with ex._writer(other, x.binding) as competing:
            assert not competing
        ex.halt(other, x.binding)
        return _transfer(x.current) if pending else x.current

    with pytest.raises(ValueError):
        _begin(x, interrupt, iter(_times(x.start)).__next__)
    assert state(x.db) == ("manual", False, 1)
    assert x.db.execute("SELECT count(*) FROM roth_execution.openings").fetchone() == (1,)


@pytest.mark.parametrize("phase", ["capture", "read", "final"])
def test_earlier_history_rewrite_invalidates_the_complete_witness(opening, monkeypatch, phase):
    x = opening
    other = x.other()
    other.execute("SET lock_timeout = '1s'")
    changes = []
    replay = execution_recovery._capture

    def rewrite():
        # Same bytes, new PostgreSQL row version. A content hash alone would miss it.
        changes.append(other.execute("""
            UPDATE roth_execution.history SET event=event
            WHERE sequence=(SELECT min(sequence) FROM roth_execution.history)
        """).rowcount)
        return x.current

    def capture(ledger, binding):
        image = replay(ledger, binding)
        rewrite()
        return image

    ticks = iter(_times(x.start))

    def clock():
        stamp = next(ticks)
        if phase == "final" and stamp == _times(x.start)[-1]:
            rewrite()
        return stamp

    with monkeypatch.context() as patch:
        if phase == "capture":
            patch.setattr(execution_recovery, "_capture", capture)
        read = {"capture": forbidden, "read": rewrite, "final": lambda: x.current}[phase]
        with pytest.raises(ValueError):
            _begin(x, read, clock)
    assert changes == [1]
    assert ex.capture(x.db, x.binding) == x.before
