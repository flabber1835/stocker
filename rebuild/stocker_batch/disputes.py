"""Suspend new work on a disputed account history, without altering receipts or claims."""

from contextlib import contextmanager
from datetime import date

import psycopg
from psycopg.types.json import Jsonb

from . import paper_coordination as coordination

DISPUTES = "stocker_rebuild.plan_disputes"
PENDING = "stocker_rebuild.unreported_disputes"
# One history per simulator or shared PAPER coordinator. Separate from the journal account lock.
REVIEW_LOCK = (0x53544450, 1)


def initialize(connection) -> None:
    existing, paper = connection.execute(
        "SELECT to_regclass(%s), to_regclass(%s)", (DISPUTES, coordination.APPROVALS),
    ).fetchone()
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
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {PENDING} (
            conflict_request_id text PRIMARY KEY,
            target_session date NOT NULL,
            plan_request_id text NOT NULL,
            incoming jsonb NOT NULL
        )
    """)

    if existing is None:
        # Older rejections kept only the fingerprint and the session in this fixed detail string.
        destination = PENDING if paper else DISPUTES
        connection.execute(f"""
            INSERT INTO {destination} (target_session, plan_request_id, conflict_request_id, incoming)
            SELECT plan.target_session, plan.request_id, rejected.request_id, jsonb_build_object('legacy', rejected.result)
            FROM stocker_rebuild.close_runs AS rejected
            JOIN stocker_rebuild.close_runs AS plan
              ON rejected.result->>'detail' = 'A different plan already exists for ' || to_char(plan.target_session, 'YYYY-MM-DD')
            WHERE rejected.result->>'reason' = 'SESSION_ALREADY_PLANNED'
            ORDER BY plan.target_session, rejected.request_id
        """)


def forward_pending(journal, dsn: str | None) -> bool:
    # Called after schema initialization commits, since the coordinator can be the same database.
    pending = journal.execute(f"""
        SELECT target_session, plan_request_id, conflict_request_id, incoming FROM {PENDING}
        ORDER BY target_session, conflict_request_id
    """).fetchall()
    return all(record_paper(journal, dsn, *row) for row in pending)


def record(connection, session: date, plan_id: str, conflict_id: str, incoming: dict) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
    connection.execute("SET LOCAL synchronous_commit = on")
    connection.execute(f"""
        INSERT INTO {DISPUTES} (target_session, plan_request_id, conflict_request_id, incoming)
        VALUES (%s, %s, %s, %s) ON CONFLICT (plan_request_id, conflict_request_id) DO NOTHING
    """, (session, plan_id, conflict_id, Jsonb(incoming)))


def record_paper(journal, dsn: str | None, session: date, plan_id: str, conflict_id: str, incoming: dict) -> bool:
    # Publish first. A crash before the local refusal commits must leave every journal held.
    try:
        if not dsn:
            raise coordination.CoordinationUnavailable
        with coordination.connect(dsn) as shared, shared.transaction():
            record(shared, session, plan_id, conflict_id, incoming)
    except (coordination.CoordinationUnavailable, psycopg.Error):
        journal.execute(f"""
            INSERT INTO {PENDING} (conflict_request_id, target_session, plan_request_id, incoming)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
        """, (conflict_id, session, plan_id, Jsonb(incoming)))
        return False
    journal.execute(f"DELETE FROM {PENDING} WHERE conflict_request_id = %s", (conflict_id,))
    return True


def review(connection, plan_id: str, conflict_id: str, decision: str, evidence: str) -> dict:
    blocked = {"status": "blocked", "plan_request_id": plan_id, "conflict_request_id": conflict_id}
    if not evidence.strip() or decision not in ("confirm-original", "retire"):
        return {**blocked, "reason": "INVALID_REVIEW"}
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        connection.execute("SET LOCAL synchronous_commit = on")
        connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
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
        pending, = journal.execute(f"SELECT EXISTS (SELECT 1 FROM {PENDING} WHERE target_session <= %s)",
                                   (session,)).fetchone()
        return pending or held(shared, session)
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None


@contextmanager
def approval_lock(shared):
    try:
        with shared.transaction():
            shared.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            shared.execute("SELECT pg_advisory_xact_lock(%s, %s)", REVIEW_LOCK)
            yield
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None


@contextmanager
def dispatch(journal, shared, session: date):
    # Session-level because both the local intent and shared claim must commit before the POST.
    # Concurrent readers still compete for the existing unique submission claim.
    try:
        shared.execute("SELECT pg_advisory_lock_shared(%s, %s)", REVIEW_LOCK)
    except psycopg.Error:
        raise coordination.CoordinationUnavailable from None
    try:
        yield paper_held(journal, shared, session)
    finally:
        try:
            shared.execute("SELECT pg_advisory_unlock_shared(%s, %s)", REVIEW_LOCK)
        except psycopg.Error:
            raise coordination.CoordinationUnavailable from None
