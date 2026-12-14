"""One frozen V3 close with Sentinel, confined to the offline journal."""

import json
from datetime import date
from decimal import Decimal, ROUND_DOWN, localcontext
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import execution, postgres, sentinel_checkpoints as journal, sentinel_planning, wealth_v3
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


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Seed(Close):
    prior: wealth_v3.Book
    prior_peak: Amount
    checkpoint_id: Digest


class Continuation(Close):
    prior_request_id: Digest
    prior_digest: Digest


def _number(token: str) -> float:
    value = float(token)
    if Decimal(str(value)) != Decimal(token):
        raise ValueError("Use a decimal string to preserve precision")
    return value


def _request_id(content: bytes) -> str:
    return postgres.request_id(content, namespace=f"{VERSION}\0{journal.VERSION}\0".encode())


def project(connection, raw: bytes) -> dict:
    """Seed a prepared close or resume a reconciled simulation from its saved book."""
    payload = json.loads(raw, object_pairs_hook=postgres.unique_keys, parse_float=_number)
    content = postgres.canonical_json(payload)
    key = _request_id(content)
    frozen = {"snapshot": content.decode()}
    with postgres.read_committed_transaction(connection):
        journal.lock_offline(connection)
        saved = sentinel_planning.cached(connection, key, frozen, version=VERSION)
        if saved is not None:
            return saved
        if isinstance(payload, dict) and "prior_request_id" in payload:
            close = Continuation.model_validate_json(content)
            session = close.market.session
            plan = approved(connection, session, close.prior_request_id, close.prior_digest)
            book, order = admission(plan)
            symbol, dollars = next(iter(order["buys"].items()))
            execution.require_reconciled_buy(connection, session, close.prior_request_id, symbol, Decimal(dollars))
            peak = Decimal(plan["shadow_peak_nav"])
            parent = plan["sentinel_checkpoint_id"]
        else:
            close = Seed.model_validate_json(content)
            book, peak, parent = close.prior, close.prior_peak, close.checkpoint_id

        session = close.market.session
        opening = closing_calendar(session).next_session(session.isoformat()).date()
        if isinstance(close, Continuation) or not postgres.planning_journal_empty(connection):
            if connection.execute(f"SELECT 1 FROM {postgres.TABLE} WHERE target_session = %s", (opening,)).fetchone():
                return postgres.session_conflict(connection, key, opening, frozen, None)
            if isinstance(close, Seed):
                raise PlanningRefused("V3_ALREADY_PLANNED", "Cannot replace a saved V3 bootstrap")
        return _advance(connection, key, frozen, close, book, peak, parent, opening)


def _advance(connection, key: str, frozen: dict, close: Close, prior: wealth_v3.Book,
             prior_peak: Amount, parent: str, opening: date) -> dict:
    day = wealth_v3.advance(prior, close.market)
    session = day.book.session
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


def approved(connection, session: date, key: str, digest: str) -> dict:
    stored = sentinel_planning.read_projection(connection, key, version=VERSION)
    if stored is not None:
        saved, frozen = stored
        snapshot = frozen.get("snapshot") if isinstance(frozen, dict) else None
        if (saved.get("status") == "projected" and saved["plan_digest"] == digest
                and saved["plan"]["target_session"] == session.isoformat()
                and isinstance(snapshot, str) and len(frozen) == 1 and _request_id(snapshot.encode()) == key):
            return saved["plan"]
    raise PlanningRefused("V3_PROJECTION_MISMATCH", "Expected the exact V3 projection for this opening")


def admission(plan: dict) -> tuple[wealth_v3.Book, dict]:
    book = wealth_v3.Book.model_validate(plan["shadow_book"])
    exposure = Decimal(plan["target_core_exposure"])
    if (exposure not in (Decimal("0.55"), Decimal(1)) or len(book.entries) != 1
            or any(lot.exit_reason for lot in book.holdings)):
        raise PlanningRefused("V3_SINGLE_BUY_REQUIRED", "Only one positive-exposure admission is supported")
    entry, = book.entries
    with localcontext() as ctx:
        ctx.prec = 64
        notional = (entry.intended * exposure).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if notional <= 0:
        raise PlanningRefused("V3_SINGLE_BUY_REQUIRED", "The admission is below one cent")
    order = {"target_session": plan["target_session"], "exits": {}, "buys": {entry.security_id: decimal_text(notional)}}
    return book, order
