"""Native PostgreSQL admission, fresh MVCC snapshots and borrowed-work safety."""
from threading import Event,Thread
from contextlib import nullcontext
import time
import select
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

from sentinel import committed_read, snapshot_scan_admission as gate
from tests.sentinel.test_rolling_snapshot_publisher import pg  # noqa: F401


def test_due_prewarm_kill_does_not_bypass_a_slow_backend_or_restart_reader(pg, monkeypatch):
    """A killed client can leave its real PostgreSQL query alive until completion."""
    from sentinel import opening_prewarm

    child_source = '''
import sys
import psycopg
from sentinel import snapshot_scan_admission as gate
with psycopg.connect(sys.argv[1]) as conn:
    with gate.discretionary(), gate.admitted(conn):
        print(conn.info.backend_pid, flush=True)
        conn.execute('SELECT pg_sleep(3)')
'''
    child = subprocess.Popen([sys.executable, '-B', '-c', child_source, pg.sync_dsn],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    now = datetime.now(timezone.utc)
    cycle = SimpleNamespace(state=SimpleNamespace(value='WAITING_OPEN'),
        historical_state_only=False, plan_id='same-plan', cycle_id='same-cycle',
        control_generation=1, plan_fingerprint='same-fingerprint',
        execute_at=now + timedelta(seconds=1))
    runtime = SimpleNamespace(_opening_warm_process=child, _operational_source_only=True,
        _dual_run_enabled=True, service=SimpleNamespace(_idle_cycle_proof=('owned', cycle)))
    with psycopg.connect(pg.sync_dsn) as observer, psycopg.connect(pg.sync_dsn) as foreground:
        try:
            assert select.select([child.stdout], [], [], 8)[0], 'private reader did not start'
            backend = int(child.stdout.readline())
            deadline = time.monotonic() + 5
            while True:
                state = observer.execute('SELECT wait_event FROM pg_stat_activity WHERE pid=%s',
                                         (backend,)).fetchone()
                observer.rollback()
                if state == ('PgSleep',):
                    break
                assert time.monotonic() < deadline, 'private backend never entered its query'
                time.sleep(.01)
            assert gate.occupied(foreground)
            foreground.rollback()
            # stop() must only signal/poll. Waiting for this optional child would
            # put its kernel/backend teardown on the due financial callback.
            original_wait = child.wait
            with monkeypatch.context() as patch:
                patch.setattr(child, 'wait', lambda *_a, **_k: pytest.fail('blocked due handoff'))
                opening_prewarm.stop(runtime)
                patch.setattr(opening_prewarm.subprocess, 'Popen',
                    lambda *_a, **_k: pytest.fail('started a second due reader'))
                opening_prewarm.start(runtime, now)
            original_wait(timeout=5)
            # The original bounded financial admission still refuses while a
            # dying reader's backend owns the resource; it does not borrow it.
            with pytest.raises((psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)):
                with gate.admitted(foreground, wait_seconds=.05):
                    pytest.fail('foreground bypassed an occupied snapshot resource')
            assert foreground.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            with gate.admitted(foreground, wait_seconds=5):
                assert foreground.execute('SELECT 1').fetchone() == (1,)
            assert cycle.execute_at == now + timedelta(seconds=1)
            assert cycle.plan_id == 'same-plan' and cycle.control_generation == 1
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            child.stdout.close()
            child.stderr.close()


def test_native_admission_serializes_and_acquires_snapshot_after_wait(pg):
    first=psycopg.connect(pg.sync_dsn);second=psycopg.connect(pg.sync_dsn)
    acquired=Event();finished=[]
    with first.transaction():first.execute('CREATE TABLE gate_probe(value integer)')
    def waiting():
        with committed_read.proof_connection(second,serialize_snapshot=True) as proof:
            acquired.set();finished.append(proof.execute('SELECT value FROM gate_probe').fetchall())
    try:
        with gate.admitted(first):
            thread=Thread(target=waiting);thread.start()
            time.sleep(.05);assert not acquired.is_set()
            first.execute('INSERT INTO gate_probe VALUES(7)');first.commit()
        thread.join(timeout=2)
        assert not thread.is_alive() and acquired.is_set() and finished==[[(7,)]]
    finally:
        if 'thread' in locals():thread.join(timeout=2)
        first.rollback();first.execute('DROP TABLE IF EXISTS gate_probe');first.commit()
        first.close();second.close()


def test_native_admission_timeout_and_exception_release_without_timeout_drift(pg):
    first=psycopg.connect(pg.sync_dsn);second=psycopg.connect(pg.sync_dsn)
    try:
        second.execute("SET statement_timeout='37ms'");second.commit()
        with gate.admitted(first):
            with pytest.raises((psycopg.errors.QueryCanceled,psycopg.errors.LockNotAvailable)):
                with gate.admitted(second,wait_seconds=.03):pytest.fail('contended admission was granted')
        assert second.execute('SHOW statement_timeout').fetchone()==('37ms',);second.rollback()
        with pytest.raises(ValueError,match='proof failed'):
            with gate.admitted(first):raise ValueError('proof failed')
        with gate.admitted(second,wait_seconds=.03):pass
    finally:first.close();second.close()


def test_borrowed_transaction_is_not_committed_or_rolled_back(pg):
    connection=psycopg.connect(pg.sync_dsn)
    try:
        connection.execute('CREATE TEMP TABLE untouched(value integer)')
        connection.execute('INSERT INTO untouched VALUES(5)')
        with committed_read.proof_connection(connection,serialize_snapshot=True) as proof:
            assert proof is not connection
            assert proof.execute('SHOW transaction_read_only').fetchone()==('on',)
        assert connection.execute('SELECT * FROM untouched').fetchall()==[(5,)]
    finally:connection.rollback();connection.close()


def test_removed_native_admission_is_detected(pg,monkeypatch):
    original=gate.admitted
    # Retain the competing owner lock, remove only proof-connection admission.
    monkeypatch.setattr(committed_read,'nullcontext',nullcontext)
    def missing(connection,**kwargs):
        return original(connection,**kwargs) if connection is owner[0] else nullcontext()
    owner=[]
    real_connect=psycopg.connect
    def connect(*a,**kw):
        connection=real_connect(*a,**kw)
        if not owner:owner.append(connection)
        return connection
    monkeypatch.setattr(psycopg,'connect',connect)
    monkeypatch.setattr(gate,'admitted',missing)
    with pytest.raises(AssertionError):
        test_native_admission_serializes_and_acquires_snapshot_after_wait(pg)


def test_discretionary_occupancy_is_bound_to_database_namespace_and_owner(pg):
    from sentinel.execution.journal import WRITER_LOCK_KEY
    with (psycopg.connect(pg.sync_dsn) as reader, psycopg.connect(pg.sync_dsn) as other,
          psycopg.connect(pg.sync_dsn.rsplit('/', 1)[0]+'/postgres') as foreign):
        reader.execute('SELECT pg_advisory_lock(%s)', (gate.LOCK_KEY,))
        foreign.execute('SELECT pg_advisory_lock(%s)', (WRITER_LOCK_KEY,))
        other.execute('SELECT pg_advisory_lock(%s,%s)', (0, WRITER_LOCK_KEY))
        assert not gate.occupied(reader)
        assert gate.occupied(other)
        reader.execute('SELECT pg_advisory_unlock(%s)', (gate.LOCK_KEY,))
        assert not gate.occupied(other)
        other.execute('SELECT pg_advisory_lock(%s)', (WRITER_LOCK_KEY,))
        assert gate.occupied(reader)
        other.execute('SELECT pg_advisory_unlock(%s)', (WRITER_LOCK_KEY,))
        assert not gate.occupied(reader)


def test_standing_scan_waiter_reserves_foreground_while_shared_lock_holder_is_excluded(pg):
    with psycopg.connect(pg.sync_dsn) as holder, psycopg.connect(pg.sync_dsn) as worker:
        holder.execute('SELECT pg_advisory_lock_shared(%s)', (gate.LOCK_KEY,))
        assert not gate.occupied(holder)
        thread = Thread(target=lambda:worker.execute('SELECT pg_advisory_lock(%s)', (gate.LOCK_KEY,)))
        thread.start()
        try:
            deadline = time.monotonic()+2
            while not gate.occupied(holder) and time.monotonic()<deadline:
                time.sleep(.01)
            assert gate.occupied(holder)
        finally:
            holder.execute('SELECT pg_advisory_unlock_shared(%s)', (gate.LOCK_KEY,))
            thread.join(3)
        assert not thread.is_alive()


def test_background_scan_releases_slot_to_foreground_at_checkpoint_boundary(pg):
    from sentinel.execution.journal import WRITER_LOCK_KEY
    with psycopg.connect(pg.sync_dsn) as display, psycopg.connect(pg.sync_dsn) as scheduler:
        display.execute('CREATE TEMP TABLE sentinel_processed_sessions(cursor_name text PRIMARY KEY, session date)')
        display.commit()
        received = Event()
        def foreground():
            with gate.admitted(scheduler):
                received.set()
        with gate.discretionary():
            thread = Thread(target=foreground)
            try:
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    with committed_read.proof_connection(display, serialize_snapshot=True):
                        thread.start()
                        deadline = time.monotonic()+3
                        while not gate.occupied(display) and time.monotonic()<deadline:
                            time.sleep(.01)
                        assert gate.occupied(display)
                        committed_read.checkpoint(display, cursor='rolling-daily-checkpoint:v1',
                            read=lambda _: pytest.fail('started another expensive checkpoint'))
            finally:
                if thread.ident is not None:
                    thread.join(3)
            assert received.is_set() and not thread.is_alive()
            scheduler.execute('SELECT pg_advisory_lock(%s)', (WRITER_LOCK_KEY,))
            with pytest.raises(psycopg.errors.LockNotAvailable):
                with gate.admitted(display):
                    pytest.fail('background verifier started while financial writer was active')
            scheduler.execute('SELECT pg_advisory_unlock(%s)', (WRITER_LOCK_KEY,))
            with gate.admitted(display):
                gate.yield_if_contended(display)
