"""Where the panel's numbers come from. The ONLY module here that does IO.

EVERY READ IS INDIVIDUALLY GUARDED. A panel whose job is to reveal that
something is broken must not go blank when something is broken — if the feed
database is unreachable, the ownership row is still the fact the operator most
needs, and a 500 page would hide it. So each source is wrapped, a failure
becomes an UNKNOWN row plus a `source_errors` entry, and the page still renders.

READ-ONLY, and structurally so: this module opens connections and runs SELECTs
against canonical durable records. It imports nothing that can submit an
order, and the broker adapter is deliberately not touched here — a page load
must never produce broker traffic, because a phone left on a desk refreshing
every 30 seconds
would be an unattended API client.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, replace
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from psycopg.errors import LockNotAvailable, QueryCanceled

from sentinel.automation import parked_wait
from sentinel.execution.retired_unsent import (
    no_planned_buy_native_match, only_retired_for_display as _only_retired_unsent_buys,
)
from sentinel.feed import publication_progress
from sentinel.panel import model

#: Wealth Core's slot count. Read from the engine config rather than hardcoded
#: the day a live book exists; until then it is only a denominator on a PENDING
#: row and is not worth an import cycle.
DEFAULT_SLOTS = 25

#: Seconds the panel will wait to OPEN a connection, and seconds any single
#: statement may run. Both are hard, and both exist because of the same
#: incident: the first version of this module issued unbounded queries, and the
#: page hung forever the first time it was opened — the readiness check runs
#: scans over `sentinel_bars` and the table was mid-bulk-load from a seed.
#:
#: A panel that HANGS is worse than one that reports UNKNOWN. Hanging is
#: indistinguishable from a dead server, gives an operator nothing to act on,
#: and does it precisely when the system is busiest — which is exactly when
#: someone opens the panel. Every source here must answer or be cut off.
CONNECT_TIMEOUT_SECONDS = 4
#: 8s, not 3s. The frontier is `MAX(session)` over an INDEXED column, so it is a
#: backwards index scan and ought to be instant — but on a NAS saturated by a
#: bulk COPY it still missed a 3s budget, because the pages it reads are the
#: ones being written. The panel is not latency-critical; the CONNECT timeout is
#: what bounds a genuine hang, and this only bounds a slow answer.
STATEMENT_TIMEOUT_MS = 8_000

#: The readiness contract is the EXPENSIVE read and the least urgent one: it
#: scans the corpus, and during an ingest it can legitimately take minutes. It
#: gets its own, tighter budget so a slow contract check costs the panel its
#: verdict but never its frontier, its ingest row or its ownership row.
READINESS_TIMEOUT_MS = 2_000
FEED_PIN_RETRY_SECONDS = 2
FEED_PIN_POLL_SECONDS = 0.1

# The full cycle also carries plan and phase metadata consumed by detailed
# progress/reconciliation. Only these presentation facts belong to the summary.
_AUTOMATION_CYCLE_ROW_FIELDS = frozenset({
    "schedule",
    "cycle_id", "plan_id", "state", "decision_session", "effective_session",
    "next_wake_at", "clean_reconciliation_id", "failure_code", "failure_detail",
    "attempt_count", "phase_attempt_count", "phase_max_attempts",
    "retry_phase",
    "original_execution_deadline_at",
    "first_failure_at", "exception_fingerprint", "terminal_reason",
    "availability_retry_unbounded", "callback_failure", "exception_type",
    "availability_retry_clocks_aware", "diagnostic",
    "protected_day_wait",
    "preflight_recovery", "observation_callback",
    "prepare_at", "execution_open_at", "execute_at", "execution_close_at",
    "created_at", "completed_at", "updated_at",
})

# The panel probes these exact columns before issuing a runtime SELECT. This is
# not a migration mechanism: old/partial schemas remain old/partial and render
# UNKNOWN. The probe prevents a missing relation in one row from cascading into
# every other row on the shared connection.
_RUNTIME_COLUMNS = {
    "sentinel_processed_sessions": {
        "cursor_name", "session", "state", "updated_at"},
    "sentinel_execution_plans": {
        "plan_id", "decision_session", "effective_session",
        "target_exposure", "unpriced_securities", "superseded_by",
        "rollout_mode", "rollout_version", "rollout_certificate_sha256",
        "created_at"},
    "sentinel_rollout_state": {
        "id", "mode", "version", "certificate_sha256", "updated_at"},
    "sentinel_observations": {
        "seq", "observed_at", "completeness", "positions", "orders",
        "runtime_state"},
    "sentinel_commands": {
        "state", "updated_at"},
}

# Automation is optional at the panel boundary so an older database can say
# NOT INSTALLED instead of making the whole read-only service fail to start.
# Once any of these relations exists, however, a partial shape is corruption
# and is surfaced as UNKNOWN.  The three authority-verdict columns are
# intentionally *not* required yet: their absence means UNKNOWN, never a
# lifecycle-derived validity claim.
_AUTOMATION_COLUMNS = {
    "sentinel_automation_control": {
        "id", "enabled", "generation", "kill_switch_engaged",
        "certificate_sha256", "updated_at"},
    "sentinel_automation_lease": {
        "id", "holder_id", "fence_token", "control_generation",
        "heartbeat_at", "expires_at"},
    "sentinel_automation_cycles": {
        "cycle_id", "state", "decision_session", "effective_session",
        "control_generation",
        "plan_id", "plan_fingerprint",
        "last_clean_reconciliation_id", "next_wake_at", "failure_code",
        "failure_detail", "attempt_count", "diagnostic", "updated_at",
        "created_at", "prepare_at", "execution_open_at", "execute_at",
        "execution_close_at", "completed_at"},
    "sentinel_automation_cycle_events": {
        "cycle_id", "from_state", "to_state", "detail", "at", "control_generation"},
    "sentinel_alert_outbox": {
        "state", "ack_state", "severity", "attempt_count", "max_attempts",
        "next_attempt_at", "updated_at"},
    "sentinel_alert_dispatcher_health": {
        "dispatcher_id", "heartbeat_at", "state", "last_attempt_at",
        "last_success_at", "consecutive_failures", "last_error",
        "updated_at"},
    "sentinel_automation_service_instances": {
        "instance_id", "state", "heartbeat_at", "next_wake_at",
        "last_error", "updated_at"},
}
_PUSH_COLUMNS = {
    "sentinel_web_push_subscriptions": {
        "subscription_id", "retired_at", "last_successful_push_at",
        "last_failed_push_at"},
}
_AUTHORITY_COLUMNS = {
    "sentinel_execution_authority_state": {
        "id", "generation", "active_certificate_sha256", "updated_at"},
    "sentinel_signed_execution_certificates": {
        "certificate_sha256", "key_id", "expires_at"},
    "sentinel_execution_certificate_lifecycle": {
        "certificate_sha256", "status"},
    "sentinel_execution_certificate_revocations": {
        "certificate_sha256"},
    "sentinel_execution_key_revocations": {"key_id"},
}
_AUTHORITY_VERDICT_COLUMNS = frozenset({
    "authority_verdict", "authority_detail", "authority_checked_at"})
_ACTIVE_COMMAND_STATES = (
    "PLANNED", "SEND_PENDING", "ACKNOWLEDGED", "UNKNOWN",
    "PARTIALLY_FILLED", "CANCEL_PENDING",
)
_UNCERTAIN_COMMAND_STATES = frozenset({
    "SEND_PENDING", "UNKNOWN", "CANCEL_PENDING"})
_WORKING_ORDER_STATES = frozenset({
    "SEND_PENDING", "ACKNOWLEDGED", "UNKNOWN", "PARTIALLY_FILLED",
    "CANCEL_PENDING"})


def _utc(dt) -> Optional[datetime]:
    """Normalize a known instant; an absent timezone cannot establish one."""
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError('source clock is malformed') from exc
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError('source clock is not timezone aware')
    return dt.astimezone(timezone.utc)


def _utc_row(row: model.Row) -> model.Row:
    """Freeze producer clocks as UTC without changing any absolute deadline."""
    recovery = (replace(row.recovery,
        next_attempt_at=_utc(row.recovery.next_attempt_at),
        deadline=_utc(row.recovery.deadline)) if row.recovery is not None else None)
    return replace(row, as_of=_utc(row.as_of), valid_until=_utc(row.valid_until),
                   recovery=recovery)


def _bounded_dsn(dsn: str) -> str:
    """Bind libpq's `connect_timeout` without changing its connection target.

    A statement timeout does nothing if the CONNECT never completes — a busy or
    unreachable Postgres leaves the socket waiting indefinitely by default, and
    the page hangs before it has run a single query.
    """
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    values = conninfo_to_dict(dsn)
    configured = values.get("connect_timeout")
    if configured is not None and int(configured) > 0:
        return dsn
    if configured is None and dsn.startswith(("postgresql://", "postgres://")):
        # Keep existing URI spelling/escaping. ConnectionInfo.dsn instead uses
        # keyword conninfo, whose quoting must be owned by libpq's parser.
        sep = "&" if "?" in dsn else "?"
        return f"{dsn}{sep}connect_timeout={CONNECT_TIMEOUT_SECONDS}"
    return make_conninfo(dsn, connect_timeout=CONNECT_TIMEOUT_SECONDS)


def _set_statement_timeout(conn, ms: int) -> None:
    """Server-side cutoff. A client-side one would leave the query RUNNING on a
    database that is already busy, which is the opposite of helping."""
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = {int(ms)}")


def _display_connect(dsn):
    """Every display read owns a short, coherent, read-only snapshot."""
    from sentinel.feed import store as feed_store

    conn = feed_store.connect(_bounded_dsn(dsn))
    try:
        import psycopg
    except ModuleNotFoundError:
        return conn
    if isinstance(conn, psycopg.Connection):
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = True
    return conn


def _read(conn, fn, timeout_ms: int, *, default=None):
    """Run ONE read under its own timeout, and leave the connection USABLE.

    Returns `(value, error)` — `error` is None on success. The rollback is
    load-bearing rather than tidy: a timed-out statement leaves the transaction
    aborted, so without it the NEXT read fails with InFailedSqlTransaction and
    one slow query cascades into "the whole feed is unreadable". That cascade is
    exactly what this function exists to stop.
    """
    try:
        conn.rollback()
        _set_statement_timeout(conn, timeout_ms)
        return fn(conn), None
    except Exception as exc:                         # noqa: BLE001
        return default, _short(exc)
    finally:
        try:
            conn.rollback()
        except Exception:                            # noqa: BLE001
            pass


def _short(exc: Exception) -> str:
    """A timeout should read as a timeout, not as a driver traceback. An
    operator seeing this at 23:00 needs to know it was slow, not which
    exception class libpq chose."""
    name = type(exc).__name__
    if isinstance(exc, TimeoutError) or "timeout" in str(exc).lower() or "Cancel" in name:
        return "timed out"
    lines = str(exc).strip().splitlines()
    return f"{name}: {lines[0][:120]}" if lines else name


def _json_mapping(value, *, label: str) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} is not a JSON object")
    return dict(value)


def _json_list(value, *, label: str) -> list:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list):
        raise ValueError(f"{label} is not a JSON array")
    return list(value)


def _finite_float(value, *, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} is not numeric")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not numeric") from exc
    if not number.is_finite():
        raise ValueError(f"{label} is not finite")
    return float(number)


def _visible_source_columns(conn, expected) -> dict[str, set[str]]:
    # Same visibility rules as information_schema.columns. Only relation and
    # column names are needed, so no type, default or collation lookups.
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.relname,a.attname FROM pg_catalog.pg_class c"
            " JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace"
            " JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid"
            " WHERE c.relname=ANY(%s::name[]) AND n.nspname=ANY(current_schemas(false))"
            " AND c.relkind IN ('r','p','f','v') AND NOT pg_is_other_temp_schema(n.oid)"
            " AND a.attnum>0 AND NOT a.attisdropped"
            " AND (pg_has_role(c.relowner,'USAGE') OR"
            " has_column_privilege(c.oid,a.attnum,'SELECT, INSERT, UPDATE, REFERENCES'))",
            (list(expected),))
        rows = cur.fetchall()
    found = {table: set() for table in expected}
    for table, column in rows:
        if str(table) in found:
            found[str(table)].add(str(column))
    return found


def _runtime_schema(conn) -> dict[str, set[str]]:
    return _visible_source_columns(conn, _RUNTIME_COLUMNS)


def _automation_schema(conn) -> dict[str, set[str]]:
    expected = {**_AUTOMATION_COLUMNS, **_AUTHORITY_COLUMNS, **_PUSH_COLUMNS}
    return _visible_source_columns(conn, expected)


def _schema_error(found: Mapping[str, set[str]], table: str) -> str | None:
    missing = _RUNTIME_COLUMNS[table] - set(found.get(table) or ())
    if not missing:
        return None
    return f"missing schema {table}({', '.join(sorted(missing))})"


def _optional_schema_error(
        found: Mapping[str, set[str]], table: str,
        expected: Mapping[str, set[str]]) -> str | None:
    columns = set(found.get(table) or ())
    if not columns:
        return None
    missing = expected[table] - columns
    if not missing:
        return None
    return f"missing schema {table}({', '.join(sorted(missing))})"


def _canonical_state(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT session, state, updated_at"
            " FROM sentinel_processed_sessions"
            " WHERE cursor_name = %s",
            ("catchup",))
        rows = cur.fetchall()
    if len(rows) > 1:
        raise ValueError("canonical cursor is not unique")
    if not rows:
        return None
    session, raw, updated_at = rows[0]
    return {
        "session": str(session),
        "state": _json_mapping(raw, label="canonical SessionState"),
        "updated_at": _utc(updated_at),
    }


def _saved_plan_adoption(conn, cycle_id):
    """Existence only. Targets require the current generation's adopted plan ID."""
    rows = conn.execute("""SELECT p.created_at,c.execute_at
        FROM sentinel_automation_cycles c
        JOIN sentinel_automation_control a ON a.id=1 AND a.enabled AND NOT a.kill_switch_engaged
          AND (a.generation,a.deployment_id,a.broker,a.broker_account_id,a.takeover_epoch,
               a.certificate_sha256,a.config_sha256,a.rollout_mode,a.rollout_version)
            = (c.control_generation,c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,
               c.certificate_sha256,c.config_sha256,c.rollout_mode,c.rollout_version)
        JOIN sentinel_execution_plans p ON (p.deployment_id,p.broker,p.broker_account_id,
               p.takeover_epoch,p.decision_session,p.effective_session,p.rollout_mode,p.rollout_version)
            = (c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch,
               c.decision_session,c.effective_session,c.rollout_mode,c.rollout_version)
        JOIN sentinel_rollout_state r ON r.id=1 AND r.mode=p.rollout_mode AND r.version=p.rollout_version
          AND r.certificate_sha256 IS NOT DISTINCT FROM p.rollout_certificate_sha256
          AND (r.mode='PINNED_1_00' OR r.certificate_sha256=c.certificate_sha256)
        WHERE c.cycle_id=%s AND c.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING')
          AND a.authority_verdict='PASS' AND NOT c.historical_state_only
          AND c.plan_id IS NULL AND c.failure_code IS NULL AND c.failure_detail IS NULL
          AND (c.data_version IS NULL OR c.data_version=p.data_version::text)
          AND (c.publication_fingerprint IS NULL OR c.publication_fingerprint=p.publication_fingerprint)
          AND c.execute_at>statement_timestamp() AND p.created_at<=statement_timestamp()
          AND p.superseded_by IS NULL LIMIT 2""", (cycle_id,)).fetchall()
    if len(rows) > 1:
        raise ValueError('multiple matching saved plans awaiting adoption')
    return rows[0] if rows else None


def _current_plan(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT plan_id, decision_session, effective_session,"
            " target_exposure, unpriced_securities, rollout_mode,"
            " rollout_version, rollout_certificate_sha256, created_at"
            " FROM sentinel_execution_plans"
            " WHERE superseded_by IS NULL"
            " ORDER BY created_at DESC, plan_id DESC LIMIT 2")
        rows = cur.fetchall()
    if len(rows) > 1:
        raise ValueError("more than one execution plan is current")
    if not rows:
        return None
    row = rows[0]
    return {
        "plan_id": str(row[0]),
        "decision_session": str(row[1]),
        "effective_session": str(row[2]),
        "target_exposure": row[3],
        "unpriced_securities": _json_list(
            row[4], label="current plan unpriced_securities"),
        "rollout_mode": str(row[5] or ""),
        "rollout_version": int(row[6]),
        "rollout_certificate_sha256": (
            str(row[7]) if row[7] is not None else None),
        "created_at": _utc(row[8]),
    }


def _rollout_state(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT mode, version, certificate_sha256, updated_at"
            " FROM sentinel_rollout_state WHERE id = 1")
        rows = cur.fetchall()
    if len(rows) > 1:
        raise ValueError("rollout authority is not unique")
    if not rows:
        raise ValueError("rollout authority is absent")
    mode = str(rows[0][0] or "")
    version = int(rows[0][1])
    certificate = str(rows[0][2]) if rows[0][2] is not None else None
    if mode not in {"PINNED_1_00", "CONTROLLER"}:
        raise ValueError(f"unknown rollout mode {mode!r}")
    if version < 1:
        raise ValueError("rollout version is not positive")
    if ((mode == "PINNED_1_00" and certificate is not None)
            or (mode == "CONTROLLER" and not certificate)):
        raise ValueError("rollout certificate does not match its mode")
    return {
        "mode": mode, "version": version, "certificate_sha256": certificate,
        "updated_at": _utc(rows[0][3]),
    }


def _latest_observation(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT observed_at, completeness, positions, orders, runtime_state, seq"
            " FROM sentinel_observations ORDER BY seq DESC LIMIT 1")
        rows = cur.fetchall()
    if not rows:
        return None
    row = rows[0]
    return {
        "observed_at": _utc(row[0]),
        "completeness": str(row[1] or ""),
        "positions": _json_mapping(row[2], label="broker observation positions"),
        "orders": _json_list(row[3], label="broker observation orders"),
        "runtime_state": str(row[4] or ""),
        "sequence": int(row[5]),
    }


def _active_commands(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state, COUNT(*), MAX(updated_at)"
            " FROM sentinel_commands WHERE state = ANY(%s) GROUP BY state",
            (list(_ACTIVE_COMMAND_STATES),))
        rows = cur.fetchall()
    counts: dict[str, int] = {}
    updated_at = None
    for state, count, updated in rows:
        counts[str(state)] = int(count)
        stamp = _utc(updated)
        if stamp is not None and (updated_at is None or stamp > updated_at):
            updated_at = stamp
    return {"counts": counts, "updated_at": updated_at}


def _previous_buy_outcomes(conn, *, preview):
    """Latest submitted BUY per proposed BUY, with exact bound lineage.

    CANCELLED does not preserve Alpaca's expired/cancelled distinction. Render
    zero filled shares as ended unfilled, without inventing a native reason.
    """
    identities = [leg.security_id for leg in preview.legs if leg.action == 'BUY']
    if not identities:
        return []
    with conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT ON (c.security_id)
            c.security_id,c.symbol,c.client_key,c.broker_order_id,c.side,
            c.quantity,c.filled_quantity,c.state,c.updated_at,c.notional
            FROM sentinel_commands c
            JOIN sentinel_account_binding b ON b.id=1
              AND b.ownership_state='SENTINEL_OWNED'
              AND c.deployment_id=b.deployment_id AND c.broker=b.broker
              AND c.broker_account_id=b.broker_account_id AND c.takeover_epoch=b.takeover_epoch
            JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND p.deployment_id=c.deployment_id AND p.broker=c.broker
              AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
            WHERE c.security_id=ANY(%s) AND c.side='BUY' AND c.broker_order_id IS NOT NULL
              AND c.created_at<%s AND p.effective_session<%s
            ORDER BY c.security_id,c.created_at DESC,c.updated_at DESC,c.client_key DESC
            LIMIT 100""", (identities, preview.created_at, preview.effective_session))
        rows = cur.fetchall()
    from sentinel.panel.overview_data import order_outcomes
    return order_outcomes(rows)


def _current_trading_run(conn):
    """Current-date intent/progress, independent of future notification eligibility."""
    with conn.cursor() as cur:
        cur.execute("""SELECT c.cycle_id,c.state,c.execute_at,c.updated_at,c.completed_at,
            p.plan_id,c.plan_fingerprint,p.created_at,p.decision_session,p.effective_session,
            p.target_basket,p.broker,p.broker_account_id,
            ((c.effective_session+1)::timestamp AT TIME ZONE 'America/New_York'),
            c.last_clean_reconciliation_id,c.failure_code,jsonb_build_object(
                'clean',c.diagnostic->'clean'='true'::jsonb,
                'runtime_state',CASE WHEN c.diagnostic->'runtime_state'='"RUNNING"'::jsonb THEN 'RUNNING' ELSE NULL END,
                'cash_plan_superseded',c.diagnostic->'cash_plan_superseded'='true'::jsonb,
                'observation_id',CASE WHEN jsonb_typeof(c.diagnostic->'observation_id')='number'
                    AND c.diagnostic->>'observation_id' ~ '^[1-9][0-9]{0,18}$'
                    THEN c.diagnostic->'observation_id' ELSE NULL END,
                'unresolved',CASE WHEN c.diagnostic->'unresolved'='[]'::jsonb THEN '[]'::jsonb ELSE NULL END,
                'foreign_orders',CASE WHEN c.diagnostic->'foreign_orders'='[]'::jsonb THEN '[]'::jsonb ELSE NULL END,
                'foreign_positions',CASE WHEN c.diagnostic->'foreign_positions'='[]'::jsonb THEN '[]'::jsonb ELSE NULL END,
                'restricted_securities',CASE WHEN c.diagnostic->'restricted_securities'='{}'::jsonb THEN '{}'::jsonb ELSE NULL END,
                'terminal_reason',CASE WHEN c.diagnostic->'terminal_reason' IS NULL
                    OR c.diagnostic->'terminal_reason'='null'::jsonb THEN NULL ELSE 'PRESENT' END)
            FROM sentinel_automation_cycles c
            JOIN sentinel_automation_control a ON a.id=1 AND c.control_generation=a.generation
              AND c.deployment_id=a.deployment_id AND c.broker=a.broker
              AND c.broker_account_id=a.broker_account_id AND c.takeover_epoch=a.takeover_epoch
              AND c.certificate_sha256=a.certificate_sha256 AND c.config_sha256=a.config_sha256
            JOIN sentinel_account_binding b ON b.id=1 AND b.ownership_state='SENTINEL_OWNED'
              AND b.deployment_id=c.deployment_id AND b.broker=c.broker
              AND b.broker_account_id=c.broker_account_id AND b.takeover_epoch=c.takeover_epoch
            JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND p.deployment_id=c.deployment_id AND p.broker=c.broker
              AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
              AND p.decision_session=c.decision_session AND p.effective_session=c.effective_session
            WHERE NOT c.historical_state_only AND (p.superseded_by IS NULL OR
              (c.state='SUPERSEDED' AND c.failure_code='MAX_EXECUTION_LATENESS_EXCEEDED'
               AND c.diagnostic ? 'actionable_deltas'))
              AND c.effective_session=(clock_timestamp() AT TIME ZONE 'America/New_York')::date
              AND c.state IN ('PLAN_READY','WAITING_OPEN','EXECUTING','RECONCILING',
                              'RETRY_WAIT','SUCCEEDED','FAILED','ABANDONED','SUPERSEDED')
            ORDER BY c.created_at DESC LIMIT 2""")
        rows = cur.fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError('multiple current-date trading runs')
    return _trading_run_row(conn, rows[0])


def _completed_trading_run(conn):
    """One account-bound completed record, never current execution authority."""
    with conn.cursor() as cur:
        cur.execute("""SELECT c.cycle_id,c.state,c.execute_at,c.updated_at,c.completed_at,
            p.plan_id,c.plan_fingerprint,p.created_at,p.decision_session,p.effective_session,
            p.target_basket,p.broker,p.broker_account_id,
            ((c.effective_session+1)::timestamp AT TIME ZONE 'America/New_York'),
            c.last_clean_reconciliation_id,c.failure_code,NULL
            FROM sentinel_automation_cycles c
            JOIN sentinel_automation_control a ON a.id=1 AND c.control_generation<a.generation
              AND c.deployment_id=a.deployment_id AND c.broker=a.broker
              AND c.broker_account_id=a.broker_account_id AND c.takeover_epoch=a.takeover_epoch
            JOIN sentinel_account_binding b ON b.id=1 AND b.ownership_state='SENTINEL_OWNED'
              AND b.deployment_id=c.deployment_id AND b.broker=c.broker
              AND b.broker_account_id=c.broker_account_id AND b.takeover_epoch=c.takeover_epoch
            JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND p.deployment_id=c.deployment_id AND p.broker=c.broker
              AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
              AND p.decision_session=c.decision_session AND p.effective_session=c.effective_session
            WHERE NOT c.historical_state_only AND
              ((c.state='SUCCEEDED' AND c.failure_code IS NULL) OR
               (c.state='SUPERSEDED' AND c.failure_code='MAX_EXECUTION_LATENESS_EXCEEDED'
                AND c.diagnostic ? 'actionable_deltas'))
              AND c.last_clean_reconciliation_id IS NOT NULL
              AND c.completed_at>=c.execute_at AND c.completed_at<=clock_timestamp()
              AND c.effective_session=(clock_timestamp() AT TIME ZONE 'America/New_York')::date
            ORDER BY c.created_at DESC LIMIT 2""")
        rows = cur.fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError('multiple completed current-date trading runs')
    return _trading_run_row(conn, rows[0], completed_history=True)


def _trading_run_row(conn, row, *, completed_history=False):
    """Share original intent/command validation across the two display scopes."""
    if len(row) not in {14, 17}:
        raise ValueError('current trading run shape changed')
    plan = dict(zip(('cycle_id','state','execute_at','updated_at','completed_at','plan_id',
        'plan_fingerprint','created_at','decision_session','effective_session','target_basket',
        'broker','broker_account_id','valid_until'), row[:14], strict=True))
    if completed_history and (
            plan['state'] not in {'SUCCEEDED', 'SUPERSEDED'} or plan['completed_at'] is None):
        raise ValueError('historical trading run is not completed')
    from sentinel.execution import journal
    stored = journal.load_plan(conn, plan['plan_id'])
    if (stored is None or stored.fingerprint() != plan['plan_fingerprint']
            or stored.target_basket != {sid:Decimal(str(value))
                                        for sid,value in plan['target_basket'].items()}):
        raise ValueError('current trading run economic plan identity changed')
    plan.update(account_nav=stored.account_nav, target_exposure=stored.target_exposure)
    from sentinel.panel.intent_memo import read as dated_intent
    authority = dated_intent(conn, plan_id=plan['plan_id'])
    if authority is None:
        raise ValueError('current trading run has no immutable sizing authority')
    with conn.cursor() as cur:
        cur.execute("SELECT session,state FROM sentinel_processed_sessions WHERE cursor_name=%s",
                    ('plan-opening-intents:v1:'+plan['plan_id'],))
        opening = cur.fetchone()
        if opening is not None:
            raw = _json_mapping(opening[1], label='current trading opening intents')
            if (str(opening[0]) != str(plan['effective_session'])
                    or raw.get('kind') != 'plan-opening-intents/v1'
                    or raw.get('plan_id') != plan['plan_id']
                    or raw.get('plan_fingerprint') != plan['plan_fingerprint']):
                raise ValueError('current trading opening intent identity changed')
            plan['opening_intents'] = raw['intents']
        cur.execute("""SELECT c.security_id,c.symbol,c.client_key,c.broker_order_id,c.side,c.quantity,
            c.filled_quantity,c.state,c.updated_at,c.filled_average_price,c.order_terms,c.notional
            FROM sentinel_commands c JOIN sentinel_execution_plans p ON p.plan_id=c.plan_id
              AND c.deployment_id=p.deployment_id AND c.broker=p.broker
              AND c.broker_account_id=p.broker_account_id AND c.takeover_epoch=p.takeover_epoch
            WHERE c.plan_id=%s ORDER BY c.created_at,c.client_key LIMIT 101""",
            (plan['plan_id'],))
        commands = [dict(zip(('security_id','ticker','client_key','broker_order_id','side',
            'quantity','filled_quantity','state','observed_at','filled_average_price','order_terms','notional'),
            row, strict=True)) for row in cur.fetchall()]
    from sentinel.panel.run_progress import project_run
    from sentinel.execution import fractional_progress, target_reprojection
    projection = target_reprojection.load_projection(conn, plan_id=plan['plan_id'])
    allocations = []
    notional_by_security = {}
    if fractional_progress.is_fractional(projection):
        from sentinel.execution.identity import DeploymentIdentity
        identity = DeploymentIdentity(stored.deployment_id, stored.broker,
            stored.broker_account_id, stored.takeover_epoch)
        progress = fractional_progress.derive(conn, projection=projection, deployment=identity)
        for sid, allocation in projection.opening_sizing['purchases'].items():
            remaining = progress.budgets.get(sid, Decimal(0))
            blocked = progress.blocked.get(sid)
            if not blocked and sid not in progress.whole_share_buys:
                notional_by_security[sid] = fractional_progress.purchase_notional(remaining)
            allocations.append(dict(security_id=sid, budget=allocation['budget'],
                acquired_quantity=sum((c.filled_quantity for c in progress.commands
                    if c.security_id == sid and c.side.value == 'BUY'), Decimal(0)),
                remaining_budget=None if blocked else remaining,
                status=blocked or ('CASH_RESIDUAL' if 0 < remaining < 2 else 'PENDING' if remaining else 'COMPLETE')))
    skipped = (_completed_opening_skips(conn, plan, stored, commands, projection=projection)
               if plan['state'] == 'SUCCEEDED' and stored.opening_intents else {})
    run = project_run(plan, authority, commands, purchase_allocations=allocations, below_whole_share=skipped)
    failed = run.state in {'FAILED','ABANDONED','SUPERSEDED'} or any(
        item.state in {'UNKNOWN','CANCEL_PENDING'} for item in run.orders)
    status = model.FAIL if failed else model.WARN if run.state in {
        'EXECUTING','RECONCILING','RETRY_WAIT'} else model.OK
    retirement = (_historical_cash_skip_fact(conn, plan, run, row[14:])
                  if not completed_history and len(row) == 17 else None)
    cutoff = None
    if len(row) == 17 and row[15] == model.OPENING_CUTOFF:
        terminal = _opening_cutoff_diagnostic(conn, plan, row[14])
        cutoff = _opening_cutoff_progress(conn, plan, run, terminal, notional_by_security)
    if cutoff is not None:
        unsent, retirement = cutoff
        run = model.TradingRun.model_validate(
            {**run.model_dump(), 'unsent_at_cutoff': unsent})
    elif completed_history and run.state != 'SUCCEEDED':
        return None
    return model.Row('completed_trading_run' if completed_history else 'trading_run',
        'Today’s recorded completed run' if completed_history else 'Today’s paper trading',
        ('OPENING WINDOW CLOSED · UNSENT DELTAS' if cutoff else
         'SKIPPED · CASH ACTIVITY RECONCILED' if retirement else
         'SUCCEEDED · NO ORDERS PLACED' if skipped and not run.orders else run.state),
        model.WARN if retirement else status,
        detail=('Recorded completed run from before the current software activation; '
                if completed_history else '')
               +'Saved original intent and durable command progress; post-close verification is separate.',
        as_of=_utc(max([run.updated_at]+[item.observed_at for item in run.orders])),
        valid_until=_utc(plan['valid_until'])-timedelta(microseconds=1), trading_run=run,
        operational_fact=retirement)


def _opening_cutoff_diagnostic(conn, plan, clean):
    """Only the recovery payload fields needed to decode this terminal cycle."""
    row = conn.execute("""SELECT jsonb_build_object(
          'clean',diagnostic->'clean'='true'::jsonb,
          'runtime_state',CASE WHEN diagnostic->>'runtime_state'='RUNNING' THEN 'RUNNING' END,
          'observation_id',CASE WHEN diagnostic->>'observation_id'=last_clean_reconciliation_id
              THEN diagnostic->'observation_id' END,
          'unresolved',CASE WHEN diagnostic->'unresolved'='[]'::jsonb THEN '[]'::jsonb END,
          'foreign_orders',CASE WHEN diagnostic->'foreign_orders'='[]'::jsonb THEN '[]'::jsonb END,
          'foreign_positions',CASE WHEN diagnostic->'foreign_positions'='[]'::jsonb THEN '[]'::jsonb END,
          'restricted_securities',CASE WHEN diagnostic->'restricted_securities'='{}'::jsonb THEN '{}'::jsonb END,
          'terminal_reason',CASE WHEN diagnostic->'terminal_reason'<>'null'::jsonb THEN 'PRESENT' END,
          'expected',CASE WHEN diagnostic->'expected'=diagnostic->'observed'
              AND octet_length((diagnostic->'expected')::text)<=16384 THEN diagnostic->'expected' END,
          'actionable_deltas',CASE WHEN octet_length((diagnostic->'actionable_deltas')::text)<=20480
              THEN diagnostic->'actionable_deltas' END)
        FROM sentinel_automation_cycles WHERE cycle_id=%s AND plan_id=%s AND state='SUPERSEDED'
          AND failure_code=%s AND last_clean_reconciliation_id=%s AND completed_at=%s
          AND NOT historical_state_only""",
        (plan['cycle_id'], plan['plan_id'], model.OPENING_CUTOFF, clean, plan['completed_at'])).fetchone()
    return clean, model.OPENING_CUTOFF, row[0] if row else None


def _planned_buy_proven_unsent(conn, order, *, execute_at, completed_at):
    """A PLANNED BUY is harmless only with its exact no-transport event chain."""
    from sentinel.automation.missed_buy_alert import no_transport_chain

    if (order.state != 'PLANNED' or order.side != 'BUY'
            or order.broker_order_id is not None or order.filled_quantity != 0):
        return False
    return no_transport_chain(
        conn, order.client_key, execute_at=execute_at, as_of=completed_at)


def _opening_cutoff_progress(conn, plan, run, terminal, notional_by_security):
    """Read partial-run history only from exact terminal economics and clean journal proof."""
    from sentinel import local_paper
    from sentinel.execution import journal
    from sentinel.execution.states import CommandState, TERMINAL

    clean, reason, diagnostic = terminal
    if (not local_paper.require_bound_account(conn) or run.state != 'SUPERSEDED'
            or run.completed_at is None or reason != model.OPENING_CUTOFF
            or not isinstance(diagnostic, dict) or diagnostic.get('terminal_reason') is not None
            or diagnostic.get('clean') is not True or diagnostic.get('runtime_state') != 'RUNNING'
            or any(diagnostic.get(key) != [] for key in ('unresolved', 'foreign_orders', 'foreign_positions'))
            or diagnostic.get('restricted_securities') != {}
            or not isinstance(diagnostic.get('expected'), dict)
            or not isinstance(clean, (int, str)) or isinstance(clean, bool)
            or not str(clean).isdigit() or not 0 < int(clean) < 2**63
            or diagnostic.get('observation_id') != int(clean)):
        return None
    raw = diagnostic.get('actionable_deltas')
    if not isinstance(raw, list) or not 0 < len(raw) <= 100:
        return None
    unsent = {}
    legs = {leg.security_id: leg for leg in run.intent.legs}
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get('security_id'), str):
            return None
        sid = item['security_id']
        if sid not in legs or sid in unsent or not isinstance(item.get('remaining'), str):
            return None
        try:
            remaining = Decimal(item['remaining'])
            if not remaining.is_finite():
                return None
            expected_side = 'SELL' if remaining < 0 else 'BUY'
            notional = notional_by_security.get(sid) if not remaining else None
            if ('side' in item and item['side'] != expected_side
                    or 'remaining_notional' in item and (
                        item['remaining_notional'] is None and notional is not None
                        or item['remaining_notional'] is not None and (
                            not isinstance(item['remaining_notional'], str) or notional is None
                            or Decimal(item['remaining_notional']) != notional))):
                return None
            unsent[sid] = model.UnsentOpeningDelta(side=expected_side,
                quantity=remaining.copy_abs() if remaining else None, notional=notional)
        except (ValueError, ArithmeticError):
            return None
    if any(CommandState(order.state) not in TERMINAL and not (
            order.security_id in unsent and unsent[order.security_id].side == 'BUY'
            and (order.quantity, order.notional) == (
                unsent[order.security_id].quantity,
                unsent[order.security_id].notional)
            and _planned_buy_proven_unsent(conn, order,
                execute_at=run.intent.execute_at, completed_at=run.completed_at))
            for order in run.orders):
        return None
    observed = conn.execute('SELECT observed_at,runtime_state,completeness FROM sentinel_observations '
                            'WHERE seq=%s', (int(clean),)).fetchone()
    if (observed is None or observed[1:] != ('RUNNING', 'COMPLETE')
            or not run.intent.execute_at <= observed[0] <= run.updated_at
            or run.updated_at > run.completed_at):
        return None
    payload = journal.load_observation_payload(conn, int(clean))
    planned_keys = {order.client_key for order in run.orders if order.state == 'PLANNED'}
    if (payload.get('completeness') != 'COMPLETE'
            or (payload.get('broker'), payload.get('account_id')) != (plan['broker'], plan['broker_account_id'])
            or any(CommandState(order['state']) not in TERMINAL for order in payload['orders'])
            or not no_planned_buy_native_match(payload, planned_keys)):
        return None
    from sentinel.paper_plan_preview import quantity
    positions = {item['security_id']: quantity(item['quantity']) for item in payload['positions']}
    expected = {sid: quantity(value) for sid, value in diagnostic['expected'].items()}
    if {sid: qty for sid, qty in positions.items() if qty} != {sid: qty for sid, qty in expected.items() if qty}:
        return None
    return unsent, model.OperationalFact(kind='EXECUTION_HISTORY', state='SUPERSEDED',
        opening=model.OpeningEvidence(cycle_id=run.intent.cycle_id, plan_id=run.intent.plan_id,
            started_at=run.updated_at, deadline=_utc(plan['valid_until'])-timedelta(microseconds=1),
            observation_id=int(clean), terminal_reason=reason, reconciled_at=_utc(observed[0])))


def _opening_cutoff_current_status(row, next_plan, cycle, *, now):
    """Retire the actionable failure after the exact next plan is admitted."""
    from sentinel.feed import calendar

    if row is None or not row.has_opening_cutoff(now):
        return row
    preview = next_plan.paper_plan
    admitted = (cycle and cycle.get('state') == 'WAITING_OPEN'
        and preview is not None and next_plan.can_show_paper_plan(now)
        and (preview.cycle_id, preview.plan_id) == (cycle.get('cycle_id'), cycle.get('plan_id'))
        and str(preview.decision_session) == str(row.trading_run.intent.effective_session)
        and str(preview.effective_session) == calendar.next_session(str(preview.decision_session)))
    return replace(row, status=model.WARN if admitted else model.FAIL)


def _pending_next_plan(trading_row, *, now):
    from sentinel.feed import calendar

    value = 'AWAITING NEXT PLAN'
    detail = 'The next saved plan will appear after preparation.'
    if (trading_row is not None and trading_row.effective_status(now) not in {model.FAIL, model.UNKNOWN}
            and trading_row.can_show_trading_run(now)
            and trading_row.trading_run.intent.execute_at <= now
            and trading_row.trading_run.state in {'EXECUTING', 'RECONCILING', 'SUCCEEDED'}):
        session = trading_row.trading_run.intent.effective_session
        value = f'{calendar.next_session(session)} · awaiting plan'
        detail = f'The {session} saved plan and its progress appear under today’s trading run.'
    return model.Row('paper_plan', 'Next paper plan', value, model.PENDING, detail=detail)


def _completed_opening_skips(conn, run_plan, plan, commands, *, projection):
    """Match a zero-share outcome to its retained protected plan and broker proof."""
    from sentinel.execution import journal, protected_limits
    from sentinel.execution.states import CommandState, TERMINAL
    from sentinel.paper_plan_preview import protected_estimate, quantity

    sizing = projection.opening_sizing if projection is not None else None
    if not sizing or sizing.get('mode') != protected_limits.PROTECTED_MODE:
        return {}
    if projection.plan_fingerprint != plan.fingerprint() or projection.through_session != plan.effective_session:
        raise ValueError('completed opening sizing names another plan or session')
    protected_limits.validate_projection(projection, plan=plan)
    submitted = {order['security_id'] for order in commands}
    candidates = {entry['security_id']: protected_estimate(
                      entry['budget'], sizing['limits'][entry['security_id']], entry['account_shares'])
                  for entry in sizing['entries'] if entry['status'] == 'BELOW_WHOLE_SHARE'
                  and entry['security_id'] not in submitted}
    if not candidates:
        return {}
    result = conn.execute("""SELECT c.last_clean_reconciliation_id,c.diagnostic->'execution',
        o.observed_at,o.runtime_state
        FROM sentinel_automation_cycles c
        JOIN sentinel_observations o ON o.seq::text=c.last_clean_reconciliation_id
        WHERE c.cycle_id=%s AND c.plan_id=%s AND c.state='SUCCEEDED' AND c.failure_code IS NULL
        AND c.completed_at=%s AND NOT c.historical_state_only""",
        (run_plan['cycle_id'], plan.plan_id, run_plan['completed_at'])).fetchone()
    if result is None:
        return {}
    clean, execution, observed_at, runtime = result
    reconciliation = (execution or {}).get('reconciliation') or {}
    if (runtime != 'RUNNING' or not run_plan['execute_at'] <= observed_at <= run_plan['completed_at']
            or reconciliation.get('clean') is not True or reconciliation.get('runtime_state') != 'RUNNING'
            or reconciliation.get('observation_id') != int(clean)
            or any(reconciliation.get(key) != [] for key in ('unresolved','foreign_orders','foreign_positions'))
            or reconciliation.get('restricted_securities') != {}
            or reconciliation.get('expected') != reconciliation.get('observed')
            or execution.get('refused') != {} or execution.get('deferred') != []):
        return {}
    payload = journal.load_observation_payload(conn, int(clean))
    if (payload.get('completeness') != 'COMPLETE'
            or (payload.get('broker'),payload.get('account_id')) != (plan.broker,plan.broker_account_id)
            or any(CommandState(order['state']) not in TERMINAL for order in payload['orders'])):
        return {}
    positions = {item['security_id']: quantity(item['quantity']) for item in payload['positions']}
    expected = {sid: quantity(qty) for sid,qty in reconciliation['expected'].items()}
    if {sid:qty for sid,qty in positions.items() if qty} != {sid:qty for sid,qty in expected.items() if qty}:
        return {}
    return {sid:estimate for sid,estimate in candidates.items()
            if projection.target_basket.get(sid) == 0 and positions.get(sid, 0) == 0}


def _historical_cash_skip_fact(conn, plan, run, terminal):
    """An immutable safe retirement is history, never current PAPER authority."""
    from sentinel import local_paper
    from sentinel.execution import journal
    clean, reason, diagnostic = terminal
    if (not local_paper.require_bound_account(conn) or run.state != 'SUPERSEDED'
            or reason != 'POST_PLAN_CASH_ACTIVITY_RECONCILED' or not isinstance(diagnostic, dict)
            or diagnostic.get('terminal_reason') is not None or diagnostic.get('clean') is not True
            or diagnostic.get('runtime_state') != 'RUNNING' or diagnostic.get('cash_plan_superseded') is not True
            or any(diagnostic.get(key) != [] for key in ('unresolved', 'foreign_orders', 'foreign_positions'))
            or diagnostic.get('restricted_securities') != {}
            or not isinstance(clean, (int, str)) or isinstance(clean, bool) or not str(clean).isdigit()
            or int(clean) < 1 or diagnostic.get('observation_id') != int(clean)
            or any(order.state not in {'FILLED', 'CANCELLED'} for order in run.orders)):
        return None
    payload = journal.load_observation_payload(conn, int(clean))
    observed = conn.execute('SELECT observed_at,runtime_state,completeness FROM sentinel_observations '
                            'WHERE seq=%s', (int(clean),)).fetchone()
    if (payload.get('completeness') != 'COMPLETE' or observed is None
            or observed[1:] != ('RUNNING', 'COMPLETE')
            or not run.intent.execute_at <= observed[0] <= run.updated_at):
        return None
    return model.OperationalFact(kind='EXECUTION_HISTORY', state='SUPERSEDED',
        opening=model.OpeningEvidence(cycle_id=run.intent.cycle_id, plan_id=run.intent.plan_id,
            started_at=run.updated_at, deadline=_utc(plan['valid_until'])-timedelta(microseconds=1),
            observation_id=int(clean), terminal_reason=reason, reconciled_at=_utc(observed[0])))


def _first_inconsistent_observation(conn, *, cycle_id):
    with conn.cursor() as cur:
        cur.execute("""SELECT min(o.observed_at) FROM sentinel_observations o
            JOIN sentinel_observation_provenance p ON p.observation_seq=o.seq
            JOIN sentinel_automation_cycles c ON c.cycle_id=%s
              AND c.broker=p.broker AND c.broker_account_id=p.broker_account_id
            WHERE o.completeness='INCONSISTENT' AND o.observed_at>=c.execute_at""",
            (cycle_id,))
        row = cur.fetchone()
    return _utc(row[0]) if row and row[0] is not None else None


def _state_view(snapshot, *, expected_version=3) -> dict:
    state = snapshot["state"]
    session = snapshot["session"]
    if int(state.get("version", 0)) != expected_version:
        raise ValueError(f"persisted production state is not canonical version {expected_version}")
    if str(state.get("last_processed_session") or "") != session:
        raise ValueError("canonical state and processed-session cursor disagree")
    wealth = _json_mapping(state.get("wealth_core"), label="Wealth Core state")
    slots = _json_mapping(wealth.get("slots"), label="Wealth Core slots")
    episodes = _json_mapping(
        wealth.get("episodes"), label="Wealth Core episodes")
    unresolved = _json_mapping(
        wealth.get("unresolved_terminals") or {},
        label="unresolved terminal state")
    carried = _json_mapping(
        wealth.get("terminal_pending_terms") or {},
        label="carried terminal state")
    pending = _json_list(state.get("pending"), label="pending operations")
    evidence = _json_mapping(
        state.get("last_evidence"), label="last session evidence")
    wealth_evidence = _json_mapping(
        evidence.get("wealth_core"), label="Wealth Core session evidence")
    blocked = wealth_evidence.get("blocked")
    if not isinstance(blocked, bool):
        raise ValueError("Wealth Core blocked evidence is not boolean")
    nav = _finite_float(
        wealth_evidence.get("estimated_equity"), label="shadow estimated NAV")
    cash = _finite_float(wealth.get("cash"), label="shadow cash")
    if nav < 0 or cash < 0:
        raise ValueError("shadow NAV/cash cannot be negative")
    if len(episodes) > len(slots):
        raise ValueError("Wealth Core episodes exceed its slot count")
    decision = state.get("last_decision")
    if decision is not None:
        decision = _json_mapping(decision, label="controller decision")
    return {
        "session": session,
        "updated_at": snapshot["updated_at"],
        "slots_used": len(episodes),
        "slots_total": len(slots),
        "nav": nav,
        "cash": cash,
        "blocked": blocked,
        "unresolved": len(unresolved),
        "carried": len(carried),
        "pending": len(pending),
        "decision": decision,
    }


class PlanRolloutMismatch(ValueError):
    """The current plan and rollout were read, but name different authority."""

    def __init__(self, plan, rollout):
        super().__init__('current plan and rollout authority disagree')
        self.plan = plan
        self.rollout = rollout


def _exposure_row(state_view, plan, rollout, *, state_error: str | None,
                  plan_error: str | None, rollout_error: str | None,
                  valid_until: datetime | None = None,
                  recovery: model.RecoveryEvidence | None = None) -> model.Row:
    if state_error or plan_error or rollout_error:
        detail = "; ".join(
            v for v in (state_error, plan_error, rollout_error) if v)
        return model.exposure_row(
            exposure=None, controller_active=None, error=detail)
    if state_view is None:
        return model.exposure_row(
            exposure=None, controller_active=None,
            error="no canonical SessionState has been persisted")
    decision = state_view.get("decision")
    if not decision:
        raise ValueError("canonical state has no controller decision")
    decision_session = str(decision.get("session") or "")
    if decision_session != state_view["session"]:
        raise ValueError("controller decision and canonical cursor disagree")
    exposure = _finite_float(
        decision.get("target_core_exposure"), label="controller exposure")
    if not 0 <= exposure <= 1:
        raise ValueError("controller exposure is outside [0, 1]")
    if rollout is None:
        raise ValueError("durable rollout authority is absent")
    if plan is None:
        return model.exposure_row(
            exposure=(1.0 if rollout["mode"] == "PINNED_1_00" else exposure),
            controller_active=(rollout["mode"] == "CONTROLLER"), adopted=False,
            session=decision_session, as_of=state_view["updated_at"],
            valid_until=valid_until, recovery=recovery)
    plan_exposure = _finite_float(
        plan["target_exposure"], label="current plan exposure")
    if plan["decision_session"] != decision_session:
        raise ValueError(
            "current plan and canonical controller decision disagree")
    plan_rollout = (
        plan["rollout_mode"], plan["rollout_version"],
        plan["rollout_certificate_sha256"])
    current_rollout = (
        rollout["mode"], rollout["version"], rollout["certificate_sha256"])
    if plan_rollout != current_rollout:
        raise PlanRolloutMismatch(plan, rollout)
    if rollout["mode"] == "PINNED_1_00":
        if Decimal(str(plan_exposure)) != Decimal(1):
            raise ValueError("pinned rollout plan exposure is not exactly 1")
        return model.exposure_row(
            exposure=plan_exposure, controller_active=False, adopted=True,
            session=decision_session, as_of=plan["created_at"],
            valid_until=valid_until, recovery=recovery)
    if Decimal(str(plan_exposure)) != Decimal(str(exposure)):
        raise ValueError(
            "controller rollout plan and canonical decision disagree")
    return model.exposure_row(
        exposure=plan_exposure, controller_active=True, adopted=True,
        session=decision_session, as_of=plan["created_at"],
        valid_until=valid_until, recovery=recovery)


def _ownership(state_dir: Path, database_url: str = "") -> model.Row:
    """The BINDING, not the file.

    The panel used to read `ownership.jsonl` and report whatever it found. That
    was correct while the file was authoritative and became a second, competing
    reality the moment the binding moved into PostgreSQL — a panel showing NOT
    ESTABLISHED beside a runtime that is correctly trading is worse than a panel
    showing nothing, because it invites someone to act.

    An unreadable binding renders as UNKNOWN rather than as a reassuring "not
    established": the operator needs to see that the question could not be
    answered.
    """
    try:
        from sentinel import ownership_view
        # BOUNDED, like every other read this page makes. See _bounded_dsn.
        view = ownership_view.read(
            database_url, state_dir,
            connect=_display_connect)
        return model.ownership_row(state=view.state.value, at=None,
                                   error=None if view.state.value != "UNKNOWN"
                                   else view.detail)
    except Exception as exc:                        # noqa: BLE001 — see module doc
        return model.ownership_row(state=None, at=None, error=repr(exc))


def _feed_status_snapshot(conn, *, clock=time.monotonic, sleep=time.sleep):
    """Own a fresh display transaction; retry only legacy pin contention."""
    from sentinel.panel import feed_display
    from sentinel.feed.publication import CorpusLockUnavailable

    deadline = clock() + FEED_PIN_RETRY_SECONDS
    last_error = None
    def limit_legacy_pin():
        remaining = deadline - clock()
        if remaining <= 0:
            raise CorpusLockUnavailable('panel source pin retry deadline expired') from last_error
        _set_statement_timeout(conn, max(1, int(remaining * 1000)))

    while True:
        # The preceding acquisition-status SELECT belongs to this display
        # connection. End it before selecting repeatable-read metadata.
        conn.rollback()
        if last_error is not None and clock() >= deadline:
            raise last_error
        _set_statement_timeout(conn, STATEMENT_TIMEOUT_MS)
        try:
            return feed_display.status_snapshot(conn, include_publication=True,
                                                before_legacy=limit_legacy_pin)
        except CorpusLockUnavailable as exc:
            last_error = exc
        finally:
            conn.rollback()
        remaining = deadline - clock()
        if remaining <= 0:
            raise last_error
        sleep(min(FEED_PIN_POLL_SECONDS, remaining))


def _feed_rows(database_url: str, now: Optional[datetime] = None) -> tuple[list[model.Row], list[str]]:
    """The feed frontier, the contract verdict and the latest ingest.

    One connection for all three: three page-load connections to serve one
    screen is how a dashboard becomes the reason a database is busy.
    """
    if not database_url:
        return ([model.feed_row(frontier=None, sessions_behind=None, ready=None,
                                checks_passed=0, checks_total=0, as_of=None,
                                error="SENTINEL_DATABASE_URL is unset"),
                 model.Row('ingest', 'Ingest', 'STATUS UNREADABLE', model.UNKNOWN,
                           'SENTINEL_DATABASE_URL is unset', required_current=True)],
                ["SENTINEL_DATABASE_URL is unset"])
    conn = None
    try:
        from sentinel.feed import store as feed_store
        conn = _display_connect(database_url)

        # EACH READ SEPARATELY, and this granularity is the whole point.
        # Grouping them meant one slow query cost the page every other row: the
        # frontier is `MAX(session)` over `sentinel_bars`, which times out while
        # that table is being bulk-loaded, and it took the INGEST row down with
        # it — the one row that matters during an ingest, and the only one that
        # can say whether the seed is alive.
        #
        # The order below is deliberately cheapest-first, so the most useful row
        # is already secured before anything expensive is attempted.
        operational = os.environ.get('SENTINEL_REVIEWED_DEPLOYMENT_MODE') in {'shadow', 'dual'}
        runs, run_err = _read(conn, _operational_acquisition if operational else
                              lambda c: feed_store.run_status(c, limit=1),
                              STATEMENT_TIMEOUT_MS, default=[])
        # Bind the cached verdict and frontier to one authenticated generation.
        # A rolling page load verifies receipts, not the full price window.
        feed, front_err = _read(conn, _feed_status_snapshot,
                               STATEMENT_TIMEOUT_MS, default=(None, None))
        if len(feed) == 3:
            frontier, snap, publication_version = feed
        else:
            frontier, snap = feed
            publication_version = None
        if snap is None:
            # NEVER False. Nothing has computed a verdict — "we have not asked"
            # is not "the corpus failed a clause", and `model.feed_row` already
            # renders None as its own third state.
            ready, passed, total, checked_at = None, 0, 0, None
        else:
            # `ready` is what was MEASURED; `trustworthy` folds in the age. The
            # panel shows the measurement and labels the staleness, rather than
            # silently downgrading a verdict the operator can date themselves.
            ready = snap.ready
            passed, total = snap.checks_passed, snap.checks_total
            checked_at = snap.computed_at

        # SESSIONS, which is what the field has always been called.
        #
        # It was computed as `(utcnow().date() - frontier).days`, and both halves
        # were wrong. Calendar days are not sessions: on a Monday evening with
        # Friday's data — the healthy state — it read 3, while a Friday with a
        # Tuesday frontier and two missing sessions also read 3. And the clock
        # was UTC for an exchange question, so after 20:00 ET it added another
        # day, during exactly the hours the daily ingest runs.
        #
        # No DB, no timeout budget: the calendar is a pinned local library.
        behind = None
        ahead = False
        if frontier:
            from sentinel.feed import calendar as _cal
            try:
                freshness = (_cal.freshness(str(frontier)) if now is None
                             else _cal.freshness(str(frontier), now))
                behind = freshness.sessions_behind
                ahead = freshness.ahead
            except Exception:                            # noqa: BLE001
                # No calendar ⇒ UNKNOWN, rendered as blank. Never 0: the panel
                # must not report a corpus current on the strength of a check
                # that could not run.
                behind = None

        run = runs[0] if runs else {}
        ingest = model.ingest_row(kind=run.get('kind'), status=run.get('status'),
            chunks_done=int(run.get('chunks_done') or 0), chunks_total=int(run.get('chunks_total') or 0),
            rows_written=int(run.get('rows_written') or 0), current_chunk=run.get('current_chunk'),
            updated_at=_utc(run.get('updated_at')), error_message=run.get('error_message'))
        if run_err:
            ingest = model.Row('ingest', 'Ingest', 'STATUS UNREADABLE', model.UNKNOWN,
                               run_err, required_current=True)
        elif operational:
            ingest = replace(ingest, value=('NO OPERATIONAL JOB YET' if not run else
                             f"OPERATIONAL SNAPSHOT · {run['current_chunk']}"),
                             detail=(run['current_chunk'] if run.get('status') == 'success'
                                     or run.get('current_chunk') in {'READY', 'VALIDATING', 'WAIT_SOURCE', 'RETRY_WAIT'}
                                     else ingest.detail))
            if run.get('preparation') is not None:
                work = model.PreparationWork.model_validate(run['preparation'])
                ingest = replace(ingest, preparation=work, detail=work.recorded_counts())
        rows = [
            # A frontier that TIMED OUT is not an unreadable database — the
            # connection is open and the ingest row right below was just read
            # over it. Reporting it as unreadable would blame the whole feed for
            # one slow scan, which is what the grouped guard used to do.
            model.feed_row(frontier=str(frontier) if frontier else None,
                           sessions_behind=behind, ready=ready,
                           checks_passed=passed, checks_total=total,
                           as_of=_utc(run.get("updated_at")),
                           # WHEN THE VERDICT WAS COMPUTED, which is not when
                           # the ingest last ran. A day-old PASS shown beside a
                           # fresh ingest timestamp reads as current, and that
                           # is the one way a stale verdict does harm.
                           checked_at=_utc(checked_at),
                           error=(f"frontier {front_err}" if front_err else None),
                           ingest_running=(run.get("status") == "running"),
                           ingest_updated_at=_utc(run.get("updated_at")),
                           frontier_ahead=ahead, publication_version=publication_version),
            ingest,
        ]
        # `source_errors` is the banner across the top of the page and it means
        # "the panel could not read the world". A single slow query does not
        # qualify — the rows below say so themselves, in the right place. Only a
        # read that failed for a reason OTHER than time gets escalated, and a
        # dead connection is caught by the outer handler.
        errs = [f"feed database: {e}" for e in (run_err,)
                if e and e != "timed out"]
        return rows, errs
    except Exception as exc:                         # noqa: BLE001
        msg = repr(exc)
        return ([model.feed_row(frontier=None, sessions_behind=None, ready=None,
                                checks_passed=0, checks_total=0, as_of=None,
                                error=msg),
                 model.Row('ingest', 'Ingest', 'STATUS UNREADABLE', model.UNKNOWN,
                           msg, required_current=True)],
                [f"feed database: {msg}"])
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                        # noqa: BLE001
                pass


def _automation_control(conn, found: Mapping[str, set[str]]) -> dict:
    columns = set(found.get("sentinel_automation_control") or ())
    verdict_columns = _AUTHORITY_VERDICT_COLUMNS.issubset(columns)
    optional = (
        ",authority_verdict,authority_detail,authority_checked_at"
        if verdict_columns else ",NULL,NULL,NULL")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT enabled,generation,kill_switch_engaged,certificate_sha256,"
            " updated_at"
            f"{optional} FROM sentinel_automation_control WHERE id=1")
        rows = cur.fetchall()
    if len(rows) != 1:
        raise ValueError("durable automation control singleton is missing")
    (enabled, generation, killed, certificate_sha256, updated,
     verdict, detail, checked) = rows[0]
    return {
        "enabled": bool(enabled), "generation": int(generation),
        "killed": bool(killed), "updated_at": _utc(updated),
        "certificate_sha256": (
            str(certificate_sha256) if certificate_sha256 else None),
        "authority_verdict": verdict,
        "authority_detail": detail,
        "authority_checked_at": _utc(checked),
    }


def _execution_authority_display(lifecycle, control, *, verdict, detail, checked_at):
    from sentinel import local_paper

    lifecycle = dict(lifecycle or {})
    digest = lifecycle.get('certificate_sha256')
    owner_local = local_paper.enabled()
    row = model.execution_authority_row(
        installed=True, runtime_verdict=verdict, runtime_detail=detail, checked_at=checked_at,
        verdict_binding_matches=bool(digest and control and control.get('certificate_sha256') == digest),
        owner_local_runtime=owner_local,
        runtime_git_commit=os.environ.get('SENTINEL_GIT_COMMIT') if owner_local else None,
        runtime_image_digest=os.environ.get('SENTINEL_RUNTIME_IMAGE_DIGEST') if owner_local else None,
        **lifecycle)
    if (row.status == model.UNKNOWN and owner_local and control is not None
            and control.get('enabled') is False and control.get('killed') is True
            and verdict is None and detail is None and checked_at is None
            and lifecycle.get('lifecycle_status') == 'ACTIVE'
            and lifecycle.get('lifecycle_current') is True
            and lifecycle.get('reviewed_git_commit') and lifecycle.get('reviewed_image_digest')
            and lifecycle.get('reviewed_git_commit') == os.environ.get('SENTINEL_GIT_COMMIT')
            and lifecycle.get('reviewed_image_digest') == os.environ.get('SENTINEL_RUNTIME_IMAGE_DIGEST')):
        return replace(row, operational_fact=model.OperationalFact(
            kind='AUTHORITY', state='ACTIVATION_VERDICT_WITHDRAWN'))
    return row


def _late_authority_display(conn, old, *, now):
    """Read an independently recorded verdict before the previous one expires."""
    if (old.status != model.OK or old.as_of is None or old.freshness is None
            or now < old.as_of + old.freshness - timedelta(seconds=30)):
        return old
    control, error = _read(conn, lambda c: _automation_control(
        c, {'sentinel_automation_control': _AUTHORITY_VERDICT_COLUMNS}),
        STATEMENT_TIMEOUT_MS, default=None)
    if error:
        return model.execution_authority_row(installed=True, error=error)
    checked = control['authority_checked_at']
    if checked is None or checked <= old.as_of:
        return old
    lifecycle, error = _read(conn, _authority_lifecycle, STATEMENT_TIMEOUT_MS, default=None)
    if error:
        return model.execution_authority_row(installed=True, error=error)
    return _execution_authority_display(lifecycle, control,
        verdict=control['authority_verdict'], detail=control['authority_detail'], checked_at=checked)


def _automation_lease(conn, generation: int) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT l.holder_id,l.fence_token,l.heartbeat_at,l.expires_at,"
            " (l.holder_id IS NOT NULL AND l.control_generation=%s AND l.expires_at>n.now),"
            f" CASE WHEN c.generation=%s AND ({parked_wait.CURRENT_PROGRESS_SQL})"
            " THEN ARRAY[i.heartbeat_at,i.next_wake_at] END"
            " FROM sentinel_automation_lease l JOIN sentinel_automation_control c ON c.id=l.id"
            " LEFT JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id"
            " CROSS JOIN (SELECT clock_timestamp() AS now) n WHERE l.id=1",
            (generation, generation))
        rows = cur.fetchall()
    if len(rows) != 1:
        raise ValueError("durable automation lease singleton is missing")
    holder, fence, heartbeat, expires, active, parked = rows[0]
    parked_heartbeat, parked_due = parked if parked is not None else (None, None)
    return {
        "holder": holder, "fence": int(fence),
        "heartbeat_at": _utc(heartbeat), "expires_at": _utc(expires),
        "active": bool(active),
        "parked_heartbeat": _utc(parked_heartbeat), "parked_due": _utc(parked_due),
        "recovery_deadline": (
            _utc(heartbeat) + timedelta(seconds=30)
            if _utc(heartbeat) is not None else None),
    }


def _late_automation_rows(conn, rows):
    """Refresh only short-lived native facts at the publication boundary.

    One MVCC statement samples the same control, lease, holder and cycle absence.
    It neither locks financial rows nor substitutes query time for evidence time.
    Failure escapes so publication cannot retain the old positive leader.
    """
    record = conn.execute(
        "WITH sampled AS (SELECT clock_timestamp() AS now) "
        "SELECT c.enabled,c.kill_switch_engaged,c.generation,l.control_generation,"
        "l.holder_id,l.fence_token,l.heartbeat_at,l.expires_at,n.now,"
        "i.instance_id,i.state,i.heartbeat_at,i.next_wake_at,i.last_error,"
        "EXISTS (SELECT 1 FROM sentinel_automation_cycles x "
        " WHERE x.control_generation=c.generation OR EXISTS ("
        " SELECT 1 FROM sentinel_automation_cycle_events e "
        " WHERE e.cycle_id=x.cycle_id AND e.control_generation=c.generation)),"
        f" COALESCE(({parked_wait.CURRENT_PROGRESS_SQL}),FALSE) "
        "FROM sampled n LEFT JOIN sentinel_automation_control c ON c.id=1 "
        "LEFT JOIN sentinel_automation_lease l ON l.id=1 "
        "LEFT JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id"
    ).fetchone()
    if record is None:
        raise ValueError('late automation observation is missing')
    (enabled, killed, generation, lease_generation, holder, fence, heartbeat,
     expires, sampled, instance_id, instance_state, instance_heartbeat,
     wake, last_error, has_cycle, parked) = record
    if (type(enabled) is not bool or type(killed) is not bool
            or type(generation) is not int or generation < 1
            or type(fence) is not int or fence < 0
            or type(has_cycle) is not bool
            or not isinstance(sampled, datetime) or sampled.utcoffset() != timedelta(0)
            or any(value is not None and (not isinstance(value, datetime)
                   or value.utcoffset() != timedelta(0))
                   for value in (heartbeat, expires, instance_heartbeat, wake))):
        raise ValueError('late automation observation is malformed')
    active = bool(holder is not None and lease_generation == generation
                  and expires is not None and sampled < expires)
    lease = dict(holder=holder, fence=fence, heartbeat_at=heartbeat,
        expires_at=expires, active=active,
        parked_heartbeat=instance_heartbeat if parked else None,
        parked_due=wake if parked else None,
        recovery_deadline=heartbeat+timedelta(seconds=30) if heartbeat else None)
    replacements = {'automation_leader': model.automation_leader_row(
        installed=True, enabled=enabled, killed=killed, **lease)}
    discovery = any(row.key == 'automation_cycle' and row.operational_fact is not None
        and row.operational_fact.kind == 'AUTOMATION_CYCLE'
        and row.operational_fact.state == 'DISCOVERY_WAIT' for row in rows)
    if discovery:
        if has_cycle:
            raise ValueError('late automation cycle changed during collection')
        instance = dict(instance_id=str(instance_id), state=instance_state,
            heartbeat_at=instance_heartbeat, next_wake_at=wake, last_error=last_error)
        recovery = (_discovery_poll_recovery(None, lease, instance, now=sampled)
                    if enabled and not killed and instance_id is not None else None)
        replacements['automation_cycle'] = model.automation_cycle_row(
            installed=True, enabled=enabled, discovery_recovery=recovery,
            next_wake_at=wake, failure_code='SERVICE_ERROR' if last_error else None,
            failure_detail=last_error)
        replacements.update((row.key, row) for row in model.automation_step_rows(
            installed=True, enabled=enabled, discovery_recovery=recovery))
    return [replacements.get(row.key, row) for row in rows]


def _latest_automation_cycle(conn, *, generation: int | None = None) -> dict | None:
    where = (" WHERE c.control_generation=%s OR EXISTS ("
             " SELECT 1 FROM sentinel_automation_cycle_events e"
             " WHERE e.cycle_id=c.cycle_id AND e.control_generation=%s)"
             if generation is not None else "")
    parameters = (generation, generation) if generation is not None else ()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT cycle_id,state,decision_session,effective_session,"
            " plan_id,plan_fingerprint,next_wake_at,"
            " last_clean_reconciliation_id,"
            " failure_code,"
            " failure_detail,attempt_count,"
            "(diagnostic - 'cash_correction_classifications') AS diagnostic,updated_at"
            ",prepare_at,execution_open_at,execute_at,execution_close_at"
            ",created_at,completed_at"
            " FROM sentinel_automation_cycles c" + where +
            " ORDER BY decision_session DESC,created_at DESC LIMIT 1",
            parameters)
        row = cur.fetchone()
    if row is None:
        return None
    (cycle_id, state, decision_session, effective_session, plan_id,
     plan_fingerprint, next_wake, clean, failure_code, failure_detail,
     attempt_count, diagnostic, updated_at, prepare_at, execution_open_at,
     execute_at, execution_close_at, created_at, completed_at) = row
    if not isinstance(diagnostic, dict):
        try:
            diagnostic = json.loads(diagnostic or "{}")
        except (TypeError, json.JSONDecodeError):
            diagnostic = {}
    value = {
        "cycle_id": str(cycle_id), "state": str(state),
        "decision_session": str(decision_session),
        "effective_session": str(effective_session),
        "plan_id": str(plan_id) if plan_id else None,
        "plan_fingerprint": (
            str(plan_fingerprint) if plan_fingerprint else None),
        "next_wake_at": _utc(next_wake),
        "clean_reconciliation_id": clean,
        "failure_code": failure_code, "failure_detail": failure_detail,
        "attempt_count": int(attempt_count),
        "phase_attempt_count": diagnostic.get("phase_attempt_count"),
        "phase_max_attempts": diagnostic.get("phase_max_attempts"),
        "availability_retry_unbounded": diagnostic.get("availability_retry_unbounded"),
        "callback_failure": diagnostic.get("callback_failure"),
        "exception_type": diagnostic.get("exception_type"),
        "diagnostic": diagnostic,
        "availability_retry_clocks_aware": all(
            isinstance(stamp, datetime) and stamp.utcoffset() is not None
            for stamp in (next_wake, execution_open_at)),
        "retry_phase": diagnostic.get("retry_phase"),
        "first_failure_at": diagnostic.get("first_failure_at"),
        "latest_failure_at": diagnostic.get("latest_failure_at"),
        "exception_fingerprint": diagnostic.get("exception_fingerprint"),
        "failure_domain": diagnostic.get("failure_domain"),
        "terminal_reason": diagnostic.get("terminal_reason"),
        "protected_day_wait": diagnostic.get("protected_day_wait"),
        "protected_cohort": diagnostic.get("protected_cohort"),
        "continuation_reason": diagnostic.get("continuation_reason"),
        "original_execution_deadline_at": diagnostic.get("original_execution_deadline_at"),
        "unsent_actionable_deltas": diagnostic.get("unsent_actionable_deltas"),
        "new_submission_cutoff_expired": diagnostic.get("new_submission_cutoff_expired"),
        "updated_at": _utc(updated_at),
        "prepare_at": _utc(prepare_at),
        "execution_open_at": _utc(execution_open_at),
        "execute_at": _utc(execute_at),
        "execution_close_at": _utc(execution_close_at),
        "created_at": _utc(created_at),
        "completed_at": _utc(completed_at),
    }
    if (str(state) in {"DISCOVERED", "EXECUTING", "RECONCILING"}
            or (str(state) == "RETRY_WAIT" and (
                failure_code == "PreflightPublicationPinUnavailable"
                or plan_id and not failure_code and not failure_detail and value["retry_phase"] == "RECOVER"))):
        value["observation_callback"] = _broker_callback(conn, str(cycle_id), str(state))
    if str(state) == "DISCOVERED":
        callback = _observation_recovery(value)
        if callback is not None:
            value["preflight_recovery"] = replace(callback, phase="AUTOMATION_PREFLIGHT_RECOVER")
    return value


def _broker_callback(conn, cycle_id: str, state: str) -> dict | None:
    """Read one original invocation deadline from its live current fence."""
    from sentinel.automation.callback_observation import broker_refresh
    row = broker_refresh(conn, cycle_id, state)
    return ({"started_at": _utc(row[0]), "deadline": _utc(row[1])} if row else None)


def _automation_cycle_events(conn, cycle_id: str) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT from_state,to_state,"
            " CASE WHEN (from_state,to_state) IN "
            " (('PLAN_READY','WAITING_OPEN'),('EXECUTING','RECONCILING'))"
            " THEN detail ELSE '{}'::jsonb END,at"
            " FROM sentinel_automation_cycle_events"
            " WHERE cycle_id=%s ORDER BY seq", (cycle_id,))
        rows = cur.fetchall()
    events = []
    for from_state, to_state, detail, at in rows:
        if not isinstance(detail, dict):
            try:
                detail = json.loads(detail or "{}")
            except (TypeError, json.JSONDecodeError):
                detail = {}
        events.append({
            "from_state": from_state, "to_state": to_state,
            "detail": detail, "at": _utc(at),
        })
    return events


def _automation_alert_counts(conn) -> dict:
    from sentinel.notification_policy import CANCELLED_TEST_SQL
    with conn.cursor() as cur:
        cur.execute(
            "SELECT"
            " COUNT(*) FILTER (WHERE state IN ('PENDING','DELIVERING')) ,"
            " COUNT(*) FILTER (WHERE state='DEAD_LETTER'),"
            " COUNT(*) FILTER (WHERE ack_state='UNACKNOWLEDGED'"
            "   AND severity='CRITICAL'),"
            " MAX(attempt_count) FILTER (WHERE state IN"
            "   ('PENDING','DELIVERING')) ,"
            " MIN(max_attempts) FILTER (WHERE state IN"
            "   ('PENDING','DELIVERING')) ,"
            " MIN(next_attempt_at) FILTER (WHERE state IN"
            "   ('PENDING','DELIVERING')) ,"
            f" MAX(updated_at) FROM sentinel_alert_outbox a WHERE NOT {CANCELLED_TEST_SQL}")
        row = cur.fetchone()
    if row is None:
        raise ValueError("durable alert outbox aggregate returned no row")
    (pending, dead, unacknowledged, retry_attempt, retry_max_attempts,
     next_attempt_at, updated_at) = row
    incidents = []
    if dead or unacknowledged:
        with conn.cursor() as cur:
            cur.execute("SELECT event_type,payload->>'reason',updated_at,state,ack_state "
                "FROM sentinel_alert_outbox a WHERE (state='DEAD_LETTER' OR "
                "(severity='CRITICAL' AND ack_state='UNACKNOWLEDGED')) "
                f"AND NOT {CANCELLED_TEST_SQL} ORDER BY updated_at DESC LIMIT 5")
            for kind, reason, stamp, state, ack in cur.fetchall():
                incidents.append(f"{kind} at {_utc(stamp)}: {str(reason or 'Open the alert history for details')[:600]} "
                                 f"({state}; {ack}; recorded incident, see current worker and daily run for present state)")
    return {
        "pending": int(pending), "dead_letter": int(dead),
        "unacknowledged": int(unacknowledged),
        "retry_attempt": (
            None if retry_attempt is None else int(retry_attempt)),
        "retry_max_attempts": (
            None if retry_max_attempts is None else int(retry_max_attempts)),
        "next_attempt_at": _utc(next_attempt_at),
        "updated_at": _utc(updated_at),
        "incidents": incidents,
    }


def _alert_dispatchers(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT dispatcher_id,state,heartbeat_at,last_attempt_at,"
            " last_success_at,consecutive_failures,last_error,"
            " EXTRACT(EPOCH FROM (clock_timestamp()-heartbeat_at))"
            " FROM sentinel_alert_dispatcher_health ORDER BY dispatcher_id")
        rows = cur.fetchall()
    return [{
        "dispatcher_id": str(row[0]), "state": str(row[1]),
        "heartbeat_at": _utc(row[2]), "last_attempt_at": _utc(row[3]),
        "last_success_at": _utc(row[4]),
        "consecutive_failures": int(row[5]), "last_error": row[6],
        "heartbeat_age_seconds": float(row[7]),
    } for row in rows]


def _push_subscription_counts(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT"
            " COUNT(*) FILTER (WHERE retired_at IS NULL),"
            " COUNT(*) FILTER (WHERE retired_at IS NOT NULL),"
            " MAX(last_successful_push_at),MAX(last_failed_push_at)"
            " FROM sentinel_web_push_subscriptions")
        row = cur.fetchone()
    if row is None:
        raise ValueError("Web Push subscription aggregate returned no row")
    return {
        "active_subscriptions": int(row[0]),
        "retired_subscriptions": int(row[1]),
        "last_push_success_at": _utc(row[2]),
        "last_push_failure_at": _utc(row[3]),
    }


def _cycle_recovery(
        cycle: Mapping | None, *, phases: tuple[str, ...] | None = None,
        failure_domains: tuple[str, ...] | None = None,
                    ) -> model.RecoveryEvidence | None:
    """Project one scoped source recovery through the shared display policy."""
    from sentinel.panel.retry_status import project_cycle_recovery
    return project_cycle_recovery(
        cycle, phases=phases, failure_domains=failure_domains).evidence


def _account_valid_until(fact_at: datetime | None) -> datetime | None:
    """The independent account collector never borrows a trading wake."""
    return fact_at + timedelta(minutes=10) if fact_at is not None else None


def _runtime_valid_until(
        cycle: Mapping | None, fact_at: datetime | None, *,
        broker_fact: bool = False) -> datetime | None:
    """Saved execution facts follow their owner's next required observation."""
    if fact_at is None:
        return None
    state = str((cycle or {}).get('state') or '').upper()
    phase = str((cycle or {}).get('retry_phase') or '').upper()
    active = (state in {'EXECUTING', 'RECONCILING'}
        or state == 'RETRY_WAIT' and phase in {'PREFLIGHT_RECOVER', 'EXECUTE', 'RECOVER'})
    known_idle = (state in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING',
                           'PLAN_READY', 'WAITING_OPEN', 'SUCCEEDED'}
        or state == 'RETRY_WAIT' and phase in {'REFRESH', 'PREPARE'})
    due = (cycle or {}).get('prepare_at')
    if (broker_fact and not (cycle or {}).get('plan_id')
            and (state in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING', 'PLAN_READY'}
                 or state == 'RETRY_WAIT' and phase in {'PREFLIGHT_RECOVER', 'REFRESH', 'PREPARE'})
            and isinstance(due, datetime) and due.utcoffset() is not None and fact_at < due):
        return due  # A new cycle cannot renew an observation predating its preflight.
    if broker_fact and (active or not known_idle):
        return fact_at + timedelta(minutes=10)
    wake = (cycle or {}).get("next_wake_at")
    if broker_fact and (state == 'REFRESHING_DATA' or state == 'RETRY_WAIT' and phase == 'REFRESH'):
        # REFRESH owns data, not a fresh broker observation. Preflight has
        # already reconciled the book. PREPARE independently reobserves it.
        due = (cycle or {}).get('prepare_at')
        opened = (cycle or {}).get('execution_open_at')
        if isinstance(due, datetime) and isinstance(opened, datetime) and due <= fact_at < opened:
            return opened
    if isinstance(wake, datetime) and wake > fact_at:
        return wake
    decision_session = (cycle or {}).get("decision_session")
    if decision_session:
        try:
            from sentinel.automation import schedule
            from sentinel.automation.model import AutomationConfig
            from sentinel.feed import calendar

            next_decision = calendar.next_session(str(decision_session))
            return schedule.for_decision_session(
                next_decision, AutomationConfig()).prepare_at
        except Exception:                                    # noqa: BLE001
            # Invalid or out-of-range durable session evidence must not gain a
            # generous inferred lifetime. The caller will fail it stale soon.
            pass
    return fact_at + timedelta(minutes=10)


def _observation_recovery(
        cycle: Mapping | None) -> model.RecoveryEvidence | None:
    retry = _cycle_recovery(
        cycle, phases=("PREFLIGHT_RECOVER", "RECOVER", "EXECUTE"))
    if retry is not None:
        if retry.phase == 'AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY':
            return replace(retry, phase='BROKER_PREFLIGHT_REFRESH')
        return retry
    callback = (cycle or {}).get("observation_callback")
    state = str((cycle or {}).get("state") or "").upper()
    if state in {"DISCOVERED", "EXECUTING", "RECONCILING"} and isinstance(callback, Mapping):
        deadline = callback.get("deadline")
        started = callback.get("started_at")
        if (not isinstance(started, datetime) or not isinstance(deadline, datetime)
                or started >= deadline):
            return None
        phase = "BROKER_CALLBACK_REFRESH"
        if state == "DISCOVERED":
            opened, due = cycle.get("execution_open_at"), cycle.get("prepare_at")
            if (cycle.get("plan_id") or cycle.get("failure_code") or cycle.get("failure_detail")
                    or not all(isinstance(stamp, datetime) and stamp.utcoffset() is not None
                               for stamp in (opened, due, started, deadline))
                    or not due <= started < opened):
                return None
            deadline, phase = min(deadline, opened), "BROKER_PREFLIGHT_REFRESH"
        return model.RecoveryEvidence(phase=phase, automatic=True, deadline=deadline)
    return None


def _backup_valid_until(fact_at: datetime | None) -> datetime | None:
    """Independent maintenance evidence never borrows a trading retry clock."""
    return fact_at + timedelta(minutes=10) if fact_at is not None else None


def _latest_automation_instance(conn, *, holder: str | None = None) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT instance_id,state,heartbeat_at,next_wake_at,last_error"
            " FROM sentinel_automation_service_instances"
            + (" WHERE instance_id=%s" if holder is not None else "")
            + " ORDER BY heartbeat_at DESC LIMIT 1",
            (holder,) if holder is not None else ())
        row = cur.fetchone()
    if row is None:
        return None
    instance_id, state, heartbeat, next_wake, last_error = row
    return {
        "instance_id": str(instance_id), "state": str(state),
        "heartbeat_at": _utc(heartbeat), "next_wake_at": _utc(next_wake),
        "last_error": last_error,
    }


def _discovery_poll_recovery(cycle, lease, instance, *, now=None):
    """A bounded current-holder poll is not proof of a discovered daily cycle."""
    now = now or datetime.now(timezone.utc)
    if cycle and cycle.get("cycle_id"):
        return None
    if (not lease or not lease.get("active") or not instance
            or not lease.get("holder")
            or instance.get("instance_id") != lease["holder"]
            or instance.get("state") != "WAITING" or instance.get("last_error")):
        return None
    heartbeat = instance.get("heartbeat_at")
    wake = instance.get("next_wake_at")
    lease_expiry = lease.get("expires_at")
    if not all(isinstance(value, datetime) and value.utcoffset() is not None
               for value in (now, heartbeat, wake, lease_expiry)):
        return None
    interval = timedelta(seconds=30)
    # The due wake remains the worker's original schedule. A reader must not
    # turn normal polling red, or refresh a stalled instance with renewed leases.
    deadline = min(lease_expiry, heartbeat + interval)
    if (not now - interval <= heartbeat <= now
            or not heartbeat - interval <= wake < deadline
            or not now < deadline):
        return None
    return model.RecoveryEvidence(
        phase="AUTOMATION_DISCOVERY", automatic=True,
        next_attempt_at=wake, deadline=deadline)


def _service_authority_verdict(
        conn, found: Mapping[str, set[str]]) -> dict | None:
    """Read only a verdict persisted by authority validation.

    The lifecycle query below is never promoted into a verdict.  During the
    schema transition the verdict may live on control or on the latest service
    instance; accepting either keeps the panel read-compatible without making
    either location an authority decision.
    """
    control_columns = set(found.get("sentinel_automation_control") or ())
    if _AUTHORITY_VERDICT_COLUMNS.issubset(control_columns):
        # Already returned with the control singleton so no second read is
        # necessary.  The caller fills it from that snapshot.
        return None
    instance_columns = set(
        found.get("sentinel_automation_service_instances") or ())
    if not _AUTHORITY_VERDICT_COLUMNS.issubset(instance_columns):
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT authority_verdict,authority_detail,authority_checked_at"
            " FROM sentinel_automation_service_instances"
            " ORDER BY heartbeat_at DESC LIMIT 1")
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "authority_verdict": row[0], "authority_detail": row[1],
        "authority_checked_at": _utc(row[2]),
    }


def _authority_lifecycle(conn) -> dict:
    endpoint = _selected_trading_endpoint()
    if endpoint.environment.name == 'LIVE':
        from sentinel.authority.live_runtime import require_live_control_lifecycle
        from sentinel.automation import store

        control = store.load_control(conn)
        result = {'authority_generation': control.generation, 'authority_mode': 'LIVE',
                  'lifecycle_status': 'DISABLED', 'lifecycle_current': False}
        if not control.enabled:
            return result
        verified = require_live_control_lifecycle(conn, control, base_url=endpoint.base_url)
        return {**result, 'certificate_sha256': verified.certificate_sha256,
                'lifecycle_status': 'ACTIVE', 'lifecycle_current': True,
                'expires_at': _utc(verified.claims.expires_at),
                'reviewed_image_digest': verified.claims.runtime_bindings['runtime_image_digest']}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT a.generation,a.active_certificate_sha256,a.updated_at,"
            " c.expires_at,l.status,c.claims,"
            " (cr.certificate_sha256 IS NOT NULL),"
            " (kr.key_id IS NOT NULL),"
            " (a.active_certificate_sha256 IS NOT NULL"
            "  AND l.status='ACTIVE'"
            "  AND (c.expires_at > clock_timestamp()"
            "       OR c.claims->>'authorization_mode'='PAPER_OBSERVATION_ONLY')"
            "  AND cr.certificate_sha256 IS NULL"
            "  AND kr.key_id IS NULL)"
            " FROM sentinel_execution_authority_state a"
            " LEFT JOIN sentinel_signed_execution_certificates c"
            "   ON c.certificate_sha256=a.active_certificate_sha256"
            " LEFT JOIN sentinel_execution_certificate_lifecycle l"
            "   ON l.certificate_sha256=a.active_certificate_sha256"
            " LEFT JOIN sentinel_execution_certificate_revocations cr"
            "   ON cr.certificate_sha256=a.active_certificate_sha256"
            " LEFT JOIN sentinel_execution_key_revocations kr"
            "   ON kr.key_id=c.key_id"
            " WHERE a.id=1")
        rows = cur.fetchall()
    if not rows:
        return {
            "authority_generation": None, "certificate_sha256": None,
            "expires_at": None, "lifecycle_status": None,
            "lifecycle_current": False,
        }
    if len(rows) != 1:
        raise ValueError("execution authority singleton is not unique")
    (generation, digest, _updated, expires, lifecycle, claims, cert_revoked,
     key_revoked, lifecycle_current) = rows[0]
    if not isinstance(claims, Mapping):
        try:
            claims = json.loads(claims or "{}")
        except (TypeError, json.JSONDecodeError):
            claims = {}
    if cert_revoked or key_revoked:
        lifecycle = "REVOKED"
    if digest is not None and lifecycle is None:
        lifecycle = "MISSING LIFECYCLE"
    deployment_artifacts = (
        claims.get("deployment_artifacts") if isinstance(claims, Mapping)
        else None)
    if not isinstance(deployment_artifacts, Mapping):
        deployment_artifacts = {}
    if claims.get("authorization_mode") == "PAPER_OBSERVATION_ONLY":
        bindings = claims.get("bindings")
        if not isinstance(bindings, Mapping):
            raise ValueError("standing paper certificate bindings are unreadable")
        for field in ("git_commit", "runtime_image_digest"):
            if (field in deployment_artifacts
                    and deployment_artifacts[field] != bindings.get(field)):
                raise ValueError("signed runtime identity claims disagree")
        deployment_artifacts = bindings
    return {
        "authority_generation": int(generation),
        "certificate_sha256": str(digest) if digest else None,
        "expires_at": _utc(expires),
        "lifecycle_status": str(lifecycle) if lifecycle else None,
        "lifecycle_current": bool(lifecycle_current),
        "authority_mode": claims.get(
            "authorization_mode", "HISTORICALLY_CERTIFIED") if claims else None,
        "historical_causality": claims.get(
            "historical_causality", "HISTORICALLY_CERTIFIED") if claims else None,
        "maximum_exposure": (str(claims.get("maximum_exposure"))
                             if claims.get("maximum_exposure") is not None
                             else None),
        "reviewed_git_commit": deployment_artifacts.get("git_commit"),
        "reviewed_image_digest": deployment_artifacts.get(
            "runtime_image_digest"),
    }


def _selected_trading_endpoint():
    from sentinel.config import DEFAULT_BASE_URL, trading_endpoint

    return trading_endpoint(os.environ.get('ALPACA_BASE_URL', DEFAULT_BASE_URL))


def _latest_account_evidence(conn) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT broker,broker_account_id,status,flags,equity,cash,"
            " buying_power,multiplier,observed_at"
            " FROM sentinel_broker_account_evidence"
            " WHERE broker=%s ORDER BY observed_at DESC,seq DESC LIMIT 1",
            (_selected_trading_endpoint().broker_namespace,))
        row = cur.fetchone()
    if row is None:
        return None
    flags = _json_mapping(row[3], label="broker account flags")
    return {
        "broker": str(row[0]), "account_id": str(row[1]),
        "status": str(row[2]), "flags": flags,
        "equity": Decimal(str(row[4])), "cash": Decimal(str(row[5])),
        "buying_power": (
            None if row[6] is None else Decimal(str(row[6]))),
        "multiplier": None if row[7] is None else Decimal(str(row[7])),
        "observed_at": _utc(row[8]),
    }


def _bound_account_id(conn) -> str | None:
    from sentinel.binding import SENTINEL_OWNED

    with conn.cursor() as cur:
        cur.execute(
            "SELECT broker_account_id FROM sentinel_account_binding"
            " WHERE id=1 AND ownership_state=%s AND broker=%s",
            (SENTINEL_OWNED, _selected_trading_endpoint().broker_namespace))
        rows = cur.fetchall()
    if len(rows) > 1:
        raise ValueError("account binding singleton is not unique")
    return str(rows[0][0]) if rows else None


def _matched_resting_reservation(conn, *, account, cycle, now):
    """Read exact owned holds; a buying-power difference alone proves nothing."""
    from sentinel.automation.model import protected_day_wait
    from sentinel.execution import journal
    from sentinel.execution.identity import DeploymentIdentity
    from sentinel.execution.states import IN_FLIGHT

    if not account or not cycle:
        return None
    reservation = cycle.get("protected_day_wait")
    if (reservation is None and cycle.get("retry_phase") == "EXECUTE"
            and not cycle.get("failure_code") and not cycle.get("failure_detail")
            and isinstance(cycle.get("continuation_reason"), Mapping)
            and cycle["continuation_reason"].get("code") == "PROTECTED_COHORT_READY"):
        cohort = cycle.get("protected_cohort")
        if isinstance(cohort, Mapping) and cohort.get("schema") == "sentinel.protected-cohort-continuation/1":
            # This shape validates only the observed resting reservations. It
            # does not change the READY cycle into an ordinary waiting cycle.
            closed = _utc(cycle.get("execution_close_at"))
            if closed is None:
                return None
            reservation = dict(cohort, schema="sentinel.protected-day-wait/1",
                               deadline=(closed + timedelta(minutes=10)).isoformat())
    wait = protected_day_wait(reservation, now=now,
        plan_id=cycle.get("plan_id"), effective_session=cycle.get("effective_session"))
    if (wait is None or account.get("account_id") != wait.deployment[2]
            or account.get("observed_at") is None
            or abs((account["observed_at"] - wait.observed_at).total_seconds()) > 600):
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT deployment_id,broker,broker_account_id,takeover_epoch"
                    " FROM sentinel_account_binding WHERE id=1")
        binding = cur.fetchone()
        cur.execute("SELECT seq,runtime_state FROM sentinel_observations ORDER BY seq DESC LIMIT 1")
        latest = cur.fetchone()
    if (binding is None or tuple(binding) != wait.deployment
            or latest is None or latest[0] < wait.observation_id or latest[1] != "RUNNING"):
        return None
    payload = journal.load_observation_payload(conn, latest[0])
    if (payload.get("completeness") != "COMPLETE"
            or payload.get("account_id") != wait.deployment[2]
            or not wait.observed_at <= datetime.fromisoformat(payload["observed_at"]) <= now
            or (latest[0] == wait.observation_id
                and datetime.fromisoformat(payload["observed_at"]) != wait.observed_at)):
        return None
    all_commands = {c.client_key: c for c in journal.load_commands(
        conn, DeploymentIdentity(*wait.deployment))}
    commands = {key: c for key, c in all_commands.items() if c.state in IN_FLIGHT}
    all_orders = {o["client_key"]: o for o in payload["orders"]}
    orders = {o["client_key"]: o for o in payload["orders"]
              if o["state"] in {state.value for state in IN_FLIGHT}}
    expected = {order.client_key for order in wait.commands}
    if not set(commands) <= expected or set(orders) != set(commands):
        return None
    remaining_facts = []
    for fact in wait.commands:
        command, order = all_commands.get(fact.client_key), all_orders.get(fact.client_key)
        if command is None or order is None:
            return None
        if (command.identity.plan_id != wait.plan_id or command.side.value != "BUY"
                or order["state"] != command.state.value
                or command.broker_order_id != fact.broker_order_id
                or order["broker_order_id"] != fact.broker_order_id
                or command.security_id != fact.security_id or order["security_id"] != fact.security_id
                or command.order_terms.to_dict() != fact.order_terms
                or order.get("order_terms") != fact.order_terms
                or command.quantity is None
                or not 0 <= command.quantity - command.filled_quantity <= fact.remaining_quantity
                or Decimal(order["filled_quantity"]) != command.filled_quantity
                or Decimal(order["quantity"]) != command.quantity
                or order["side"] != "BUY" or order.get("external_replacement")
                or order.get("replaced_by") or order.get("replaces")):
            return None
        if command.state.value in {"ACKNOWLEDGED", "PARTIALLY_FILLED"}:
            remaining_facts.append(dict(fact.model_dump(mode="json"), state=command.state.value,
                remaining_quantity=str(command.quantity - command.filled_quantity)))
        elif command.state.value not in {"FILLED", "CANCELLED", "REJECTED"}:
            return None
    if not remaining_facts:
        return None  # No working holds remain; account cash must stand on its own.
    value = wait.model_dump(mode="json", by_alias=True)
    value.update(commands=remaining_facts, observation_id=latest[0],
        observed_at=payload["observed_at"],
        reserved_cash=str(sum((Decimal(f["remaining_quantity"]) * Decimal(f["limit_price"])
                               for f in remaining_facts), Decimal(0))))
    matched = protected_day_wait(value, now=now, plan_id=wait.plan_id,
                                effective_session=wait.effective_session)
    return matched.model_dump(mode="json", by_alias=True) if matched else None


def _matched_market_order_wait(conn, *, account, cycle, now, trading_row=None, plan=None):
    """A finite display wait for the current plan's positively matched native order."""
    from sentinel import dual_plan_authority
    from sentinel.execution import account_status, journal
    from sentinel.panel.intent_memo import require_current_display_policy

    if not account or not cycle:
        return None
    state, failure = cycle.get("state"), cycle.get("failure_code")
    if state not in {"EXECUTING", "RECONCILING", "RETRY_WAIT"} or any(
            cycle.get(key) for key in ("terminal_reason", "callback_failure", "exception_type")):
        return None
    if state == "RETRY_WAIT" and cycle.get("retry_phase") != "RECOVER":
        return None
    if failure not in {None, "COMMANDS_IN_FLIGHT"} or (failure is None and cycle.get("failure_detail")):
        return None
    diagnostic = cycle.get("diagnostic") or {}
    if state == "RETRY_WAIT":
        from sentinel.execution.market_reservation_record import current_working_receipt
        if failure is None and not current_working_receipt(diagnostic, plan_id=cycle.get("plan_id"),
                observation_id=cycle.get("clean_reconciliation_id"), now=now):
            return None
        if (diagnostic.get("clean") is not True or diagnostic.get("runtime_state") != "RUNNING"
                or any(diagnostic.get(field) != [] for field in (
                    "unresolved", "foreign_orders", "foreign_positions"))):
            return None
    from sentinel.execution import observed_dollar_hold
    receipt = (account.get("flags") or {}).get(account_status.RESERVATION_FLAG)
    if isinstance(receipt, dict) and receipt.get("schema") == observed_dollar_hold.SCHEMA:
        binding = account_status._bound(conn)
        if (not binding or binding[2] != account.get("account_id")
                or receipt.get("plan_id") != cycle.get("plan_id")):
            return None
        hold = observed_dollar_hold.verify(conn, binding, receipt, account["cash"],
            account["buying_power"], account["observed_at"], now)
        if hold is None:
            return None
        proof = {"orders": receipt["working"], "valid_until": datetime.fromisoformat(hold["valid_until"])}
    else:
        proof = account_status.recorded_market_working(
            conn, account=account, now=now, plan_id=cycle.get("plan_id"))
    if proof is None:
        return None
    orders = proof["orders"]
    keys = {order["client_key"] for order in orders}
    has_sales = any(order["side"] == "SELL" for order in orders)
    if has_sales and (state != "RETRY_WAIT" or failure is not None):
        return None
    if state == "RETRY_WAIT":
        inflight = diagnostic.get("in_flight_commands" if failure else "working_order_keys")
        if not isinstance(inflight, list) or len(inflight) != len(keys) or set(inflight) != keys:
            return None
    current = trading_row if trading_row is not None else _current_trading_run(conn)
    run = current.trading_run if current is not None else None
    if (run is None or current.valid_until is None or not current.can_show_trading_run(now)
            or current.effective_status(now) != model.WARN
            or run.state != state or run.completed_at is not None
            or run.intent.cycle_id != cycle.get("cycle_id")
            or run.intent.plan_id != cycle.get("plan_id")
            or run.updated_at != cycle.get("updated_at")):
        return None
    recorded_orders = {item.client_key: item for item in run.orders}
    if len(recorded_orders) != len(run.orders):
        return None
    for order in orders:
        recorded = recorded_orders.get(order["client_key"])
        if (recorded is None or recorded.broker_order_id != order["broker_order_id"]
                or recorded.state != order["state"] or recorded.order_terms != order["terms"]
                or recorded.side != order["side"]
                or (recorded.side == "SELL" and (recorded.security_id != order.get("security_id")
                                                 or recorded.ticker != order.get("symbol")))
                or recorded.quantity != (None if order["quantity"] is None else Decimal(order["quantity"]))
                or recorded.notional != (None if order.get("notional") is None else Decimal(order["notional"]))
                or recorded.filled_quantity != Decimal(order["filled_quantity"])
                or recorded.filled_average_price != (
                    Decimal(order["filled_average_price"]) if order["filled_average_price"] else None)):
            return None
    opened, closed = (cycle.get(key) for key in ("execute_at", "execution_close_at"))
    observed = account.get("observed_at")
    if (not all(isinstance(value, datetime) and value.utcoffset() is not None
                for value in (opened, closed, observed))
            or opened != run.intent.execute_at or not opened <= observed <= now < closed):
        return None
    callback = cycle.get("observation_callback")
    if isinstance(callback, Mapping):
        started, deadline = (callback.get(key) for key in ("started_at", "deadline"))
        if (not all(isinstance(value, datetime) and value.utcoffset() is not None
                    for value in (started, deadline))
                or not run.updated_at <= started <= now < deadline):
            return None
    elif state != "EXECUTING":
        deadline = cycle.get("next_wake_at")
        if (not isinstance(deadline, datetime) or deadline.utcoffset() is None
                or not run.updated_at <= now < deadline <= closed):
            return None
    else:
        return None
    boundary = min(deadline, closed, proof["valid_until"], _account_valid_until(observed),
                   current.valid_until)
    if state == "RETRY_WAIT" and failure is None:
        boundary = min(boundary, datetime.fromisoformat(diagnostic["observed_at"]) + timedelta(seconds=60))
    if now >= boundary:
        return None
    if plan is None:
        plan = journal.load_plan(conn, run.intent.plan_id)
    if (plan is None or plan.plan_id != run.intent.plan_id
            or plan.fingerprint() != cycle.get("plan_fingerprint")):
        return None
    try:
        require_current_display_policy(conn, plan=plan)
    except dual_plan_authority.DualPlanAuthorityRefused:
        return None
    phase = (model.MARKET_BUY_OBSERVATION if any(o["side"] == "BUY" for o in orders)
             else model.MARKET_SALE_OBSERVATION)
    return model.RecoveryEvidence(phase=phase, automatic=True,
                                  deadline=boundary)


def _latest_backup_evidence(conn, kind: str) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT proof,observed_at FROM sentinel_backup_evidence"
            " WHERE kind=%s ORDER BY observed_at DESC,seq DESC LIMIT 1",
            (kind,))
        row = cur.fetchone()
    if row is None:
        return None
    return {
        "proof": _json_mapping(row[0], label=f"{kind} backup proof"),
        "observed_at": _utc(row[1]),
    }


def _backup_evidence_snapshot(conn) -> dict:
    """Consume all durability generations in one bounded MVCC snapshot."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT kinds.kind,e.proof,e.observed_at FROM (VALUES "
            "('BASE_BACKUP'),('RESTORE_DRILL'),('RUNTIME_CHAIN'),"
            "('MAINTENANCE_PROGRESS')) AS kinds(kind) LEFT JOIN LATERAL "
            "(SELECT proof,observed_at FROM sentinel_backup_evidence "
            "WHERE kind=kinds.kind ORDER BY observed_at DESC,seq DESC LIMIT 1) e ON TRUE")
        rows = cur.fetchall()
    return {kind: (None if at is None else {
        'proof': _json_mapping(proof, label=f'{kind} backup proof'),
        'observed_at': _utc(at)}) for kind, proof, at in rows}


def _runtime_verdict(conn) -> dict | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT authority_verdict,authority_checked_at,certificate_sha256"
            " FROM sentinel_automation_control WHERE id=1")
        row = cur.fetchone()
    if row is None:
        return None
    return {"verdict": row[0], "checked_at": _utc(row[1]), "certificate_sha256": row[2]}


def _inferred_fee_overview(conn, *, account_id):
    if _selected_trading_endpoint().broker_namespace != 'alpaca':
        return None
    from sentinel.execution import broker_cash, omitted_fee_reconciliation as fees
    proofs = broker_cash.ledger_inferred_fees(conn, broker='alpaca', account_id=account_id)
    if not proofs:
        return None
    proof = max(proofs.values(), key=lambda item: item.accepted_at)
    confirmation = fees._read(conn, f'{fees.CONFIRM_PREFIX}alpaca:{account_id}:{proof.native_event["ref_id"]}')
    return model.InferredFeeOverview(debit=-proof.amount, business_day=proof.business_day,
                                     recorded_at=proof.accepted_at, confirmed=confirmation is not None)


def _cash_posting_overview(conn, *, account_id, now):
    from sentinel.paper.cash_postings import read_posting_status

    plan = _current_plan(conn)
    if plan is None:
        return None
    status = read_posting_status(conn, plan_id=plan['plan_id'], account_id=account_id)
    if status is None:
        return None
    if (status['account_id'] != account_id or status['broker'] != 'alpaca'
            or status['plan_id'] != plan['plan_id']):
        raise ValueError('cash posting evidence belongs to a different plan or account')
    observed = _utc(status['observed_at'])
    if observed is None or observed > now:
        raise ValueError('invalid cash posting observation time')
    amounts = [Decimal(value) for value in status['events'].values()]
    reserve = Decimal(status['reserve'])
    if reserve != -sum(amount for amount in amounts if amount < 0):
        raise ValueError('reserved fees differ from the outstanding cash events')
    if not amounts:
        return None
    return model.CashPostingOverview(
        credit=sum(amount for amount in amounts if amount > 0),
        reserved_debit=reserve, observed_at=observed,
        funding_ceiling=max(Decimal(0), min(Decimal(status['buying_power']),
                                            Decimal(status['account_cash']) - reserve)))


def _operator_evidence_rows(
        database_url: str, *, now: datetime,
        observation_clock: Callable[[], datetime] | None = None,
        frame=None,
        ) -> tuple[list[model.Row], list[str]]:
    """Account, backup and runtime identity from append-only durable evidence."""
    if not database_url:
        detail = "SENTINEL_DATABASE_URL is unset"
        return ([
            model.alpaca_account_row(available=None, error=detail),
            model.backup_restore_row(
                base_at=None, restore_at=None, now=now, error=detail),
            model.runtime_identity_row(
                runtime_git=None, runtime_image=None, reviewed_git=None,
                reviewed_image=None, certificate_sha256=None,
                lifecycle_current=None, authority_verdict=None,
                checked_at=None, error=detail),
        ], [detail])

    conn = None
    try:
        conn = frame.connection if frame is not None else _display_connect(database_url)
        read = frame.read if frame is not None else _read
        account, account_error = read(
            conn, _latest_account_evidence, STATEMENT_TIMEOUT_MS, default=None)
        from sentinel import local_paper
        owner = local_paper.bound_account(conn) if frame is not None else None
        if owner is not None:
            local = True
            bound, binding_error = (owner.broker_account_id if owner.is_owned else None), None
            backups_suspended = local_paper.backups_suspended()
        else:
            bound, binding_error = read(conn, _bound_account_id, STATEMENT_TIMEOUT_MS, default=None)
            local = local_paper.require_bound_account(conn)
            backups_suspended = local_paper.backups_suspended_for_account(conn)
        base = restore = runtime_backup = maintenance = None
        base_error = restore_error = runtime_backup_error = maintenance_error = None
        if not backups_suspended:
            evidence, base_error = read(
                conn, _backup_evidence_snapshot, STATEMENT_TIMEOUT_MS, default={})
            base, restore, runtime_backup, maintenance = (
                evidence.get(kind) for kind in ('BASE_BACKUP', 'RESTORE_DRILL',
                    'RUNTIME_CHAIN', 'MAINTENANCE_PROGRESS'))
        cycle, _cycle_error = read(
            conn, _latest_automation_cycle,
            STATEMENT_TIMEOUT_MS, default=None)
        account_observed_at = observation_clock() if observation_clock is not None else now
        reservation, reservation_error = read(
            conn, lambda c: _matched_resting_reservation(
                c, account=account, cycle=cycle, now=account_observed_at),
            STATEMENT_TIMEOUT_MS, default=None)

        operator_reservation = market_working = None
        if local and reservation is None and reservation_error is None:
            from sentinel.execution import account_status, observed_dollar_hold
            proof = ((account or {}).get("flags") or {}).get(account_status.RESERVATION_FLAG)
            if isinstance(proof, Mapping) and proof.get("schema") == observed_dollar_hold.SCHEMA:
                if proof.get("plan_id") == (cycle or {}).get("plan_id") and account.get("account_id") == bound:
                    operator_reservation, reservation_error = read(
                        conn, lambda c: observed_dollar_hold.verify(c, account_status._bound(c), proof,
                            account["cash"], account["buying_power"], account["observed_at"], account_observed_at),
                        STATEMENT_TIMEOUT_MS, default=None)
            elif isinstance(proof, Mapping) and proof.get("schema") == account_status.MARKET_WORKING_SCHEMA:
                market_working, reservation_error = read(
                    conn, lambda c: _matched_market_order_wait(
                        c, account=account, cycle=cycle, now=account_observed_at),
                    STATEMENT_TIMEOUT_MS, default=None)
            else:
                operator_reservation, reservation_error = read(
                    conn, lambda c: account_status.recorded_reservation(
                        c, account=account, now=account_observed_at),
                    STATEMENT_TIMEOUT_MS, default=None)

        cash_posting = posting_error = None
        if local and account is not None and bound and account.get('account_id') == bound:
            cash_posting, posting_error = read(
                conn, lambda c: _cash_posting_overview(c, account_id=bound, now=account_observed_at),
                STATEMENT_TIMEOUT_MS)
        inferred_fee = inference_error = None
        if local and account is not None and bound and account.get('account_id') == bound:
            inferred_fee, inference_error = read(
                conn, lambda c: _inferred_fee_overview(c, account_id=bound), STATEMENT_TIMEOUT_MS)
        account_detail = account_error or binding_error or reservation_error or posting_error or inference_error
        account_recovery = _observation_recovery(cycle)
        if account_recovery is not None and account_recovery.phase == 'BROKER_PREFLIGHT_REFRESH':
            account_recovery = None
        account_valid_until = _account_valid_until((account or {}).get("observed_at"))
        if operator_reservation is not None:
            expiry = _utc(operator_reservation["valid_until"])
            account_valid_until = min(account_valid_until, expiry) if account_valid_until else expiry
        if reservation is not None:
            original = ((cycle or {}).get("protected_day_wait")
                        or (cycle or {}).get("protected_cohort") or {})
            original_expiry = _utc(original.get("observed_at")) + timedelta(minutes=10)
            account_valid_until = min(account_valid_until, original_expiry) if account_valid_until else original_expiry
        selected_broker = _selected_trading_endpoint().broker_namespace
        account_row = (
            model.alpaca_account_row(
                available=None, error=account_detail,
                observed_at=(account or {}).get("observed_at"))
            if account_detail else
            model.alpaca_account_row(
                available=account is not None, expected_account_id=bound,
                expected_broker=selected_broker,
                valid_until=account_valid_until,
                recovery=account_recovery,
                matched_protected_reservation=reservation,
                matched_operator_reservation=(operator_reservation or {}).get("reserved_cash"),
                operator_reservation_terms=(operator_reservation or {}).get("terms", "LIMIT/DAY"),
                market_working=market_working, **(account or {})))
        if account_row.status == model.OK or (
                market_working is not None and account_row.recovery == market_working):
            from sentinel.panel.overview_data import account_overview
            account_row = replace(account_row, paper_account=account_overview(
                account, expected_account_id=bound, expected_broker=selected_broker,
                cash_posting=cash_posting, inferred_fee=inferred_fee))

        backup_error = base_error or restore_error or runtime_backup_error or maintenance_error
        backup_row = model.backup_restore_row(
            base_at=(base or {}).get("observed_at"),
            restore_at=(restore or {}).get("observed_at"),
            runtime_at=(runtime_backup or {}).get("observed_at"),
            base_proof=(base or {}).get("proof"),
            restore_proof=(restore or {}).get("proof"),
            runtime_proof=(runtime_backup or {}).get("proof"),
            maintenance_proof=(maintenance or {}).get('proof'),
            maintenance_at=(maintenance or {}).get('observed_at'),
            # PostgreSQL archive catch-up may self-heal while the automation's
            # typed backup retry remains bounded. Phase or error prose alone
            # can never lend that recovery budget to backup evidence.
            now=(observation_clock() if observation_clock is not None else now), recovery=_cycle_recovery(
                cycle, failure_domains=("BACKUP",)),
            runtime_valid_until=_backup_valid_until(
                (runtime_backup or {}).get("observed_at")),
            error=backup_error)
        if backups_suspended:
            backup_row = model.Row(
                "backup_restore", "Backup and restore", "DISABLED BY OWNER",
                model.OK, "Local PAPER iteration: backup creation, drills and verification are suspended.",
                now, required_current=False)

        identity_error = None
        if owner is None:
            lifecycle, lifecycle_error = read(conn, _authority_lifecycle, STATEMENT_TIMEOUT_MS, default=None)
            verdict, verdict_error = read(conn, _runtime_verdict, STATEMENT_TIMEOUT_MS, default=None)
            identity_error = lifecycle_error or verdict_error
            lifecycle = dict(lifecycle or {})
            runtime_verdict = dict(verdict or {})
            if (selected_broker == 'alpaca-live'
                    and lifecycle.get('certificate_sha256') != runtime_verdict.get('certificate_sha256')):
                identity_error = identity_error or 'Runtime verdict names another LIVE certificate.'
            identity_row = model.runtime_identity_row(
                runtime_git=os.environ.get("SENTINEL_GIT_COMMIT", "").strip(),
                runtime_image=os.environ.get("SENTINEL_RUNTIME_IMAGE_DIGEST", "").strip(),
                reviewed_git=lifecycle.get("reviewed_git_commit"),
                reviewed_image=lifecycle.get("reviewed_image_digest"),
                certificate_sha256=lifecycle.get("certificate_sha256"),
                lifecycle_current=lifecycle.get("lifecycle_current"),
                authority_verdict=runtime_verdict.get("verdict"),
                checked_at=runtime_verdict.get("checked_at"),
                live=selected_broker == 'alpaca-live',
                valid_until=lifecycle.get('expires_at') if selected_broker == 'alpaca-live' else None,
                error=identity_error)
        if local:
            from sentinel import identity as runtime_identity
            artifacts = {"deployment_artifacts": runtime_identity.deployment_artifacts()}
            if owner is None:
                local_paper.require_runtime(conn, artifacts)
            else:
                local_paper.validate_runtime_identity(artifacts)
            identity_row = model.Row(
                "runtime_identity", "Runtime identity",
                "LOCAL PAPER " + os.environ["SENTINEL_GIT_COMMIT"][:12],
                model.OK, "Owner-authorized PAPER runtime; image "
                + os.environ["SENTINEL_RUNTIME_IMAGE_DIGEST"]
                + ". Historical performance certification is separate.", now,
                required_current=True)

        errors = []
        for label, error in (
                ("account", account_detail), ("backup", backup_error),
                ("runtime identity", identity_error)):
            if error:
                errors.append(f"operator {label}: {error}")
        issuer_rows = []
        if local:
            from sentinel.execution import issuer_refresh
            def issuer_fact(c):
                observed_owner = owner if owner is not None else local_paper.bound_account(c)
                return issuer_refresh.diagnostic(c, binding=observed_owner.identity, now=now)
            issuer, issuer_error = read(conn, issuer_fact, STATEMENT_TIMEOUT_MS, default=None)
            if issuer_error:
                issuer_rows.append(model.Row('issuer_reference', 'SEC issuer reference', 'UNREADABLE',
                    model.UNKNOWN, issuer_error, now, required_current=True))
                errors.append('operator issuer reference: ' + issuer_error)
            elif issuer is not None:
                issuer_rows.append(model.Row('issuer_reference', 'SEC issuer reference',
                    'VALID LOCAL REFERENCE' if issuer['valid'] else 'REFERENCE EXPIRED',
                    model.OK if issuer['valid'] else model.FAIL,
                    'Scope ' + issuer['coverage'] + '; quarantined symbols: ' + str(issuer['quarantined'])
                    + '; source observed ' + issuer['source_observed_at'].isoformat()
                    + '; last successful check ' + str(issuer['last_success_at'])
                    + '; next attempt ' + issuer['next_attempt_at'].isoformat()
                    + '; ' + issuer['reason'] + '. Individual BUY identity checks remain mandatory.',
                    issuer['source_observed_at'], valid_until=issuer['expires_at'], required_current=True))
        return [account_row, backup_row, identity_row, *issuer_rows], errors
    except Exception as exc:                                  # noqa: BLE001
        detail = _short(exc)
        return ([
            model.alpaca_account_row(available=None, error=detail),
            model.backup_restore_row(
                base_at=None, restore_at=None, now=now, error=detail),
            model.runtime_identity_row(
                runtime_git=None, runtime_image=None, reviewed_git=None,
                reviewed_image=None, certificate_sha256=None,
                lifecycle_current=None, authority_verdict=None,
                checked_at=None, error=detail),
        ], [f"operator database: {detail}"])
    finally:
        if conn is not None and frame is None:
            try:
                conn.close()
            except Exception:                                 # noqa: BLE001
                pass


def _automation_rows(database_url: str, *, frame=None) -> tuple[list[model.Row], list[str]]:
    """SELECT-only automation, lease, cycle, alert, and authority projection."""
    if not database_url:
        detail = "SENTINEL_DATABASE_URL is unset"
        return ([
            model.execution_authority_row(installed=None, error=detail),
            model.automation_row(installed=None, error=detail),
            model.automation_leader_row(installed=None, error=detail),
            model.automation_cycle_row(installed=None, error=detail),
            *model.automation_step_rows(installed=None, error=detail),
            model.automation_alerts_row(installed=None, error=detail),
            model.alert_dispatcher_row(installed=None, error=detail),
        ], [detail])

    conn = None
    try:
        conn = frame.connection if frame is not None else _display_connect(database_url)
        read = frame.read if frame is not None else _read
        found, schema_error = read(
            conn, _automation_schema, STATEMENT_TIMEOUT_MS, default={})
        if schema_error:
            detail = f"automation schema: {schema_error}"
            return ([
                model.execution_authority_row(installed=None, error=detail),
                model.automation_row(installed=None, error=detail),
                model.automation_leader_row(installed=None, error=detail),
                model.automation_cycle_row(installed=None, error=detail),
                *model.automation_step_rows(installed=None, error=detail),
                model.automation_alerts_row(installed=None, error=detail),
                model.alert_dispatcher_row(installed=None, error=detail),
            ], [detail])

        automation_present = any(
            found.get(table) for table in _AUTOMATION_COLUMNS)
        authority_present = any(
            found.get(table) for table in _AUTHORITY_COLUMNS)
        push_required = bool(os.environ.get(
            "SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY", "").strip())
        if not automation_present:
            automation = [
                model.automation_row(installed=False),
                model.automation_leader_row(installed=False),
                model.automation_cycle_row(installed=False),
                *model.automation_step_rows(installed=False),
                model.automation_alerts_row(installed=False),
                model.alert_dispatcher_row(installed=False, push_required=push_required),
            ]
            control = None
        else:
            core_errors = {
                table: _optional_schema_error(
                    found, table, _AUTOMATION_COLUMNS)
                for table in _AUTOMATION_COLUMNS
            }
            core_errors = {
                table: error for table, error in core_errors.items() if error}
            missing_tables = [
                table for table in _AUTOMATION_COLUMNS
                if not found.get(table)]
            for table in missing_tables:
                core_errors[table] = f"missing schema {table}"
            if core_errors:
                detail = "; ".join(core_errors.values())
                automation = [
                    model.automation_row(installed=None, error=detail),
                    model.automation_leader_row(installed=None, error=detail),
                    model.automation_cycle_row(installed=None, error=detail),
                    *model.automation_step_rows(installed=None, error=detail),
                    model.automation_alerts_row(installed=None, error=detail),
                    model.alert_dispatcher_row(installed=None, error=detail),
                ]
                control = None
            else:
                control, control_error = read(
                    conn, lambda c: _automation_control(c, found),
                    STATEMENT_TIMEOUT_MS, default=None)
                if control_error or control is None:
                    detail = control_error or "automation control is missing"
                    automation = [
                        model.automation_row(installed=True, error=detail),
                        model.automation_leader_row(
                            installed=True, error=detail),
                        model.automation_cycle_row(
                            installed=True, error=detail),
                        *model.automation_step_rows(
                            installed=True, error=detail),
                        model.automation_alerts_row(
                            installed=True, error=detail),
                        model.alert_dispatcher_row(
                            installed=True, error=detail),
                    ]
                else:
                    lease, lease_error = read(
                        conn,
                        lambda c: _automation_lease(c, control["generation"]),
                        STATEMENT_TIMEOUT_MS, default=None)
                    cycle, cycle_error = read(
                        conn, lambda c: _latest_automation_cycle(
                            c, generation=control["generation"]),
                        STATEMENT_TIMEOUT_MS, default=None)
                    cycle_events = []
                    cycle_events_error = None
                    if cycle is not None:
                        cycle_events, cycle_events_error = read(
                            conn,
                            lambda c: _automation_cycle_events(
                                c, str(cycle["cycle_id"])),
                            STATEMENT_TIMEOUT_MS, default=[])
                    instance, instance_error = read(
                        conn, lambda c: _latest_automation_instance(
                            c, holder=(lease or {}).get("holder")),
                        STATEMENT_TIMEOUT_MS, default=None)
                    alerts, alerts_error = read(
                        conn, _automation_alert_counts,
                        STATEMENT_TIMEOUT_MS, default=None)
                    dispatchers, dispatchers_error = read(
                        conn, _alert_dispatchers,
                        STATEMENT_TIMEOUT_MS, default=None)
                    push_required = bool(os.environ.get(
                        "SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY", "").strip())
                    push_counts: dict = {}
                    push_error = None
                    push_columns = set(found.get(
                        "sentinel_web_push_subscriptions") or ())
                    if push_required:
                        missing_push = (
                            _PUSH_COLUMNS[
                                "sentinel_web_push_subscriptions"]
                            - push_columns)
                        if missing_push:
                            push_error = (
                                "missing schema "
                                "sentinel_web_push_subscriptions("
                                + ", ".join(sorted(missing_push)) + ")")
                        else:
                            value, push_error = read(
                                conn, _push_subscription_counts,
                                STATEMENT_TIMEOUT_MS, default=None)
                            push_counts = dict(value or {})
                    cycle_view = dict(cycle or {})
                    cycle_view["schedule"] = model.opening_schedule(cycle_view, cycle_events)
                    if instance:
                        if (cycle_view.get("next_wake_at") is None
                                and cycle_view.get("state") not in {
                                    "SUCCEEDED", "SUPERSEDED", "MISSED_STATE_ONLY", "BLOCKED"}):
                            cycle_view["next_wake_at"] = instance["next_wake_at"]
                        if (not cycle_view.get("failure_detail")
                                and instance.get("last_error")):
                            cycle_view["failure_code"] = "SERVICE_ERROR"
                            cycle_view["failure_detail"] = instance["last_error"]
                    automation = [
                        model.automation_row(
                            installed=True, enabled=control["enabled"],
                            killed=control["killed"],
                            generation=control["generation"],
                            updated_at=control["updated_at"]),
                        model.automation_leader_row(
                            installed=True, enabled=control["enabled"],
                            killed=control["killed"],
                            error=lease_error, **(lease or {})),
                        model.automation_cycle_row(
                            installed=True, enabled=control["enabled"],
                            discovery_recovery=_discovery_poll_recovery(
                                cycle, lease, instance),
                            error=cycle_error or instance_error,
                            **{key: value for key, value in cycle_view.items()
                               if key in _AUTOMATION_CYCLE_ROW_FIELDS}),
                        *model.automation_step_rows(
                            installed=True, enabled=control["enabled"],
                            cycle=cycle_view, events=cycle_events,
                            discovery_recovery=_discovery_poll_recovery(
                                cycle, lease, instance),
                            error=cycle_error or cycle_events_error),
                        model.automation_alerts_row(
                            installed=True, error=alerts_error,
                            as_of=(alerts or {}).get("updated_at"),
                            **{key: value for key, value in (alerts or {}).items()
                               if key != "updated_at"}),
                        model.alert_dispatcher_row(
                            installed=True, dispatchers=dispatchers,
                            push_required=push_required,
                            retry_attempt=(alerts or {}).get("retry_attempt"),
                            retry_max_attempts=(alerts or {}).get(
                                "retry_max_attempts"),
                            next_attempt_at=(alerts or {}).get(
                                "next_attempt_at"),
                            error=dispatchers_error or push_error,
                            **push_counts),
                    ]

        authority_errors: list[str] = []
        runtime_verdict = None
        runtime_detail = None
        checked_at = None
        if control is not None:
            runtime_verdict = control.get("authority_verdict")
            runtime_detail = control.get("authority_detail")
            checked_at = control.get("authority_checked_at")
        if runtime_verdict is None and automation_present:
            service_verdict, verdict_error = read(
                conn, lambda c: _service_authority_verdict(c, found),
                STATEMENT_TIMEOUT_MS, default=None)
            if verdict_error:
                authority_errors.append(verdict_error)
            if service_verdict:
                runtime_verdict = service_verdict["authority_verdict"]
                runtime_detail = service_verdict["authority_detail"]
                checked_at = service_verdict["authority_checked_at"]

        if not authority_present:
            authority = model.execution_authority_row(installed=False)
        else:
            authority_schema_errors = [
                error for table in _AUTHORITY_COLUMNS
                if (error := _optional_schema_error(
                    found, table, _AUTHORITY_COLUMNS))]
            authority_schema_errors.extend(
                f"missing schema {table}" for table in _AUTHORITY_COLUMNS
                if not found.get(table))
            if authority_schema_errors:
                authority_errors.extend(authority_schema_errors)
                authority = model.execution_authority_row(
                    installed=None, error="; ".join(authority_schema_errors))
            else:
                lifecycle, lifecycle_error = read(
                    conn, _authority_lifecycle,
                    STATEMENT_TIMEOUT_MS, default=None)
                if lifecycle_error:
                    authority_errors.append(lifecycle_error)
                    authority = model.execution_authority_row(
                        installed=True, error=lifecycle_error,
                        runtime_verdict=runtime_verdict,
                        runtime_detail=runtime_detail, checked_at=checked_at)
                else:
                    authority = _execution_authority_display(lifecycle, control,
                        verdict=runtime_verdict, detail=runtime_detail, checked_at=checked_at)

        raw_errors = (
            ([] if not automation_present else
             [row.detail for row in automation if row.status == model.UNKNOWN])
            + authority_errors)
        errors = []
        for error in raw_errors:
            rendered = f"automation {error}"
            if rendered not in errors:
                errors.append(rendered)
        return [authority, *automation], errors
    except Exception as exc:                                  # noqa: BLE001
        detail = _short(exc)
        return ([
            model.execution_authority_row(installed=None, error=detail),
            model.automation_row(installed=None, error=detail),
            model.automation_leader_row(installed=None, error=detail),
            model.automation_cycle_row(installed=None, error=detail),
            *model.automation_step_rows(installed=None, error=detail),
            model.automation_alerts_row(installed=None, error=detail),
            model.alert_dispatcher_row(installed=None, error=detail),
        ], [f"automation database: {detail}"])
    finally:
        if conn is not None and frame is None:
            try:
                conn.close()
            except Exception:                                 # noqa: BLE001
                pass


def _percent(value) -> str | None:
    if value is None:
        return None
    number = _finite_float(value, label="trial return")
    return f"{number * 100:+.2f}%"


def _annualized_twr(*, current_factor: float | None,
                    verified_mark_count: int,
                    return_interval_count: int) -> float | None:
    """Annualize elapsed return intervals, never the opening anchor mark."""
    if (current_factor is None or verified_mark_count < 2
            or return_interval_count < 1 or current_factor <= 0):
        return None
    return current_factor ** (252.0 / return_interval_count) - 1.0


def _latest_verified_chain(history: list[dict]) -> list[dict]:
    """Return only VERIFIED marks in the latest certified return segment."""
    if not history:
        return []
    latest_chain = ((history[-1].get("performance") or {}).get("chain") or {})
    chain_id = latest_chain.get("chain_id")
    if isinstance(chain_id, str) and chain_id:
        selected = [
            index for index, row in enumerate(history)
            if (row.get("verdict") == "VERIFIED"
                and (((row.get("performance") or {}).get("chain") or {})
                     .get("chain_id") == chain_id))]
        if not selected:
            return []
        start = min(selected)
        first_chain = (
            ((history[start].get("performance") or {}).get("chain") or {}))
        # A v3 row written immediately before chain ids were introduced can be
        # a certified predecessor of the first id-bearing row. Include that
        # contiguous verified ancestry only when the new row explicitly says
        # it is continuous; an anchor/reset never reaches backward.
        if first_chain.get("continuous"):
            expected = first_chain.get("predecessor_session")
            index = start - 1
            while index >= 0 and expected:
                row = history[index]
                if (row.get("verdict") != "VERIFIED"
                        or row.get("session") != expected):
                    break
                row_chain = (
                    ((row.get("performance") or {}).get("chain") or {}))
                row_chain_id = row_chain.get("chain_id")
                if row_chain_id not in (None, "", chain_id):
                    break
                start = index
                expected = row_chain.get("predecessor_session")
                if not row_chain:
                    expected = (history[index - 1].get("session")
                                if index > 0 else None)
                index -= 1
        return [
            row for row in history[start:]
            if (row.get("verdict") == "VERIFIED"
                and ((((row.get("performance") or {}).get("chain") or {})
                      .get("chain_id") in (None, "", chain_id))))]

    # Backward-compatible projection for already-retained rows written before
    # chain ids existed.  An explicit reset marker starts a new segment; in its
    # absence preserve the historical single-chain interpretation.
    start = 0
    for index, row in enumerate(history):
        chain = ((row.get("performance") or {}).get("chain") or {})
        if chain.get("reset_reason"):
            start = index
    return [row for row in history[start:]
            if row.get("verdict") == "VERIFIED"]


_LATEST_OPERATIONAL_JOB_SQL = """
    SELECT j.state,j.reason,j.updated_at,j.rows_done,j.publication_version,j.job_id
    FROM sentinel_snapshot_jobs j JOIN sentinel_operational_snapshot_jobs o USING(job_id)
    ORDER BY j.created_at DESC,j.job_id DESC LIMIT 1
"""


_PREPARATION_SQL = """WITH current_publication AS (
    SELECT version,previous_version FROM sentinel_corpus_publications
    ORDER BY version DESC LIMIT 1)
    SELECT to_jsonb(j),clock_timestamp(),p.version,p.previous_version,
        (b.job_id IS NOT NULL),
        EXISTS (SELECT 1 FROM sentinel_snapshot_workers w
            WHERE w.owner=j.owner AND w.job_id=j.job_id),
        components.count,components.source_rows,components.final_price, live_phase.proof
    FROM sentinel_snapshot_jobs j
    JOIN sentinel_operational_snapshot_jobs o USING(job_id)
    CROSS JOIN LATERAL (
        SELECT count(*),coalesce(sum(c.rows_done),0)::bigint AS source_rows,
            coalesce(bool_or(left(c.component,4)='SEP.' AND
                right(c.component,11)='.' || (j.request #>> '{window,sessions,-1}')),false) AS final_price
        FROM sentinel_snapshot_job_components c WHERE c.job_id=j.job_id) components
    LEFT JOIN LATERAL (""" + publication_progress.OBSERVATION_SQL + """) live_phase ON TRUE
    LEFT JOIN current_publication p ON TRUE
    LEFT JOIN sentinel_operational_snapshots b ON b.publication_version=p.version
        AND b.job_id=j.job_id AND b.candidate_id=j.candidate_id
        AND j.publication_version=p.version
    WHERE j.request #>> '{window,sessions,-1}'=%s
        AND j.request->>'cursor' IS NULL
        AND j.state IN ('ACQUIRING','WAIT_SOURCE','STAGING','VALIDATING',
                        'READY','RETRY_WAIT','PUBLISHED')
        AND ((j.state<>'PUBLISHED' AND j.request->>'expected_publication_version'
                IS NOT DISTINCT FROM p.version::text)
            OR (j.state='PUBLISHED' AND b.job_id IS NOT NULL))
    ORDER BY j.created_at DESC,j.job_id DESC LIMIT 2"""


def _preparation_work(record, *, target):
    """Validate cheap producer metadata, never corpus or execution admission."""
    from sentinel.feed import calendar, operational_snapshot, rolling_go_inputs, rolling_jobs
    from sentinel.feed.rolling_contract import digest

    (job, sampled, current_version, prior_version, published_binding, registered,
     components, source_rows, final_price, phase_proof) = record
    def clock(value):
        if value is None:
            return None
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
        if not isinstance(parsed, datetime) or parsed.utcoffset() is None:
            raise ValueError('operational preparation clock is not timezone aware')
        return parsed
    sampled = clock(sampled)
    created = clock(job['created_at'])
    request = rolling_jobs.PreparationRequest.model_validate(job['request'])
    expected_scope = digest({'schema': operational_snapshot.SCHEMA,
        'dependencies': digest({'scope': rolling_go_inputs.SCHEMA})})
    if (request.request_sha256 != job['request_sha256']
            or request.cursor is not None
            or request.dependencies_sha256 != expected_scope
            or str(request.window.end) != target
            or calendar.latest_closed_session(sampled) != target
            or created < calendar.session_window(target)[1]):
        raise ValueError('operational preparation request is not current closing-data work')
    if job['state'] == 'PUBLISHED':
        if (published_binding is not True or type(current_version) is not int
                or job['publication_version'] != current_version
                or request.expected_publication_version != prior_version):
            raise ValueError('published preparation lacks the current job/candidate binding')
    elif request.expected_publication_version != current_version:
        raise ValueError('operational preparation publication CAS changed')
    # No strategy-source/dependency hashing here: this is a progress fact, not
    # the independent feed readiness or signed financial subject proof.
    work = model.PreparationWork(job_id=str(job['job_id']),
        decision_session=date.fromisoformat(target),
        effective_session=date.fromisoformat(calendar.next_session(target)),
        state=job['state'], rows_done=job['rows_done'], components_done=components,
        source_rows_done=source_rows, final_price_batch_recorded=final_price,
        created_at=created, updated_at=clock(job['updated_at']),
        last_progress_at=clock(job['last_progress_at']), observed_at=sampled,
        deadline=clock(job['deadline']), lease_until=clock(job.get('lease_until')),
        owner_registered=registered, fence=job['fence'],
        next_retry=clock(job.get('next_retry')))
    if work.active_at(sampled):
        phase = publication_progress.read_phase(phase_proof, job.get('owner'))
        if phase is not None:
            try:
                work = model.PreparationWork.model_validate({**work.model_dump(), 'producer_phase': phase})
            except ValueError:
                pass  # Optional live metadata never discards committed progress.
    return work.model_dump()


def _operational_acquisition(conn, *, now=None):
    """Current source jobs, never the empty legacy ingest ledger."""
    from sentinel.feed import calendar

    target = calendar.latest_closed_session(now or datetime.now(timezone.utc))
    records = conn.execute(f"""
        WITH latest AS MATERIALIZED ({_LATEST_OPERATIONAL_JOB_SQL})
        SELECT latest.*,candidate.* FROM latest
        LEFT JOIN LATERAL ({_PREPARATION_SQL}) candidate ON TRUE
        """, (target,)).fetchall()
    if not records:
        return []
    state, reason, updated, count, version, latest_job_id = records[0][:6]
    if state == 'PUBLISHED' and version is None:
        raise ValueError('published acquisition lacks publication identity')
    candidate = records[0][6:]
    work = None
    if len(records) == 1 and candidate[0] is not None and state not in {'REFUSED', 'ABORTED'}:
        try:
            if str(candidate[0]['job_id']) == str(latest_job_id):
                work = _preparation_work(candidate, target=target)
        except (AttributeError, KeyError, TypeError, ValueError):
            work = None
    status = ('success' if state == 'PUBLISHED' else 'failed' if state in {
        'REFUSED', 'ABORTED'} else 'running')
    chunk = 'PREPARATION' if state == 'ACQUIRING' else state
    run = dict(kind='OPERATIONAL SNAPSHOT', status=status, updated_at=updated,
               rows_written=count, chunks_done=0, chunks_total=0,
               current_chunk=f'{chunk} · publication {version}' if version is not None else chunk,
               error_message=reason if status == 'failed' else None)
    if work is not None:
        run['preparation'] = work
    return [run]


def _informational_mirror_count(conn) -> int:
    from sentinel import informational_paper_mirror

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM sentinel_processed_sessions"
            " WHERE cursor_name LIKE %s",
            (f"{informational_paper_mirror.CURSOR_PREFIX}%:pending",))
        row = cur.fetchone()
    if row is None:
        raise ValueError("informational PAPER mirror count returned no row")
    return max(0, int(row[0]))


def _scheduled_preopen_mirror(conn, cycle, active_publication, frontier, *, now=None):
    """Expected future mirror evidence, bounded by an actually ready current cycle."""
    now = now or datetime.now(timezone.utc)
    execute_at = _utc(cycle.get("execute_at"))
    if (cycle.get("state") != "WAITING_OPEN" or execute_at is None
            or not now < execute_at or cycle.get("failure_code")
            or cycle.get("failure_detail") or cycle.get("terminal_reason")):
        return None
    from sentinel.automation.health import read_health
    from sentinel.execution import journal
    from sentinel.feed import calendar

    health = read_health(conn)
    if (not health.healthy or not health.operational_ready
            or health.enabled is not True or health.kill_switch_engaged is not False
            or health.policy_state not in {"LEADER_ACTIVE", "PARKED"}
            or health.authority_verdict != "PASS"
            or health.authority_lifecycle_current is not True
            or health.broker_outcome_unresolved != 0
            or health.latest_cycle_id != cycle.get("cycle_id")
            or health.latest_cycle_state != "WAITING_OPEN"):
        return None
    plan = journal.latest_plan(conn)
    rollout = _rollout_state(conn)
    certificate = health.certificate_sha256
    if (plan is None or not certificate
            or plan.plan_id != cycle.get("plan_id")
            or plan.fingerprint() != cycle.get("plan_fingerprint")
            or str(plan.decision_session) != cycle.get("decision_session")
            or str(plan.effective_session) != cycle.get("effective_session")
            or str(plan.decision_session) != str(frontier)
            or str(plan.effective_session) != calendar.next_session(str(frontier))
            or plan.data_version != active_publication.version
            or (plan.rollout_mode, plan.rollout_version, plan.rollout_certificate_sha256)
                != (rollout["mode"], rollout["version"], certificate)
            or rollout["certificate_sha256"] != certificate
            or (health.rollout_mode, health.rollout_version)
                != (rollout["mode"], rollout["version"])):
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.certificate_sha256,c.historical_state_only,"
            " (c.control_generation=%s OR EXISTS ("
            " SELECT 1 FROM sentinel_automation_cycle_events e"
            " WHERE e.cycle_id=c.cycle_id AND e.control_generation=%s))"
            " FROM sentinel_automation_cycles c WHERE c.cycle_id=%s",
            (health.control_generation, health.control_generation, cycle["cycle_id"]))
        binding = cur.fetchone()
    if binding != (certificate, False, True):
        return None
    return model.paper_reconciliation_row(
        state="SCHEDULED", cycle_state="WAITING_OPEN", scheduled_until=execute_at,
        detail=("current admitted plan is scheduled for " + execute_at.isoformat()
                + "; orders have not completed and post-close mirror evidence remains pending"))


def _completed_postopen_mirror(conn, cycle, active_publication, frontier, *, now=None):
    """Prove completed current transport without certifying post-close history."""
    now = now or datetime.now(timezone.utc)
    if (cycle.get('state') != 'SUCCEEDED' or not cycle.get('clean_reconciliation_id')
            or cycle.get('failure_code') or cycle.get('failure_detail')
            or cycle.get('terminal_reason')):
        return None
    from sentinel import local_paper
    from sentinel.automation.health import read_health
    from sentinel.execution import journal
    from sentinel.feed import calendar

    if not local_paper.require_bound_account(conn):
        return None
    health = read_health(conn)
    if (not health.healthy or not health.operational_ready
            or health.enabled is not True or health.kill_switch_engaged is not False
            or health.policy_state not in {'LEADER_ACTIVE', 'PARKED'}
            or health.authority_verdict != 'PASS'
            or health.authority_lifecycle_current is not True
            or health.broker_outcome_unresolved != 0):
        return None
    if (health.latest_cycle_id == cycle.get('cycle_id')
            and health.latest_cycle_state == 'SUCCEEDED'):
        current = _current_trading_run(conn)
        expected_key = 'trading_run'
    elif health.latest_cycle_id is None and health.latest_cycle_state is None:
        current = _completed_trading_run(conn)
        expected_key = 'completed_trading_run'
    else:
        return None
    if (current is None or current.key != expected_key
            or current.effective_status(now) != model.OK
            or not current.can_show_trading_run(now)):
        return None
    run = current.trading_run
    if (run.state != 'SUCCEEDED' or run.intent.cycle_id != cycle.get('cycle_id')
            or run.intent.plan_id != cycle.get('plan_id')
            or run.completed_at != _utc(cycle.get('completed_at'))
            or str(run.intent.decision_session) != str(frontier)
            or str(run.intent.effective_session) != calendar.next_session(str(frontier))):
        return None
    plan = journal.load_plan(conn, run.intent.plan_id)
    if (plan is None or plan.fingerprint() != cycle.get('plan_fingerprint')
            or plan.data_version != active_publication.version):
        return None
    account = _latest_account_evidence(conn)
    if not account:
        return None
    account_row = model.alpaca_account_row(
        available=True, expected_account_id=_bound_account_id(conn), **account)
    if (account_row.effective_status(now) != model.OK or account_row.as_of is None
            or account_row.freshness is None or current.valid_until is None):
        return None
    boundaries = [account_row.as_of + account_row.freshness, current.valid_until]
    if account_row.valid_until is not None:
        boundaries.append(account_row.valid_until)
    boundary = min(boundaries)
    if now >= boundary:
        return None
    return replace(model.paper_reconciliation_row(
        state='PENDING', cycle_state='SUCCEEDED',
        detail='current trading cycle completed; post-close market-data and share-unit verification is pending'),
        as_of=account_row.as_of, valid_until=boundary, required_current=True,
        paper_alignment='COMPLETED_WITH_HISTORY')


def _in_progress_paper_mirror(conn, cycle, active_publication, frontier, *, now=None):
    """Historical warnings cannot turn proven ongoing transport into a mismatch."""
    from sentinel import local_paper
    from sentinel.automation.health import read_health
    from sentinel.execution import journal
    from sentinel.feed import calendar
    from sentinel.panel.retry_status import (
        execution_entry_backup_retry, project_cycle_recovery, submitted_commands_progress,
    )

    now = now or datetime.now(timezone.utc)
    state = cycle.get('state')
    entry_retry = execution_entry_backup_retry(cycle)
    if (state not in {'EXECUTING', 'RECONCILING', 'RETRY_WAIT'}
            or entry_retry is None and any(
                cycle.get(k) for k in ('terminal_reason', 'callback_failure', 'exception_type'))
            or not local_paper.require_bound_account(conn)):
        return None
    if state == 'RECONCILING':
        if not submitted_commands_progress(cycle):
            return None
    elif ((cycle.get('failure_code') or cycle.get('failure_detail'))
          and entry_retry is None
          and not (state == 'RETRY_WAIT' and cycle.get('failure_code') == 'COMMANDS_IN_FLIGHT')):
        return None
    if state == 'RETRY_WAIT' and entry_retry is None and cycle.get('retry_phase') != 'RECOVER':
        return None
    opened, closed = (cycle.get(k) for k in ('execute_at', 'execution_close_at'))
    if (not all(isinstance(value, datetime) and value.utcoffset() is not None for value in (opened, closed))
            or not opened <= now < closed):
        return None
    health = read_health(conn)
    if (not health.healthy or not health.operational_ready
            or health.enabled is not True or health.kill_switch_engaged is not False
            or health.policy_state != 'LEADER_ACTIVE' or health.authority_verdict != 'PASS'
            or health.authority_lifecycle_current is not True
            or (health.latest_cycle_id, health.latest_cycle_state) != (cycle.get('cycle_id'), state)):
        return None
    current = _current_trading_run(conn)
    if (current is None or current.key != 'trading_run'
            or current.effective_status(now) != model.WARN
            or not current.can_show_trading_run(now) or current.valid_until is None
            or current.as_of is None):
        return None
    run = current.trading_run
    in_flight = {'ACKNOWLEDGED', 'PARTIALLY_FILLED'}
    allowed = in_flight | {'FILLED'}
    if state == 'EXECUTING':
        in_flight.add('SEND_PENDING')
        allowed.update({'SEND_PENDING', 'PLANNED'})
    if entry_retry is not None:
        in_flight = set()
        allowed = {'FILLED', 'CANCELLED', 'REJECTED', 'SUPERSEDED'}
    if (run.state != state or run.intent.cycle_id != cycle.get('cycle_id')
            or run.intent.plan_id != cycle.get('plan_id') or run.completed_at is not None
            or run.intent.execute_at != opened or run.updated_at != cycle.get('updated_at')
            or str(run.intent.decision_session) != str(frontier)
            or str(run.intent.effective_session) != calendar.next_session(str(frontier))
            or any(order.state not in allowed for order in run.orders)
            or health.broker_outcome_unresolved != sum(order.state in in_flight for order in run.orders)):
        return None
    if state == 'RECONCILING' and not set(cycle['diagnostic']['execution']['submitted']) <= {
            order.client_key for order in run.orders}:
        return None
    plan = journal.load_plan(conn, run.intent.plan_id)
    if (plan is None or plan.fingerprint() != cycle.get('plan_fingerprint')
            or plan.data_version != active_publication.version):
        return None
    callback = cycle.get('observation_callback')
    detail = 'current saved plan is executing; recorded orders and fills remain in progress; post-close verification is separate'
    if entry_retry is not None:
        account = _latest_account_evidence(conn)
        if not account or not entry_retry.active(now):
            return None
        account_row = model.alpaca_account_row(available=True, expected_account_id=_bound_account_id(conn),
            valid_until=_account_valid_until(account.get('observed_at')), **account)
        if account_row.effective_status(now) != model.OK or account_row.valid_until is None:
            return None
        deadline = min(entry_retry.deadline, account_row.valid_until)
        detail = 'this submission attempt stopped before reaching Alpaca; waiting for the backup proof within the opening window'
    elif state == 'RETRY_WAIT':
        recovery = project_cycle_recovery(cycle, phases=('RECOVER',)).protected_recovery
        diagnostic = cycle.get('diagnostic') or {}
        if (diagnostic.get('clean') is not True or diagnostic.get('runtime_state') != 'RUNNING'
                or any(diagnostic.get(field) != [] for field in (
                    'unresolved', 'foreign_orders', 'foreign_positions'))):
            return None
        account = _latest_account_evidence(conn)
        if recovery is not None and recovery.active(now):
            match = _matched_resting_reservation(conn, account=account, cycle=cycle, now=now)
            if match is None:
                return None
            account_row = model.alpaca_account_row(available=True, expected_account_id=_bound_account_id(conn),
                matched_protected_reservation=match, **account)
            if account_row.effective_status(now) != model.OK:
                return None
            deadline = recovery.deadline
        else:
            market_working = _matched_market_order_wait(conn, account=account, cycle=cycle,
                                                       now=now, trading_row=current, plan=plan)
            if market_working is None:
                return None
            account_row = model.alpaca_account_row(available=True, expected_account_id=_bound_account_id(conn),
                market_working=market_working, **account)
            expected = model.OK if market_working.phase == model.MARKET_SALE_OBSERVATION else model.WARN
            if account_row.effective_status(now) != expected:
                return None
            deadline = market_working.deadline
    elif isinstance(callback, Mapping):
        started, deadline = (callback.get(k) for k in ('started_at', 'deadline'))
        if (not all(isinstance(value, datetime) and value.utcoffset() is not None for value in (started, deadline))
                or not run.updated_at <= started <= now < deadline):
            return None
    elif state == 'RECONCILING':
        deadline = cycle['next_wake_at']
    else:
        return None
    boundary = min(closed, current.valid_until, deadline)
    if now >= boundary:
        return None
    return replace(model.paper_reconciliation_row(state='PENDING', cycle_state=state,
        detail=detail),
        as_of=current.as_of, valid_until=boundary, required_current=True,
        recovery=model.RecoveryEvidence(phase='PAPER_TRANSPORT', automatic=True, deadline=boundary))


def _scheduled_paper_mirror(conn, cycle, active_publication, frontier, mirror, *, unstamped=False):
    """Keep historical mirror warnings separate from current plan progress."""
    from sentinel import informational_paper_mirror
    historical = mirror.get('status') == informational_paper_mirror.MISMATCH
    count = mirror.get('historical_mismatch_count')
    if historical and (type(count) is not int or count <= 0):
        return model.paper_reconciliation_row(state='HISTORICAL_READINESS_UNPROVED',
            cycle_state=cycle.get('state'),
            detail='historical mirror mismatch has no valid authenticated count')
    scheduled = _scheduled_preopen_mirror(conn, cycle, active_publication, frontier)
    if not historical:
        if cycle.get('state') in {'EXECUTING', 'RECONCILING', 'RETRY_WAIT'}:
            return _in_progress_paper_mirror(conn, cycle, active_publication, frontier)
        return scheduled
    from sentinel.panel import mirror_history
    history = mirror_history.detail(conn, active_publication, mirror)
    if scheduled is None:
        ongoing = _in_progress_paper_mirror(conn, cycle, active_publication, frontier)
        if ongoing is not None:
            return replace(ongoing, detail=history + ongoing.detail)
        if unstamped:
            return None
        completed = _completed_postopen_mirror(conn, cycle, active_publication, frontier)
        if completed is not None:
            return replace(completed, detail=history + completed.detail)
        row = model.paper_reconciliation_row(state='HISTORICAL_READINESS_UNPROVED',
            cycle_state=cycle.get('state'),
            detail=history + 'current PAPER readiness is unproved')
        if cycle.get('state') == 'WAITING_OPEN' and str(cycle.get('decision_session')) == frontier:
            from sentinel import activation_fee_wait

            now = datetime.now(timezone.utc)
            wait = activation_fee_wait.read_owned(conn, now=now)
            if (wait is not None and wait.decision_session.isoformat() == frontier
                    and wait.observed_at <= now < wait.valid_until):
                return replace(row, value='PAPER NOT VERIFIED · PENDING', status=model.PENDING,
                    as_of=wait.observed_at, valid_until=wait.valid_until, required_current=True,
                    operational_fact=model.OperationalFact(kind='PAPER_VERIFICATION',
                        state='HISTORICAL_READINESS_WITHDRAWN', session=wait.decision_session))
        return row
    return model.paper_reconciliation_row(
        state='SCHEDULED_WITH_HISTORY',
        scheduled_until=scheduled.valid_until+timedelta(microseconds=1),
        detail=history + 'this is not a mismatch of the current scheduled plan. ' + scheduled.detail)


@dataclass(frozen=True)
class RetiredPaperFailureEligibility:
    account_observed_at: datetime
    valid_until: datetime


@dataclass(frozen=True)
class MissedOpenUnattendedWait:
    cycle_id: str
    cycle_updated_at: datetime
    next_decision_at: datetime
    recovery: model.RecoveryEvidence
    partial_buy_only: bool = False
    opening: model.OpeningEvidence | None = None


def _partial_buy_only_cutoff_run(conn, cycle, *, now):
    """Return only a clean dated cutoff with no required sale left unfinished."""
    row = _current_trading_run(conn)
    if (row is None or row.status != model.FAIL or not row.has_opening_cutoff(now)
            or row.as_of != cycle['updated_at']
            or row.trading_run.intent.cycle_id != cycle['cycle_id']
            or row.trading_run.intent.plan_id != cycle.get('plan_id')
            or cycle.get('completed_at') != row.trading_run.completed_at
            or any(delta.side != 'BUY' for delta in row.trading_run.unsent_at_cutoff.values())):
        return None
    return row if row.trading_run.required_sales_filled() else None


def _cutoff_planned_buys_are_only_active_commands(conn, run, commands, *, cycle, proof):
    """Require the exact current journal set, including any proven retired stubs."""
    planned = {order.client_key for order in run.orders if order.state == 'PLANNED'}
    retired = set(proof.get('retired_unsent_buy_keys', ()))
    if retired:
        from time import monotonic
        from sentinel.execution.retired_unsent import retired_at_cutoff
        if not retired_at_cutoff(conn, cycle, current_keys=planned, retired_keys=retired,
                                 deadline=monotonic() + 4.0):
            return False
        planned |= retired
    if commands['counts'] != ({'PLANNED': len(planned)} if planned else {}):
        return False
    if not planned:
        return True
    rows = conn.execute(
        'SELECT client_key,state FROM sentinel_commands '
        'WHERE state=ANY(%s) ORDER BY client_key LIMIT 101',
        (list(_ACTIVE_COMMAND_STATES),)).fetchall()
    return (len(rows) == len(planned)
            and {key for key, state in rows if state == 'PLANNED'} == planned)


def _recoverable_superseded_wait(conn, cycle) -> MissedOpenUnattendedWait | None:
    """Prove a no-send or clean partial BUY miss has a safe next decision.

    This is display evidence only. It never adopts a plan, grants execution
    authority, or refreshes the saved full broker observation.
    """
    missed_codes = frozenset({
        'CONTROL_GENERATION_SUPERSEDED', 'MISSED_EXECUTION_WINDOW',
        'MAX_EXECUTION_LATENESS_EXCEEDED'})
    if (not cycle or cycle.get('state') != 'SUPERSEDED'
            or cycle.get('failure_code') not in missed_codes
            or type(cycle.get('attempt_count')) is not int
            or cycle['attempt_count'] < 0
            or (cycle['attempt_count'] > 0
                and cycle['failure_code'] != 'MAX_EXECUTION_LATENESS_EXCEEDED')
            or cycle.get('terminal_reason') is not None
            or not isinstance(cycle.get('updated_at'), datetime)):
        return None

    from sentinel import local_paper
    from sentinel.automation import env_config, missed_buy_alert, schedule, store, unsent_recovery
    from sentinel.automation.health import read_health
    from sentinel.automation.model import AutomationRefused, CycleState
    from sentinel.execution.target_reprojection import TargetProjectionRefused
    from sentinel.feed import calendar

    health = read_health(conn, include_alert_counts=False)
    now = health.database_now
    if (not local_paper.require_bound_account(conn)
            or not health.healthy or not health.operational_ready
            or health.policy_state != 'LEADER_ACTIVE'
            or not health.leader_active or not health.service_heartbeat_fresh
            or health.authority_verdict != 'PASS'
            or health.authority_lifecycle_current is not True
            or health.latest_cycle_id != cycle['cycle_id']
            or health.latest_cycle_state != 'SUPERSEDED'
            or health.latest_failure_code != cycle['failure_code']
            or health.broker_outcome_unresolved != 0
            or not isinstance(now, datetime) or now.utcoffset() != timedelta(0)
            or cycle['updated_at'] > now + model.MAXIMUM_FUTURE_SKEW):
        return None

    control = store.load_control(conn)
    previous = store.load_cycle(conn, cycle['cycle_id'])
    try:
        timing_config = env_config.config_from_env()
    except (ValueError, TypeError, TargetProjectionRefused):
        return None
    if (control.binding is None or previous is None
            or previous.state is not CycleState.SUPERSEDED
            or previous.failure_code != cycle['failure_code']
            or previous.attempt_count != cycle['attempt_count']
            or previous.historical_state_only
            or previous.updated_at != cycle['updated_at']
            or control.generation != health.control_generation
            or control.config_sha256 != timing_config.fingerprint
            or health.config_sha256 != control.config_sha256
            or not store.adoption_identity_matches(previous, control)
            or (control.broker, control.broker_account_id, control.takeover_epoch)
                != (health.broker, health.broker_account_id, health.takeover_epoch)):
        return None
    if cycle['failure_code'] == 'CONTROL_GENERATION_SUPERSEDED':
        if (previous.control_generation >= control.generation
                or previous.diagnostic.get('adopting_control_generation')
                    != control.generation
                or previous.diagnostic.get('originating_control_generation')
                    != previous.control_generation):
            return None
    elif (previous.control_generation != control.generation
            or previous.config_sha256 != control.config_sha256):
        return None
    partial_run = None
    if cycle['attempt_count'] == 0:
        try:
            unsent_recovery.require_unsent(
                conn, [previous], binding=control.binding,
                effective_session=previous.effective_session)
        except AutomationRefused:
            return None
    else:
        proof = missed_buy_alert.saved_terminal_proof(conn, previous, control)
        if proof is None:
            return None
        partial_run = _partial_buy_only_cutoff_run(conn, cycle, now=now)
        if partial_run is None:
            return None
    commands = _active_commands(conn)
    observation = _latest_observation(conn)
    active_clear = (not commands['counts'] if partial_run is None else
        _cutoff_planned_buys_are_only_active_commands(
            conn, partial_run.trading_run, commands, cycle=previous, proof=proof))
    if (not active_clear or observation is None
            or observation['completeness'] != 'COMPLETE'
            or observation['runtime_state'] != 'RUNNING'
            or observation['observed_at'] is None
            or observation['observed_at'] > now + model.MAXIMUM_FUTURE_SKEW
            or any(not isinstance(order, Mapping)
                   or str(order.get('state') or '').upper() not in {
                       'FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED', 'SUPERSEDED'}
                   for order in observation['orders'])):
        return None
    if partial_run is not None:
        opening = partial_run.operational_fact.opening
        run = partial_run.trading_run
        planned = {item.client_key: item.security_id for item in run.orders
                   if item.state == 'PLANNED'}
        if (opening.observation_id != proof['observation_id']
                or sorted(planned) != proof['unsent_buy_keys']
                or sorted(run.unsent_at_cutoff) != proof['remaining_buy_security_ids']
                or sorted(item.client_key for item in run.orders if item.side == 'SELL')
                    != proof['filled_sell_keys']
                or not missed_buy_alert.current_observation_matches(
                    conn, previous, proof, sequence=observation['sequence'],
                    reconciled_at=opening.reconciled_at, as_of=now,
                    current_plan_keys={item.client_key for item in run.orders},
                    planned_buy_ids=set(planned.values()))):
            return None
    account = _latest_account_evidence(conn)
    if account is None:
        return None
    account_row = model.alpaca_account_row(
        available=True, expected_account_id=health.broker_account_id,
        valid_until=_account_valid_until(account.get('observed_at')), **account)
    if (account_row.effective_status(now) != model.OK
            or account_row.valid_until is None):
        return None
    instance = _latest_automation_instance(conn, holder=health.leader_holder)
    poll = _discovery_poll_recovery(None, {
        'active': health.leader_active, 'holder': health.leader_holder,
        'expires_at': health.leader_expires_at}, instance, now=now)
    if poll is None:
        return None
    try:
        if (calendar.latest_closed_session(now) != str(previous.decision_session)
                or calendar.next_session(previous.decision_session)
                    != str(previous.effective_session)):
            return None
        next_decision = schedule.for_decision_session(
            previous.effective_session, timing_config).prepare_at
    except (ValueError, TypeError, RuntimeError):
        return None
    # The signed PAPER observer refreshes less often than the live worker
    # heartbeat. Current leader/authority rows are read independently at each
    # panel projection; this historical warning expires with its original
    # account evidence or the next decision, whichever comes first.
    deadline = min(account_row.valid_until, next_decision)
    if not now < deadline <= next_decision:
        return None
    return MissedOpenUnattendedWait(
        cycle_id=cycle['cycle_id'], cycle_updated_at=cycle['updated_at'],
        next_decision_at=next_decision,
        recovery=model.RecoveryEvidence(
            phase='AWAITING_NEXT_DECISION', automatic=True,
            next_attempt_at=poll.next_attempt_at, deadline=deadline),
        partial_buy_only=partial_run is not None,
        opening=(partial_run.operational_fact.opening.model_copy(update={
            'terminal_reason': None, 'reconciled_at': None})
            if partial_run is not None else None))


def _retired_local_paper_failure(conn) -> Optional[RetiredPaperFailureEligibility]:
    """A healthy new generation may display prior failure as history, never completion."""
    from sentinel import local_paper
    from sentinel.automation import store
    from sentinel.automation.health import read_health
    from sentinel.execution import account_status
    if not local_paper.require_bound_account(conn):
        return None
    control = store.load_control(conn)
    if (not control.enabled or control.kill_switch_engaged
            or _latest_automation_cycle(conn, generation=control.generation) is not None):
        return None
    health = read_health(conn)
    if (not health.healthy or not health.operational_ready
            or health.control_generation != control.generation
            or not health.leader_active or not health.service_heartbeat_fresh
            or health.authority_verdict != "PASS"
            or health.authority_lifecycle_current is not True):
        return None
    account = _latest_account_evidence(conn)
    if not account:
        return None
    now = datetime.now(timezone.utc)
    proof = account_status.recorded_reservation(conn, account=account, now=now)
    # Health counts known ACK/PARTIAL commands as outstanding too. Require
    # every outstanding command to be covered by the exact native proof;
    # UNKNOWN or foreign/uncovered outcomes never become historical warnings.
    if health.broker_outcome_unresolved != (proof or {}).get("order_count", 0):
        return None
    row = model.alpaca_account_row(available=True, expected_account_id=_bound_account_id(conn),
        matched_operator_reservation=(proof or {}).get("reserved_cash"), **account)
    if row.effective_status(now) != model.OK or row.as_of is None or row.freshness is None:
        return None
    deadlines = [row.as_of+row.freshness]
    if row.valid_until is not None:
        deadlines.append(row.valid_until)
    if proof is not None:
        try:
            reservation_until = datetime.fromisoformat(proof["valid_until"])
        except (KeyError,TypeError,ValueError):
            return None
        if reservation_until.utcoffset() != timedelta(0) or reservation_until < now:
            return None
        deadlines.append(reservation_until)
    return RetiredPaperFailureEligibility(account_observed_at=row.as_of, valid_until=min(deadlines))


def _clean_cash_supersession(conn, cycle, *, trading_row=None, now=None):
    """Explain one cleanly skipped immutable plan, never a generic terminal error."""
    from sentinel import local_paper
    from sentinel.automation.health import read_health
    from sentinel.execution import journal
    from sentinel.automation import schedule
    from sentinel.automation.model import AutomationConfig
    from sentinel.feed import calendar
    from sentinel.panel.overview_data import account_overview

    now = now or datetime.now(timezone.utc)
    diagnostic = (cycle or {}).get('diagnostic')
    if (not cycle or cycle.get('state') != 'SUPERSEDED'
            or cycle.get('failure_code') != 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
            or cycle.get('terminal_reason') is not None
            or not isinstance(diagnostic, dict) or diagnostic.get('clean') is not True
            or diagnostic.get('runtime_state') != 'RUNNING'
            or diagnostic.get('cash_plan_superseded') is not True
            or any(diagnostic.get(key) != [] for key in ('unresolved', 'foreign_orders', 'foreign_positions'))
            or diagnostic.get('restricted_securities') != {}
            or not local_paper.require_bound_account(conn)):
        return None
    clean = cycle.get('clean_reconciliation_id')
    if (not isinstance(clean, (str, int)) or isinstance(clean, bool)
            or not str(clean).isdigit() or int(clean) < 1
            or diagnostic.get('observation_id') != int(clean)):
        return None
    health = read_health(conn)
    if (not health.healthy or not health.operational_ready
            or health.enabled is not True or health.kill_switch_engaged is not False
            or health.authority_verdict != 'PASS' or health.authority_lifecycle_current is not True
            or not health.leader_active or not health.service_heartbeat_fresh
            or health.broker_outcome_unresolved != 0
            or (health.latest_cycle_id, health.latest_cycle_state) != (cycle.get('cycle_id'), 'SUPERSEDED')):
        return None
    current = trading_row if trading_row is not None else _current_trading_run(conn)
    run = current.trading_run if current is not None else None
    if (run is None or run.state != 'SUPERSEDED'
            or (run.intent.cycle_id, run.intent.plan_id) != (cycle.get('cycle_id'), cycle.get('plan_id'))
            or run.updated_at != cycle.get('updated_at')
            or current.valid_until is None or now >= current.valid_until or current.is_future(now)
            or any(order.state not in {'FILLED', 'CANCELLED'} for order in run.orders)):
        return None
    if _active_commands(conn)['counts']:
        return None
    latest = conn.execute('SELECT seq,observed_at,completeness,runtime_state FROM sentinel_observations '
                          'ORDER BY seq DESC LIMIT 1').fetchone()
    if (latest is None or latest[0] < int(clean) or latest[2:] != ('COMPLETE', 'RUNNING')
            or not isinstance(latest[1], datetime) or not run.intent.execute_at <= latest[1] <= now):
        return None
    historical = current.operational_fact
    proved_history = (historical is not None and historical.kind == 'EXECUTION_HISTORY'
        and historical.state == 'SUPERSEDED' and historical.opening is not None
        and historical.opening.terminal_reason == 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
        and historical.opening.reconciled_at is not None
        and (historical.opening.cycle_id, historical.opening.plan_id, historical.opening.observation_id,
             historical.opening.started_at) == (run.intent.cycle_id, run.intent.plan_id, int(clean), run.updated_at))
    for observation_id in ({int(clean), latest[0]} - ({int(clean)} if proved_history else set())):
        payload = journal.load_observation_payload(conn, observation_id)
        if payload.get('completeness') != 'COMPLETE':
            return None
    clean_state = ((historical.opening.reconciled_at, 'RUNNING', 'COMPLETE') if proved_history else
        conn.execute('SELECT observed_at,runtime_state,completeness FROM sentinel_observations '
                     'WHERE seq=%s', (int(clean),)).fetchone())
    if (clean_state is None or clean_state[1:] != ('RUNNING', 'COMPLETE')
            or not run.intent.execute_at <= clean_state[0] <= run.updated_at <= now):
        return None
    account = _latest_account_evidence(conn)
    if not account:
        return None
    expected = _bound_account_id(conn)
    account_row = model.alpaca_account_row(available=True, expected_account_id=expected,
        valid_until=_account_valid_until(account.get('observed_at')), **account)
    if (account_row.effective_status(now) != model.OK or account_row.as_of is None
            or account_row.is_future(now) or account_row.valid_until is None):
        return None
    account_overview(account, expected_account_id=expected)
    # This is the existing saved idle-observation obligation, not a renewal of
    # native broker liveness or of the independent account collector's clock.
    decision = calendar.next_session(str(run.intent.decision_session))
    broker_boundary = _utc(schedule.for_decision_session(decision, AutomationConfig()).prepare_at)
    if not now < broker_boundary:
        return None
    boundary = min(account_row.valid_until, current.valid_until, broker_boundary)
    fact = model.OperationalFact(kind='PAPER_VERIFICATION', state='AWAITING_NEXT_DECISION',
        opening=model.OpeningEvidence(cycle_id=run.intent.cycle_id, plan_id=run.intent.plan_id,
            started_at=run.updated_at, deadline=boundary, observation_id=int(clean)))
    return fact, account_row.as_of, boundary, broker_boundary


def _clean_idle_candidate(cycle, trading_row, broker, commands, *, now):
    """Already-read metadata is a candidate, never the independent clean proof."""
    from sentinel.automation import schedule
    from sentinel.automation.model import AutomationConfig
    from sentinel.feed import calendar
    run = trading_row.trading_run if trading_row is not None else None
    diagnostic = (cycle or {}).get('diagnostic') or {}
    if (not cycle or cycle.get('state') != 'SUPERSEDED'
            or cycle.get('failure_code') != 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
            or cycle.get('terminal_reason') is not None or diagnostic.get('clean') is not True
            or diagnostic.get('runtime_state') != 'RUNNING'
            or diagnostic.get('cash_plan_superseded') is not True
            or any(diagnostic.get(key) != [] for key in ('unresolved', 'foreign_orders', 'foreign_positions'))
            or diagnostic.get('restricted_securities') != {}
            or not commands or commands['counts'] or broker.status != model.OK
            or run is None or run.state != 'SUPERSEDED'
            or trading_row.valid_until is None or now >= trading_row.valid_until or trading_row.is_future(now)
            or (run.intent.cycle_id, run.intent.plan_id) != (cycle.get('cycle_id'), cycle.get('plan_id'))
            or run.updated_at != cycle.get('updated_at') or run.updated_at > now
            or any(order.state not in {'FILLED', 'CANCELLED'} for order in run.orders)):
        return None
    clean = cycle.get('clean_reconciliation_id')
    if (not isinstance(clean, (int, str)) or isinstance(clean, bool) or not str(clean).isdigit()
            or int(clean) < 1 or diagnostic.get('observation_id') != int(clean)):
        return None
    boundary = _utc(schedule.for_decision_session(
        calendar.next_session(str(run.intent.decision_session)), AutomationConfig()).prepare_at)
    if not now < boundary:
        return None
    return model.OperationalFact(kind='EXECUTION_PROGRESS', state='AWAITING_NEXT_DECISION',
        opening=model.OpeningEvidence(cycle_id=run.intent.cycle_id, plan_id=run.intent.plan_id,
            started_at=run.updated_at, deadline=boundary, observation_id=int(clean)))


def _execution_progress_fact(cycle, trading_row, broker, *, now):
    callback = (cycle or {}).get('observation_callback')
    run = trading_row.trading_run if trading_row is not None else None
    if (run is None or not isinstance(callback, Mapping)
            or trading_row.valid_until is None or now >= trading_row.valid_until or trading_row.is_future(now)
            or trading_row.effective_status(now) != model.WARN
            or run.state not in {'EXECUTING', 'RECONCILING'} or cycle.get('state') != run.state
            or (run.intent.cycle_id, run.intent.plan_id) != (cycle.get('cycle_id'), cycle.get('plan_id'))
            or run.updated_at != cycle.get('updated_at')
            or any(cycle.get(key) for key in ('terminal_reason', 'callback_failure', 'exception_type'))
            or run.state == 'EXECUTING' and (cycle.get('failure_code') or cycle.get('failure_detail'))
            or run.state == 'RECONCILING' and not model.submitted_commands_progress(cycle)
            or not run.callback_order_states_known()
            or broker.effective_status(now) not in {model.OK, model.WARN}
            or broker.recovery is None or broker.recovery.phase != 'BROKER_CALLBACK_REFRESH'):
        return None
    start, deadline, closed = callback.get('started_at'), callback.get('deadline'), cycle.get('execution_close_at')
    if (not all(isinstance(value, datetime) and value.utcoffset() == timedelta(0)
                for value in (start, deadline, closed))
            or not run.intent.execute_at <= run.updated_at <= start <= now < min(deadline, closed)):
        return None
    return model.OperationalFact(kind='EXECUTION_PROGRESS', state=run.state,
        opening=model.OpeningEvidence(cycle_id=run.intent.cycle_id, plan_id=run.intent.plan_id,
            started_at=start, deadline=min(deadline, closed)))


def _dual_paper_row(conn, *, informational_paper_mirror, publication,
                    feed_store) -> model.Row:
    """Project PAPER independently of an already-proven shadow result."""
    cycle = _latest_automation_cycle(conn)
    cycle_state = str((cycle or {}).get("state") or "").upper()
    if (cycle_state == "SUPERSEDED"
            and cycle.get("failure_code") == "DISCOVERED_AFTER_SESSION_OPEN"):
        return model.paper_reconciliation_row(
            state="PENDING", cycle_state=cycle_state,
            detail="activation waits for the next eligible session; no new order was sent")
    if cycle_state in {"BLOCKED", "MISSED_STATE_ONLY", "SUPERSEDED"}:
        safe_wait = _recoverable_superseded_wait(conn, cycle)
        if safe_wait is not None:
            return model.Row(
                'paper_reconciliation', 'Alpaca PAPER mirror',
                'PAPER NOT VERIFIED · BUY MISSED · NEXT DECISION SCHEDULED'
                    if safe_wait.partial_buy_only else
                    'PAPER NOT VERIFIED · OPEN MISSED · NEXT DECISION SCHEDULED',
                model.WARN,
                ('The scheduled opening filled its required sales, but a purchase was missed; '
                 if safe_wait.partial_buy_only else
                 'The scheduled opening was missed without sending an order; ')
                +
                'the current worker owns the next scheduled decision. '
                'The old PAPER result remains unverified.',
                as_of=safe_wait.cycle_updated_at,
                required_current=True,
                valid_until=safe_wait.recovery.deadline,
                recovery=safe_wait.recovery,
                paper_alignment=('MISSED_OPEN_BUY_ONLY' if safe_wait.partial_buy_only
                                 else 'MISSED_OPEN_UNATTENDED'),
                next_eligible_decision_at=safe_wait.next_decision_at,
                operational_fact=model.OperationalFact(
                    kind='PAPER_VERIFICATION',
                    state='AWAITING_NEXT_DECISION' if safe_wait.partial_buy_only else 'PENDING',
                    opening=safe_wait.opening))
        clean_skip = _clean_cash_supersession(conn, cycle)
        if clean_skip is not None:
            fact, observed, boundary, _ = clean_skip
            return model.Row('paper_reconciliation', 'Alpaca PAPER mirror',
                'PLAN SKIPPED · CASH ACTIVITY RECONCILED', model.WARN,
                'The immutable plan was retired after positively reconciled native cash activity; '
                'awaiting the next ordinary decision. No order or completed-plan success is claimed.',
                as_of=observed, required_current=True, valid_until=boundary, operational_fact=fact,
                recovery=model.RecoveryEvidence(phase='AWAITING_NEXT_DECISION', automatic=True, deadline=boundary))
        retired = _retired_local_paper_failure(conn)
        if retired is not None:
            current = publication.current(conn)
            frontier = publication.frontier(conn, current) if current is not None else None
            if current is None or not isinstance(frontier, str):
                return model.paper_reconciliation_row(state="UNKNOWN", error="current publication/frontier is unavailable")
            try:
                integrity = informational_paper_mirror.require_transport_permitted(
                    conn, current_frontier=frontier, current_publication_version=current.version)
                if integrity.get("status") == informational_paper_mirror.MISMATCH:
                    return model.paper_reconciliation_row(state="MISMATCH", detail="historical mirror mismatch remains recorded")
            except informational_paper_mirror.InformationalPaperMirrorRefused as exc:
                return model.paper_reconciliation_row(state="MISMATCH", detail=_short(exc))
            return replace(model.paper_reconciliation_row(state="PRIOR_CYCLE_FAILED", cycle_state=cycle_state,
                detail=("retired cycle " + cycle["cycle_id"] + " failed: "
                    + str(cycle.get("failure_code") or cycle_state) + ": "
                    + str(cycle.get("failure_detail") or "no recorded detail")
                    + "; current healthy generation is waiting for its next decision; no completed reconciliation or qualification is claimed")),
                as_of=retired.account_observed_at,
                valid_until=retired.valid_until, required_current=False)
        failed = model.paper_reconciliation_row(
            state="CYCLE_FAILED", cycle_state=cycle_state,
            detail=("latest recorded decision " + str(cycle.get('decision_session') or 'unknown')
                    + "; no broker mismatch is established by this cycle status; "
                    + str(cycle.get('failure_code') or 'cycle did not converge')
                    + ": " + str(cycle.get('failure_detail') or 'no recorded detail')))
        if cycle.get('failure_code') == model.OPENING_CUTOFF:
            current = _current_trading_run(conn)
            history = current.operational_fact if current is not None else None
            opening = history.opening if history is not None else None
            if (opening is not None and opening.terminal_reason == model.OPENING_CUTOFF
                    and (opening.cycle_id, opening.plan_id, opening.started_at,
                         str(opening.observation_id)) ==
                        (cycle['cycle_id'], cycle['plan_id'], cycle['updated_at'],
                         cycle['clean_reconciliation_id'])):
                return replace(failed, value='OPENING WINDOW CLOSED · UNSENT DELTAS',
                    as_of=opening.started_at, valid_until=opening.deadline,
                    operational_fact=model.OperationalFact(
                        kind='PAPER_VERIFICATION', state='SUPERSEDED', opening=opening))
        if cycle_state == 'BLOCKED' and cycle.get('completed_at') is not None:
            return replace(failed, operational_fact=model.OperationalFact(
                kind='PAPER_VERIFICATION', state='BLOCKED'))
        return failed
    mirror_count = _informational_mirror_count(conn)
    if cycle is None and mirror_count == 0:
        return model.paper_reconciliation_row(
            state="NOT_STARTED", cycle_state=cycle_state)
    if cycle is None:
        return model.paper_reconciliation_row(
            state="MISMATCH", detail=(
                "informational mirror evidence is not bound to a current "
                "automation cycle"))
    from sentinel.panel.retry_status import execution_entry_backup_retry
    active_transport = (cycle_state in {'EXECUTING', 'RECONCILING'}
                        or execution_entry_backup_retry(cycle or {}) is not None)
    if mirror_count == 0 and not active_transport:
        state = "MISMATCH" if cycle_state == "SUCCEEDED" else "PENDING"
        return model.paper_reconciliation_row(
            state=state, cycle_state=cycle_state,
            detail=("a completed PAPER cycle has no informational stamp"
                    if state == "MISMATCH" else
                    "the current PAPER cycle has not transported a plan"))
    active_publication = publication.current(conn)
    frontier = publication.frontier(conn, active_publication)
    if active_publication is None or not isinstance(frontier, str):
        return model.paper_reconciliation_row(
            state="UNKNOWN", error="current publication/frontier is unavailable")
    try:
        mirror = informational_paper_mirror.require_transport_permitted(
            conn, current_frontier=frontier,
            current_publication_version=active_publication.version)
        if (not cycle.get("plan_id") or not cycle.get("plan_fingerprint")):
            if cycle_state in {
                    "DISCOVERED", "REFRESHING_DATA", "PREPARING",
                    "RETRY_WAIT"}:
                return model.paper_reconciliation_row(
                    state="PENDING", cycle_state=cycle_state,
                    detail="the current PAPER cycle has not prepared its plan")
            return model.paper_reconciliation_row(
                state="MISMATCH", cycle_state=cycle_state,
                detail="the current PAPER cycle has no durable plan identity")
        plan = informational_paper_mirror.require_current_plan_status(
            conn,
            plan_id=str(cycle.get("plan_id") or ""),
            plan_fingerprint=str(cycle.get("plan_fingerprint") or ""),
            current_frontier=frontier,
            current_publication_version=active_publication.version)
        mirror_state = str(mirror.get("status") or "")
        plan_state = str(plan.get("status") or "")
        active = cycle_state in {
            "DISCOVERED", "REFRESHING_DATA", "PREPARING", "PLAN_READY",
            "WAITING_OPEN", "EXECUTING", "RECONCILING", "RETRY_WAIT"}
        if cycle_state != "SUCCEEDED" and not active:
            return model.paper_reconciliation_row(
                state="MISMATCH", cycle_state=cycle_state,
                detail="the current PAPER cycle has an invalid lifecycle state")
        pending = (active
                   or mirror_state == informational_paper_mirror.PENDING
                   or plan_state == informational_paper_mirror.PENDING)
        if (cycle_state == "SUCCEEDED"
                and not cycle.get("clean_reconciliation_id")):
            return model.paper_reconciliation_row(
                state="MISMATCH", cycle_state=cycle_state,
                detail=("the completed PAPER cycle has no exact durable clean "
                        "reconciliation"))
        if pending and plan_state == informational_paper_mirror.PENDING:
            scheduled = _scheduled_paper_mirror(
                conn, cycle, active_publication, frontier, mirror)
            if scheduled is not None:
                return scheduled
        return model.paper_reconciliation_row(
            state="PENDING" if pending else "CLEAN",
            cycle_state=cycle_state,
            detail=(
                "trading cycle completed; waiting for post-close market-data "
                "and share-unit verification" if pending and cycle_state=='SUCCEEDED' else
                "raw plan remains pre-open unproven; post-close market-data "
                "unit check is pending" if pending else
                "post-close unit evidence and durable broker reconciliation "
                "are clean; P/L remains informational"))
    except informational_paper_mirror.InformationalPaperMirrorMismatch as exc:
        return model.paper_reconciliation_row(
            state="MISMATCH", cycle_state=cycle_state, detail=_short(exc))
    except informational_paper_mirror.InformationalPaperMirrorUnstamped as exc:
        from sentinel import local_paper
        if active_transport or (cycle_state == "WAITING_OPEN" and local_paper.require_bound_account(conn)):
            scheduled = _scheduled_paper_mirror(
                conn, cycle, active_publication, frontier, mirror, unstamped=active_transport)
            if scheduled is not None:
                return scheduled
        return model.paper_reconciliation_row(
            state=("MISMATCH" if cycle_state == "SUCCEEDED" else "PENDING"),
            cycle_state=cycle_state, detail=_short(exc))
    except informational_paper_mirror.InformationalPaperMirrorPending as exc:
        return model.paper_reconciliation_row(
            state="PENDING", cycle_state=cycle_state, detail=_short(exc))
    except informational_paper_mirror.InformationalPaperMirrorRefused as exc:
        return model.paper_reconciliation_row(
            state="MISMATCH", cycle_state=cycle_state,
            detail=f"integrity refusal: {_short(exc)}")


def _shadow_holdings(state, session, nav):
    """Small projection of the canonical book and its own exact-session marks."""
    ledger = state['ledger']
    if not isinstance(ledger, Mapping) or not isinstance(ledger.get('receivables'), list):
        raise ValueError('canonical dividend receivables are not an array')
    receivables = Decimal(0)
    for claim in ledger['receivables']:
        if (not isinstance(claim, Mapping) or 'amount' not in claim
                or isinstance(claim['amount'], bool)):
            raise ValueError('canonical dividend receivable is invalid')
        amount = Decimal(str(claim['amount']))
        if not amount.is_finite() or amount < 0:
            raise ValueError('canonical dividend receivable is invalid')
        model._bounded_display_decimal(amount)
        receivables += amount
    holdings = {}
    series = state['feed']['series']
    for episode in state['wealth_core']['episodes'].values():
        security_id, ticker = episode['security_id'], episode['ticker']
        quantity = Decimal(str(episode['current_shares']))
        if not quantity.is_finite() or quantity <= 0:
            raise ValueError('canonical held quantity is invalid')
        if security_id in holdings:
            if holdings[security_id]['ticker'] != ticker:
                raise ValueError('canonical holding ticker is inconsistent')
            holdings[security_id]['quantity'] += quantity
            continue
        mark = None
        history = series.get(security_id, {})
        sessions = history.get('sessions', [])
        if sessions and sessions[-1] == session:
            raw = history['raw_closes'][-1]
            mark = Decimal(str(raw)) if raw is not None else None
        holdings[security_id] = dict(security_id=security_id, ticker=ticker,
                                     quantity=quantity, raw_close=mark)
    for item in holdings.values():
        value = item['quantity'] * item['raw_close'] if item['raw_close'] is not None else None
        item.update(value=value, weight=value/nav if value is not None else None)
    from sentinel.panel.overview_data import shadow_slots
    return model.ShadowBook(session=session, cash=state['wealth_core']['cash'],
        receivables=receivables, nav=nav, pending_operations=len(state['pending']),
        holdings=[holdings[key] for key in sorted(holdings)],
        slots=shadow_slots(state['wealth_core']))


def _verified_shadow_book_rows(conn, result, *, verified: bool, now: datetime,
                               propagate_read_unavailability: bool = False,
                               project_execution_context: bool = True,
                               source_wait=None):
    """Project the actual canonical shadow; never create a catchup book."""
    if result is None or not verified:
        detail = "current canonical shadow verification is unavailable"
        return [
            model.exposure_row(exposure=None, controller_active=None, error=detail),
            model.book_row(available=None, error=detail),
            model.terminals_row(error=detail),
        ], []
    try:
        from sentinel.core.session import ENVELOPE_VERSION, SessionState
        from sentinel.shadow_observation import ShadowObservationResult, VERIFIED
        # The current observer returns a detached, already authenticated checkpoint.
        # Both projections below only read its fields and construct new display values.
        if (source_wait is None and type(result) is ShadowObservationResult
                and type(result.state) is SessionState and result.verification == VERIFIED
                and result.sessions_lag == 0 and result.live_frontier == result.session):
            state = vars(result.state)
        else:
            state = result.state.to_dict()
        view = _state_view(dict(session=result.session, state=state, updated_at=now),
                           expected_version=ENVELOPE_VERSION)
        plan, rollout = ((_current_plan(conn), _rollout_state(conn))
                         if project_execution_context else (None, None))
        # Execution may still retain another decision's unsuperseded plan.
        # Only this verified strategy session can establish plan adoption or
        # contribute its unpriced counts to the canonical book projection.
        if plan is not None and plan["decision_session"] != view["session"]:
            plan = None
        basis = None
        if project_execution_context:
            exposure = _exposure_row(
                view, plan, rollout, state_error=None, plan_error=None, rollout_error=None)
        else:
            decision = view['decision'] or {}
            if decision.get('session') != view['session']:
                raise ValueError('canonical controller decision session changed')
            if source_wait is not None:
                target = _finite_float(decision['target_core_exposure'], label='historical controller exposure')
                if not 0 <= target <= 1:
                    raise ValueError('historical controller exposure is outside [0, 1]')
                boundary = source_wait.deadline-timedelta(microseconds=1)
                exposure = model.Row('exposure', 'Exposure',
                    f'LAST ATTESTED THROUGH {source_wait.session} · {target:.0%}', model.WARN,
                    'Historical controller allocation. Current-session verification is pending.',
                    as_of=source_wait.attested_at, required_current=True, valid_until=boundary,
                    recovery=model.RecoveryEvidence(phase='SOURCE_FRONTIER', automatic=True,
                                                    deadline=boundary))
            else:
                basis = model.ShadowProjectionBasis(session=view['session'], observed_at=now,
                    target_core_exposure=str(decision['target_core_exposure']),
                    **{key: view[key] for key in ('slots_used','slots_total','blocked','unresolved','carried','pending')},
                    nav=str(view['nav']), cash=str(view['cash']))
                exposure = model.exposure_row(exposure=float(basis.target_core_exposure),
                    controller_active=True, adopted=False, session=basis.session, as_of=now)
        book = model.book_row(
            available=True, slots_used=view['slots_used'], slots_total=view['slots_total'],
            nav=view['nav'], cash=view['cash'], blocked=view['blocked'],
            unresolved_terminals=view['unresolved'], pending_actions=view['pending'],
            unpriced_securities=len(plan['unpriced_securities']) if plan else None,
            as_of=now)
        book = replace(book, shadow_book=_shadow_holdings(state, result.session, Decimal(str(view['nav']))))
        if basis is not None:
            book = replace(book, shadow_projection=basis)
        terminals = model.terminals_row(
            current_unresolved=view['unresolved'], current_pending=view['carried'],
            as_of=now)
        return [exposure, book, terminals], []
    except Exception as exc:                                 # noqa: BLE001
        if propagate_read_unavailability and isinstance(exc, (QueryCanceled, LockNotAvailable)):
            raise
        detail = _short(exc)
        return [
            model.exposure_row(exposure=None, controller_active=None, error=detail),
            model.book_row(available=None, error=detail),
            model.terminals_row(error=detail),
        ], [f"canonical shadow book: {detail}"]


def _dual_authority_rows(
        database_url: str, *, now: datetime, include_paper: bool = True,
        propagate_corpus_lock: bool = False, propagate_read_unavailability: bool = False,
        project_execution_context: bool = True, observation_clock=None
        ) -> tuple[list[model.Row], dict, list[dict], list[str]]:
    """Project the sole shadow authority and separate PAPER transport state.

    Reviewed shadow and dual modes use this independent authority. It never
    reads a legacy broker trial certificate, so Alpaca accounting cannot be
    promoted to strategy performance by an old retained row.
    """
    if not database_url:
        shadow = model.shadow_verification_row(
            verdict=None, verification=None, session=None,
            error="SENTINEL_DATABASE_URL is unset", unreadable=True)
        paper = model.paper_reconciliation_row(
            state="UNKNOWN", error="SENTINEL_DATABASE_URL is unset")
        return ([shadow, paper] if include_paper else [shadow]), {}, [], [
            "shadow authority database: SENTINEL_DATABASE_URL is unset"]

    observation_id = os.environ.get(
        "SENTINEL_SHADOW_OBSERVATION_ID", "primary").strip()
    starting_cash = os.environ.get(
        "SENTINEL_SHADOW_STARTING_CASH", "50000").strip()
    if not observation_id or not starting_cash:
        detail = "reviewed shadow observation id/capital is not configured"
        return ([
            model.shadow_verification_row(
                verdict=None, verification=None, session=None, error=detail),
            *([model.paper_reconciliation_row(state="UNKNOWN", error=detail)]
              if include_paper else []),
        ], {}, [], [])

    from sentinel import informational_paper_mirror, shadow_runtime
    from sentinel.feed import readers as publication
    from sentinel.feed import store as feed_store
    from sentinel.feed.publication import CorpusLockUnavailable

    conn = None
    try:
        conn = _display_connect(database_url)
        _set_statement_timeout(conn, STATEMENT_TIMEOUT_MS)

        result = None
        shadow_error = None
        source_wait = None
        from sentinel.panel import shadow_source_wait
        options = {}
        if not project_execution_context:
            options['historical_frontier'] = True
            if not include_paper:
                options['observe_handoff'] = shadow_source_wait.close_handoff_observer(database_url)
        try:
            result = shadow_runtime.verified_shadow_status(
                conn, observation_id=observation_id,
                starting_cash=starting_cash, **options)
            if not project_execution_context:
                from sentinel.prepare_shadow_wait import ShadowPreparationWait
                if isinstance(result, ShadowPreparationWait):
                    return shadow_source_wait.preparation_rows(result, include_paper=False), {}, [], []
                from sentinel.rolling_runtime import HistoricalSourceFrontier
                if isinstance(result, HistoricalSourceFrontier):
                    if observation_clock is not None:
                        now = observation_clock()
                    source_wait = shadow_source_wait.from_history(result, now=now)
                    result = source_wait.result
        except shadow_runtime.ShadowRuntimeRefused as exc:
            shadow_error = _short(exc)
            if project_execution_context:
                if observation_clock is not None:
                    now = observation_clock()
                source_wait = shadow_source_wait.read(
                    conn, exc, observation_id=observation_id,
                    starting_cash=starting_cash, now=now)
                if source_wait is not None:
                    result = source_wait.result
                    shadow_error = None

        current = source_wait is None and result is not None and result.sessions_lag == 0
        shadow = model.shadow_verification_row(
            verdict=(result.shadow_verdict if result is not None else None),
            verification=(result.verification if result is not None else None),
            session=(result.session if result is not None else None),
            sessions_lag=(result.sessions_lag if result is not None else None),
            error=shadow_error, source_wait=source_wait, now=now)
        verified = shadow.status == model.OK and current

        nav_value = None
        return_value = None
        if result is not None:
            try:
                nav = Decimal(str(result.strategy_nav))
                cumulative = Decimal(str(result.strategy_cumulative_return))
                if not nav.is_finite() or nav <= 0 or not cumulative.is_finite():
                    raise ValueError("shadow performance is non-finite")
                nav_value = f"${nav:,.2f}"
                return_value = f"{cumulative * Decimal(100):+.2f}%"
            except (InvalidOperation, TypeError, ValueError) as exc:
                shadow_error = _short(exc)
                source_wait = None
                shadow = model.shadow_verification_row(
                    verdict=None, verification=None, session=None,
                    error=shadow_error)
                verified = False
        rows = [
            shadow,
            model.shadow_metric_row(
                "shadow_nav", "Certified shadow NAV", nav_value,
                verified=verified,
                detail="broker-free strategy NAV; not Alpaca account equity",
                source_wait=source_wait),
            model.shadow_metric_row(
                "shadow_return", "Certified strategy return", return_value,
                verified=verified,
                detail="cumulative return from the certified shadow ledger",
                source_wait=source_wait),
        ]
        book_rows, book_errors = _verified_shadow_book_rows(
            conn, result, verified=(verified or source_wait is not None),
            now=(source_wait.attested_at if source_wait else datetime.now(timezone.utc)),
            propagate_read_unavailability=propagate_read_unavailability,
            project_execution_context=project_execution_context, source_wait=source_wait)
        if source_wait is not None:
            book_rows = [replace(row, status=model.WARN,
                value=f"LAST ATTESTED THROUGH {source_wait.session} · {row.value}",
                detail=f"LAST ATTESTED THROUGH {source_wait.session} · CURRENT SESSION NOT VERIFIED · {row.detail}",
                as_of=source_wait.attested_at, required_current=True,
                valid_until=shadow.valid_until, recovery=shadow.recovery)
                if row.status == model.OK else row for row in book_rows]

        if not include_paper:
            return [*rows, *book_rows], {}, [], book_errors
        paper_errors: list[str] = list(book_errors)
        try:
            paper = _dual_paper_row(
                conn,
                informational_paper_mirror=informational_paper_mirror,
                publication=publication, feed_store=feed_store)
        except Exception as exc:                             # noqa: BLE001
            if propagate_corpus_lock and isinstance(exc, CorpusLockUnavailable):
                raise
            if propagate_read_unavailability and isinstance(exc, (QueryCanceled, LockNotAvailable)):
                raise
            # PAPER evidence cannot erase a shadow result that already passed
            # its independent full-corpus verification above.
            detail = _short(exc)
            paper = model.paper_reconciliation_row(
                state="UNKNOWN", error=detail)
            paper_errors.append(f"PAPER mirror database: {detail}")
        rows.append(paper)
        rows.extend(book_rows)
        return rows, {}, [], paper_errors
    except Exception as exc:                                 # noqa: BLE001
        if propagate_corpus_lock and isinstance(exc, CorpusLockUnavailable):
            raise
        if propagate_read_unavailability and isinstance(exc, (QueryCanceled, LockNotAvailable)):
            raise
        detail = _short(exc)
        return ([
            model.shadow_verification_row(
                verdict=None, verification=None, session=None,
                error=detail, unreadable=True),
            model.shadow_metric_row(
                "shadow_nav", "Certified shadow NAV", None,
                verified=False, detail=detail),
            model.shadow_metric_row(
                "shadow_return", "Certified strategy return", None,
                verified=False, detail=detail),
            *([model.paper_reconciliation_row(state="UNKNOWN", error=detail)]
              if include_paper else []),
            model.exposure_row(exposure=None, controller_active=None, error=detail),
            model.book_row(available=None, error=detail),
            model.terminals_row(error=detail),
        ], {}, [], [f"shadow authority database: {detail}"])
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                                # noqa: BLE001
                pass


def _current_trial_operational_failures(
        *, latest_session: date, control, cycle) -> list[str]:
    """Return current facts that immediately invalidate VERIFIED styling.

    This deliberately does not wait for ``execution_close_at``. A terminal
    missed or superseded cycle is already conclusive economic evidence even
    when the ordinary close/certification deadline remains hours away.
    """
    reasons: list[str] = []
    if control is None:
        reasons.append("CURRENT_AUTOMATION_UNAVAILABLE")
    elif not control.enabled:
        reasons.append("CURRENT_AUTOMATION_DISABLED")
    elif control.kill_switch_engaged:
        reasons.append("CURRENT_AUTOMATION_KILLED")

    if cycle is None or cycle.effective_session < latest_session:
        return reasons
    cycle_state = str(getattr(cycle.state, "value", cycle.state)).upper()
    invalidating = {"BLOCKED", "MISSED_STATE_ONLY", "SUPERSEDED"}
    if cycle_state in invalidating:
        reasons.append(
            "CURRENT_CYCLE_" + str(
                cycle.failure_code or cycle_state).upper())
    elif cycle_state == "SUCCEEDED" and (
            cycle.failure_code or cycle.failure_detail):
        reasons.append("CURRENT_CYCLE_INVALID_SUCCESS")
    return reasons


def _trial_rows(database_url: str, *, now: datetime
                ) -> tuple[list[model.Row], dict, list[dict], list[str]]:
    """Project immutable trial certificates; never contact or repair a broker."""
    if not database_url:
        row = model.trial_verification_row(
            verdict=None, session=None, error="SENTINEL_DATABASE_URL is unset")
        return [row], {}, [], ["trial database: SENTINEL_DATABASE_URL is unset"]
    conn = None
    try:
        from sentinel import trial
        from sentinel.automation import schedule
        from sentinel.automation import store as automation_store
        from sentinel.automation.model import AutomationConfig
        from sentinel.core.decision import publication_fingerprint
        from sentinel.feed import calendar, publication
        from sentinel.feed import store as feed_store

        conn = _display_connect(database_url)
        history, history_error = _read(
            conn, trial.load_verifications, STATEMENT_TIMEOUT_MS, default=[])
        if history_error:
            row = model.trial_verification_row(
                verdict=None, session=None, error=history_error)
            return [row], {}, [], [f"trial ledger: {history_error}"]
        latest = history[-1] if history else {}
        from sentinel import paper_performance
        current_binding, binding_error = _read(
            conn, trial._read_binding, STATEMENT_TIMEOUT_MS, default=None)
        quarantine, quarantine_error = _read(
            conn, lambda c: paper_performance.load(c, current_binding),
            STATEMENT_TIMEOUT_MS, default=None)
        if quarantine is not None:
            latest = paper_performance.project(
                {**latest, "binding": current_binding,
                 "stored_verification_session": latest.get("session"),
                 "session": max(latest.get("session") or "",
                                quarantine["first_affected_session"])},
                quarantine)
        verdict = latest.get("verdict")
        reasons = list(latest.get("reason_codes") or ())
        if binding_error or quarantine_error:
            verdict = "NOT_VERIFIED"
            reasons.append("PAPER_PERFORMANCE_AUTHORITY_UNREADABLE")
            latest = {**latest, "performance": {}}

        # A historical certificate cannot silently certify a newer current
        # publication/state.  These are cheap identity reads, not a recomputed
        # financial verdict; a mismatch has only negative authority.
        current, current_error = _read(
            conn, publication.current, STATEMENT_TIMEOUT_MS, default=None)
        frontier, frontier_error = _read(
            conn, feed_store.latest_visible_session,
            STATEMENT_TIMEOUT_MS, default=None)
        from sentinel.panel import cycle_status
        cycle, cycle_error = _read(
            conn, cycle_status.latest,
            STATEMENT_TIMEOUT_MS, default=None)
        control, control_error = _read(
            conn, automation_store.load_control,
            STATEMENT_TIMEOUT_MS, default=None)
        if current_error or frontier_error or cycle_error or control_error:
            verdict = "NOT_VERIFIED"
            reasons.append("CURRENT_IDENTITY_UNREADABLE")
        if latest:
            current_reasons = _current_trial_operational_failures(
                latest_session=date.fromisoformat(str(latest["session"])),
                control=control, cycle=cycle)
            if current_reasons:
                verdict = "NOT_VERIFIED"
                reasons.extend(current_reasons)
        if latest and current is not None:
            recorded = latest.get("publication") or {}
            if (recorded.get("valuation_version") != current.version
                    or recorded.get("valuation_fingerprint")
                    != publication_fingerprint(current)):
                verdict = "NOT_VERIFIED"
                reasons.append("CURRENT_PUBLICATION_CHANGED")
        if latest and frontier is not None:
            freshness = calendar.freshness(str(frontier), now)
            if (not freshness.evaluable or freshness.sessions_behind > 0
                    or freshness.ahead):
                verdict = "NOT_VERIFIED"
                reasons.append("SESSIONS_BEHIND")
        if latest and cycle is not None:
            latest_session = date.fromisoformat(str(latest["session"]))
            if (cycle.effective_session > latest_session
                    and now >= cycle.execution_close_at):
                verdict = "NOT_VERIFIED"
                reasons.append("OWED_SESSION_UNVERIFIED")
            if (cycle.effective_session == latest_session
                    and cycle.cycle_id != (latest.get("cycle") or {}).get("cycle_id")):
                verdict = "NOT_VERIFIED"
                reasons.append("LATEST_CYCLE_MISMATCH")
        if latest:
            # Certification for a just-closed effective session is due at the
            # same post-publication preparation checkpoint that finalizes it.
            # This catches an absent cycle/service, not merely a bad latest row.
            closed = date.fromisoformat(str(
                calendar.latest_closed_session(now)))
            delay = os.environ.get(
                "SENTINEL_AUTOMATION_PUBLICATION_DELAY_SECONDS")
            timing = (AutomationConfig(publication_delay_seconds=int(delay))
                      if str(delay or "").strip() else AutomationConfig())
            certification_due = schedule.for_decision_session(
                closed, timing).prepare_at
            if (now >= certification_due
                    and date.fromisoformat(str(latest["session"])) < closed):
                verdict = "NOT_VERIFIED"
                reasons.append("OWED_SESSION_UNVERIFIED")

        verified_at = None
        if latest.get("verified_at"):
            verified_at = _utc(latest["verified_at"])
            if verified_at is None or verified_at - now > timedelta(seconds=5):
                verdict = "NOT_VERIFIED"
                reasons.append("VERIFICATION_FUTURE")
        headline = model.trial_verification_row(
            verdict=verdict, session=latest.get("session"),
            reason_codes=reasons, verified_at=verified_at)

        performance = latest.get("performance") or {}
        account = (latest.get("account_evidence") or {}).get("account") or {}
        nav = latest.get("nav_attribution") or {}
        plan = latest.get("plan") or {}
        is_verified = headline.status == model.OK
        rows = [headline]
        rows.append(model.trial_metric_row(
            "actual_account", "Latest live Alpaca account",
            (f"${_finite_float(account['equity'], label='equity'):,.2f} · "
             f"cash ${_finite_float(account['cash'], label='cash'):,.2f}"
             if account.get("equity") is not None
             and account.get("cash") is not None else None),
            verified=is_verified,
            detail=("later live broker diagnostic; not the historical close "
                    "performance source"),
            as_of=verified_at))
        rows.append(model.trial_metric_row(
            "trial_return", "Trial total return",
            _percent(performance.get("total_return")), verified=is_verified,
            detail=(f"historical close equity, external capital removed · "
                    f"strategy P&L "
                    f"${_finite_float(performance.get('strategy_pl'), label='P&L'):,.2f}"
                    if performance.get("strategy_pl") is not None
                    else "historical close equity with external capital removed"),
            as_of=verified_at))

        verified_history = (_latest_verified_chain(history)
                            if quarantine is None and not binding_error
                            and not quarantine_error else [])
        factors = [float((row.get("performance") or {}).get(
            "cumulative_factor", 1)) for row in verified_history]
        # The first verified close is an anchor, not a zero-return session.
        # Keep its factor in the drawdown path, but count only certificates
        # with an actual daily return as elapsed TWR intervals.
        return_interval_count = sum(
            1 for row in verified_history
            if (row.get("performance") or {}).get("daily_return") is not None)
        current_factor = factors[-1] if factors else None
        peak = max([1.0, *factors]) if factors else None
        drawdown = ((current_factor / peak) - 1
                    if current_factor is not None and peak else None)
        running_peak = 1.0
        max_drawdown = 0.0
        for factor in factors:
            running_peak = max(running_peak, factor)
            max_drawdown = min(max_drawdown, factor / running_peak - 1)
        rows.append(model.trial_metric_row(
            "trial_drawdown", "Trial drawdown",
            (f"current {drawdown * 100:.2f}% · max {max_drawdown * 100:.2f}%"
             if drawdown is not None else None), verified=is_verified,
            detail="external-capital-adjusted verified equity chain",
            as_of=verified_at))
        annualized = _annualized_twr(
            current_factor=current_factor,
            verified_mark_count=len(factors),
            return_interval_count=return_interval_count)
        rows.append(model.trial_metric_row(
            "trial_annualized", "Annualized TWR",
            f"{annualized * 100:+.2f}%" if annualized is not None else None,
            verified=is_verified,
            detail="252-session geometric annualization of verified daily TWR",
            as_of=verified_at))
        rows.append(model.trial_metric_row(
            "trial_intent", "Current certified intent",
            (f"exposure {_finite_float(plan.get('target_exposure'), label='exposure'):.2f}"
             f" · decision {latest.get('decision_session')}"
             f" · effective {latest.get('session')}" if plan else None),
            verified=is_verified,
            detail=(f"independent close NAV "
                    f"${_finite_float(nav.get('marked_nav'), label='close NAV'):,.2f}"
                    f" · unexplained ${_finite_float(nav.get('unexplained'), label='unexplained'):,.2f}"
                    if nav.get("marked_nav") is not None
                    and nav.get("unexplained") is not None else
                    "durable target plan and independent account marks"),
            as_of=verified_at))
        return rows, latest, history, []
    except Exception as exc:                                 # noqa: BLE001
        detail = _short(exc)
        return ([model.trial_verification_row(
                    verdict=None, session=None, error=detail)], {}, [],
                [f"trial ledger: {detail}"])
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:                                # noqa: BLE001
                pass


def _runtime_rows(database_url: str, *, frame=None) -> tuple[list[model.Row], list[str]]:
    reviewed_shadow = os.environ.get('SENTINEL_REVIEWED_DEPLOYMENT_MODE') in {'shadow', 'dual'}
    rows, errors = _runtime_projection(database_url, include_book=not reviewed_shadow,
        **({'frame': frame} if frame is not None else {}))
    return ([row for row in rows if row.key in {
        'broker','paper_plan','trading_run','completed_trading_run'}] if reviewed_shadow else rows), errors


def _runtime_projection(database_url: str, *, include_book=True,
                        now: datetime | None = None, frame=None) -> tuple[list[model.Row], list[str]]:
    """Canonical state, current plan and durable broker evidence.

    This is a PostgreSQL projection only. The newest journal observation is
    shown with its original clock, or with the independently recorded clock
    that confirmed those same positions and zero working orders at the open.
    """
    if not database_url:
        detail = "SENTINEL_DATABASE_URL is unset"
        return ([
            model.exposure_row(
                exposure=None, controller_active=None, error=detail),
            model.book_row(available=None, error=detail),
            model.terminals_row(error=detail),
            model.broker_row(available=None, error=detail),
        ], [detail])

    conn = None
    try:
        conn = frame.connection if frame is not None else _display_connect(database_url)
        read = frame.read if frame is not None else _read
        found, schema_read_error = read(
            conn, _runtime_schema, STATEMENT_TIMEOUT_MS, default={})
        if schema_read_error:
            detail = f"runtime schema: {schema_read_error}"
            return ([
                model.exposure_row(
                    exposure=None, controller_active=None, error=detail),
                model.book_row(available=None, error=detail),
                model.terminals_row(error=detail),
                model.broker_row(available=None, error=detail),
            ], [detail])

        state_error = _schema_error(found, "sentinel_processed_sessions") if include_book else None
        plan_error = _schema_error(found, "sentinel_execution_plans") if include_book else None
        rollout_error = _schema_error(found, "sentinel_rollout_state") if include_book else None
        observation_error = _schema_error(found, "sentinel_observations")
        command_error = _schema_error(found, "sentinel_commands")

        state_snapshot = None
        if include_book and state_error is None:
            state_snapshot, state_error = read(
                conn, _canonical_state, STATEMENT_TIMEOUT_MS, default=None)
        plan = None
        if include_book and plan_error is None:
            plan, plan_error = read(
                conn, _current_plan, STATEMENT_TIMEOUT_MS, default=None)
        rollout = None
        if include_book and rollout_error is None:
            rollout, rollout_error = read(
                conn, _rollout_state, STATEMENT_TIMEOUT_MS, default=None)
        observation = None
        if observation_error is None:
            observation, observation_error = read(
                conn, _latest_observation, STATEMENT_TIMEOUT_MS, default=None)
        commands = None
        if command_error is None:
            commands, command_error = read(
                conn, _active_commands, STATEMENT_TIMEOUT_MS, default=None)
        recovery_cycle, _recovery_cycle_error = read(
            conn, _latest_automation_cycle,
            STATEMENT_TIMEOUT_MS, default=None)
        trading_row, trading_error = (None, None)
        completed_row, completed_error = (None, None)
        if os.environ.get('SENTINEL_REVIEWED_DEPLOYMENT_MODE') in {'dual','paper'}:
            trading_row, trading_error = read(
                conn, _current_trading_run, STATEMENT_TIMEOUT_MS, default=None)
            if trading_row is None and trading_error is None:
                completed_row, completed_error = read(
                    conn, _completed_trading_run, STATEMENT_TIMEOUT_MS, default=None)

        state_view = None
        if state_error is None and state_snapshot is not None:
            try:
                state_view = _state_view(state_snapshot)
            except Exception as exc:                         # noqa: BLE001
                state_error = _short(exc)

        state_recovery = _cycle_recovery(
            recovery_cycle, phases=("REFRESH", "PREPARE"))
        broker_recovery = _observation_recovery(recovery_cycle)
        state_valid_until = _runtime_valid_until(
            recovery_cycle, (state_view or {}).get("updated_at"))
        plan_valid_until = _runtime_valid_until(
            recovery_cycle, (plan or {}).get("created_at"))

        try:
            exposure = _exposure_row(
                state_view, plan, rollout, state_error=state_error,
                plan_error=plan_error, rollout_error=rollout_error,
                valid_until=plan_valid_until or state_valid_until,
                recovery=state_recovery)
        except Exception as exc:                             # noqa: BLE001
            plan_error = _short(exc)
            exposure = model.exposure_row(
                exposure=None, controller_active=None, error=plan_error,
                as_of=(plan or {}).get("created_at"))

        if state_error:
            book = model.book_row(available=None, error=state_error)
            terminals = model.terminals_row(error=state_error)
        elif state_view is None:
            book = model.book_row(available=False)
            terminals = model.terminals_row(counters=None)
        else:
            if plan_error or rollout_error:
                book = model.book_row(
                    available=None, error=plan_error or rollout_error)
            else:
                book = model.book_row(
                    available=True,
                    slots_used=state_view["slots_used"],
                    slots_total=state_view["slots_total"],
                    nav=state_view["nav"], cash=state_view["cash"],
                    blocked=state_view["blocked"],
                    unresolved_terminals=state_view["unresolved"],
                    unpriced_securities=(len(plan["unpriced_securities"])
                                         if plan is not None else None),
                    pending_actions=state_view["pending"],
                    as_of=state_view["updated_at"],
                    valid_until=state_valid_until,
                    recovery=state_recovery)
            terminals = model.terminals_row(
                current_unresolved=state_view["unresolved"],
                current_pending=state_view["carried"],
                as_of=state_view["updated_at"],
                valid_until=state_valid_until,
                recovery=state_recovery)

        if observation_error or command_error:
            detail = "; ".join(
                value for value in (observation_error, command_error) if value)
            broker = model.broker_row(available=None, error=detail)
        elif observation is None:
            broker = model.broker_row(available=False)
        else:
            try:
                position_count = 0
                for security_id, quantity in observation["positions"].items():
                    if not str(security_id).strip():
                        raise ValueError(
                            "broker observation has a blank security id")
                    number = Decimal(str(quantity))
                    if not number.is_finite():
                        raise ValueError(
                            "broker observation has a non-finite quantity")
                    if number != 0:
                        position_count += 1
                working_orders = 0
                for raw in observation["orders"]:
                    order = _json_mapping(
                        raw, label="broker observation order")
                    state = str(order.get("state") or "").upper()
                    if not state:
                        raise ValueError(
                            "broker observation order has no state")
                    if state in _WORKING_ORDER_STATES:
                        working_orders += 1
                counts = commands["counts"]
                active = sum(counts.values())
                uncertain = sum(
                    count for state, count in counts.items()
                    if state in _UNCERTAIN_COMMAND_STATES)
                observed_at = observation['observed_at']
                if observed_at is None:
                    raise ValueError('broker observation clock is missing')
                if active and not working_orders and not uncertain:
                    clear, _ = read(conn, lambda c: _only_retired_unsent_buys(
                        c, recovery_cycle, observation, counts,
                        now=now or datetime.now(timezone.utc)),
                        STATEMENT_TIMEOUT_MS, default=False)
                    if clear:
                        active = 0
                confirmed = None
                if (recovery_cycle is not None and recovery_cycle.get('state') in {'WAITING_OPEN', 'EXECUTING'}
                        and recovery_cycle.get('plan_id') and recovery_cycle.get('execute_at')
                        and not (working_orders or active or uncertain)
                        and observation['completeness'] == 'COMPLETE'
                        and observation['runtime_state'] == 'RUNNING'):
                    from sentinel.execution import opening_display
                    confirmed, _ = read(conn,
                        lambda c: opening_display.observed_at(
                            c, cycle_id=recovery_cycle['cycle_id'], plan_id=recovery_cycle['plan_id'],
                            broker=_selected_trading_endpoint().broker_namespace,
                            reconciliation=observation.get('sequence')),
                        STATEMENT_TIMEOUT_MS, default=None)
                journal_observed_at = observed_at
                if confirmed is not None and confirmed > observed_at:
                    observed_at = confirmed
                broker_valid_until = _runtime_valid_until(
                    recovery_cycle, observed_at, broker_fact=True)
                if working_orders or active or uncertain:
                    broker_valid_until = min(broker_valid_until,
                        observed_at+timedelta(minutes=10))
                broker = model.broker_row(
                    available=True, positions=position_count,
                    completeness=observation["completeness"],
                    runtime_state=observation["runtime_state"],
                    working_orders=working_orders, active_commands=active,
                    uncertain_commands=uncertain,
                    command_counts=counts,
                    command_as_of=commands["updated_at"],
                    as_of=observed_at,
                    recovery=broker_recovery,
                    valid_until=broker_valid_until)
                if observed_at != journal_observed_at:
                    broker = replace(broker, detail=broker.detail
                        + ' · native positions and working orders independently refreshed before open')
                if (trading_row is not None and observation['completeness']=='INCONSISTENT'
                        and recovery_cycle and recovery_cycle.get('observation_callback')
                        and recovery_cycle.get('cycle_id') == trading_row.trading_run.intent.cycle_id
                        and not uncertain):
                    first, first_error = read(conn,
                        lambda c: _first_inconsistent_observation(c, cycle_id=recovery_cycle['cycle_id']),
                        STATEMENT_TIMEOUT_MS, default=None)
                    if first_error:
                        raise ValueError('first moving observation is unreadable')
                    from sentinel.panel.run_progress import moving_snapshot_recovery
                    wait = moving_snapshot_recovery(run=trading_row.trading_run,
                        observation=observation, callback=recovery_cycle['observation_callback'],
                        first_inconsistent=first, now=now or datetime.now(timezone.utc),
                        failure_code=recovery_cycle.get('failure_code'))
                    if wait is not None:
                        broker = replace(broker, status=model.WARN, recovery=wait,
                            valid_until=wait.deadline,
                            detail=broker.detail+' · Reconciling fills; broker snapshot is not yet verified')
            except Exception as exc:                         # noqa: BLE001
                observation_error = _short(exc)
                broker = model.broker_row(
                    available=None, error=observation_error,
                    as_of=observation.get("observed_at"))

        errors = [
            f"runtime {name}: {error}"
            for name, error in (
                ("state", state_error), ("plan", plan_error),
                ("rollout", rollout_error),
                ("observation", observation_error),
                ("commands", command_error))
            if error
        ]
        if not observation_error and not command_error and recovery_cycle is not None:
            fact = _clean_idle_candidate(recovery_cycle, trading_row, broker, commands,
                                        now=now or datetime.now(timezone.utc))
            if fact is None:
                fact = _execution_progress_fact(recovery_cycle, trading_row, broker,
                                                now=now or datetime.now(timezone.utc))
            if fact is not None:
                broker = replace(broker, operational_fact=fact)
        if trading_error:
            errors.append('current trading run: '+trading_error)
            trading_row = model.Row('trading_run','Today’s paper trading','UNAVAILABLE',
                                    model.UNKNOWN, detail=trading_error)
        if completed_error:
            errors.append('recorded completed trading run: '+completed_error)
            completed_row = model.Row('completed_trading_run','Today’s recorded completed run',
                'UNAVAILABLE',model.UNKNOWN,detail=completed_error)
        broker_namespace = _selected_trading_endpoint().broker_namespace
        live = broker_namespace == 'alpaca-live'
        if not live and os.environ.get('SENTINEL_REVIEWED_DEPLOYMENT_MODE') not in {'dual','paper'}:
            return [exposure, book, terminals, broker], errors
        from sentinel.panel import saved_plan
        from sentinel.panel.intent_memo import read as dated_intent
        preview, preview_error = read(conn, lambda c: saved_plan.read(
            c, authority_loader=dated_intent, expected_broker=broker_namespace),
            STATEMENT_TIMEOUT_MS, default=None)
        adopting = None
        if (preview is None and not preview_error and recovery_cycle
                and recovery_cycle.get('state') in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING'}
                and not recovery_cycle.get('plan_id')):
            adopting, preview_error = read(conn, lambda c: _saved_plan_adoption(c, recovery_cycle['cycle_id']),
                STATEMENT_TIMEOUT_MS, default=None)
        if preview_error:
            plan_row = model.Row('paper_plan','Next paper plan','UNAVAILABLE',model.UNKNOWN,detail=preview_error)
        elif adopting is not None:
            plan_row = model.Row('paper_plan', 'Next paper plan', model.AWAITING_PLAN_ADOPTION, model.PENDING,
                detail='The saved plan matches this cycle. Verification for scheduled execution is pending.',
                as_of=_utc(adopting[0]), valid_until=_utc(adopting[1]))
        elif preview is None:
            plan_row = _pending_next_plan(trading_row or completed_row, now=now or datetime.now(timezone.utc))
        else:
            plan_row = model.Row('paper_plan','Next paper plan',
                (f'{preview.effective_session} · changes unavailable' if any(leg.action == 'UNAVAILABLE' for leg in preview.legs)
                 else f'{preview.effective_session} · {preview.buys} '
                      f'{"buy" if preview.buys == 1 else "buys"} · {preview.sells} '
                      f'{"sell" if preview.sells == 1 else "sells"}'),model.OK,
                detail='Saved plan; proposed changes use the dated recorded Alpaca observation. '
                       'Fresh account, funding, corporate-action and execution checks can restrict saved targets. '
                       'No orders are submitted by this view.',
                as_of=_utc(preview.created_at),valid_until=_utc(preview.execute_at),paper_plan=preview)
            outcomes, outcome_error = read(conn,
                lambda c: _previous_buy_outcomes(c, preview=preview),
                STATEMENT_TIMEOUT_MS, default=[])
            if outcome_error:
                # A supplementary projection cannot replace the saved plan;
                # unreadable outcome provenance remains visible to operators.
                errors.append('previous broker order outcomes: '+outcome_error)
            else:
                plan_row = replace(plan_row, order_outcomes=outcomes)
        sampled = now or datetime.now(timezone.utc)
        if live:
            plan_row = replace(plan_row, label='Next live plan')
        trading_row = _opening_cutoff_current_status(trading_row, plan_row, recovery_cycle, now=sampled)
        completed_row = _opening_cutoff_current_status(completed_row, plan_row, recovery_cycle, now=sampled)
        return [exposure, book, terminals, broker, plan_row,
                *([trading_row] if trading_row else []),
                *([completed_row] if completed_row else [])], errors
    except Exception as exc:                                 # noqa: BLE001
        detail = _short(exc)
        return ([
            model.exposure_row(
                exposure=None, controller_active=None, error=detail),
            model.book_row(available=None, error=detail),
            model.terminals_row(error=detail),
            model.broker_row(available=None, error=detail),
        ], [f"runtime database: {detail}"])
    finally:
        if conn is not None and frame is None:
            try:
                conn.close()
            except Exception:                                # noqa: BLE001
                pass


def _bounded_dual_authority_rows(database_url, *, now, include_paper=True,
                                 error_owners=None):
    del now
    from sentinel.panel.verification_monitor import monitor
    monitored = monitor.read(database_url, include_paper=include_paper,
        **({'with_error_scopes': True} if error_owners is not None else {}))
    if monitored is not None:
        if error_owners is not None:
            error_owners.update(monitored[4])
            return monitored[:4]
        return monitored
    from sentinel.panel.authority_reader import _unknown
    unknown = _unknown(include_paper,
                    'background verification monitor is not initialized; no current verification is claimed')
    if error_owners is not None:
        error_owners['GLOBAL'] = list(unknown[3])
    return unknown


def _shadow_worker_row(state_dir, database_url, *, observer=None, diagnostics=None):
    from sentinel import shadow_service_status as status, shadow_service_probe as probe
    try:
        snapshot = (probe.read(Path(state_dir), timeout=2) if observer is None
                    else observer.read(timeout=2))
        value = status.decode_probe(snapshot, database_url)
        reason = value['reason']
        running = value['state'] == 'RUNNING'
        clean_stop = (reason == 'STOPPED' and value.get('attempt_id') is None
                      and snapshot['pending'] is None and snapshot['latest_pending'] is None)
        labels = {'IDLE': 'RUNNING · WAITING FOR NEXT CHECK',
                  'ACTIVE_WORKER': 'RUNNING · CHECKING STRATEGY',
                  'CRITICAL_LATCH': 'HALTED · INTEGRITY FENCE',
                  'UNACKNOWLEDGED_WORKER': 'HALTED · INTERRUPTED WORK',
                  'STOPPED': 'STOPPED'}
        if running:
            detail = 'The publisher is running. Portfolio verification is a separate check.'
        elif clean_stop:
            detail = 'The publisher stopped cleanly. Strategy updates resume when the worker is running.'
        elif reason == 'CRITICAL_LATCH':
            detail = 'An integrity check fenced the publisher. Review the recorded failure before restarting it.'
        else:
            detail = 'A worker attempt is unaccounted for. Verify the retained state before restarting the publisher.'
        return model.Row('shadow_worker', 'Strategy worker', labels[reason],
            model.OK if running else model.FAIL,
            detail,
            as_of=value.get('observed_at'), freshness=timedelta(seconds=status.MAX_AGE_SECONDS),
            operational_fact=(model.OperationalFact(kind='SHADOW_WORKER', state='ACTIVE_WORKER')
                              if running and reason == 'ACTIVE_WORKER'
                              else model.OperationalFact(kind='SHADOW_WORKER', state='STOPPED')
                              if clean_stop else None),
            required_current=True, valid_until=(min(value['observed_at']+timedelta(
                seconds=status.MAX_AGE_SECONDS), value['worker_deadline'])
                if value.get('worker_deadline') is not None else
                value['observed_at']+timedelta(seconds=status.MAX_AGE_SECONDS)
                if value.get('observed_at') is not None else None))
    except status.WorkerStatusNotReported:
        return model.Row('shadow_worker', 'Strategy worker', 'STATUS NOT REPORTED',
            model.UNKNOWN, 'The strategy worker has not reported its status.', required_current=True,
            operational_fact=model.OperationalFact(kind='SHADOW_WORKER', state='NOT_REPORTED'))
    except Exception as exc:
        stage = getattr(exc, 'probe_stage', None)
        if (isinstance(exc, TimeoutError) and isinstance(stage, str) and stage in {
                'ADMISSION', 'LAUNCH', 'SEND', 'RECEIVE', 'DECODE', 'REAP'}
                and diagnostics is not None):
            diagnostics['worker_observation_failure'] = {
                'schema': 'sentinel.worker-observation-failure/1',
                'code': 'TIMEOUT', 'stage': stage}
        return model.Row('shadow_worker', 'Strategy worker', 'WORKER STATUS UNREADABLE',
            model.UNKNOWN, 'No current worker-liveness proof: '+(
                'TimeoutError' if isinstance(exc, TimeoutError) else type(exc).__name__),
            required_current=True)


def trading_environment_row(base_url: str) -> model.Row:
    """Display URL selection without asserting account or execution authority."""
    from sentinel.trading_environment import TradingEndpoint, TradingEnvironment
    try:
        endpoint = TradingEndpoint.parse(base_url)
    except ValueError:
        return model.Row('trading_environment', 'Selected trading environment',
                         'UNCONFIGURED', model.UNKNOWN,
                         'Alpaca trading URL is invalid; execution must refuse')
    live = endpoint.environment is TradingEnvironment.LIVE
    return model.Row('trading_environment', 'Selected trading environment',
                     'LIVE · real money' if live else 'PAPER · simulation',
                     model.OK, endpoint.base_url +
                     ' · URL selection alone does not authorize trading')


def _project_missed_open_idle(
        rows: list[model.Row], *, now: datetime,
        source_errors: list[str]) -> list[model.Row]:
    """Show one signed, proved missed open as history, never a live halt.

    The financial observer proved either no send or a BUY-only cutoff and the
    current worker owns the next decision. Other current rows must agree.
    """
    if source_errors or len({row.key for row in rows}) != len(rows):
        return rows
    by_key = {row.key: row for row in rows}
    paper, cycle, broker = (by_key.get(key) for key in (
        'paper_reconciliation', 'automation_cycle', 'broker'))
    partial = paper is not None and paper.paper_alignment == 'MISSED_OPEN_BUY_ONLY'
    run = by_key.get('trading_run')
    paper_opening = (paper.operational_fact.opening if partial
                     and paper.operational_fact is not None else None)
    run_opening = (run.operational_fact.opening if partial and run is not None
                   and run.operational_fact is not None else None)
    planned = (sum(order.state == 'PLANNED' for order in run.trading_run.orders)
               if partial and run is not None and run.trading_run is not None else 0)
    partial_run_valid = bool(partial and run is not None and run.status == model.FAIL
        and run.has_opening_cutoff(now) and run.as_of == paper.as_of
        and paper.operational_fact is not None
        and paper.operational_fact.kind == 'PAPER_VERIFICATION'
        and paper.operational_fact.state == 'AWAITING_NEXT_DECISION'
        and paper_opening is not None and run_opening is not None
        and (paper_opening.cycle_id, paper_opening.plan_id, paper_opening.observation_id)
            == (run_opening.cycle_id, run_opening.plan_id, run_opening.observation_id)
        and all(delta.side == 'BUY' for delta in run.trading_run.unsent_at_cutoff.values())
        and run.trading_run.required_sales_filled())
    if (paper is None or paper.paper_alignment not in {
                'MISSED_OPEN_UNATTENDED', 'MISSED_OPEN_BUY_ONLY'}
            or paper.effective_status(now) != model.WARN
            or paper.recovery is None or paper.next_eligible_decision_at is None
            or cycle is None or cycle.status != model.FAIL
            or cycle.operational_fact is None
            or cycle.operational_fact.kind != 'AUTOMATION_CYCLE'
            or cycle.operational_fact.state != 'SUPERSEDED'
            or cycle.as_of != paper.as_of
            or broker is None or broker.status != model.OK
            or broker.recovery is not None or broker.as_of is None
            or broker.is_future(now)
             or broker.broker_working_orders != 0
             or broker.broker_active_commands != (planned if partial else 0)
             or broker.broker_uncertain_commands != 0
            or any((row := by_key.get(key)) is None
                   or row.effective_status(now) != model.OK
                   for key in ('automation', 'automation_leader',
                               'authority', 'alpaca_account'))
             or (not partial and run is not None
                 and run.status not in {model.PENDING, model.OK})
             or partial and not partial_run_valid):
        return rows
    steps = [by_key.get(key) for key in (
        ('automation_step_transport', 'automation_step_reconcile', 'automation_step_complete')
        if partial else ('automation_step_open', 'automation_step_complete'))]
    if partial:
        if any(step is None for step in steps):
            return rows
        steps = [step for step in steps if step is not None and step.status == model.FAIL]
        if not steps or not any(step.key == 'automation_step_complete' for step in steps):
            return rows
    if any(row is None or row.status != model.FAIL
           or (row.as_of != cycle.as_of if not partial else row.as_of is None
               or row.as_of > cycle.as_of)
           or row.operational_fact is None
           or row.operational_fact.kind != 'AUTOMATION_CYCLE'
           or row.operational_fact.state != 'SUPERSEDED'
           for row in steps):
        return rows
    replacements = {
        row.key: replace(row, status=model.WARN, recovery=paper.recovery,
                         valid_until=paper.valid_until,
                         detail=row.detail + ' · missed old opening; current worker owns next decision')
        for row in (cycle, *steps)
    }
    if partial:
        replacements['trading_run'] = replace(
            run, status=model.WARN, recovery=paper.recovery,
            detail=run.detail + ' · required sales filled; unsent purchases missed the window')
    if broker.is_stale(now):
        replacements['broker'] = replace(
            broker, status=model.WARN,
            recovery=model.RecoveryEvidence(
                phase='BROKER_NEXT_PREFLIGHT', automatic=True,
                next_attempt_at=paper.recovery.next_attempt_at,
                deadline=paper.recovery.deadline),
            detail=broker.detail + ' · full snapshot is dated; next owned pre-open check must refresh it before any order')
    return [replacements.get(row.key, row) for row in rows]


def _display_database_rows(database_url, *, now, fixed_now, frame=None):
    opts = {'frame': frame} if frame is not None else {}
    runtime = _runtime_rows(database_url, **opts)
    automation = _automation_rows(database_url, **opts)
    operator = _operator_evidence_rows(database_url, now=now, **opts,
        **({'observation_clock': lambda: datetime.now(timezone.utc)} if fixed_now is None else {}))
    return runtime, automation, operator


def build_panel(*, state_dir: Path, database_url: str,
                now: Optional[datetime] = None, shadow_observer=None,
                coherent_display=False) -> model.Panel:
    """Assemble the whole page.

    Runtime rows project only durable PostgreSQL facts. Their absence is named;
    a malformed or unreadable fact becomes UNKNOWN rather than falling back to
    the deployment-stage placeholders this panel used before item E landed.
    """
    fixed_now = now
    now = now or datetime.now(timezone.utc)
    errors: list[str] = []
    financial_error_owners = {}
    from sentinel import local_paper
    try:
        local_mode = local_paper.enabled()
    except (RuntimeError, ValueError):
        local_mode = False  # Existing runtime/account error rows remain visible.

    mode = os.environ.get(
        "SENTINEL_REVIEWED_DEPLOYMENT_MODE", "").strip().lower()
    if mode in {"dual", "shadow"}:
        financial_rows, trial_details, trial_history, financial_errs = (
            _bounded_dual_authority_rows(database_url, now=now,
                error_owners=financial_error_owners) if mode == "dual" else
            _bounded_dual_authority_rows(database_url, now=now, include_paper=False,
                error_owners=financial_error_owners))
    elif local_mode and not mode:
        financial_rows = [model.Row('financial_activation', 'PAPER financial activation',
            'ACTIVATION PENDING', model.PENDING, required_current=True,
            detail='The deployment has not selected a reviewed financial mode.')]
        trial_details, trial_history, financial_errs = {}, [], []
    else:
        financial_rows, trial_details, trial_history, financial_errs = (
            _trial_rows(database_url, now=now))
    errors.extend(financial_errs)

    own = _ownership(Path(state_dir), database_url)
    if own.status is model.UNKNOWN:
        errors.append("ownership binding")
    worker_diagnostics = {}
    worker = (_shadow_worker_row(state_dir, database_url, observer=shadow_observer,
                                diagnostics=worker_diagnostics)
              if mode in {'dual', 'shadow'} else None)
    feed_rows, feed_errs = _feed_rows(database_url, fixed_now)
    errors.extend(feed_errs)
    # Reviewed dual mode changes performance authority, not visibility into
    # the execution membrane. Durable runtime rows are always projected.
    if coherent_display and database_url:
        from sentinel.panel.display_read_frame import own as own_read_frame
        with own_read_frame(_display_connect(database_url), timeout_ms=STATEMENT_TIMEOUT_MS,
                            error_text=_short) as frame:
            runtime, automation, operator = _display_database_rows(
                database_url, now=now, fixed_now=fixed_now, frame=frame)
    else:
        runtime, automation, operator = _display_database_rows(
            database_url, now=now, fixed_now=fixed_now)
    runtime_rows, runtime_errs = runtime
    errors.extend(runtime_errs)
    automation_rows, automation_errs = automation
    errors.extend(automation_errs)
    if (local_mode and not mode and any(row.key == 'authority' and row.operational_fact is not None
            and row.operational_fact.state == 'ACTIVATION_VERDICT_WITHDRAWN' for row in automation_rows)):
        financial_rows = [replace(financial_rows[0], value='DISABLED · KILL ENGAGED',
            detail='The installed PAPER runtime has withdrawn its financial verdict. '
                   'Automation is disabled with the kill switch engaged.')]
    operator_rows, operator_errs = operator
    errors.extend(operator_errs)

    rows = [
        trading_environment_row(os.environ.get('ALPACA_BASE_URL',
                                               'https://paper-api.alpaca.markets')),
        *financial_rows,
        *([worker] if worker is not None else []),
        own,
        automation_rows[0],
        *operator_rows,
        automation_rows[1],
        *runtime_rows[:1],
        *feed_rows,
        *runtime_rows[1:],
        *automation_rows[2:],
    ]
    completed_at = fixed_now or datetime.now(timezone.utc)
    rows = _project_missed_open_idle(rows, now=completed_at, source_errors=errors)
    return model.Panel(rows=[_utc_row(row) for row in rows], now=completed_at,
                       source_errors=errors, financial_source_errors=financial_error_owners,
                       trial_details={**trial_details, **worker_diagnostics},
                       trial_history=trial_history,
                       local_paper_mode=local_mode)


__all__ = ["DEFAULT_SLOTS", "build_panel"]
