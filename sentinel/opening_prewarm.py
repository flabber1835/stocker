"""One broker-free verification of a waiting plan after scheduler startup."""
from __future__ import annotations

from datetime import timedelta
import json
import os
import signal
import subprocess
import sys

RESOURCE_DEFERRED = 75
RETRY_DELAY = timedelta(minutes=1)


def start(runtime, now):
    """Called only by the leader after the scheduler proved an idle cycle."""
    child = getattr(runtime, '_opening_warm_process', None)
    if child is not None:
        code = child.poll()
        if code is None:
            return
        runtime._opening_warm_process = None
        if code == RESOURCE_DEFERRED:
            runtime._opening_warm_attempted = None
            runtime._opening_warm_retry_at = now + RETRY_DELAY
    if (not getattr(runtime, '_operational_source_only', False)
            or not (runtime._dual_run_enabled or getattr(runtime, '_live_run_enabled', False))):
        return
    service = getattr(runtime, 'service', None)
    canonical = getattr(service, '_released_wait_enabled', False)
    proof = getattr(service, '_idle_cycle_proof', None)
    cycle = (getattr(service, '_canonical_waiting_cycle', None) if canonical
             else proof[1] if proof else None)
    if cycle is None:
        return
    if canonical:
        from sentinel.automation.parked_wait import PREWARM_LEAD
        if cycle.execute_at - now > PREWARM_LEAD:
            return
    identity = (cycle.cycle_id, cycle.plan_id, cycle.control_generation, cycle.plan_fingerprint)
    if (cycle.state.value != 'WAITING_OPEN' or cycle.historical_state_only or not cycle.plan_id
            or cycle.execute_at - now <= timedelta(minutes=3)
            or getattr(runtime, '_opening_warm_attempted', None) == identity
            or now < getattr(runtime, '_opening_warm_retry_at', now)):
        return
    runtime._opening_warm_attempted = identity
    try:
        expected = [json.dumps(identity[1:])] if canonical else []
        runtime._opening_warm_process = subprocess.Popen(
            [sys.executable, '-m', __name__, str(os.getpid()), *expected, cycle.cycle_id],
            stdin=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        runtime._opening_warm_attempted = None
        runtime._opening_warm_retry_at = now + RETRY_DELAY
        print(f'opening prewarm unavailable: {type(exc).__name__}', file=sys.stderr, flush=True)


def stop(runtime):
    child = getattr(runtime, '_opening_warm_process', None)
    if child is not None:
        if child.poll() is None:
            child.kill()
        # The reader has its own exec'd process and owns no financial permit.
        # poll() reaps without making a due callback wait for kernel I/O.
        if child.poll() is not None:
            runtime._opening_warm_process = None


def verify_waiting(conn, *, cycle_id, observation_id, starting_cash, expected=None):
    from sentinel import dual_reconciliation, prepared_opening_material, snapshot_scan_admission
    from sentinel.automation import store
    from sentinel.execution import feed_inputs, journal
    cycle = store.load_cycle(conn, cycle_id)
    now = conn.execute('SELECT clock_timestamp()').fetchone()[0]
    if (cycle.state.value != 'WAITING_OPEN' or cycle.historical_state_only or not cycle.plan_id
            or cycle.execute_at - now <= timedelta(minutes=2)):
        return
    if expected is not None:
        control = store.load_control(conn)
        if ([cycle.plan_id, cycle.control_generation, cycle.plan_fingerprint] != expected
                or not control.enabled or control.kill_switch_engaged
                or control.generation != cycle.control_generation):
            return
    signal.alarm(min(240, int((cycle.execute_at - now).total_seconds()) - 60))
    with snapshot_scan_admission.discretionary(), prepared_opening_material.cycle(cycle), feed_inputs.pinned(conn, commit=False):
        plan = journal.latest_plan(conn)
        if plan is None or plan.plan_id != cycle.plan_id or plan.fingerprint() != cycle.plan_fingerprint:
            return
        dual_reconciliation.require_plan_matches_verified_shadow(conn, plan=plan,
            observation_id=observation_id, starting_cash=starting_cash)


def main():
    from sentinel import supervisor_io
    from sentinel.config import SentinelConfig
    from sentinel.feed import store
    from sentinel.snapshot_scan_admission import DiscretionaryScanDeferred
    supervisor_io._parent_death(int(sys.argv[1]))
    signal.alarm(240)
    config = SentinelConfig.from_env()
    try:
        with store.connect(config.database_url, connect_timeout=2, statement_timeout_ms=45000) as conn:
            conn.read_only = True
            verify_waiting(conn, cycle_id=sys.argv[-1],
                observation_id=os.environ.get('SENTINEL_SHADOW_OBSERVATION_ID', 'primary'),
                starting_cash=os.environ.get('SENTINEL_SHADOW_STARTING_CASH', '50000'),
                expected=json.loads(sys.argv[2]) if len(sys.argv) == 4 else None)
    except DiscretionaryScanDeferred:
        print('opening prewarm deferred: scan resource is occupied', file=sys.stderr, flush=True)
        return RESOURCE_DEFERRED
    except Exception as exc:
        # The foreground retains the canonical proof path. Log no account data.
        print(f'opening prewarm incomplete: {type(exc).__name__}', file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
