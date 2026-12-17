"""Suspend new work on a disputed account history, without altering receipts or claims."""

from contextlib import contextmanager
from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from . import paper_coordination as coordination

DISPUTES = "stocker_rebuild.plan_disputes"
# One history per simulator or shared PAPER coordinator. Separate from the journal account lock.
REVIEW_LOCK = (0x53544450, 1)
LOCAL_REPORT_LOCK = (0x53544450, 2)


def initialize(connection) -> None:
    existing, = connection.execute("SELECT to_regclass(%s)", (DISPUTES,)).fetchone()
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {DISPUTES} (
            sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            target_session date NOT NULL,
            plan_request_id text NOT NULL,
            conflict_request_id text NOT NULL,
            UNIQUE (plan_request_id, conflict_request_id),
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            reviewed_at timestamptz,
            incoming jsonb NOT NULL,
            decision text CHECK (decision IN ('confirm-original', 'retire')),
            evidence text CHECK (length(trim(evidence)) > 0),
            CHECK ((decision IS NULL) = (evidence IS NULL))
        )
    """)
    if existing is None:
        # Older rejections kept only the fingerprint and the session in this fixed detail string.
        connection.execute(f"""
            INSERT INTO {DISPUTES} (target_session, plan_request_id, conflict_request_id, incoming)
            SELECT plan.target_session, plan.request_id, rejected.request_id, jsonb_build_object('legacy', rejected.result)
            FROM stocker_rebuild.close_runs AS rejected
            JOIN stocker_rebuild.close_runs AS plan
              ON rejected.result->>'detail' = 'A different plan already exists for ' || to_char(plan.target_session, 'YYYY-MM-DD')
            WHERE rejected.result->>'reason' = 'SESSION_ALREADY_PLANNED'
            ORDER BY plan.target_session, rejected.request_id
        """)


def paper_database(connection) -> bool:
    return connection.execute("SELECT to_regclass(%s) IS NOT NULL", (coordination.APPROVALS,)).fetchone()[0]


@contextmanager
def report_to(dsn: str):
    with coordination.connect(dsn) as shared, shared.transaction():
        shared.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
        if not paper_database(shared) or coordination.dedicated(shared):
            raise coordination.CoordinationUnavailable
        yield shared


def forward_pending(journal, dsn: str | None) -> bool:
    # Called after schema initialization commits, since the coordinator can be the same database.
    local = journal.execute(f"""
        SELECT target_session, plan_request_id, conflict_request_id FROM {DISPUTES} ORDER BY sequence
    """).fetchall()
    if not local:
        return True
    if not dsn:
        return False
    try:
        with report_to(dsn) as shared:
            known = set(shared.execute(f"""
                SELECT target_session, plan_request_id, conflict_request_id FROM {DISPUTES}
            """).fetchall())
            for key in local:
                if key not in known:
                    incoming, = journal.execute(f"""
                        SELECT incoming FROM {DISPUTES} WHERE plan_request_id = %s AND conflict_request_id = %s
                    """, key[1:]).fetchone()
                    record(shared, *key, incoming)
        return True
    except (coordination.CoordinationUnavailable, psycopg.Error):
        return False


def record(connection, session: date, plan_id: str, conflict_id: str, incoming: dict) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
    connection.execute("SET LOCAL synchronous_commit = on")
    connection.execute(f"""
        INSERT INTO {DISPUTES} (target_session, plan_request_id, conflict_request_id, incoming)
        VALUES (%s, %s, %s, %s) ON CONFLICT (plan_request_id, conflict_request_id) DO NOTHING
    """, (session, plan_id, conflict_id, Jsonb(incoming)))


def record_paper(journal, dsn: str | None, session: date, plan_id: str, conflict_id: str, incoming: dict) -> bool:
    # The coordinator must commit before the local refusal. Retain evidence locally even
    # if the coordinator is unreachable or later restored to a pre-dispute snapshot.
    reported = False
    if dsn:
        try:
            with report_to(dsn) as shared:
                record(shared, session, plan_id, conflict_id, incoming)
            reported = True
        except (coordination.CoordinationUnavailable, psycopg.Error):
            pass
    # With a co-located coordinator the row is already present.
    if not journal.execute(f"""
        SELECT 1 FROM {DISPUTES} WHERE plan_request_id = %s AND conflict_request_id = %s
    """, (plan_id, conflict_id)).fetchone():
        journal.execute("SELECT pg_advisory_xact_lock(%s, %s)", LOCAL_REPORT_LOCK)
        record(journal, session, plan_id, conflict_id, incoming)
    return reported


def review(connection, plan_id: str, conflict_id: str, decision: str, evidence: str, *, paper: bool) -> dict:
    blocked = {"status": "blocked", "plan_request_id": plan_id, "conflict_request_id": conflict_id}
    if not evidence.strip() or decision not in ("confirm-original", "retire"):
        return {**blocked, "reason": "INVALID_REVIEW"}
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        connection.execute("SET LOCAL synchronous_commit = on")
        connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
        if paper_database(connection) != paper:
            return {**blocked, "reason": "REVIEW_MODE_MISMATCH"}
        changed = connection.execute(f"""
            UPDATE {DISPUTES} SET decision = %s, evidence = %s, reviewed_at = clock_timestamp()
            WHERE conflict_request_id = %s AND sequence = (
                SELECT max(sequence) FROM {DISPUTES} WHERE plan_request_id = %s AND decision IS NULL
            )
        """, (decision, evidence, conflict_id, plan_id))
        if not changed.rowcount:
            return {**blocked, "reason": "STALE_DISPUTE"}
        return {**blocked, "status": "reviewed", "decision": decision}


def held(connection, session: date) -> bool:
    return connection.execute(f"""
        SELECT EXISTS (SELECT 1 FROM {DISPUTES}
                       WHERE target_session <= %s AND decision IS DISTINCT FROM 'confirm-original')
    """, (session,)).fetchone()[0]


def paper_held(journal, shared, session: date) -> bool:
    try:
        reviews = shared.execute(f"""
            SELECT target_session, plan_request_id, conflict_request_id, decision
            FROM {DISPUTES} WHERE target_session <= %s
        """, (session,)).fetchall()
        if any(decision != "confirm-original" for _, _, _, decision in reviews):
            return True

        # Check only the sparse set of disputed dates. A confirmed review applies to
        # the original plan alone, including when another journal obtained approval first.
        confirmed = {(day, plan, conflict) for day, plan, conflict, _ in reviews}
        known = journal.execute(f"""
            SELECT target_session, plan_request_id, conflict_request_id FROM {DISPUTES}
            WHERE target_session <= %s
        """, (session,)).fetchall()
        if not confirmed.issuperset(known):
            return True
        if not confirmed:
            return False
        plans = dict(journal.execute("""
            SELECT target_session, request_id FROM stocker_rebuild.close_runs WHERE target_session = ANY(%s::date[])
        """, (list({day for day, _, _ in confirmed}),)).fetchall())
        return any(plans.get(day) != plan for day, plan, _ in confirmed)
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None


@contextmanager
def read_lock(connection, key):
    # Session-level because the intent and claim must both commit before the POST.
    try:
        connection.execute("SELECT pg_advisory_lock_shared(%s, %s)", key)
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None
    try:
        yield
    finally:
        try:
            connection.execute("SELECT pg_advisory_unlock_shared(%s, %s)", key)
        except psycopg.Error:
            raise coordination.CoordinationUnavailable from None


@contextmanager
def approval_lock(journal, shared):
    try:
        with read_lock(journal, LOCAL_REPORT_LOCK), shared.transaction():
            shared.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            shared.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
            yield
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None


@contextmanager
def dispatch(journal, shared, session: date):
    # Same order as local reporting, with distinct keys when both connections
    # use one database. Concurrent readers still compete for the unique claim.
    with read_lock(journal, LOCAL_REPORT_LOCK), read_lock(shared, REVIEW_LOCK):
        yield paper_held(journal, shared, session)
