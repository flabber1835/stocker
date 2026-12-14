"""One append-only history of offline Sentinel decisions per planning database."""

from datetime import date
from hashlib import sha256

from pydantic import BaseModel, ConfigDict

from . import sentinel_replay
from .execution import PAPER_ACCOUNT, PAPER_INITIALIZED_SQL
from .planning import PlanningRefused, closing_calendar
from .postgres import ACCOUNT_LOCK, read_committed_transaction
from .sentinel_replay import Decision, Observation

TABLE = "stocker_rebuild.sentinel_checkpoints"
# Bump for changes to controller rules, calendar semantics or checkpoint encoding.
VERSION = "compact-champion-owned55-xnys-v1"


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    version: str
    observation: Observation
    decision: Decision


def initialize(connection) -> None:
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            session date PRIMARY KEY,
            checkpoint_id text UNIQUE NOT NULL,
            previous_id text UNIQUE NULLS NOT DISTINCT REFERENCES {TABLE} (checkpoint_id),
            payload bytea NOT NULL
        )
    """)


def _identity(previous_id: str | None, payload: bytes) -> str:
    return sha256((previous_id or "").encode() + b"\0" + payload).hexdigest()


def _restore(session: date, key: str, previous_id: str | None, payload: bytes) -> _Record:
    try:
        if _identity(previous_id, payload) != key:
            raise ValueError("Checkpoint digest mismatch")
        saved = _Record.model_validate_json(payload)
        if (saved.version != VERSION or saved.observation.session != session
                or saved.decision.checkpoint.session != session
                or saved.model_dump_json().encode() != payload):
            raise ValueError("Incompatible checkpoint")
        return saved
    except ValueError as error:
        raise PlanningRefused("SENTINEL_CHECKPOINT_INVALID", "Cannot restore this Sentinel close") from error


def replay_close(connection, observation: Observation | dict, *, previous_id: str | None) -> tuple[str, Decision]:
    """Persist one close, or return its original result. Only an explicit None starts a history."""
    # Pydantic trusts existing instances, including unvalidated model_copy updates.
    # Check the actual fields once before computing or comparing any decision.
    fields = vars(observation) if isinstance(observation, Observation) else observation
    observation = Observation.model_validate(fields)
    with read_committed_transaction(connection):
        # The same writer lock also protects journal mode changes in init-paper-db.
        _, initialized, fixed_snapshot = connection.execute(f"""
            SELECT pg_advisory_xact_lock(%s, %s), to_regclass('{TABLE}') IS NOT NULL,
                   current_setting('transaction_isolation') IN ('repeatable read', 'serializable')
        """, ACCOUNT_LOCK).fetchone()
        # An outer transaction can pin a snapshot from before the lock was granted.
        if fixed_snapshot:
            raise PlanningRefused("SENTINEL_FRESH_TRANSACTION_REQUIRED", "Retry in a fresh transaction")
        if not initialized or connection.execute(f"""
            SELECT {PAPER_INITIALIZED_SQL} OR EXISTS (SELECT 1 FROM {PAPER_ACCOUNT})
        """).fetchone()[0]:
            raise PlanningRefused("SENTINEL_OFFLINE_REQUIRED", "Use an offline journal initialized with init-db")

        # Read just the requested close on retry, otherwise the latest checkpoint.
        row = connection.execute(f"""
            SELECT session, checkpoint_id, previous_id, payload FROM {TABLE}
            WHERE session = COALESCE(
                (SELECT session FROM {TABLE} WHERE session = %s),
                (SELECT max(session) FROM {TABLE})
            )
        """, (observation.session,)).fetchone()
        key = prior = None
        if row:
            session, key, parent, payload = row
            if session > observation.session:
                raise PlanningRefused("SENTINEL_CLOSE_CONFLICT", "Cannot insert an earlier close")
            saved = _restore(session, key, parent, payload)
            if session == observation.session:
                if previous_id != parent or observation != saved.observation:
                    raise PlanningRefused("SENTINEL_CLOSE_CONFLICT", "A different close is already saved")
                return key, saved.decision
            prior = saved.decision.checkpoint

        if previous_id != key:
            raise PlanningRefused("SENTINEL_PREDECESSOR_MISMATCH", "Expected the last saved Sentinel checkpoint")
        decision = sentinel_replay.advance(closing_calendar(observation.session), prior, observation)
        record = _Record(version=VERSION, observation=observation, decision=decision)
        payload = record.model_dump_json().encode()
        key = _identity(previous_id, payload)
        connection.execute(f"""
            INSERT INTO {TABLE} (session, checkpoint_id, previous_id, payload) VALUES (%s, %s, %s, %s)
        """, (observation.session, key, previous_id, payload))
        return key, decision
