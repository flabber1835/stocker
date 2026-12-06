"""Observe whether a previously verified PAPER waiting interval still exists."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from sentinel.automation.model import (
    CycleState, LeaderPermit, SessionSchedule, TickAction, TickResult,
)


SECONDS = 30
MAX_CYCLES = 64
MAX_EVENTS = 2048
_TERMINAL_STATES = frozenset({
    CycleState.SUCCEEDED, CycleState.MISSED_STATE_ONLY, CycleState.SUPERSEDED,
})
_TABLES = [
    "sentinel_automation_control", "sentinel_automation_lease",
    "sentinel_automation_cycles", "sentinel_automation_cycle_events",
    "sentinel_commands", "sentinel_operational_read_revisions",
    "sentinel_operational_ddl_epoch",
]


@dataclass(frozen=True)
class Observation:
    cycle_id: str
    database_at: datetime
    versions: tuple


def observe(conn, permit: LeaderPermit, *, now: datetime,
            maximum_clock_skew_seconds: int) -> Observation | None:
    """One bounded read transaction. Unsupported evidence takes the normal path."""
    if (not isinstance(conn, psycopg.Connection) or conn.autocommit
            or conn.row_factory is not tuple_row
            or conn.info.transaction_status != TransactionStatus.IDLE):
        return None
    try:
        with conn.transaction(force_rollback=True):
            conn.execute("SET LOCAL statement_timeout='750ms'")
            row = conn.execute("""
                WITH relations AS MATERIALIZED (
                    SELECT c.oid,c.xmin,c.ctid,pg_relation_filenode(c.oid) AS file
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relname=ANY(%s::name[])
                      AND c.relkind='r' AND c.relpersistence='p'
                      AND NOT (c.relrowsecurity OR c.relforcerowsecurity
                               OR c.relhasrules OR c.relispartition)
                      AND NOT EXISTS (SELECT FROM pg_catalog.pg_inherits i
                                      WHERE c.oid IN (i.inhparent,i.inhrelid))
                ), newest AS MATERIALIZED (
                    SELECT cycle_id,state,decision_session,created_at,control_generation,
                           deployment_id,broker,broker_account_id,takeover_epoch
                    FROM public.sentinel_automation_cycles WHERE NOT historical_state_only
                    ORDER BY decision_session DESC,created_at DESC LIMIT 1
                ), cycles AS MATERIALIZED (
                    SELECT c.cycle_id,c.tableoid,c.xmin,c.ctid
                    FROM public.sentinel_automation_cycles c JOIN newest w ON
                        (c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,c.decision_session)
                        =(w.deployment_id,w.broker,w.broker_account_id,w.takeover_epoch,w.decision_session)
                    ORDER BY c.cycle_id LIMIT %s
                ), events AS MATERIALIZED (
                    SELECT e.seq,e.tableoid,e.xmin,e.ctid
                    FROM cycles c CROSS JOIN LATERAL (
                        SELECT e.seq,e.tableoid,e.xmin,e.ctid
                        FROM public.sentinel_automation_cycle_events e
                        WHERE e.cycle_id=c.cycle_id ORDER BY e.seq LIMIT %s
                    ) e LIMIT %s
                ), sample_clock AS MATERIALIZED (
                    SELECT clock_timestamp() AS at
                )
                SELECT w.cycle_id, sample_clock.at,
                       s.system_identifier,d.oid,pg_postmaster_start_time(),
                       current_user,session_user,
                       floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
                       e.incarnation,e.epoch,e.tableoid,e.xmin::text,e.ctid::text,
                       t.oid,t.xmin::text,t.ctid::text,p.oid,p.xmin::text,p.ctid::text,
                       r.incarnation,r.revision,r.tableoid,r.xmin::text,r.ctid::text,
                       c.tableoid,c.xmin::text,c.ctid::text,
                       ARRAY(SELECT ROW(oid,xmin,ctid,file)::text FROM relations ORDER BY oid),
                       sha256(convert_to(ARRAY(SELECT ROW(cycle_id,tableoid,xmin,ctid)::text
                           FROM cycles ORDER BY cycle_id)::text,'UTF8')),
                       sha256(convert_to(ARRAY(SELECT ROW(seq,tableoid,xmin,ctid)::text
                           FROM events ORDER BY seq)::text,'UTF8')),
                       l.holder_id,l.fence_token,l.control_generation,l.acquired_at
                FROM newest w CROSS JOIN sample_clock
                CROSS JOIN pg_catalog.pg_control_system() s
                JOIN pg_catalog.pg_database d ON d.datname=current_database()
                JOIN public.sentinel_automation_control c ON c.id=1
                JOIN public.sentinel_automation_lease l ON l.id=c.id
                JOIN public.sentinel_operational_ddl_epoch e ON e.id=1
                JOIN public.sentinel_operational_read_revisions r ON r.scope='PAPER'
                JOIN pg_catalog.pg_event_trigger t
                    ON t.evtname='sentinel_operational_evidence_ddl_changed'
                JOIN pg_catalog.pg_proc p ON p.oid=t.evtfoid
                WHERE current_schemas(true)=ARRAY['pg_catalog','public']::name[]
                  AND current_setting('session_replication_role')='origin'
                  AND current_user=session_user AND NOT pg_is_in_recovery()
                  AND pg_current_xact_id_if_assigned() IS NULL
                  AND t.evtenabled='O' AND t.evtevent='ddl_command_end' AND t.evttags IS NULL
                  AND p.oid=to_regprocedure('public.sentinel_operational_evidence_ddl_changed()')
                  AND (SELECT count(*) FROM relations)=%s
                  AND (SELECT count(*) FROM cycles)<=%s
                  AND (SELECT count(*) FROM events)<=%s
                  AND c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
                  AND l.holder_id=%s AND l.fence_token=%s
                  AND l.control_generation=%s
                  AND c.generation=l.control_generation AND w.control_generation=c.generation
                  AND l.acquired_at=%s AND l.expires_at>sample_clock.at
                  AND w.state IN ('WAITING_OPEN','SUCCEEDED','MISSED_STATE_ONLY','SUPERSEDED')
                  AND NOT EXISTS (SELECT FROM public.sentinel_automation_cycles other
                    WHERE other.cycle_id<>w.cycle_id
                    AND (other.state NOT IN ('SUCCEEDED','MISSED_STATE_ONLY','SUPERSEDED','BLOCKED')
                         OR (NOT other.historical_state_only
                             AND (other.decision_session,other.created_at)
                                 >= (w.decision_session,w.created_at))))
                  AND NOT EXISTS (
                    SELECT FROM public.sentinel_automation_cycles blocked
                    JOIN public.sentinel_automation_cycle_events event ON event.cycle_id=blocked.cycle_id
                    WHERE blocked.state='BLOCKED' AND event.to_state='BLOCKED'
                      AND event.control_generation=c.generation)
                  AND NOT EXISTS (SELECT FROM public.sentinel_commands
                    WHERE state IN ('SEND_PENDING','ACKNOWLEDGED','UNKNOWN',
                                    'PARTIALLY_FILLED','CANCEL_PENDING'))
                """, (_TABLES, MAX_CYCLES + 1, MAX_EVENTS + 1, MAX_EVENTS + 1, len(_TABLES),
                      MAX_CYCLES, MAX_EVENTS, permit.holder_id, permit.fence_token,
                      permit.control_generation, permit.acquired_at)).fetchone()
    except psycopg.Error:
        return None
    if row is None or abs((row[1] - now).total_seconds()) > maximum_clock_skew_seconds:
        return None
    return Observation(row[0], row[1], row[2:])


def observe_after_tick(connect, foreground, permit: LeaderPermit, *, now: datetime,
                       maximum_clock_skew_seconds: int) -> Observation | None:
    """Witness committed state without ending the ordinary tick's transaction."""
    try:
        reader = connect()
        if reader is foreground:
            return None
        with closing(reader):
            reader.read_only = True
            return observe(reader, permit, now=now,
                           maximum_clock_skew_seconds=maximum_clock_skew_seconds)
    except psycopg.Error:
        return None


@dataclass(frozen=True)
class ParkedWait:
    """An expiring instruction to wait. A miss must run the regular tick."""
    head: Observation
    wall_started: datetime
    monotonic_started: float
    due: datetime
    obligation: SessionSchedule
    last_wall: datetime
    last_monotonic: float
    last_database: datetime

    @classmethod
    def begin(cls, head: Observation, *, now: datetime, monotonic: float,
              due: datetime, obligation: SessionSchedule) -> ParkedWait:
        return cls(head, now, monotonic, due, obligation, now, monotonic, head.database_at)

    def advance(self, *, head: Observation | None, now: datetime, monotonic: float,
                obligation: SessionSchedule | None,
                maximum_clock_skew_seconds: int) -> ParkedWait | None:
        wall_age = (now - self.wall_started).total_seconds()
        monotonic_age = monotonic - self.monotonic_started
        if not (
            head is not None
            and head.cycle_id == self.head.cycle_id
            and head.versions == self.head.versions
            and self.last_database <= head.database_at < self.due
            and now >= self.last_wall
            and monotonic >= self.last_monotonic
            and 0 <= wall_age < SECONDS and 0 <= monotonic_age < SECONDS
            and abs(wall_age - monotonic_age) <= maximum_clock_skew_seconds
            and now < self.due
            and obligation == self.obligation
        ):
            return None
        return replace(self, last_wall=now, last_monotonic=monotonic,
                       last_database=head.database_at)


def eligible_until(result: TickResult, *, now: datetime) -> datetime | None:
    cycle, permit = result.cycle, result.permit
    if (result.action is not TickAction.WAITING or cycle is None or permit is None
            or cycle.broker != 'alpaca' or cycle.control_generation != permit.control_generation):
        return None
    if cycle.state is CycleState.WAITING_OPEN:
        due = cycle.execute_at
    elif cycle.state in _TERMINAL_STATES:
        due = cycle.execution_close_at
    else:
        return None
    if cycle.next_wake_at is not None and now < cycle.next_wake_at:
        due = min(due, cycle.next_wake_at)
    return due if now < due else None
