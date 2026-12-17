"""Persist the outcome and its frozen input as one PostgreSQL transaction."""

from contextlib import contextmanager
from datetime import date
import hashlib
import json

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from . import disputes, paper_coordination
from .planning import CloseInput, PlanningRefused, ShadowOpening, VERSION, next_trading_session, plan_close

TABLE = "stocker_rebuild.close_runs"
REJECTED_CAPTURES = "stocker_rebuild.alpaca_rejected_captures"
ACCOUNT_LOCK = (1398033227, 1)  # One execution account per database.
CLOSE_SESSION_LOCK = 0x5354434C


def initialize(connection) -> None:
    connection.execute("CREATE SCHEMA IF NOT EXISTS stocker_rebuild")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS stocker_rebuild.close_runs (
            request_id text PRIMARY KEY,
            target_session date UNIQUE,
            frozen_input jsonb,
            result jsonb NOT NULL,
            CHECK ((target_session IS NULL) = (frozen_input IS NULL))
        )
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {REJECTED_CAPTURES} (
            selection_id text PRIMARY KEY,
            request_id text NOT NULL REFERENCES {TABLE} (request_id),
            frozen_input jsonb NOT NULL
        )
    """)
    disputes.initialize(connection)


def add_notional_size(connection, table: str) -> None:
    connection.execute(f"""
        ALTER TABLE {table}
            ALTER COLUMN shares DROP NOT NULL,
            ADD COLUMN IF NOT EXISTS notional numeric
                CHECK ((shares IS NULL) <> (notional IS NULL)
                       AND (notional IS NULL OR (notional > 0 AND notional < 'Infinity'::numeric)))
    """)


def unique_keys(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def request_id(content: bytes, *, namespace: bytes = b"") -> str:
    return hashlib.sha256(namespace + VERSION.encode() + b"\0" + content).hexdigest()


def canonical_json(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def alpaca_capture_id(payload: dict) -> str:
    return request_id(canonical_json(payload), namespace=b"alpaca-close-capture\0")


def captured_plan_matches(payload: dict, plan: dict) -> bool:
    if "plan_digest" not in payload:
        return "ranking" not in payload
    return payload["plan_digest"] == hashlib.sha256(canonical_json(plan)).hexdigest()


def load_result(connection, key: str) -> dict | None:
    row = connection.execute(
        f"SELECT result FROM {TABLE} WHERE request_id = %s", (key,),
    ).fetchone()
    return row[0] if row else None


@contextmanager
def read_committed_transaction(connection):
    starts_transaction = connection.info.transaction_status == TransactionStatus.IDLE
    with connection.transaction():
        if starts_transaction:
            # Concurrent workers can observe the winning commit without a serialization failure.
            connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        yield


def load_or_lock(connection, key: str) -> dict | None:
    stored = load_result(connection, key)
    if stored is not None:
        return stored

    # PostgreSQL releases this fingerprint lock when the result commits.
    lock_id = int.from_bytes(bytes.fromhex(key[:16]), byteorder="big", signed=True)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock_id,))
    return load_result(connection, key)


def save_result(connection, key: str, result: dict, *, target=None, payload=None) -> dict | None:
    row = connection.execute(
        f"""INSERT INTO {TABLE} (request_id, target_session, frozen_input, result)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING result""",
        (key, target, Jsonb(payload) if payload is not None else None, Jsonb(result)),
    ).fetchone()
    return row[0] if row else load_result(connection, key)


def dedicated_close(connection) -> bool:
    """A generic close must never write to the supervised PAPER journal."""
    if not disputes.paper_database(connection):
        return False
    # Protect the first write against an RC1 reservation. Once a plan or a
    # refusal exists, the journal cannot be repurposed. Do not delay disputes
    # against published plans behind a running opening's account lock.
    if not connection.execute(f"SELECT 1 FROM {TABLE} LIMIT 1").fetchone():
        connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK)
    return paper_coordination.dedicated(connection)


def block(connection, key: str, reason: str, detail: str) -> dict:
    if dedicated_close(connection):
        return {"status": "blocked", "reason": "RC1_DEDICATED_JOURNAL"}
    result = {"status": "blocked", "request_id": key, "reason": reason, "detail": detail}
    saved = save_result(connection, key, result)
    if saved is None:
        raise RuntimeError("Blocked outcome could not be recorded")
    return saved


def record_unavailable_snapshot(connection, path_key: bytes, *, missing: bool, prior_state: bool = False) -> dict:
    file_key, label, name = ("prior-state", "PRIOR_STATE", "Starting state") if prior_state else (
        "snapshot", "SNAPSHOT", "Closing snapshot",
    )
    namespace = f"{'missing' if missing else 'unreadable'}-{file_key}\0".encode()
    reason = f"{label}_{'MISSING' if missing else 'UNREADABLE'}"
    detail = f"{name} file {'is missing' if missing else 'could not be read'}"
    key = request_id(path_key, namespace=namespace)
    with read_committed_transaction(connection):
        stored = load_or_lock(connection, key)
        return stored if stored is not None else block(connection, key, reason, detail)


def session_conflict(connection, key: str, session: date, incoming: dict, coordinator_dsn: str | None) -> dict:
    plan_id, paper = connection.execute(f"""
        SELECT request_id, to_regclass('{paper_coordination.APPROVALS}') IS NOT NULL
        FROM {TABLE} WHERE target_session = %s
    """, (session,)).fetchone()
    if paper:
        if not disputes.record_paper(connection, coordinator_dsn, session, plan_id, key, incoming):
            # Leave this request retryable until its hold reaches the coordinator.
            return {"status": "blocked", "reason": "PAPER_COORDINATOR_UNAVAILABLE", "request_id": key}
    else:
        disputes.record(connection, session, plan_id, key, incoming)
    return block(connection, key, "SESSION_ALREADY_PLANNED", f"A different plan already exists for {session}")


def lock_account_for_close(connection, session: date) -> None:
    acquired, = connection.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK).fetchone()
    if acquired:
        return
    # The opening worker owns the account throughout a batch. An immutable PAPER
    # publication can only be reused or disputed. Let its dispute reach the next leg.
    published, = connection.execute(f"""
        SELECT to_regclass('{paper_coordination.APPROVALS}') IS NOT NULL AND
               EXISTS (SELECT 1 FROM {TABLE} WHERE target_session = %s)
    """, (session,)).fetchone()
    if not published:
        connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK)


def lock_close_session(connection, session) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", (CLOSE_SESSION_LOCK, session.toordinal()))


def planning_journal_empty(connection) -> bool:
    # A seed can bootstrap only once, even if another worker plans a different session.
    connection.execute(f"LOCK TABLE {TABLE} IN SHARE ROW EXCLUSIVE MODE")
    has_plan, = connection.execute(f"SELECT EXISTS (SELECT 1 FROM {TABLE} WHERE target_session IS NOT NULL)").fetchone()
    return not has_plan


def require_empty_planning_journal(connection) -> None:
    if not planning_journal_empty(connection):
        raise PlanningRefused("ALPACA_BOOTSTRAP_ALREADY_PLANNED", "Use the date-only command to continue a planning journal")


def load_rejected_capture(connection, selection_id: str) -> dict | None:
    row = connection.execute(f"""
        SELECT result FROM {REJECTED_CAPTURES} JOIN {TABLE} USING (request_id)
        WHERE selection_id = %s
    """, (selection_id,)).fetchone()
    return row[0] if row else None


def publish_close(connection, key: str | None, inputs: CloseInput, payload: dict, session, *,
                  selection_id: str | None = None, pin_plan: bool = False, opening: ShadowOpening | None = None) -> dict:
    try:
        if opening is None:
            plan = plan_close(inputs, target_session=session)
        else:
            plan = plan_close(inputs, target_session=session, opening=opening)
    except PlanningRefused as error:
        key = key or alpaca_capture_id(payload)
        result = block(connection, key, error.reason, str(error))
        if selection_id is not None:
            connection.execute(f"""
                INSERT INTO {REJECTED_CAPTURES} (selection_id, request_id, frozen_input) VALUES (%s, %s, %s)
            """, (selection_id, key, Jsonb(payload)))
        return result

    if pin_plan:
        payload = {**payload, "plan_digest": hashlib.sha256(canonical_json(plan)).hexdigest()}
    key = key or alpaca_capture_id(payload)
    result = {"status": "planned", "request_id": key, "planner_version": VERSION, "plan": plan}
    saved = save_result(connection, key, result, target=session, payload=payload)
    if saved is None:
        raise RuntimeError("Plan changed under the target session lock")
    return saved


def run_close(connection, raw: bytes, *, paper_coordinator_dsn: str | None = None) -> dict:
    with read_committed_transaction(connection):
        if dedicated_close(connection):
            return {"status": "blocked", "reason": "RC1_DEDICATED_JOURNAL"}
        try:
            payload = json.loads(raw, object_pairs_hook=unique_keys)
            content = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, RecursionError):
            key = request_id(raw)
            stored = load_or_lock(connection, key)
            return stored if stored is not None else block(
                connection, key, "INVALID_JSON", "Expected unambiguous JSON",
            )

        sentinel = isinstance(payload, dict) and payload.get("schema") == "stocker.sentinel-close/1"
        if sentinel:
            from . import sentinel_planning
            from .sentinel_checkpoints import lock_offline

            key = sentinel_planning.projection_id(content.encode())
            try:
                lock_offline(connection)
                stored = sentinel_planning.cached(connection, key, payload)
            except PlanningRefused as error:
                return {"status": "blocked", "request_id": key, "reason": error.reason}
        else:
            key = request_id(content.encode())
            stored = load_or_lock(connection, key)
        if stored is not None:
            return stored

        try:
            model = sentinel_planning.SentinelInput if sentinel else CloseInput
            inputs = model.model_validate(payload)
            if inputs.snapshot.source != "synthetic":
                return block(connection, key, "ALPACA_ACQUISITION_REQUIRED", "Capture SIP inputs with plan-alpaca-close")
            if inputs.prior_plan_id is not None or inputs.opening_prices() or inputs.opening_buy is not None:
                return block(connection, key, "AUTOMATIC_PRIOR_REQUIRED", "Only a resumed Alpaca close can bind a prior plan")
            session = next_trading_session(inputs)
        except ValidationError as error:
            detail = repr([item["loc"] for item in error.errors(include_input=False)])
            return block(connection, key, "INVALID_INPUT", f"Check fields: {detail}")
        except PlanningRefused as error:
            return block(connection, key, error.reason, str(error))

        if not sentinel:
            lock_account_for_close(connection, session)
        lock_close_session(connection, session)
        published = connection.execute(
            f"SELECT 1 FROM {TABLE} WHERE target_session = %s", (session,),
        ).fetchone()
        if published is not None:
            return session_conflict(connection, key, session, payload, paper_coordinator_dsn)

        if sentinel:
            return sentinel_planning.publish(connection, key, inputs, payload, session)
        return publish_close(connection, key, inputs, payload, session)
