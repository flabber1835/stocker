"""Separately bounded GET-only account/fill collection; no push credentials."""
from __future__ import annotations

import sys
if __name__ == '__main__' and sys.argv[1:] == ['--health']:
    from sentinel.collector_health import health
    raise SystemExit(health())

import asyncio
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import math
import os
import signal
from threading import Event, Thread
import time
from typing import Literal

from sentinel import supervisor_io
from sentinel.collector_health import HEARTBEAT

DEADLINE_SECONDS = 30
ACCOUNT_SETUP_AND_RECOVERY_SECONDS = 12
IDLE_HEARTBEAT_SECONDS = 15.0
PARKED_ACCOUNT_SECONDS = 180
PARKED_ACCOUNT_RECHECK_SECONDS = 30
OVERRUN_PAUSE_SECONDS = 2.0
CollectionKind = Literal['ACCOUNT', 'FILL', 'ISSUER']
DiagnosticStage = Literal['COLLECT_JOB', 'FAILURE_RECORD']


class _FailureDiagnostics:
    """Six bounded diagnostic slots; never collection or notification authority."""

    def __init__(self) -> None:
        self._last: dict[tuple[CollectionKind, DiagnosticStage], tuple[str, int | None, str | None]] = {}

    def failure(self, kind: CollectionKind, stage: DiagnosticStage, error: BaseException) -> bool:
        try:
            if kind not in {'ACCOUNT', 'FILL', 'ISSUER'} or stage not in {'COLLECT_JOB', 'FAILURE_RECORD'}:
                return False
            observed_at = datetime.now(timezone.utc)
            monotonic_at = time.monotonic()
            diagnostic = supervisor_io._validate_diagnostic(supervisor_io.error_diagnostic(error))
            if (observed_at.utcoffset() != timedelta(0)
                    or type(monotonic_at) not in {int, float}
                    or not math.isfinite(monotonic_at) or monotonic_at < 0):
                return False
            slot = (kind, stage)
            cause = (diagnostic['exception_type'], diagnostic['errno'], diagnostic['sqlstate'])
            if self._last.get(slot) == cause:
                return False
            record = dict(schema='sentinel.execution-collector-diagnostic/1', kind=kind,
                stage=stage, observed_at=observed_at.isoformat(), monotonic_at=monotonic_at,
                error=diagnostic)
            encoded = json.dumps(record, sort_keys=True, separators=(',', ':'), allow_nan=False)
            if len(encoded.encode('utf-8'))+1 > supervisor_io.MAX_RECORD_BYTES:
                return False
            if supervisor_io._pipe_report(encoded) is not True:
                return False
            self._last[slot] = cause
            return True
        except Exception:
            return False

    def collected(self, kind: CollectionKind, result: object) -> None:
        positive = (kind in {'ACCOUNT', 'FILL'} and type(result) is str and result == 'COLLECTED'
                    or kind == 'ISSUER' and type(result) is dict
                    and type(result.get('status')) is str and result['status'] == 'REFRESHED')
        if positive:
            for stage in ('COLLECT_JOB', 'FAILURE_RECORD'):
                self._last.pop((kind, stage), None)


class _PaperAdmission:
    """One bounded read-only session, with no authority to perform a collection."""

    def __init__(self, database_url):
        self.database_url = database_url
        self.conn = None

    def observe(self, read, *, default):
        from sentinel.feed import store
        try:
            if self.conn is None:
                self.conn = store.connect(self.database_url, connect_timeout=2,
                                          statement_timeout_ms=1000)
                self.conn.read_only = True
            with self.conn.transaction(force_rollback=True):
                self.conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                return read(self.conn, now=datetime.now(timezone.utc))
        except Exception:
            self.close()
            return default

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None


def _account_may_park(conn, *, now):
    from sentinel import local_paper
    from sentinel.feed import calendar

    last_session = calendar.latest_closed_session(now)
    session = calendar.next_session(last_session)
    opened, closed = calendar.session_window(session)
    last_closed = calendar.session_window(last_session)[1]
    margin = timedelta(minutes=15)
    if last_closed <= now <= last_closed + margin or opened - margin <= now <= closed:
        return False
    owner = local_paper.bound_account(conn)
    if owner is None:
        return False
    row = conn.execute("""
        WITH latest AS MATERIALIZED (
            SELECT cycle_id,state,prepare_at,execute_at,next_wake_at,control_generation,
                   deployment_id,broker,broker_account_id,takeover_epoch,
                   certificate_sha256,rollout_mode,rollout_version,config_sha256
            FROM sentinel_automation_cycles
            WHERE NOT historical_state_only AND
                  (deployment_id,broker,broker_account_id,takeover_epoch) = (%s,%s,%s,%s)
            ORDER BY decision_session DESC,created_at DESC,cycle_id DESC LIMIT 1
        )
        SELECT c.state,c.prepare_at,c.execute_at,c.next_wake_at,
               NOT EXISTS (SELECT FROM sentinel_commands
                   WHERE state IN ('SEND_PENDING','ACKNOWLEDGED','PARTIALLY_FILLED',
                                   'CANCEL_PENDING','UNKNOWN'))
               AND NOT EXISTS (SELECT FROM sentinel_automation_cycles other
                   WHERE NOT other.historical_state_only AND other.cycle_id<>c.cycle_id
                     AND other.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING','PLAN_READY',
                                         'WAITING_OPEN','EXECUTING','RECONCILING','RETRY_WAIT'))
               AND NOT EXISTS (
                   SELECT FROM sentinel_automation_cycles blocked
                   LEFT JOIN LATERAL (
                       SELECT to_state,control_generation,fence_token
                       FROM sentinel_automation_cycle_events
                       WHERE cycle_id=blocked.cycle_id ORDER BY seq DESC LIMIT 1
                   ) terminal ON TRUE
                   WHERE NOT blocked.historical_state_only AND blocked.state='BLOCKED'
                     AND (blocked.control_generation>=control.generation
                          OR terminal.to_state IS DISTINCT FROM 'BLOCKED'
                          OR terminal.control_generation<blocked.control_generation
                          OR terminal.fence_token IS DISTINCT FROM blocked.last_fence_token
                          OR EXISTS (SELECT FROM sentinel_automation_cycle_events event
                              WHERE event.cycle_id=blocked.cycle_id AND event.to_state='BLOCKED'
                                AND event.control_generation>=control.generation)))
        FROM latest c JOIN sentinel_automation_control control ON control.id=1
        WHERE control.enabled AND NOT control.kill_switch_engaged AND control.authority_verdict='PASS'
          AND (c.control_generation,c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,
               c.certificate_sha256,c.rollout_mode,c.rollout_version,c.config_sha256)
            = (control.generation,control.deployment_id,control.broker,control.broker_account_id,
               control.takeover_epoch,control.certificate_sha256,control.rollout_mode,
               control.rollout_version,control.config_sha256)
        """, (owner.deployment_id, owner.broker, owner.broker_account_id,
              owner.takeover_epoch)).fetchone()
    if row is None or not row[4]:
        return False
    state, prepare, execute, wake, _ = row
    # Completed obligations need no timing estimate. A waiting obligation
    # needs a future opening and may carry an earlier wake.
    return state == 'SUCCEEDED' or (
        state == 'WAITING_OPEN' and execute is not None and execute > now + margin
        and all(value is None or not now <= value <= now + margin for value in (prepare, wake)))


def record_stall(kind, reason):
    from sentinel import account_collection_incidents
    from sentinel.feed import store
    from sentinel.automation import outbox
    conn = store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=2000)
    try:
        if kind == 'ACCOUNT':
            account_collection_incidents.record_failure(conn, reason=reason, stage='COLLECT_JOB')
        else:
            outbox.enqueue(conn,idempotency_key='fill-notification-collection:'+reason,
                event_type='FILL_NOTIFICATION_COLLECTION_FAILED',severity='WARN',payload={'reason':reason})
    finally:
        conn.rollback();conn.close()


def collect_once(kind, fill_rotation=0, *, reader=None, config=None, connection_factory=None):
    """Existing execution collectors keep their binding and native receipt rules."""
    from sentinel.config import SentinelConfig
    from sentinel.feed import store
    config = config or SentinelConfig.from_env()
    config.trading_endpoint  # Refuse unknown origins before any collector I/O.
    factory = connection_factory or store.connect
    conn = factory(config.database_url,connect_timeout=3,statement_timeout_ms=2000)
    try:
        if kind == 'ISSUER':
            from sentinel.execution import issuer_refresh
            from sentinel.feed.issuer_refresh import CONTACT_ENV
            return issuer_refresh.collect(conn, email=os.environ.get(CONTACT_ENV, ''))
        if kind == 'ACCOUNT':
            from sentinel import account_collection_incidents
            from sentinel.execution import account_status as module
        elif kind == 'FILL':
            from sentinel.automation import outbox
            from sentinel.execution import fill_notifications as module
        else:
            raise KeyError(kind)
        try:
            options = ({'report_reservation_recheck': True} if kind == 'ACCOUNT'
                       else {'rotation': fill_rotation})
            result = asyncio.run(module.collect(conn,config=config,reader=reader, **options))
            if kind == 'ACCOUNT' and result is False:
                return 'NOT_BOUND'
            if kind == 'ACCOUNT' and result == module.SAMPLE_SUPERSEDED:
                return result
            return (module.RESERVATION_RECHECK
                    if kind == 'ACCOUNT' and result == module.RESERVATION_RECHECK
                    else 'COLLECTED')
        except Exception as exc:
            conn.rollback()
            if kind == 'ACCOUNT':
                if isinstance(exc, module.AccountEvidenceBusy):
                    reason = ('ACCOUNT_EVIDENCE_LOCK_TIMEOUT' if str(exc) == 'ACCOUNT_EVIDENCE_LOCK_TIMEOUT'
                              else 'ACCOUNT_EVIDENCE_PUBLICATION_EXPIRED')
                    account_collection_incidents.record_failure(conn, reason=reason, stage='PERSIST_ACCOUNT',
                        sqlstate='55P03' if reason == 'ACCOUNT_EVIDENCE_LOCK_TIMEOUT' else None,
                        dependency=exc.dependency,lock_timeouts=exc.lock_timeouts, blocker=exc.blocker)
                else:
                    account_collection_incidents.record_failure(conn, reason=type(exc).__name__, stage='COLLECT_ACCOUNT',
                        sqlstate=supervisor_io.error_diagnostic(exc)['sqlstate'])
                return 'REFUSED'
            typed = isinstance(exc,module.FillNotificationRefused)
            reason = str(exc) if typed else type(exc).__name__
            outbox.enqueue(conn,idempotency_key='fill-notification-collection:'+reason,
                event_type='FILL_NOTIFICATION_COLLECTION_FAILED',
                severity='CRITICAL' if typed else 'WARN',payload={'reason':reason})
            return 'REFUSED'
    finally:
        conn.rollback(); conn.close()


def _due_collection(jobs, due, now, completed):
    """Oldest due first; fill latency wins ties, each job runs once per sweep."""
    priority = {'FILL': 0, 'ACCOUNT': 1, 'ISSUER': 2}
    ready = [job for job in jobs if job[1] and job[0] not in completed and now >= due[job[0]]]
    return min(ready, key=lambda job: (due[job[0]], priority[job[0]]), default=None)


def _collection_delay(jobs, due, now):
    next_due = min((due[kind] for kind, enabled, *_ in jobs if enabled), default=math.inf)
    remaining = next_due - now
    if remaining <= 0:
        return OVERRUN_PAUSE_SECONDS
    return min(IDLE_HEARTBEAT_SECONDS, remaining)


def run(*, stopped=None, runner=supervisor_io.run, clock=time.monotonic):
    from sentinel import local_paper
    from sentinel.config import trading_endpoint, DEFAULT_BASE_URL
    from sentinel.execution import fill_notifications
    from sentinel.trading_environment import TradingEnvironment

    if os.environ.get('SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY'):
        raise ValueError('execution collector must not hold push signing credentials')
    stopped = stopped or Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.set())
    live = trading_endpoint(os.environ.get('ALPACA_BASE_URL', DEFAULT_BASE_URL)).environment is TradingEnvironment.LIVE
    separate_fill = bool(os.environ.get(fill_notifications.SINCE_ENV)) and (live or local_paper.enabled())
    if not separate_fill:
        return _run_collections(stopped=stopped, runner=runner, clock=clock)

    def lane_runner():
        if runner is supervisor_io.run:
            return partial(runner, unreaped=[], cancelled=stopped.is_set)
        return runner

    errors = []

    def fill_lane():
        try:
            _run_collections(stopped=stopped, runner=lane_runner(), clock=clock, fills_only=True)
        except BaseException as exc:
            errors.append(exc)
            stopped.set()

    worker = Thread(target=fill_lane, name='sentinel-fill-collector')
    worker.start()
    try:
        result = _run_collections(stopped=stopped, runner=lane_runner(), clock=clock, include_fill=False)
    finally:
        stopped.set()
        worker.join()
    if errors:
        raise errors[0]
    return result


def _run_collections(*, stopped, runner, clock, fills_only=False, include_fill=True):
    from sentinel import local_paper
    from sentinel.execution import account_status, fill_notifications, issuer_refresh, opening_display
    from sentinel.feed.issuer_refresh import CONTACT_ENV
    from sentinel.config import trading_endpoint, DEFAULT_BASE_URL
    from sentinel.trading_environment import TradingEnvironment
    due = {'ACCOUNT':float('-inf'),'FILL':float('-inf'),'ISSUER':float('-inf')}
    diagnostics = _FailureDiagnostics()
    reservation_retry = False
    fill_rotation = 0
    parked_recheck_at = float('-inf')
    last_account_success = None
    database_url = os.environ.get('SENTINEL_DATABASE_URL', '')
    paper = local_paper.enabled()
    admission = _PaperAdmission(database_url) if paper and database_url else None
    paper_account_deadline = (ACCOUNT_SETUP_AND_RECOVERY_SECONDS + opening_display.TIMEOUT_SECONDS
                              + account_status.DEADLINE_SECONDS + account_status.PUBLICATION_SECONDS)
    try:
        while not stopped.is_set():
            live = trading_endpoint(os.environ.get('ALPACA_BASE_URL', DEFAULT_BASE_URL)).environment is TradingEnvironment.LIVE
            jobs = (
                    ('ACCOUNT',not fills_only and (live or paper),account_status.POLL_SECONDS,
                     DEADLINE_SECONDS if live else paper_account_deadline),
                    ('FILL',include_fill and bool(os.environ.get(fill_notifications.SINCE_ENV)),fill_notifications.POLL_SECONDS,
                     DEADLINE_SECONDS),
                    ('ISSUER',not fills_only and (live or paper) and bool(os.environ.get(CONTACT_ENV)),3600,
                     issuer_refresh.DEADLINE_SECONDS))
            now = clock()
            if (admission is not None and last_account_success is not None
                    and parked_recheck_at <= now < last_account_success + PARKED_ACCOUNT_SECONDS):
                quiet = admission.observe(_account_may_park, default=False)
                interval = PARKED_ACCOUNT_SECONDS if quiet else account_status.POLL_SECONDS
                due['ACCOUNT'] = last_account_success + interval
                parked_recheck_at = clock() + PARKED_ACCOUNT_RECHECK_SECONDS
                active_due = last_account_success + account_status.POLL_SECONDS
                if now < active_due:
                    parked_recheck_at = min(parked_recheck_at, active_due)
            completed = set()
            while not stopped.is_set():
                selected = _due_collection(jobs, due, clock(), completed)
                if selected is None:
                    break
                kind, _, interval, timeout = selected
                completed.add(kind)
                job_started = clock()
                due[kind] = job_started + interval
                args = (kind,)
                if kind == 'FILL':
                    if admission is not None and not admission.observe(
                            fill_notifications.paper_work_pending, default=True):
                        continue
                    args += (fill_rotation,)
                    fill_rotation += 1
                try:
                    result = runner(collect_once,*args,timeout=timeout,start_method='spawn')
                    if kind == 'ACCOUNT':
                        last_account_success = job_started if result == 'COLLECTED' else None
                        # Until the first active deadline approaches, the
                        # outcome of an eligibility read cannot schedule work.
                        parked_recheck_at = job_started + max(
                            0, account_status.POLL_SECONDS - PARKED_ACCOUNT_RECHECK_SECONDS)
                        recheck = result == account_status.RESERVATION_RECHECK
                        if recheck and not reservation_retry:
                            due[kind] = min(due[kind], clock() + account_status.RESERVATION_RECHECK_SECONDS)
                        reservation_retry = recheck and not reservation_retry
                        if recheck:
                            result = 'COLLECTED'
                    diagnostics.collected(kind, result)
                    if kind == 'ISSUER' and isinstance(result,dict):
                        retry = result.get('retry_after_seconds')
                        if type(retry) is int and 60 <= retry <= 86400:
                            due[kind] = clock()+retry
                except Exception as exc:
                    if isinstance(exc, supervisor_io.ObservationCancelled) and stopped.is_set():
                        break
                    if kind == 'ACCOUNT':
                        last_account_success = None
                    # No dependency response or credential is emitted. Existing
                    # account freshness expires; no invented observation replaces it.
                    diagnostics.failure(kind, 'COLLECT_JOB', exc)
                    supervisor_io.report('execution collector unavailable: '+type(exc).__name__)
                    if stopped.is_set():
                        break
                    if kind != 'ISSUER':
                        try:
                            runner(record_stall,kind,type(exc).__name__,timeout=5,start_method='spawn')
                        except Exception as recording_error:
                            if isinstance(recording_error, supervisor_io.ObservationCancelled) and stopped.is_set():
                                break
                            diagnostics.failure(kind, 'FAILURE_RECORD', recording_error)
                            supervisor_io.report('execution collection failure receipt unavailable')
                if not fills_only:
                    HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(),encoding='ascii')
            if not fills_only:
                HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(),encoding='ascii')
            delay = _collection_delay(jobs, due, clock())
            if admission is not None and last_account_success is not None:
                delay = min(delay, max(0, parked_recheck_at - clock()))
            stopped.wait(delay)
    finally:
        if admission is not None:
            admission.close()
        if not fills_only:
            HEARTBEAT.unlink(missing_ok=True)
    return 0


def health():
    from sentinel.collector_health import health as probe
    return probe(target=HEARTBEAT)


if __name__ == '__main__':
    import sys
    raise SystemExit(health() if sys.argv[1:] == ['--health'] else run())
