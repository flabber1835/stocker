"""One append-only history of offline Sentinel decisions per planning database."""

from dataclasses import dataclass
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


@dataclass(frozen=True)
class ShadowContext:
    previous: date
    next_open: date
    prior_peak: float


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


def lock_offline(connection) -> None:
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


def replay_close(connection, observation: Observation | dict, *, previous_id: str | None) -> tuple[str, Decision]:
    """Persist one close, or return its original result. Only an explicit None starts a history."""
    # Pydantic trusts existing instances, including unvalidated model_copy updates.
    # Check the actual fields once before computing or comparing any decision.
    fields = vars(observation) if isinstance(observation, Observation) else observation
    observation = Observation.model_validate(fields)
    with read_committed_transaction(connection):
        lock_offline(connection)
        return replay_locked(connection, observation, previous_id=previous_id)


def _check_prior(saved: _Record, shadow: ShadowContext, session: date) -> None:
    if saved.observation.session != shadow.previous or saved.decision.next_open != session:
        raise PlanningRefused("SESSION_GAP", "Sentinel and the starting shadow book must end on the same close")
    try:
        drawdown = sentinel_replay.research_drawdown(saved.observation.shadow_nav, shadow.prior_peak)
    except ValueError as exc:
        raise PlanningRefused("SENTINEL_PEAK_MISMATCH", "Invalid starting peak") from exc
    recorded = saved.observation.shadow_drawdown
    if abs(drawdown - recorded) > 1e-15 or any(
            (drawdown <= limit) != (recorded <= limit) for limit in sentinel_replay.DRAWDOWN_LIMITS):
        raise PlanningRefused("SENTINEL_PEAK_MISMATCH", "The starting peak conflicts with the prior close")


def replay_locked(connection, observation: Observation, *, previous_id: str | None,
                  shadow: ShadowContext | None = None) -> tuple[str, Decision]:
    """Advance within a transaction holding the offline journal lock."""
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
            if shadow and saved.decision.next_open != shadow.next_open:
                raise PlanningRefused("SENTINEL_CHECKPOINT_INVALID", "The checkpoint targets a different open")
            if shadow and parent is not None:
                # A standalone replay has no shadow book against which to check its starting peak.
                previous = connection.execute(f"""
                    SELECT session, checkpoint_id, previous_id, payload FROM {TABLE} WHERE checkpoint_id = %s
                """, (parent,)).fetchone()
                if previous is None:
                    raise PlanningRefused("SENTINEL_CHECKPOINT_INVALID", "The preceding checkpoint is missing")
                _check_prior(_restore(*previous), shadow, observation.session)
            return key, saved.decision
        prior = saved.decision.checkpoint

    if previous_id != key:
        raise PlanningRefused("SENTINEL_PREDECESSOR_MISMATCH", "Expected the last saved Sentinel checkpoint")
    if shadow is None:
        decision = sentinel_replay.advance(closing_calendar(observation.session), prior, observation)
    else:
        if prior:
            _check_prior(saved, shadow, observation.session)
        decision = sentinel_replay.advance_verified(prior, observation, shadow.next_open)
    record = _Record(version=VERSION, observation=observation, decision=decision)
    payload = record.model_dump_json().encode()
    key = _identity(previous_id, payload)
    connection.execute(f"""
        INSERT INTO {TABLE} (session, checkpoint_id, previous_id, payload) VALUES (%s, %s, %s, %s)
    """, (observation.session, key, previous_id, payload))
    return key, decision
