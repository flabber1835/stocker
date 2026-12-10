"""Bounded wake hints for notification work on the dispatcher's owned connection."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import psycopg

from sentinel.automation.parked_wait import CURRENT_PROGRESS_SQL

PARKED_POLL_SECONDS = 8.0
_CLOCK = "WITH sampled AS MATERIALIZED (SELECT clock_timestamp() AS now)"
_DELIVERY_DUE = """
    EXISTS (SELECT 1 FROM sentinel_alert_outbox a
            WHERE a.state='PENDING' AND a.next_attempt_at<=n.now)
    OR EXISTS (SELECT 1 FROM sentinel_alert_outbox a
               WHERE a.state='DELIVERING' AND a.delivery_expires_at<=n.now)
"""
_DUE_SQL = f"{_CLOCK} SELECT {_DELIVERY_DUE} FROM sampled n"
_PULSE_SQL = f"""
{_CLOCK}
SELECT n.now,{_DELIVERY_DUE},
    c.generation,l.holder_id,l.fence_token,x.state,
    COALESCE(c.enabled AND NOT c.kill_switch_engaged AND c.authority_verdict='PASS'
      AND ((l.control_generation=c.generation AND l.expires_at>n.now
            AND i.heartbeat_at BETWEEN n.now-w.duration AND n.now)
           OR ({CURRENT_PROGRESS_SQL}))
      AND right(i.state,9)<>'_CALLBACK' AND i.callback_deadline_at IS NULL
      AND h.id IS NOT NULL AND h.active_identity IS NULL
      AND (requested.cycle_id IS NULL OR (
        x.cycle_id IS NOT NULL AND x.diagnostic->'protected_day_wait' IS NULL
        AND (x.state IN ('SUCCEEDED','SUPERSEDED','MISSED_STATE_ONLY')
             OR (x.state='WAITING_OPEN' AND (x.next_wake_at IS NULL
                  OR x.next_wake_at+w.duration>n.now))))), FALSE),
    CASE WHEN r.incarnation IS NOT NULL AND d.incarnation IS NOT NULL
      AND e.incarnation IS NOT NULL AND k.hmac_sha256 IS NOT NULL
      AND current_setting('session_replication_role')='origin'
      AND NOT pg_is_in_recovery()
      THEN ARRAY[pg_postmaster_start_time()::text,current_database(),current_user::text,
        r.incarnation::text,r.revision::text,r.tableoid::text,r.xmin::text,r.ctid::text,
        d.incarnation::text,d.epoch::text,d.tableoid::text,d.xmin::text,d.ctid::text,
        e.incarnation::text,e.head_seq::text,e.reset_generation::text,
        k.hmac_sha256,k.tableoid::text,k.xmin::text,k.ctid::text,
        c.generation::text,c.certificate_sha256,l.holder_id,l.fence_token::text,
        last.seq::text,last.xmin::text,last.ctid::text]
    END
FROM sampled n CROSS JOIN (SELECT %s::text AS cycle_id) requested
LEFT JOIN sentinel_automation_control c ON c.id=1
LEFT JOIN sentinel_automation_lease l ON l.id=1
LEFT JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id
LEFT JOIN sentinel_automation_cycles x ON x.cycle_id=requested.cycle_id
LEFT JOIN sentinel_alert_health_cursor h ON h.id=1
LEFT JOIN public.sentinel_operational_read_revisions r ON r.scope='PAPER'
LEFT JOIN public.sentinel_operational_ddl_epoch d ON d.id=1
LEFT JOIN public.sentinel_execution_evidence_heads e ON e.domain='OBSERVATION'
LEFT JOIN public.sentinel_execution_evidence_coverage k ON k.domain=e.domain
LEFT JOIN LATERAL (SELECT seq,xmin,ctid FROM sentinel_automation_events
                  ORDER BY seq DESC LIMIT 1) last ON TRUE
CROSS JOIN LATERAL (SELECT GREATEST(interval '1 second',l.expires_at-l.heartbeat_at)
                   AS duration) w
"""


@dataclass(frozen=True)
class Pulse:
    now: datetime
    delivery_due: bool
    control_generation: int | None
    holder: str | None
    fence: int | None
    cycle_state: str | None
    quiet: bool
    key: tuple[str | None, ...] | None


def _read_hint(conn, sql, params):
    if not isinstance(conn, psycopg.Connection):
        return None
    conn.autocommit = True
    try:
        return conn.execute(sql, params).fetchone()
    except psycopg.Error:
        # Optional wake hints must not block the independent delivery path.
        return None
    finally:
        if not conn.closed:
            conn.autocommit = False


def sample(conn, *, cycle_id: str | None) -> Pulse | None:
    """One snapshot and no transaction retained. Failure restores full polling."""
    row = _read_hint(conn, _PULSE_SQL, (cycle_id,))
    if row is None:
        return None
    return Pulse(*row[:-1], tuple(row[-1]) if row[-1] is not None else None)


def delivery_due(conn) -> bool | None:
    """Recheck committed delivery work after an independent observation."""
    row = _read_hint(conn, _DUE_SQL, ())
    return None if row is None else row[0]


@dataclass(frozen=True)
class QuietObservation:
    key: tuple[str | None, ...]
    cycle_id: str | None
    last_database_now: datetime
    started_at: float
    observe_by: float
    authority_expires_at: datetime | None
    parked: bool = False

    def still_quiet(self, pulse: Pulse | None, *, now: float) -> bool:
        return bool(pulse is not None and pulse.quiet and pulse.key == self.key
                    and self.started_at <= now < self.observe_by
                    and pulse.now >= self.last_database_now
                    and (self.authority_expires_at is None
                         or pulse.now < self.authority_expires_at))

    def next_delay(self, *, now: float, poll: float) -> float:
        interval = max(poll, PARKED_POLL_SECONDS) if self.parked else poll
        return min(interval, max(0.0, self.observe_by-now))


def quiet_observation(before: Pulse | None, after: Pulse | None, *, health,
                      started_at: float, poll: float) -> QuietObservation | None:
    """Use two matching wake hints around an actual canonical observation."""
    if (before is None or after is None or before.key is None or before.key != after.key
            or not after.quiet or not health.operational_ready
            or health.policy_state not in {'LEADER_ACTIVE', 'PARKED'} or health.broker_outcome_unresolved
            or health.control_generation != after.control_generation
            or health.leader_holder != after.holder or health.fencing_token != after.fence
            or health.latest_cycle_state != after.cycle_state or health.database_now is None
            or not before.now <= health.database_now <= after.now):
        return None
    return QuietObservation(after.key, health.latest_cycle_id, after.now, started_at,
                            started_at+max(poll, PARKED_POLL_SECONDS),
                            None if health.authority_mode=='PAPER_OBSERVATION_ONLY'
                            else health.authority_expires_at,
                            parked=health.policy_state=='PARKED')
