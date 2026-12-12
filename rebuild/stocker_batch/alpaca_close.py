"""Acquire and publish the completed Alpaca close at most once per session."""

from datetime import date, datetime, timezone
import json

from pydantic import ValidationError

from .alpaca_data import MarketData, SIP_DELAY
from .close_carry import resume_close
from .execution import ACCOUNT_LOCK, PAPER_INITIALIZED_SQL, require_close_mode
from .paper_orders import valid_paper_symbol
from .planning import (
    ALPACA_CLOSE_SOURCE, CloseInput, PlanningRefused, PriorState, adjacent_sessions, closing_calendar, require_settled,
)
from .postgres import (
    TABLE, alpaca_capture_id, block, canonical_json, load_rejected_capture, lock_close_session, publish_close, read_committed_transaction,
    request_id, require_empty_planning_journal, session_conflict, unique_keys,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_alpaca_close(
    connection, session: date, raw_prior: bytes | None = None, *, paper_coordinator_dsn: str | None = None,
) -> dict:
    with read_committed_transaction(connection):
        prior = None
        try:
            if raw_prior is not None:
                prior = PriorState.model_validate(json.loads(raw_prior, object_pairs_hook=unique_keys))
        except (ValueError, RecursionError):
            key = request_id(session.isoformat().encode() + b"\0" + raw_prior, namespace=b"alpaca-invalid-prior\0")
            return block(connection, key, "INVALID_PRIOR_STATE", "Read a settled prior state in the closing snapshot format")

        state = prior.model_dump(mode="json") if prior is not None else None
        selection = canonical_json({"session": session.isoformat(), "prior": state})
        try:
            if prior is not None:
                require_settled(prior)
            calendar = closing_calendar(session)
            previous, target = adjacent_sessions(calendar, session, prior.session if prior is not None else None)
            close_time = calendar.session_close(session.isoformat()).to_pydatetime()
            if utcnow() < close_time + SIP_DELAY:
                raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")

            lock_close_session(connection, target)
            prior_plan_id = None
            opening_symbols = ()
            if prior is None:
                prior_plan_id, prior, opening_symbols = resume_close(
                    connection, session, previous, paper_coordinator_dsn=paper_coordinator_dsn,
                )
                state = prior.model_dump(mode="json")
                selected = {"session": session.isoformat(), "prior": state, "prior_plan_id": prior_plan_id}
                if len(opening_symbols) == 1:
                    selected["opening_exit"] = opening_symbols[0]
                elif opening_symbols:
                    selected["opening_exits"] = opening_symbols
                selection = canonical_json(selected)
            else:
                connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", ACCOUNT_LOCK)
                paper_initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
                require_close_mode(paper_initialized, paper=paper_coordinator_dsn is not None)
            if not all(valid_paper_symbol(symbol) for symbol in prior.positions):
                raise PlanningRefused("ALPACA_SYMBOL_INVALID", "Use literal Alpaca equity symbols in the starting state")

            published = connection.execute(
                f"SELECT request_id, frozen_input, result FROM {TABLE} WHERE target_session = %s", (target,),
            ).fetchone()
            if published is not None:
                capture_id, frozen, result = published
                first_exit = (frozen.get("opening_exit") or {}).get("security_id")
                saved_symbols = (first_exit,) if first_exit is not None else tuple(sorted(frozen.get("opening_exits") or {}))
                if (frozen["snapshot"]["source"] == ALPACA_CLOSE_SOURCE and frozen["prior"] == state
                        and frozen.get("prior_plan_id") == prior_plan_id
                        and saved_symbols == opening_symbols):
                    if alpaca_capture_id(frozen) != capture_id:
                        raise PlanningRefused("CLOSE_FINGERPRINT_MISMATCH", "The frozen input differs from the published capture ID")
                    return result
                key = request_id(selection, namespace=b"alpaca-close-conflict\0")
                return session_conflict(connection, key, target)

            selection_id = request_id(selection, namespace=b"alpaca-close-selection\0")
            rejected = load_rejected_capture(connection, selection_id)
            if rejected is not None:
                return rejected
            if prior_plan_id is None:
                require_empty_planning_journal(connection)

            symbols = ",".join(sorted(prior.positions))
            market = MarketData()
            market.check_actions(symbols, prior.session, session)
            raw, opening_prices = market.session_prices(
                symbols, session, "raw", close_time=close_time, opening_symbols=opening_symbols,
            )
            signal, _ = market.session_prices(symbols, session, "split", close_time=close_time)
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
            if prior_plan_id is not None:
                payload["prior_plan_id"] = prior_plan_id
            if len(opening_symbols) == 1:
                symbol = opening_symbols[0]
                payload["opening_exit"] = {"security_id": symbol, "raw_open": str(opening_prices[symbol])}
            elif opening_symbols:
                payload["opening_exits"] = {symbol: str(price) for symbol, price in opening_prices.items()}
            inputs = CloseInput.model_validate(payload)
        except PlanningRefused as error:
            key = request_id(selection, namespace=f"alpaca-close-blocked:{error.reason}\0".encode())
            return block(connection, key, error.reason, str(error))
        except ValidationError:
            key = request_id(selection, namespace=b"alpaca-invalid-close\0")
            return block(connection, key, "ALPACA_DATA_INVALID_RESPONSE", "Closing marks must fit the frozen snapshot format")

        key = alpaca_capture_id(payload)
        return publish_close(connection, key, inputs, payload, target, selection_id=selection_id)
