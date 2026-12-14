"""Offline projection of a marked shadow book under Sentinel's next-open decision."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import postgres, sentinel_checkpoints as journal
from .planning import CloseInput, PlanningRefused, PriorState, Session, decimal_text, mark_close
from .sentinel_replay import Measurements, Observation

VERSION = "sentinel-projection-v1"


class SentinelPrior(PriorState):
    controller_mode: Literal["sentinel"]
    checkpoint_id: Annotated[str, Field(pattern=r"^(origin|[0-9a-f]{64})$")]


class DatedSignals(Measurements):
    session: Session


class SentinelInput(CloseInput):
    schema_id: Literal["stocker.sentinel-close/1"] = Field(alias="schema")
    prior: SentinelPrior
    signals: DatedSignals

    @model_validator(mode="after")
    def same_close(self):
        if self.signals.session != self.snapshot.session:
            raise ValueError("Sentinel measurements must be for the closing session")
        return self


def projection_id(content: bytes) -> str:
    namespace = f"{VERSION}\0{journal.VERSION}\0".encode()
    return postgres.request_id(content, namespace=namespace)


def _digest(key: str, plan: dict) -> str:
    return sha256(key.encode() + postgres.canonical_json(plan)).hexdigest()


def _same_input(saved, incoming) -> bool:
    # JSONB equality accepts 0.0 for an integer and Python equality accepts False.
    # Preserve the schema's type distinctions while allowing signed float zero.
    if type(saved) is not type(incoming):
        return False
    if isinstance(saved, dict):
        return saved.keys() == incoming.keys() and all(_same_input(saved[k], v) for k, v in incoming.items())
    if isinstance(saved, list):
        return len(saved) == len(incoming) and all(_same_input(a, b) for a, b in zip(saved, incoming))
    return saved == incoming


def cached(connection, key: str, payload: dict, *, version: str = VERSION) -> dict | None:
    stored = read_projection(connection, key, version=version)
    if stored is None:
        return None
    saved, frozen = stored
    if saved.get("status") != "blocked" and not _same_input(frozen, payload):
        raise PlanningRefused("SENTINEL_PROJECTION_INVALID", "The stored projection input changed")
    return saved


def read_projection(connection, key: str, *, version: str) -> tuple[dict, dict | None] | None:
    """Verify the saved link without running the calendar, book or controller."""
    row = connection.execute(f"""
        SELECT p.target_session, p.frozen_input, p.result,
               c.session, c.checkpoint_id, c.previous_id, c.payload
        FROM {postgres.TABLE} p LEFT JOIN {journal.TABLE} c
          ON c.checkpoint_id = p.result->'plan'->>'sentinel_checkpoint_id'
        WHERE p.request_id = %s
    """, (key,)).fetchone()
    if row is None:
        return None
    target, frozen, saved, day, checkpoint_id, parent, blob = row
    if target is None and isinstance(saved, dict) and saved.get("status") == "blocked":
        return saved, frozen
    plan = saved.get("plan") if isinstance(saved, dict) else None
    if (isinstance(plan, dict) and saved.get("status") == "projected" and saved.get("planner_version") == version
            and saved.get("request_id") == key
            and target and target.isoformat() == plan.get("target_session")
            and day and day.isoformat() == plan.get("close_session")
            and saved.get("plan_digest") == _digest(key, plan)
            and journal._identity(parent, blob) == checkpoint_id):
        return saved, frozen
    raise PlanningRefused("SENTINEL_PROJECTION_INVALID", "The stored projection or checkpoint changed")


def publish(connection, key: str, inputs: SentinelInput, payload: dict, session: date) -> dict:
    """The caller holds the journal and session locks through both writes."""
    try:
        marked = mark_close(inputs, target_session=session, full_risk_only=False)
        peak = max(marked.nav, inputs.prior.peak_nav)
        nav = float(marked.nav)
        observation = Observation(**vars(inputs.signals), shadow_nav=nav, shadow_drawdown=nav / float(peak) - 1)
        parent = inputs.prior.checkpoint_id
        checkpoint_id, decision = journal.replay_locked(
            connection, observation, previous_id=None if parent == "origin" else parent,
            shadow=journal.ShadowContext(inputs.prior.session, session, float(inputs.prior.peak_nav)),
        )
    except PlanningRefused as error:
        if error.reason in {"SENTINEL_PREDECESSOR_MISMATCH", "SENTINEL_CHECKPOINT_INVALID"}:
            # A missing predecessor may yet arrive. Do not cache a transient refusal.
            return {"status": "blocked", "request_id": key, "reason": error.reason}
        return postgres.block(connection, key, error.reason, str(error))
    except ValueError:
        return postgres.block(connection, key, "SENTINEL_OBSERVATION_INVALID", "Check the dated Sentinel signals")

    plan = {
        **marked.book,
        **marked.allocation(decision.target, include_entries=True),
        "shadow_peak_nav": decimal_text(peak),
        "sentinel_checkpoint_id": checkpoint_id,
        "bil_weight": decimal_text(1 - decision.target),
    }
    plan["shadow_exits"] = plan.pop("exits")
    plan["shadow_buys"] = plan.pop("buys", {})
    return save_projection(connection, key, plan, payload, session, version=VERSION)


def save_projection(connection, key: str, plan: dict, payload: dict, session: date, *, version: str) -> dict:
    result = {"status": "projected", "request_id": key, "planner_version": version,
              "plan": plan, "plan_digest": _digest(key, plan)}
    saved = postgres.save_result(connection, key, result, target=session, payload=payload)
    if saved is None:
        raise RuntimeError("Projection changed under the target session lock")
    return saved
