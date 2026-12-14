"""One frozen V3 close with Sentinel, confined to the offline journal."""

import json
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import postgres, sentinel_checkpoints as journal, sentinel_planning, wealth_v3
from .planning import Contract, PlanningRefused, closing_calendar, decimal_text
from .sentinel_replay import Observation
from .v3_entries import Amount

VERSION = "v3-cycle-1"


class Close(Contract):
    source: Literal["synthetic"]
    market: wealth_v3.Market
    signals: sentinel_planning.DatedSignals

    @model_validator(mode="after")
    def check_session(self):
        if self.market.session != self.signals.session or self.market.miss is not None:
            raise ValueError("Expected same-session measurements without a modeled fault")
        return self


class Seed(Close):
    prior: wealth_v3.Book
    prior_peak: Amount
    checkpoint_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def _number(token: str) -> float:
    value = float(token)
    if Decimal(str(value)) != Decimal(token):
        raise ValueError("Use a decimal string to preserve precision")
    return value


def project(connection, raw: bytes) -> dict:
    """Seed a projection from a prepared book and a committed controller history."""
    content = postgres.canonical_json(json.loads(raw, object_pairs_hook=postgres.unique_keys, parse_float=_number))
    key = postgres.request_id(content, namespace=f"{VERSION}\0{journal.VERSION}\0".encode())
    frozen = {"snapshot": content.decode()}
    with postgres.read_committed_transaction(connection):
        journal.lock_offline(connection)
        saved = sentinel_planning.cached(connection, key, frozen, version=VERSION)
        if saved is not None:
            return saved
        seed = Seed.model_validate_json(content)
        if not postgres.planning_journal_empty(connection):
            raise PlanningRefused("V3_ALREADY_PLANNED", "Cannot replace a saved V3 bootstrap")
        return _advance(connection, key, frozen, seed, seed.prior, seed.prior_peak, seed.checkpoint_id)


def _advance(connection, key: str, frozen: dict, close: Close, prior: wealth_v3.Book,
             prior_peak: Amount, parent: str) -> dict:
    day = wealth_v3.advance(prior, close.market)
    session = day.book.session
    opening = closing_calendar(session).next_session(session.isoformat()).date()
    peak = max(prior_peak, day.nav)
    nav = float(day.nav)
    observation = Observation(**vars(close.signals), shadow_nav=nav, shadow_drawdown=nav / float(peak) - 1)
    checkpoint, decision = journal.replay_locked(
        connection, observation, previous_id=parent,
        shadow=journal.ShadowContext(prior.session, opening, float(prior_peak)),
    )
    plan = {
        "close_session": session.isoformat(),
        "target_session": decision.next_open.isoformat(),
        "shadow_book": day.book.model_dump(mode="json"),
        "shadow_nav": decimal_text(day.nav),
        "shadow_peak_nav": decimal_text(peak),
        "sentinel_checkpoint_id": checkpoint,
        "target_core_exposure": decimal_text(decision.target),
        "bil_weight": decimal_text(1 - decision.target),
    }
    return sentinel_planning.save_projection(connection, key, plan, frozen, opening, version=VERSION)
