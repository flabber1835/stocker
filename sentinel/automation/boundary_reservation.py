"""Read-only authority facts for scheduling optional market-boundary work."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sentinel.automation.callback_observation import ENABLED


_BOUND_CYCLE = """
FROM sentinel_automation_cycles c
JOIN sentinel_automation_control a ON a.id=1
JOIN sentinel_account_binding b ON b.id=1
  AND (b.deployment_id,b.broker,b.broker_account_id,b.takeover_epoch)
      =(c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch)
"""
_CURRENT_CERTIFIED_CYCLE = """
a.generation=c.control_generation AND a.certificate_sha256=c.certificate_sha256
AND a.config_sha256=c.config_sha256
"""
_CURRENT_LEASE = """
JOIN sentinel_automation_lease l ON l.id=1 AND l.control_generation=a.generation
"""
_APPROVED_PAPER = f"""
{ENABLED} AND b.broker='alpaca' AND b.ownership_state='SENTINEL_OWNED'
AND (a.deployment_id,a.broker,a.broker_account_id,a.takeover_epoch)
    =(b.deployment_id,b.broker,b.broker_account_id,b.takeover_epoch)
"""


class ReservationKind(StrEnum):
    OPENING = 'OPENING'
    SETTLED = 'SETTLED'
    CALLBACK = 'CALLBACK'
    SOURCE_JOB = 'SOURCE_JOB'


@dataclass(frozen=True)
class Reservation:
    kind: ReservationKind
    cycle_id: str
    deadline: datetime


def _preparation_window(clock):
    return f"c.prepare_at<={clock} AND {clock}<c.execution_open_at"


def verifier_open(conn, now):
    """The current certified cycle may defer a new optional opening scan."""
    cycle = conn.execute(f"""
        WITH sampled AS MATERIALIZED (
            SELECT %s::timestamptz AS at,clock_timestamp() AS database_now
        )
        SELECT c.state,c.execution_open_at,c.execute_at,c.execution_close_at,c.next_wake_at,
               c.diagnostic->>'retry_phase',c.cycle_id,l.expires_at
        {_BOUND_CYCLE}
        {_CURRENT_LEASE}
        CROSS JOIN sampled
        WHERE {_APPROVED_PAPER} AND ({_CURRENT_CERTIFIED_CYCLE})
          AND l.expires_at>GREATEST(sampled.database_now,sampled.at)
          AND c.effective_session=(sampled.at AT TIME ZONE 'America/New_York')::date
        ORDER BY c.created_at DESC,c.cycle_id DESC LIMIT 1
        """, (now,)).fetchone()
    if cycle is None:
        return None
    state, opened, execute, closed, wake, retry, cycle_id, lease_expiry = cycle
    cutoff = min(closed, opened + timedelta(minutes=10))
    if not opened <= execute < cutoff or not execute - timedelta(seconds=90) <= now < cutoff:
        return None
    scheduled_open = state == 'WAITING_OPEN' and now <= execute + timedelta(seconds=15)
    executing = state in {'EXECUTING', 'RECONCILING'}
    recovery_due = (state == 'RETRY_WAIT' and retry == 'RECOVER' and wake is not None
                    and wake <= now + timedelta(seconds=30))
    if scheduled_open or executing or recovery_due:
        return Reservation(ReservationKind.OPENING, cycle_id, min(cutoff, lease_expiry))
    return None


def verifier_close(conn, now, *, lead_seconds):
    """Defer optional scans for the exact closing boundary or a live callback."""
    from sentinel.automation.callback_observation import active_instance
    row = conn.execute(f"""
        WITH tick AS MATERIALIZED (
            SELECT %s::timestamptz AS at, clock_timestamp() AS database_now
        ), market AS (
            SELECT at, database_now, (at AT TIME ZONE 'America/New_York')::date AS session
            FROM tick
        )
        SELECT c.cycle_id, CASE WHEN c.effective_session=market.session THEN 'SETTLED'
                    WHEN c.state='RETRY_WAIT' AND c.diagnostic->>'retry_phase'='REFRESH'
                        THEN 'SOURCE_JOB' ELSE 'CALLBACK' END,
               CASE WHEN c.effective_session=market.session
                        THEN LEAST(c.execution_close_at+INTERVAL '60 seconds',l.expires_at)
                    WHEN c.state='RETRY_WAIT' AND c.diagnostic->>'retry_phase'='REFRESH'
                        THEN LEAST(c.next_wake_at,c.execution_open_at,l.expires_at)
                    ELSE LEAST(s.callback_deadline_at,c.execution_open_at,l.expires_at) END,
               c.decision_session,c.prepare_at
        {_BOUND_CYCLE}
        {_CURRENT_LEASE}
        LEFT JOIN sentinel_automation_service_instances s ON s.instance_id=l.holder_id
        CROSS JOIN market
        WHERE {_APPROVED_PAPER}
          AND l.expires_at>GREATEST(market.database_now,market.at)
          AND (
              (c.effective_session=market.session AND c.state='SUCCEEDED'
               AND market.at>=c.execution_close_at-make_interval(secs=>%s)
               AND market.at<c.execution_close_at+INTERVAL '60 seconds'
               AND (({_CURRENT_CERTIFIED_CYCLE})
                    OR (c.control_generation<a.generation AND NOT c.historical_state_only
                        AND c.failure_code IS NULL AND c.last_clean_reconciliation_id IS NOT NULL
                        AND c.completed_at BETWEEN c.execute_at AND market.at
                        AND EXISTS (SELECT 1 FROM sentinel_automation_events current_release
                            WHERE current_release.generation=a.generation AND current_release.action='KILL_RELEASED'
                              AND current_release.at>=a.enabled_at
                              AND current_release.at BETWEEN c.completed_at AND market.at
                              AND current_release.detail @> jsonb_build_object(
                                  'deployment_id',a.deployment_id,'broker',a.broker,
                                  'broker_account_id',a.broker_account_id,'takeover_epoch',a.takeover_epoch,
                                  'config_sha256',a.config_sha256,'certificate_sha256',a.certificate_sha256))
                        AND EXISTS (SELECT 1 FROM sentinel_execution_plans p
                            WHERE p.plan_id=c.plan_id AND p.decision_session=c.decision_session
                              AND p.effective_session=c.effective_session
                              AND (p.deployment_id,p.broker,p.broker_account_id,p.takeover_epoch)
                                  =(c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch))
                        AND EXISTS (SELECT 1 FROM sentinel_automation_events e
                            WHERE e.generation=c.control_generation AND e.action='KILL_RELEASED'
                              AND e.at<=c.completed_at AND e.detail @> jsonb_build_object(
                                  'deployment_id',c.deployment_id,'broker',c.broker,
                                  'broker_account_id',c.broker_account_id,'takeover_epoch',c.takeover_epoch,
                                  'config_sha256',c.config_sha256,'certificate_sha256',c.certificate_sha256)))))
              OR
              (({_CURRENT_CERTIFIED_CYCLE}) AND c.decision_session=market.session
               AND ({_preparation_window('market.at')})
               AND ((c.state='RETRY_WAIT' AND c.plan_id IS NULL AND c.last_fence_token=l.fence_token
                     AND c.failure_code IN ('ClosingDataPending','RefreshPublicationPinUnavailable')
                     AND c.diagnostic->>'retry_phase'='REFRESH' AND c.next_wake_at>market.at)
                    OR ((c.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING')
                         OR (c.state='RETRY_WAIT' AND c.plan_id IS NULL
                             AND c.failure_code='PreflightPublicationPinUnavailable'
                             AND c.diagnostic->>'retry_phase'='PREFLIGHT_RECOVER'
                             AND c.next_wake_at<=s.callback_started_at))
                        AND ({active_instance('market.database_now')})
                        AND s.callback_started_at<=market.at AND s.callback_deadline_at>market.at)))
          )
        ORDER BY (c.state='RETRY_WAIT' AND c.diagnostic->>'retry_phase'='REFRESH'),
                 c.created_at DESC,c.cycle_id DESC LIMIT 1
        """, (now, lead_seconds)).fetchone()
    if row is None:
        return None
    cycle_id, kind, deadline, session, prepare_at = row
    if kind == 'SOURCE_JOB':
        deadline = _publisher_deadline(conn, now, session, prepare_at, deadline)
    return Reservation(ReservationKind(kind), cycle_id, deadline) if deadline is not None and now < deadline else None


def _publisher_deadline(conn, now, session, prepare_at, deadline):
    """Yield optional work only to the current, registered successor's live job."""
    from sentinel.feed import calendar, rolling_jobs
    rows = conn.execute("""
        SELECT j.request,j.request_sha256,j.created_at,LEAST(j.lease_until,j.deadline)
        FROM sentinel_snapshot_jobs j
        JOIN sentinel_operational_snapshot_jobs o USING(job_id)
        JOIN sentinel_snapshot_workers w ON w.job_id=j.job_id AND w.owner=j.owner
        WHERE j.owner IS NOT NULL AND j.fence>0
          AND j.state IN ('ACQUIRING','STAGING','VALIDATING','READY')
          AND j.publication_version IS NULL AND j.created_at BETWEEN %s AND %s
          AND j.lease_until>GREATEST(%s,clock_timestamp()) AND j.lease_until<=j.deadline
          AND j.request#>>'{window,sessions,-1}'=%s
          AND j.request->>'expected_publication_version'=(SELECT max(version)::text
                FROM sentinel_corpus_publications)
        LIMIT 2""", (prepare_at, now, now, str(session))).fetchall()
    if len(rows) != 1:
        return None
    raw, sha, created, job_deadline = rows[0]
    try:
        request = rolling_jobs.PreparationRequest.model_validate(raw)
        if (request.request_sha256 == sha and request.window.end == session
                and calendar.session_window(session.isoformat())[1] <= created):
            return min(deadline, job_deadline)
    except (TypeError, ValueError):
        pass
    return None


def retention_preparation_pending(conn):
    """Protect possible preparation independently of verifier deferral."""
    if conn.execute("SELECT to_regclass('sentinel_automation_cycles')").fetchone()[0] is None:
        return False
    return conn.execute(f"""
        SELECT EXISTS (
            SELECT 1
            {_BOUND_CYCLE}
            WHERE a.enabled AND NOT a.kill_switch_engaged
              AND ({_CURRENT_CERTIFIED_CYCLE})
              AND ({_preparation_window('statement_timestamp()')})
              AND (c.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING','PLAN_READY')
                   OR c.state='RETRY_WAIT' AND c.diagnostic->>'retry_phase' IN
                       ('PREFLIGHT_RECOVER','REFRESH','PREPARE'))
        )
        """).fetchone()[0] is True
