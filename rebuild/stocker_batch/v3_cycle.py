"""One frozen V3 close with Sentinel, confined to the offline journal."""

import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from . import postgres, rc1_signals, sentinel_checkpoints as journal, sentinel_planning, v3_open, wealth_v3
from .planning import Contract, PlanningRefused, closing_calendar, decimal_text
from .sentinel_replay import Observation
from .v3_entries import Amount

VERSION = "v3-cycle-1"


class Close(Contract):
    source: Literal["synthetic", "historical"]
    action_account: UUID | None = None
    market: wealth_v3.Market
    signals: sentinel_planning.DatedSignals | rc1_signals.Start | rc1_signals.Window

    @model_validator(mode="after")
    def check_session(self):
        if not isinstance(self.signals, sentinel_planning.DatedSignals):
            if self.source != "historical" or isinstance(self, Seed) != isinstance(self.signals, rc1_signals.Start):
                raise ValueError("native measurements require a historical start and subsequent windows")
        if self.action_account is not None and (not self.action_account.int or self.source != "historical"):
            raise ValueError("An action account requires a historical fixture")
        if self.market.session != self.signals.session or self.market.miss is not None:
            raise ValueError("Expected same-session measurements without a modeled fault")
        return self


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Seed(Close):
    prior: wealth_v3.Book
    prior_peak: Amount
    checkpoint_id: Digest | Literal["origin"]

    @model_validator(mode="after")
    def check_origin(self):
        if self.source == "historical":
            if (self.checkpoint_id != "origin" or self.prior.formation_started or self.prior.initialized
                    or self.prior.cash != self.prior_peak):
                raise ValueError("Historical replay requires an unused cash book at its starting peak")
        elif self.checkpoint_id == "origin":
            raise ValueError("Synthetic replay requires a prior checkpoint")
        return self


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
        deferred = []
        state = None
        if isinstance(payload, dict) and "prior_request_id" in payload:
            close = Continuation.model_validate_json(content)
            session = close.market.session
            plan = approved(connection, session, close.prior_request_id, close.prior_digest)
            if plan.get("action_account") != (str(close.action_account) if close.action_account else None):
                raise PlanningRefused("RC1_ACCOUNT_CHANGED", "Keep the original action account")
            if close.source != plan.get("source", "synthetic"):
                raise PlanningRefused("V3_SOURCE_MISMATCH", "Keep the source of the original V3 book")
            carried = plan.get("measurement_state")
            if isinstance(close.signals, rc1_signals.Window) != (carried is not None):
                raise PlanningRefused("RC1_MEASUREMENT_MODE_CHANGED", "Keep the original measurement mode")
            if carried is not None:
                state = rc1_signals.State.model_validate(carried)
            book, deferred = v3_open.require_opening(
                connection, session, close.prior_request_id, plan, close.prior_digest, close.market.events,
                securities=close.market.securities)
            peak = Decimal(plan["shadow_peak_nav"])
            parent = plan["sentinel_checkpoint_id"]
        else:
            close = Seed.model_validate_json(content)
            book, peak, parent = close.prior, close.prior_peak, close.checkpoint_id
            if parent == "origin":
                if connection.execute(f"SELECT 1 FROM {journal.TABLE} LIMIT 1").fetchone():
                    raise PlanningRefused("V3_ALREADY_PLANNED", "Historical origin requires an empty Sentinel journal")
                parent = None

        session = close.market.session
        opening = closing_calendar(session).next_session(session.isoformat()).date()
        if isinstance(close, Continuation) or not postgres.planning_journal_empty(connection):
            if connection.execute(f"SELECT 1 FROM {postgres.TABLE} WHERE target_session = %s", (opening,)).fetchone():
                return postgres.session_conflict(connection, key, opening, frozen, None)
            if isinstance(close, Seed):
                raise PlanningRefused("V3_ALREADY_PLANNED", "Cannot replace a saved V3 bootstrap")
        return _advance(connection, key, frozen, close, book, peak, parent, opening, deferred, state)


def _advance(connection, key: str, frozen: dict, close: Close, prior: wealth_v3.Book,
             prior_peak: Amount, parent: str | None, opening: date, deferred: list,
             state: rc1_signals.State | None) -> dict:
    day = wealth_v3.advance(prior, close.market)
    session = day.book.session
    peak = max(prior_peak, day.nav)
    nav = float(day.nav)
    signals = close.signals
    if isinstance(signals, (rc1_signals.Start, rc1_signals.Window)):
        signals, state = rc1_signals.measure(day, close.market, signals, state)
    observation = Observation(**vars(signals), shadow_nav=nav, shadow_drawdown=nav / float(peak) - 1)
    checkpoint, decision = journal.replay_locked(
        connection, observation, previous_id=parent,
        shadow=journal.ShadowContext(prior.session, opening, float(prior_peak)),
    )
    plan = projection(day.book, day.nav, peak, state, checkpoint, decision)
    if close.source == "historical":
        plan["source"] = close.source
        if close.action_account:
            plan["action_account"] = str(close.action_account)
            if isinstance(close, Continuation):
                plan["action_parent"] = close.prior_request_id
            if any(lot.security_id not in close.market.securities for lot in (*day.book.holdings, *day.book.entries)):
                raise PlanningRefused("RC1_ACTION_MISMATCH", "Missing closing listing")
            plan["action_tickers"] = {
                lot.security_id: close.market.securities[lot.security_id].ticker
                for lot in (*day.book.holdings, *day.book.entries)
            }
        if deferred:
            plan["deferred"] = deferred
    return sentinel_planning.save_projection(connection, key, plan, frozen, opening, version=VERSION)


def projection(book, nav, peak, state, checkpoint, decision):
    plan = {
        "close_session": book.session.isoformat(),
        "target_session": decision.next_open.isoformat(),
        "shadow_book": book.model_dump(mode="json"),
        "shadow_nav": decimal_text(nav),
        "shadow_peak_nav": decimal_text(peak),
        "sentinel_checkpoint_id": checkpoint,
        "target_core_exposure": decimal_text(decision.target),
        "bil_weight": decimal_text(1 - decision.target),
    }
    if state is not None:
        plan["measurement_state"] = state.model_dump(mode="json")
    return plan


def _require_formation(connection, key, digest, plan):
    row = connection.execute("""
        SELECT encode(p.capture, 'hex'), p.account::text, p.seed, e.equity
        FROM stocker_rebuild.rc1_publication p
        JOIN stocker_sim.closing_equity e ON (p.session,p.request_id) = (e.session,e.plan_request_id)
        WHERE p.session=%s AND p.request_id=%s AND p.plan_digest=%s
    """, (plan["close_session"], key, digest)).fetchone()
    cash = Decimal(plan["formation"]["cash"])
    if row != (plan["formation"]["capture"], plan["action_account"], cash, cash):
        raise PlanningRefused("RC1_HANDOVER_CONFLICT", "Verify the starting publication and equity")


def approved(connection, session: date, key: str, digest: str, *, source_scales: dict[str, Decimal] | None = None) -> dict:
    stored = sentinel_planning.read_projection(connection, key, version=VERSION)
    if stored is not None:
        saved, frozen = stored
        snapshot = frozen.get("snapshot") if isinstance(frozen, dict) else None
        if (saved.get("status") == "projected" and saved["plan_digest"] == digest
                and saved["plan"]["target_session"] == session.isoformat()
                and isinstance(snapshot, str) and len(frozen) == 1 and _request_id(snapshot.encode()) == key):
            plan = saved["plan"]
            if "formation" in plan:
                _require_formation(connection, key, digest, plan)
            if source_scales and "measurement_state" in plan:
                market = json.loads(snapshot)["market"]
                for sid, scale in source_scales.items():
                    raw = market["securities"].get(sid, {}).get("raw_close")
                    signal = market["signals"].get(sid)
                    if not raw or not signal or float(Decimal(raw) * scale) != float(signal):
                        raise PlanningRefused("RC1_ACTION_MISMATCH", "Check the prior conversion price basis")
            previous = v3_open.previous_target(connection, plan)
            # The warmed book has a controller predecessor but the new account has no positions.
            changed = "formation" in plan or Decimal(plan["target_core_exposure"]) != previous
            # Execution context only. Leave the stored plan and its digest unchanged.
            return {**plan, "resize_snapshot": snapshot if changed else None, "prior_exposure": previous}
    raise PlanningRefused("V3_PROJECTION_MISMATCH", "Expected the exact V3 projection for this opening")
