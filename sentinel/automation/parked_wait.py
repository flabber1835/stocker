"""Observe whether a previously verified PAPER waiting interval still exists."""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from sentinel.authority.verdict_timing import FRESHNESS
from sentinel.automation.model import (
    CycleState, LeaderPermit, SessionSchedule, TickAction, TickResult,
)
from sentinel.operational_catalog import OperationalCatalogRefused
from sentinel.panel import parked_valuation
from sentinel.panel.operational_schema import OperationalReadSchemaRefused


SECONDS = 30
OBSERVATION_SECONDS = 6
PROGRESS_SECONDS = 24
BACKUP_RECHECK_SECONDS = 30
MAX_PROGRESS_AGE_SECONDS = 38
MAX_RELEASED_SECONDS = 300
STARTUP_ACTIVE_SECONDS = 120
PREWARM_LEAD = timedelta(minutes=10)
RELEASED_AT = datetime(1970, 1, 1, tzinfo=timezone.utc)
WAKE_CHANNEL = 'sentinel_automation_wake'
CURRENT_PROGRESS_SQL = f"""
    c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
    AND l.control_generation=c.generation AND l.expires_at=TIMESTAMPTZ '1970-01-01 00:00:00+00'
    AND i.state='PARKED' AND i.callback_deadline_at IS NULL AND i.heartbeat_at<=n.now
    AND n.now<LEAST(i.next_wake_at,i.heartbeat_at+INTERVAL '{MAX_PROGRESS_AGE_SECONDS} seconds')
    AND i.next_wake_at IS NOT NULL
    AND NOT EXISTS (SELECT FROM public.sentinel_commands
        WHERE state IN ('SEND_PENDING','ACKNOWLEDGED','UNKNOWN','PARTIALLY_FILLED','CANCEL_PENDING'))
"""


def scheduled_wake_sql(*, pending_age: str, parked_age: str, authority_age: str) -> str:
    """Raw released-marker predicate shared by health and dashboard readers."""
    return f"""
        c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
        AND l.control_generation=c.generation AND l.expires_at=TIMESTAMPTZ '1970-01-01 00:00:00+00'
        AND i.state='PARKED' AND i.last_error IS NULL
        AND i.callback_started_at IS NULL AND i.callback_deadline_at IS NULL
        AND l.acquired_at<=l.heartbeat_at AND l.heartbeat_at<=l.updated_at AND l.updated_at<=i.heartbeat_at
        AND i.heartbeat_at<i.next_wake_at AND i.next_wake_at<=n.now
        AND n.now<i.next_wake_at+{pending_age}
        AND n.now<i.heartbeat_at+{parked_age}
        AND c.authority_verdict='PASS' AND c.authority_checked_at<=n.now
        AND n.now<c.authority_checked_at+{authority_age}
        AND NOT EXISTS (SELECT FROM public.sentinel_commands
            WHERE state IN ('SEND_PENDING','ACKNOWLEDGED','UNKNOWN','PARTIALLY_FILLED','CANCEL_PENDING'))
    """


MAX_CYCLES = 64
MAX_EVENTS = 2048
MAX_CONTROL_EVENTS = 1024
_TERMINAL_STATES = frozenset({
    CycleState.SUCCEEDED, CycleState.MISSED_STATE_ONLY, CycleState.SUPERSEDED,
})
_TABLES = [
    "sentinel_automation_control", "sentinel_automation_lease",
    "sentinel_automation_events",
    "sentinel_automation_cycles", "sentinel_automation_cycle_events",
    "sentinel_commands", "sentinel_operational_read_revisions",
    "sentinel_operational_ddl_epoch",
]


@dataclass(frozen=True)
class ReleasedWait:
    """The identity of an expressly surrendered lease, with no execution permit."""

    holder_id: str
    fence_token: int
    control_generation: int
    acquired_at: datetime
    due: datetime


def progress_expiry(heartbeat: datetime, due: datetime) -> datetime:
    return min(heartbeat + timedelta(seconds=MAX_PROGRESS_AGE_SECONDS), due)


def wake_pending_expiry(heartbeat: datetime, due: datetime, checked: datetime,
                        certificate_expiry: datetime | None) -> datetime:
    expiry = min(due + timedelta(seconds=OBSERVATION_SECONDS),
                 heartbeat + timedelta(seconds=MAX_PROGRESS_AGE_SECONDS), checked + FRESHNESS)
    return min(expiry, certificate_expiry) if certificate_expiry is not None else expiry


def listen(conn) -> bool:
    try:
        with conn.transaction():
            conn.execute(f"LISTEN {WAKE_CHANNEL}")
    except psycopg.Error:
        return False
    return True


def notify_committed_change(conn) -> None:
    """Optional wake after the authority change has independently committed."""
    if not isinstance(conn, psycopg.Connection) or conn.info.transaction_status != TransactionStatus.IDLE:
        return
    try:
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout='500ms'")
            conn.execute("SELECT pg_notify(%s,'')", (WAKE_CHANNEL,))
    except psycopg.Error:
        pass


async def wait_for_change(conn, stop, delay: float, *, listening: bool) -> None:
    if listening:
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        fd = conn.fileno()

        def readable():
            loop.remove_reader(fd)
            if not ready.done():
                ready.set_result(None)

        try:
            loop.add_reader(fd, readable)
        except (NotImplementedError, OSError):
            pass
        else:
            stopped = asyncio.create_task(stop.wait())
            try:
                await asyncio.wait((ready, stopped), timeout=delay,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                loop.remove_reader(fd)
                stopped.cancel()
                await asyncio.gather(stopped, return_exceptions=True)
            return
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
    except TimeoutError:
        pass


@dataclass(frozen=True)
class Observation:
    cycle_id: str
    database_at: datetime
    versions: tuple
    valuation: tuple | None = None
    authority_checked_at: datetime | None = None

    def same_wait_authority(self, previous: Observation) -> bool:
        if self.versions == previous.versions:
            return True
        if (self.valuation is None or previous.valuation is None
                or self.versions[1:] != previous.versions[1:]):
            return False
        # The first tuple is the PAPER row. Both counters are sampled under
        # one snapshot and their last updates must be from the same transaction.
        paper, prior_paper = self.versions[0], previous.versions[0]
        valuation, prior_valuation = self.valuation, previous.valuation
        return (paper[0] == prior_paper[0] and paper[2] == prior_paper[2]
                and valuation[0] == prior_valuation[0] and valuation[2] == prior_valuation[2]
                and paper[3] == valuation[3]
                and 0 < paper[1] - prior_paper[1] == valuation[1] - prior_valuation[1])


def observe(conn, permit: LeaderPermit | ReleasedWait, *, now: datetime,
            maximum_clock_skew_seconds: int,
            previous: Observation | None = None) -> Observation | None:
    """One bounded read transaction. Unsupported evidence takes the normal path."""
    if (not isinstance(conn, psycopg.Connection) or conn.autocommit
            or conn.row_factory is not tuple_row
            or conn.info.transaction_status != TransactionStatus.IDLE):
        return None
    try:
        with conn.transaction(force_rollback=True):
            released = isinstance(permit, ReleasedWait)
            if released:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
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
                ), control_events AS MATERIALIZED (
                    SELECT seq,tableoid,xmin,ctid FROM public.sentinel_automation_events
                    ORDER BY seq LIMIT %s
                ), sample_clock AS MATERIALIZED (
                    SELECT clock_timestamp() AS at
                )
                SELECT w.cycle_id, sample_clock.at,
                       r.incarnation,r.revision,r.tableoid,r.xmin::text,r.ctid::text,
                       to_regclass(%s)::oid,
                       s.system_identifier,d.oid,pg_postmaster_start_time(),
                       current_user,session_user,
                       floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
                       e.incarnation,e.epoch,e.tableoid,e.xmin::text,e.ctid::text,
                       t.oid,t.xmin::text,t.ctid::text,p.oid,p.xmin::text,p.ctid::text,
                       c.tableoid,c.xmin::text,c.ctid::text,
                       ARRAY(SELECT ROW(oid,xmin,ctid,file)::text FROM relations ORDER BY oid),
                       sha256(convert_to(ARRAY(SELECT ROW(cycle_id,tableoid,xmin,ctid)::text
                           FROM cycles ORDER BY cycle_id)::text,'UTF8')),
                       sha256(convert_to(ARRAY(SELECT ROW(seq,tableoid,xmin,ctid)::text
                           FROM events ORDER BY seq)::text,'UTF8')),
                       sha256(convert_to(ARRAY(SELECT ROW(seq,tableoid,xmin,ctid)::text
                           FROM control_events ORDER BY seq)::text,'UTF8')),
                       l.holder_id,l.fence_token,l.control_generation,l.acquired_at,
                       CASE WHEN c.authority_verdict='PASS' THEN c.authority_checked_at END
                FROM newest w CROSS JOIN sample_clock
                CROSS JOIN pg_catalog.pg_control_system() s
                JOIN pg_catalog.pg_database d ON d.datname=current_database()
                JOIN public.sentinel_automation_control c ON c.id=1
                JOIN public.sentinel_automation_lease l ON l.id=c.id
                LEFT JOIN public.sentinel_automation_service_instances i ON i.instance_id=l.holder_id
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
                  AND (SELECT count(*) FROM control_events)<=%s
                  AND c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
                  AND l.holder_id=%s AND l.fence_token=%s
                  AND l.control_generation=%s
                  AND c.generation=l.control_generation AND w.control_generation=c.generation
                  AND l.acquired_at=%s
                  AND CASE WHEN %s THEN l.expires_at=%s
                         AND i.state='PARKED' AND i.next_wake_at=%s
                         AND i.callback_deadline_at IS NULL
                         AND i.heartbeat_at<=sample_clock.at
                         AND sample_clock.at < LEAST(i.next_wake_at,
                             i.heartbeat_at+(%s * INTERVAL '1 second'))
                    ELSE l.expires_at>sample_clock.at END
                  AND w.state IN ('WAITING_OPEN','SUCCEEDED','MISSED_STATE_ONLY',
                                  'SUPERSEDED','DISCOVERED','RETRY_WAIT')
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
                """, (_TABLES, MAX_CYCLES + 1, MAX_EVENTS + 1, MAX_EVENTS + 1,
                      MAX_CONTROL_EVENTS + 1, 'public.' + parked_valuation.TABLE,
                      len(_TABLES), MAX_CYCLES, MAX_EVENTS,
                      MAX_CONTROL_EVENTS, permit.holder_id, permit.fence_token,
                      permit.control_generation, permit.acquired_at, released, RELEASED_AT,
                      permit.due if released else None, MAX_PROGRESS_AGE_SECONDS)).fetchone()
            if row is None or abs((row[1] - now).total_seconds()) > maximum_clock_skew_seconds:
                return None
            paper = row[2:7]
            versions = (paper, *row[7:-1])
            valuation = None
            if released and row[7] is not None:
                if previous is None:
                    parked_valuation.require_schema(conn)
                    valuation = parked_valuation.current(conn)
                elif previous.valuation is not None and versions[1:] == previous.versions[1:]:
                    valuation = (previous.valuation if paper == previous.versions[0]
                                 else parked_valuation.current(conn))
            return Observation(row[0], row[1], versions, valuation, row[-1])
    except (psycopg.Error, OperationalCatalogRefused, OperationalReadSchemaRefused):
        return None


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
                maximum_clock_skew_seconds: int, lifetime: float = SECONDS) -> ParkedWait | None:
        wall_age = (now - self.wall_started).total_seconds()
        monotonic_age = monotonic - self.monotonic_started
        if not (
            head is not None
            and head.cycle_id == self.head.cycle_id
            and head.same_wait_authority(self.head)
            and self.last_database <= head.database_at < self.due
            and now >= self.last_wall
            and monotonic >= self.last_monotonic
            and 0 <= wall_age < lifetime and 0 <= monotonic_age < lifetime
            and abs(wall_age - monotonic_age) <= maximum_clock_skew_seconds
            and now < self.due
            and obligation == self.obligation
        ):
            return None
        return replace(self, head=head, last_wall=now, last_monotonic=monotonic,
                       last_database=head.database_at)


def eligible_until(result: TickResult, *, now: datetime,
                   allow_planless: bool = False) -> datetime | None:
    cycle, permit = result.cycle, result.permit
    if (result.action is not TickAction.WAITING or cycle is None or permit is None
            or cycle.broker != 'alpaca' or cycle.control_generation != permit.control_generation):
        return None
    if cycle.state is CycleState.WAITING_OPEN:
        due = cycle.execute_at
    elif cycle.state in _TERMINAL_STATES:
        due = cycle.execution_close_at
    elif allow_planless and cycle.plan_id is None and cycle.state is CycleState.DISCOVERED:
        due = cycle.prepare_at
    elif allow_planless and cycle.plan_id is None and close_retry(cycle):
        due = min(cycle.next_wake_at, cycle.execution_open_at)
    else:
        return None
    if cycle.next_wake_at is not None and now < cycle.next_wake_at:
        due = min(due, cycle.next_wake_at)
    return due if now < due else None


def close_retry(cycle) -> bool:
    diagnostic = cycle.diagnostic
    return (cycle.state is CycleState.RETRY_WAIT and cycle.next_wake_at is not None
            and ((diagnostic.get('retry_phase') == 'REFRESH'
                  and diagnostic.get('callback_failure') == 'SOURCE_DATA_PENDING'
                  and diagnostic.get('source_completion_hint') is not None)
                 or (diagnostic.get('retry_phase') in {'REFRESH', 'PREPARE'}
                     and cycle.failure_code == 'BackupProofBusy')))
