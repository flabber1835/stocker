"""Acquire and publish the completed Alpaca close at most once per session."""

from datetime import date, datetime, timezone
import json

from pydantic import ValidationError

from .alpaca_data import MarketData, SIP_DELAY
from .paper_orders import valid_paper_symbol
from .planning import (
    ALPACA_CLOSE_SOURCE, CloseInput, PlanningRefused, PriorState, adjacent_target, closing_calendar, require_settled,
)
from .postgres import TABLE, block, lock_close_session, publish_close, read_committed_transaction, request_id, session_conflict, unique_keys


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def run_alpaca_close(connection, session: date, raw_prior: bytes) -> dict:
    with read_committed_transaction(connection):
        try:
            prior = PriorState.model_validate(json.loads(raw_prior, object_pairs_hook=unique_keys))
        except (ValueError, RecursionError):
            key = request_id(session.isoformat().encode() + b"\0" + raw_prior, namespace=b"alpaca-invalid-prior\0")
            return block(connection, key, "INVALID_PRIOR_STATE", "Read a settled prior state in the closing snapshot format")

        state = prior.model_dump(mode="json")
        selection = canonical({"session": session.isoformat(), "prior": state})
        try:
            require_settled(prior)
            calendar = closing_calendar(session)
            target = adjacent_target(calendar, session, prior.session)
            close_time = calendar.session_close(session.isoformat()).to_pydatetime()
            if utcnow() < close_time + SIP_DELAY:
                raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")
            if not all(valid_paper_symbol(symbol) for symbol in prior.positions):
                raise PlanningRefused("ALPACA_SYMBOL_INVALID", "Use literal Alpaca equity symbols in the starting state")

            lock_close_session(connection, target)
            published = connection.execute(
                f"SELECT frozen_input, result FROM {TABLE} WHERE target_session = %s", (target,),
            ).fetchone()
            if published is not None:
                frozen, result = published
                if frozen["snapshot"]["source"] == ALPACA_CLOSE_SOURCE and frozen["prior"] == state:
                    return result
                key = request_id(selection, namespace=b"alpaca-close-conflict\0")
                return session_conflict(connection, key, target)

            symbols = ",".join(sorted(prior.positions))
            market = MarketData()
            market.check_actions(symbols, prior.session, session)
            raw = market.closes(symbols, session, "raw", close_time=close_time)
            signal = market.closes(symbols, session, "split", close_time=close_time)
            if raw != signal:
                raise PlanningRefused("ALPACA_SPLIT_BASIS_UNSUPPORTED", "Raw and split-adjusted closing marks disagree")
            payload = {
                "schema": "stocker.offline-close/1",
                "prior": state,
                "snapshot": {
                    "session": session.isoformat(), "source": ALPACA_CLOSE_SOURCE, "corporate_actions": [],
                    "closes": {symbol: {"raw": str(raw[symbol]), "signal": str(signal[symbol])} for symbol in raw},
                },
            }
            inputs = CloseInput.model_validate(payload)
        except PlanningRefused as error:
            key = request_id(selection, namespace=f"alpaca-close-blocked:{error.reason}\0".encode())
            return block(connection, key, error.reason, str(error))
        except ValidationError:
            key = request_id(selection, namespace=b"alpaca-invalid-close\0")
            return block(connection, key, "ALPACA_DATA_INVALID_RESPONSE", "Closing marks must fit the frozen snapshot format")

        key = request_id(canonical(payload), namespace=b"alpaca-close-capture\0")
        return publish_close(connection, key, inputs, payload, target)
