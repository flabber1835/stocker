"""Acquire and publish the completed Alpaca close at most once per session."""

from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
from functools import partial
import json
from pathlib import Path

from pydantic import ValidationError

from .alpaca_data import MarketData, SIP_DELAY
from .close_carry import rank_cooldown, resume_close, saved_dividend_terms
from .execution import PAPER_INITIALIZED_SQL, require_close_mode
from .paper_orders import valid_paper_symbol
from .paper_price_refresh import publish_window
from .planning import (
    ALPACA_CLOSE_SOURCE, BootstrapBinding, CloseInput, OpeningBuy, PlanningRefused, PriorState, ShadowOpening, V5_SLOTS, adjacent_sessions,
    admission_notional, apply_opening, closing_calendar, decimal_text, dividend_claims, intended_admission, require_settled,
    settle_dividend_cash, stop_triggered,
)
from .postgres import (
    TABLE, alpaca_capture_id, block, canonical_json, captured_plan_matches, load_rejected_capture, load_result,
    dedicated_close, lock_account_for_close, lock_close_session, publish_close,
    read_committed_transaction, request_id, require_empty_planning_journal, session_conflict, unique_keys,
)
from .ranking import FrozenRanking, MINIMUM_LEADERS, RankCooldown, RankDay, RankHistory, select_candidate
from .ranking_window import compile_scheduled_ranking, load_scheduled_ranking


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ranking_prices(frame: FrozenRanking, held: set[str], session: date, calendar) -> dict[str, Decimal]:
    try:
        expected_days = calendar.sessions_window(session.isoformat(), -5)[:-1].strftime("%Y-%m-%d").tolist()
    except ValueError:
        raise PlanningRefused("PAPER_RANKING_SESSION_MISMATCH", "The exchange calendar must cover four prior sessions") from None
    if frame.session != session.isoformat() or [day.session for day in frame.previous] != expected_days:
        raise PlanningRefused("PAPER_RANKING_SESSION_MISMATCH", "Use a ranking for this close with the prior four XNYS sessions")

    marks = {row.ticker: row.raw_close for row in frame.securities.values() if row.raw_close is not None}
    if frame.held_issuers.keys() != held or not held <= marks.keys():
        raise PlanningRefused("PAPER_RANKING_BOOK_MISMATCH", "Freeze the issuer and raw close for each settled holding")
    return marks


def ranked_admission(frame: FrozenRanking, opening: ShadowOpening, marks: dict[str, Decimal],
                     cooldown: RankCooldown, claims: dict[str, Decimal]) -> tuple[str | None, RankHistory]:
    cash, positions = opening.cash, opening.positions
    admit = len(positions) + len(cooldown.tickers) < V5_SLOTS and not any(
        stop_triggered(marks[symbol], holding.peak_signal_close) for symbol, holding in positions.items()
    )
    nav = None
    if admit:
        with localcontext() as context:
            context.prec = 64
            nav = cash + sum(holding.shares * marks[symbol] for symbol, holding in positions.items()) + sum(claims.values())

    def affordable(raw_close: Decimal) -> bool:
        intended = intended_admission(nav, cash, raw_close)
        return intended is not None and admission_notional(intended, cash) > 0

    decision = select_candidate(frame, affordable=affordable, sold_tickers=cooldown.fallback_tickers,
                                cooling_ids=cooldown.security_ids, admit=admit)
    selected = frame.securities[decision.selected].ticker if decision.selected is not None else None
    history = RankHistory(
        orders=(*frame.previous[1:], RankDay(session=frame.session, order=decision.durable_order)),
        formation_started=frame.formation_started or len(decision.durable_order) >= MINIMUM_LEADERS,
    )
    return selected, history


def run_alpaca_close(
    connection, session: date, raw_prior: bytes | None = None, *, paper_coordinator_dsn: str | None = None,
    admission_candidate: str | None = None, raw_ranking: bytes | None = None, ranking_directory: Path | None = None,
    refresh_ranking: bool = False, bootstrap: BootstrapBinding | None = None,
) -> dict:
    with read_committed_transaction(connection):
        if dedicated_close(connection):
            return {"status": "blocked", "reason": "RC1_DEDICATED_JOURNAL"}
        prior = None
        try:
            if raw_prior is not None:
                prior = PriorState.model_validate(json.loads(raw_prior, object_pairs_hook=unique_keys))
        except (ValueError, RecursionError):
            key = request_id(session.isoformat().encode() + b"\0" + raw_prior, namespace=b"alpaca-invalid-prior\0")
            return block(connection, key, "INVALID_PRIOR_STATE", "Read a settled prior state in the closing snapshot format")

        state = prior.model_dump(mode="json") if prior is not None else None
        chosen = {"session": session.isoformat()}
        if admission_candidate is not None:
            chosen["admission_candidate"] = admission_candidate
        if bootstrap is not None:
            chosen["bootstrap"] = bootstrap.model_dump(mode="json")
        ranking = None
        if raw_ranking is not None:
            try:
                ranking = FrozenRanking.model_validate(json.loads(raw_ranking, object_pairs_hook=unique_keys))
            except (ValueError, RecursionError):
                key = request_id(session.isoformat().encode() + b"\0" + raw_ranking, namespace=b"paper-invalid-ranking\0")
                return block(connection, key, "PAPER_RANKING_INVALID", "Use a frozen V5 ranking for the closing session")
            # Keep the normalized ranking text through JSONB's numeric normalization.
            chosen["ranking"] = canonical_json(ranking.model_dump(mode="json", by_alias=True)).decode()
        selection = {**chosen, "prior": state}
        try:
            if prior is not None:
                require_settled(prior)
            calendar = closing_calendar(session)
            previous, target = adjacent_sessions(calendar, session, prior.session if prior is not None else None)
            close_time = calendar.session_close(session.isoformat()).to_pydatetime()
            now = utcnow()
            if now < close_time + SIP_DELAY:
                raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")
            if admission_candidate is not None and (paper_coordinator_dsn is None or not valid_paper_symbol(admission_candidate)):
                raise PlanningRefused("PAPER_ADMISSION_INVALID", "Select one literal equity symbol on a PAPER close")
            if ranking is not None and (paper_coordinator_dsn is None or admission_candidate is not None):
                raise PlanningRefused("PAPER_RANKING_INVALID", "Use a frozen ranking as the only selection on a PAPER close")
            if bootstrap is not None and (prior is None or ranking is None):
                raise PlanningRefused("PAPER_BOOTSTRAP_INVALID", "A first PAPER close needs the prepared book and ranking")
            if ranking_directory is not None and (paper_coordinator_dsn is None or admission_candidate is not None
                                                 or ranking is not None or prior is not None):
                raise PlanningRefused("PAPER_RANKING_INVALID", "Use the dated ranking window with a resumed PAPER journal")
            if refresh_ranking and ranking_directory is None:
                raise PlanningRefused("PAPER_RANKING_DIRECTORY_REQUIRED", "Set the price window directory for automatic refresh")

            # The scheduled evening worker already holds the account lock.
            lock_account_for_close(connection, target)
            lock_close_session(connection, target)
            prior_plan_id = None
            opening_symbols = ()
            opening_buy = None
            buy_intent = None
            prior_ranks = None
            paper_share_balances = {}
            if prior is None:
                prior_plan_id, prior, opening_symbols, opening_buy, prior_ranks, paper_balances = resume_close(
                    connection, session, previous, paper_coordinator_dsn=paper_coordinator_dsn,
                )
                state = prior.model_dump(mode="json")
                selection = {**chosen, "prior": state, "prior_plan_id": prior_plan_id}
                if len(opening_symbols) == 1:
                    selection["opening_exit"] = opening_symbols[0]
                elif opening_symbols:
                    selection["opening_exits"] = opening_symbols
                if opening_buy is not None:
                    buy_intent = opening_buy.model_dump(mode="json")
                    selection["opening_buy"] = buy_intent
                if paper_balances:
                    paper_share_balances = {symbol: decimal_text(shares) for symbol, shares in paper_balances.items()}
                    selection["paper_share_balances"] = paper_share_balances
            else:
                paper_initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
                require_close_mode(paper_initialized, paper=paper_coordinator_dsn is not None)
            if admission_candidate is not None and (opening_buy is not None or admission_candidate in prior.positions
                                                     or len(prior.positions) >= V5_SLOTS):
                raise PlanningRefused("UNSUPPORTED_ADMISSION", "The selected admission requires one vacant slot")
            published = connection.execute(
                f"SELECT request_id, frozen_input, result FROM {TABLE} WHERE target_session = %s", (target,),
            ).fetchone()
            if published is not None:
                capture_id, frozen, result = published
                first_exit = (frozen.get("opening_exit") or {}).get("security_id")
                saved_symbols = (first_exit,) if first_exit is not None else tuple(sorted(frozen.get("opening_exits") or {}))
                saved_buy = frozen.get("opening_buy")
                if isinstance(saved_buy, dict):
                    saved_buy = {key: value for key, value in saved_buy.items() if key != "raw_open"}
                if (frozen["snapshot"]["source"] == ALPACA_CLOSE_SOURCE and frozen["prior"] == state
                        and frozen.get("prior_plan_id") == prior_plan_id
                        and saved_symbols == opening_symbols and saved_buy == buy_intent
                        and ("paper_share_balances" not in frozen or frozen["paper_share_balances"] == paper_share_balances)
                        and (bootstrap is None or frozen.get("bootstrap") == chosen["bootstrap"])
                        and (ranking_directory is None or frozen.get("rank_history") is not None)
                        and (ranking is None or frozen.get("ranking") == chosen["ranking"])
                        and (admission_candidate is None or frozen.get("admission_candidate") == admission_candidate)):
                    if alpaca_capture_id(frozen) != capture_id:
                        raise PlanningRefused("CLOSE_FINGERPRINT_MISMATCH", "The frozen input differs from the published capture ID")
                    if not captured_plan_matches(frozen, result.get("plan")):
                        raise PlanningRefused("CLOSE_PLAN_FINGERPRINT_MISMATCH", "The plan differs from the published capture")
                    return result
                key = request_id(canonical_json(selection), namespace=b"alpaca-close-conflict\0")
                return load_result(connection, key) or session_conflict(
                    connection, key, target, selection, paper_coordinator_dsn,
                )

            required_symbols = set(prior.positions)
            execution_opens = opening_symbols
            if opening_buy is not None:
                required_symbols.add(opening_buy.security_id)
                execution_opens = (*opening_symbols, opening_buy.security_id)
            if not all(valid_paper_symbol(symbol) for symbol in required_symbols):
                raise PlanningRefused("ALPACA_SYMBOL_INVALID", "Use literal Alpaca equity symbols in the starting state")
            held = required_symbols.difference(opening_symbols)
            market = None
            if ranking_directory is not None:
                if prior_ranks is None:
                    had_ranks, = connection.execute(
                        f"SELECT EXISTS (SELECT 1 FROM {TABLE} WHERE target_session < %s AND frozen_input ? 'rank_history')",
                        (session,),
                    ).fetchone()
                    if had_ranks:
                        raise PlanningRefused("PAPER_RANKING_HISTORY_GAP", "Backfill the missing ranked close before resuming")
                if refresh_ranking:
                    market = MarketData()
                    try:
                        window, _ = publish_window(ranking_directory, session, calendar, now, market=market)
                    except OSError:
                        raise PlanningRefused("PAPER_RANKING_WINDOW_UNWRITABLE", "Publish the dated window in the price directory") from None
                    ranking = compile_scheduled_ranking(window, prior_ranks, held, calendar)
                else:
                    ranking = load_scheduled_ranking(ranking_directory, session, prior_ranks, held, calendar)
                chosen["ranking"] = selection["ranking"] = canonical_json(ranking.model_dump(mode="json", by_alias=True)).decode()

            selection_id = request_id(canonical_json(selection), namespace=b"alpaca-close-selection\0")
            rejected = load_rejected_capture(connection, selection_id)
            if rejected is not None:
                return rejected
            if prior_plan_id is None:
                require_empty_planning_journal(connection)

            raw, opening_prices, expected_marks = {}, {}, {}
            opening = None
            resumed_paper = paper_coordinator_dsn is not None and prior_plan_id is not None
            dividends = {}
            checked_dividends = set()
            if ranking is not None:
                marks = ranking_prices(ranking, held, session, calendar)
                funded_prior = settle_dividend_cash(prior)
                if execution_opens:
                    market = market if market is not None else MarketData()
                    # A confirmed order still needs the canonical SIP open for shadow sizing.
                    raw, opening_prices = market.session_prices(
                        ",".join(execution_opens), session, "raw", close_time=close_time, opening_symbols=execution_opens,
                    )
                    opening_fill, buy_signal_close = None, None
                    if opening_buy is not None:
                        symbol = opening_buy.security_id
                        opening_fill = OpeningBuy(**buy_intent, raw_open=str(opening_prices[symbol]))
                        buy_signal_close = raw[symbol]
                    sale_prices = {symbol: opening_prices[symbol] for symbol in opening_symbols}
                    opening = apply_opening(funded_prior, sale_prices, opening_fill, prior_plan_id=prior_plan_id,
                                            buy_signal_close=buy_signal_close)
                if resumed_paper and required_symbols:
                    market = market if market is not None else MarketData()
                    dividends = market.paper_dividend_announcements(required_symbols, prior.session, session)
                    checked_dividends = required_symbols.copy()
                shadow = opening if opening is not None else ShadowOpening(funded_prior.cash, funded_prior.positions)
                cooldown = rank_cooldown(connection, session, calendar, opening_symbols)
                claims = dividend_claims(prior, tuple(dividends.values()))
                admission_candidate, history = ranked_admission(ranking, shadow, marks, cooldown, claims)
                expected_marks = {symbol: marks[symbol] for symbol in held}
                if admission_candidate is not None:
                    expected_marks[admission_candidate] = marks[admission_candidate]

            if admission_candidate is not None:
                if not valid_paper_symbol(admission_candidate):
                    raise PlanningRefused("ALPACA_SYMBOL_INVALID", "Use a literal Alpaca equity symbol for the selected admission")
                required_symbols.add(admission_candidate)
            signal = {}
            if required_symbols:
                symbols = ",".join(sorted(required_symbols))
                market = market if market is not None else MarketData()
                if resumed_paper:
                    unchecked = required_symbols - checked_dividends
                    if unchecked:
                        dividends.update(market.paper_dividend_announcements(unchecked, prior.session, session))
                    market.verify_paper_dividends(required_symbols, prior.session, session, dividends,
                                                  retained=partial(saved_dividend_terms, connection, calendar))
                else:
                    market.check_actions(symbols, prior.session, session)
                missing_raw = required_symbols - raw.keys()
                if missing_raw:
                    prices, opens = market.session_prices(
                        ",".join(sorted(missing_raw)), session, "raw", close_time=close_time,
                        opening_symbols=() if raw else execution_opens,
                    )
                    raw.update(prices)
                    opening_prices.update(opens)
                if any(raw[symbol] != price for symbol, price in expected_marks.items()):
                    raise PlanningRefused("PAPER_RANKING_PRICE_MISMATCH", "The ranked holding and selected closes must match the SIP marks")
                signal, _ = market.session_prices(symbols, session, "split", close_time=close_time)
                if raw != signal:
                    raise PlanningRefused("ALPACA_SPLIT_BASIS_UNSUPPORTED", "Raw and split-adjusted closing marks disagree")
            payload = {
                "schema": "stocker.offline-close/1",
                "prior": state,
                "snapshot": {
                    "session": session.isoformat(), "source": ALPACA_CLOSE_SOURCE,
                    "corporate_actions": [dividends[symbol].model_dump(mode="json") for symbol in sorted(dividends)],
                    "closes": {symbol: {"raw": str(raw[symbol]), "signal": str(signal[symbol])} for symbol in raw},
                },
            }
            if prior_plan_id is not None:
                payload["prior_plan_id"] = prior_plan_id
            if bootstrap is not None:
                payload["bootstrap"] = chosen["bootstrap"]
            if paper_share_balances:
                payload["paper_share_balances"] = paper_share_balances
            if admission_candidate is not None:
                payload["admission_candidate"] = admission_candidate
            if ranking is not None:
                payload["ranking"] = chosen["ranking"]
                payload["rank_history"] = history.model_dump(mode="json")
                if cooldown.tickers:
                    payload["rank_cooldown"] = cooldown.model_dump(mode="json")
            if opening_buy is not None:
                payload["opening_buy"] = {**buy_intent, "raw_open": str(opening_prices[opening_buy.security_id])}
            if len(opening_symbols) == 1:
                symbol = opening_symbols[0]
                payload["opening_exit"] = {"security_id": symbol, "raw_open": str(opening_prices[symbol])}
            elif opening_symbols:
                payload["opening_exits"] = {symbol: str(price) for symbol, price in opening_prices.items()}
            inputs = CloseInput.model_validate(payload)
            if bootstrap is not None and utcnow() >= calendar.session_open(target).to_pydatetime():
                raise PlanningRefused("PAPER_BOOTSTRAP_TARGET_OPENED", "Publish the first plan before its target session opens")
        except PlanningRefused as error:
            key = request_id(canonical_json(selection), namespace=f"alpaca-close-blocked:{error.reason}\0".encode())
            return block(connection, key, error.reason, str(error))
        except ValidationError:
            key = request_id(canonical_json(selection), namespace=b"alpaca-invalid-close\0")
            return block(connection, key, "ALPACA_DATA_INVALID_RESPONSE", "Closing marks must fit the frozen snapshot format")

        return publish_close(connection, None, inputs, payload, target, selection_id=selection_id,
                             pin_plan=ranking is not None or admission_candidate is not None
                             or bool(paper_share_balances or dividends or prior.pending_dividends),
                             opening=opening)
