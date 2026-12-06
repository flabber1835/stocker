"""Separately bounded GET-only account/fill collection; no push credentials."""
from __future__ import annotations

import sys
if __name__ == '__main__' and sys.argv[1:] == ['--health']:
    from sentinel.collector_health import health
    raise SystemExit(health())

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
import os
import signal
from threading import Event
import time
from typing import Literal

from sentinel import supervisor_io
from sentinel.collector_health import HEARTBEAT

DEADLINE_SECONDS = 30
ACCOUNT_SETUP_AND_RECOVERY_SECONDS = 12
IDLE_HEARTBEAT_SECONDS = 5.0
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
    from sentinel.execution import account_status, fill_notifications, issuer_refresh, opening_display
    from sentinel.feed.issuer_refresh import CONTACT_ENV
    from sentinel.config import trading_endpoint, DEFAULT_BASE_URL
    from sentinel.trading_environment import TradingEnvironment
    if os.environ.get('SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY'):
        raise ValueError('execution collector must not hold push signing credentials')
    stopped = stopped or Event()
    for signum in (signal.SIGTERM,signal.SIGINT):
        signal.signal(signum,lambda *_:stopped.set())
    due = {'ACCOUNT':float('-inf'),'FILL':float('-inf'),'ISSUER':float('-inf')}
    diagnostics = _FailureDiagnostics()
    reservation_retry = False
    fill_rotation = 0
    paper_account_deadline = (ACCOUNT_SETUP_AND_RECOVERY_SECONDS + opening_display.TIMEOUT_SECONDS
                              + account_status.DEADLINE_SECONDS + account_status.PUBLICATION_SECONDS)
    try:
        while not stopped.is_set():
            live = trading_endpoint(os.environ.get('ALPACA_BASE_URL', DEFAULT_BASE_URL)).environment is TradingEnvironment.LIVE
            jobs = (
                    ('ACCOUNT',live or local_paper.enabled(),account_status.POLL_SECONDS,
                     DEADLINE_SECONDS if live else paper_account_deadline),
                    ('FILL',bool(os.environ.get(fill_notifications.SINCE_ENV)),fill_notifications.POLL_SECONDS,
                     DEADLINE_SECONDS),
                    ('ISSUER',(live or local_paper.enabled()) and bool(os.environ.get(CONTACT_ENV)),3600,
                     issuer_refresh.DEADLINE_SECONDS))
            completed = set()
            while not stopped.is_set():
                selected = _due_collection(jobs, due, clock(), completed)
                if selected is None:
                    break
                kind, _, interval, timeout = selected
                completed.add(kind)
                due[kind] = clock()+interval
                args = (kind,)
                if kind == 'FILL':
                    args += (fill_rotation,)
                    fill_rotation += 1
                try:
                    result = runner(collect_once,*args,timeout=timeout,start_method='spawn')
                    if kind == 'ACCOUNT':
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
                    # No dependency response or credential is emitted. Existing
                    # account freshness expires; no invented observation replaces it.
                    diagnostics.failure(kind, 'COLLECT_JOB', exc)
                    supervisor_io.report('execution collector unavailable: '+type(exc).__name__)
                    if kind != 'ISSUER':
                        try:
                            runner(record_stall,kind,type(exc).__name__,timeout=5,start_method='spawn')
                        except Exception as recording_error:
                            diagnostics.failure(kind, 'FAILURE_RECORD', recording_error)
                            supervisor_io.report('execution collection failure receipt unavailable')
                HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(),encoding='ascii')
            HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(),encoding='ascii')
            stopped.wait(_collection_delay(jobs, due, clock()))
    finally:
        HEARTBEAT.unlink(missing_ok=True)
    return 0


def health():
    from sentinel.collector_health import health as probe
    return probe(target=HEARTBEAT)


if __name__ == '__main__':
    import sys
    raise SystemExit(health() if sys.argv[1:] == ['--health'] else run())
