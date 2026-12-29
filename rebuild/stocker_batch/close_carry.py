"""Load the previous shadow book and verify the opening journal."""

from datetime import date
from decimal import Decimal, DecimalException, localcontext
import os
from uuid import UUID

from pydantic import Field

from . import disputes, paper_coordination as coordination
from .alpaca_paper import PAPER_BINDINGS, parse_nonzero_uuid
from .execution import (
    INTENTS, PAPER_ACCOUNT, PAPER_INITIALIZED_SQL, PREFLIGHT, OpeningPlan, full_exit_matches, has_opening_intents,
    require_close_mode, require_reconciled_exit,
)
from .purchase_cost import filled_buy_matches
from .paper_orders import fill_matches_session
from .paper_sell import PaperExit, confirmed_remainder, exit_order_id, planned_order_key
from .planning import (
    ALPACA_CLOSE_SOURCE, VERSION, AdmissionIntent, AlpacaDividend, CloseInput, DividendAmount, MarkedPosition, NetAssetValue,
    PlanningRefused, PriorState, SecurityID, Session, ShadowCash, adjacent_sessions, admission_notional, decimal_text, dividend_claims,
    intended_admission, settle_dividend_cash, shadow_admission, shadow_cash_after_sales,
)
from .postgres import TABLE, alpaca_capture_id, captured_plan_matches
from .ranking import COOLDOWN_SESSIONS, FrozenRanking, RankCooldown, RankHistory


class SavedShadow(OpeningPlan):
    close_session: Session
    shadow_cash: ShadowCash
    shadow_nav: NetAssetValue
    shadow_receivables: ShadowCash = Decimal(0)
    pending_dividends: dict[SecurityID, DividendAmount] = Field(default_factory=dict)
    holdings: dict[SecurityID, MarkedPosition]


def saved_dividend_terms(connection, calendar, ex_date: date) -> dict[str, AlpacaDividend]:
    if ex_date < calendar.first_session.date() or not calendar.is_session(ex_date):
        return {}
    _, target = adjacent_sessions(calendar, ex_date)
    row = connection.execute(f"""
        SELECT request_id, frozen_input, result FROM {TABLE} WHERE target_session = %s
    """, (target,)).fetchone()
    if row is None:
        return {}
    plan_id, frozen, saved = row
    try:
        capture = CloseInput.model_validate(frozen)
        if (capture.snapshot.source != ALPACA_CLOSE_SOURCE or capture.snapshot.session != ex_date
                or not capture.snapshot.corporate_actions):
            return {}
        if (alpaca_capture_id(frozen) != plan_id or saved.get("request_id") != plan_id
                or saved.get("status") != "planned" or saved.get("planner_version") != VERSION
                or "plan_digest" not in frozen or not captured_plan_matches(frozen, saved["plan"])):
            raise ValueError("Dividend capture fingerprint differs")
    except (AttributeError, KeyError, TypeError, ValueError):
        raise PlanningRefused("PAPER_DIVIDEND_HISTORY_INVALID", "Verify the saved dividend's ex-date capture") from None
    return {event.security_id: event for event in capture.snapshot.corporate_actions if isinstance(event, AlpacaDividend)}


def rank_cooldown(connection, session: date, calendar, opening_symbols: tuple[str, ...]) -> RankCooldown:
    # The sale day is age zero, then each subsequent exchange close ages it once.
    count = min(COOLDOWN_SESSIONS, calendar.sessions.get_loc(session.isoformat()) + 1)
    earliest = calendar.sessions_window(session.isoformat(), -count)[0].date()
    rows = connection.execute(f"""
        SELECT request_id, frozen_input FROM {TABLE}
        WHERE target_session > %s AND target_session <= %s
          AND (frozen_input ? 'opening_exit' OR frozen_input ? 'opening_exits')
        ORDER BY target_session
    """, (earliest, session)).fetchall()
    tickers = list(opening_symbols)
    fallback = set(opening_symbols)
    ids = set()
    for capture_id, frozen in rows:
        try:
            capture = CloseInput.model_validate(frozen)
            if capture.snapshot.source != ALPACA_CLOSE_SOURCE or alpaca_capture_id(frozen) != capture_id:
                raise ValueError("Invalid sale capture")
            sold = capture.opening_prices()
            known = {}
            if capture.ranking is not None:
                frame = FrozenRanking.model_validate_json(capture.ranking)
                known = {row.ticker: sid for sid, row in frame.securities.items() if row.ticker in sold}
        except ValueError:
            raise PlanningRefused("PAPER_COOLDOWN_CAPTURE_INVALID", "Verify the recent sale capture before ranking") from None
        ids.update(known.values())
        fallback.update(sold.keys() - known.keys())
        tickers.extend(sorted(sold))
    return RankCooldown(tickers=tuple(tickers), security_ids=tuple(sorted(ids)), fallback_tickers=tuple(sorted(fallback)))


def require_paper_account(bound_account: UUID | None) -> UUID:
    account_id = parse_nonzero_uuid(os.getenv(PAPER_BINDINGS[2], ""))
    if account_id is None:
        raise PlanningRefused("PAPER_ACCOUNT_ID_INVALID", "Configure the dedicated PAPER account ID")
    if bound_account != account_id:
        raise PlanningRefused("PAPER_JOURNAL_ACCOUNT_MISMATCH", "The planning journal must be bound to the configured PAPER account")
    return account_id


def require_paper_approval(connection, dsn: str, session: date, saved: dict, account_id: UUID, approval_id: object,
                           *, order_ids: tuple[str, ...] = ()) -> None:
    if not isinstance(approval_id, str):
        raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The opening receipt must name the PAPER approval")
    try:
        with coordination.connect(dsn) as coordinator:
            if disputes.paper_held(connection, coordinator, session):
                raise PlanningRefused("PLAN_DISPUTED", "Resolve the disputed close before carrying the book forward")
            approval = coordination.find_approval(coordinator, approval_id)
            if approval is None or not coordination.approval_matches(approval, saved, account_id, session):
                raise PlanningRefused("PAPER_PLAN_APPROVAL_MISMATCH", "The opening receipt must pin the exact approved PAPER plan")
            if order_ids and not coordination.has_claims(coordinator, order_ids, approval_id):
                raise PlanningRefused("PAPER_EXIT_CLAIM_MISSING", "Each PAPER sell must have a claim for this approval")
    except coordination.CoordinationUnavailable:
        raise PlanningRefused("PAPER_COORDINATOR_UNAVAILABLE", "The PAPER approval could not be verified") from None


def verify_sell_chain(rows: dict, session: date, planned: PaperExit) -> list[tuple[str, str, UUID]]:
    verified = []
    previous = None
    shares = planned.shares
    day = session.isoformat()
    refused = PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Each PAPER sell must be filled in the approved session with a zero position")
    while True:
        order_id = exit_order_id(planned.broker_key, previous)
        row = rows.pop(order_id, None)
        if row is None or row[:3] != (planned.symbol, shares, previous):
            raise refused
        result = row[3]
        expected = {"target_session": day, "plan_request_id": planned.plan_request_id, "client_order_id": order_id,
                    "security_id": planned.symbol, "shares": decimal_text(shares)}
        if (not isinstance(result, dict) or any(result.get(key) != value for key, value in expected.items())
                or result.get("previous_client_order_id") != previous):
            raise refused
        broker_id = parse_nonzero_uuid(result.get("broker_order_id"))
        if broker_id is None:
            raise refused
        approval = result.get("plan_approval_id")
        if not isinstance(approval, str):
            raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The sell receipt must name the PAPER approval")
        verified.append((order_id, approval, broker_id))
        if full_exit_matches(result, session, planned.plan_request_id, order_id, planned.symbol, shares):
            if result.get("broker_status") != "filled" or not fill_matches_session(result.get("filled_at"), day):
                raise refused
            return verified
        try:
            remaining = confirmed_remainder(result, planned)
            filled = Decimal(result.get("filled_shares", "0"))
            if (remaining is None or not filled.is_finite() or filled < 0 or remaining > shares
                    or result.get("remaining_shares") != decimal_text(remaining)
                    or (result.get("broker_status") == "rejected" and filled != 0)):
                raise refused
        except (DecimalException, KeyError, ValueError, TypeError):
            raise refused from None
        shares, previous = remaining, order_id


def require_paper_exits(connection, dsn: str, session: date, saved: dict, bound_account: UUID | None,
                        exits: dict[str, Decimal]) -> None:
    plan_id = saved["request_id"]
    rows = connection.execute(f"""
        SELECT client_order_id, security_id, shares, previous_order_id, result FROM {INTENTS}
        WHERE plan_request_id = %s AND kind = 'paper_exit' AND notional IS NULL
    """, (plan_id,)).fetchall()
    if not rows:
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The opening requires the original approved PAPER sell")
    account_id = require_paper_account(bound_account)
    by_id = {row[0]: row[1:] for row in rows}
    verified = []
    for symbol, shares in sorted(exits.items()):
        key = planned_order_key(account_id, session, f"sell:{symbol}" if len(exits) > 1 else None)
        verified.extend(verify_sell_chain(by_id, session, PaperExit(plan_id, symbol, shares, key)))
    order_ids, approvals, broker_ids = zip(*verified, strict=True)
    if len(set(approvals)) != 1:
        raise PlanningRefused("PAPER_PLAN_APPROVAL_MISMATCH", "All sell receipts must name the same approved PAPER plan")
    if (by_id or len(set(broker_ids)) != len(broker_ids)
            or has_opening_intents(connection, session, plan_id, paper=True, accepted_ids=order_ids)):
        raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "Resolve the other opening orders before resuming the close")
    require_paper_approval(connection, dsn, session, saved, account_id, approvals[0], order_ids=order_ids)


def require_paper_buy(connection, dsn: str, session: date, saved: dict, bound_account: UUID | None,
                      symbol: str, notional: Decimal) -> Decimal:
    unconfirmed = PlanningRefused("OPENING_BUY_UNCONFIRMED", "The original PAPER buy must fill its approved notional in the opening session")
    if bound_account is None:
        raise unconfirmed
    account_id = require_paper_account(bound_account)
    plan_id = saved["request_id"]
    order_id = exit_order_id(planned_order_key(account_id, session))
    row = connection.execute(f"""
        SELECT result FROM {INTENTS} WHERE plan_request_id = %s AND client_order_id = %s AND kind = 'paper_entry'
          AND security_id = %s AND notional = %s AND shares IS NULL AND previous_order_id IS NULL
    """, (plan_id, order_id, symbol, notional)).fetchone()
    result = row[0] if row is not None else None
    day = session.isoformat()
    expected = {"status": "reconciled", "broker_status": "filled", "target_session": day, "plan_request_id": plan_id,
                "client_order_id": order_id, "security_id": symbol, "notional": decimal_text(notional)}
    if (not isinstance(result, dict) or any(result.get(key) != value for key, value in expected.items())
            or parse_nonzero_uuid(result.get("broker_order_id")) is None or not fill_matches_session(result.get("filled_at"), day)):
        raise unconfirmed
    shares, price = result.get("filled_shares"), result.get("fill_price")
    if not isinstance(shares, str) or not isinstance(price, str):
        raise unconfirmed
    try:
        quantity = Decimal(shares)
        if not filled_buy_matches(notional, quantity, Decimal(price)):
            raise unconfirmed
    except DecimalException:
        raise unconfirmed from None
    if has_opening_intents(connection, session, plan_id, paper=True, accepted_ids=(order_id,)):
        raise PlanningRefused("OPENING_BUY_UNCONFIRMED", "Resolve the other opening orders before resuming the close")
    require_paper_approval(connection, dsn, session, saved, account_id, result.get("plan_approval_id"), order_ids=(order_id,))
    return quantity


def resume_close(
    connection, session: date, previous: date, *, paper_coordinator_dsn: str | None = None,
) -> tuple[str, PriorState, tuple[str, ...], AdmissionIntent | None, RankHistory | None, dict[str, Decimal]]:
    # The caller holds the account lock through publication of the next plan.
    row = connection.execute(f"""
        SELECT closed.request_id, closed.frozen_input, closed.result, opened.result,
               (SELECT account_id FROM {PAPER_ACCOUNT}), {PAPER_INITIALIZED_SQL}
        FROM {TABLE} AS closed
        LEFT JOIN {PREFLIGHT} AS opened
            ON opened.target_session = closed.target_session AND opened.plan_request_id = closed.request_id
        WHERE closed.target_session = %s
    """, (session,)).fetchone()
    if row is None:
        raise PlanningRefused("PRIOR_CLOSE_MISSING", "The immediately preceding close has no saved plan")
    plan_id, frozen, saved, opened, account_id, paper_initialized = row
    paper = paper_coordinator_dsn is not None
    if not paper:
        paper_initialized = paper_initialized or account_id is not None or (isinstance(opened, dict) and "paper_account_id" in opened)
    require_close_mode(paper_initialized, paper=paper)
    if not paper and disputes.held(connection, session):
        raise PlanningRefused("PLAN_DISPUTED", "Resolve the disputed close before carrying the book forward")
    try:
        if (not isinstance(saved, dict) or saved.get("status") != "planned" or saved.get("planner_version") != VERSION
                or saved.get("request_id") != plan_id):
            raise ValueError("Invalid preceding result")
        source = CloseInput.model_validate(frozen)
        plan = SavedShadow.model_validate(saved.get("plan"))
        opening_prices = source.opening_prices()
        recorded_buy = source.opening_buy
        expected_holdings = source.prior.positions.keys() - opening_prices.keys()
        if recorded_buy is not None:
            if opening_prices or recorded_buy.security_id in expected_holdings:
                raise ValueError("Incompatible preceding opening buy")
            expected_holdings.add(recorded_buy.security_id)
        expected_buys = {source.admission_candidate} if source.admission_candidate is not None else set()
        if (source.snapshot.source != ALPACA_CLOSE_SOURCE or source.snapshot.session != previous
                or plan.close_session != previous or plan.target_session != session
                or plan.buys.keys() != expected_buys or not opening_prices.keys() <= source.prior.positions.keys()
                or plan.holdings.keys() != expected_holdings
                or (not paper and (source.paper_share_balances or source.snapshot.corporate_actions
                                   or source.prior.pending_dividends))):
            raise ValueError("Incompatible preceding plan")
    except ValueError:
        raise PlanningRefused("PRIOR_CLOSE_INVALID", "The preceding plan is not an eligible Alpaca shadow close") from None

    if alpaca_capture_id(frozen) != plan_id:
        raise PlanningRefused("PRIOR_CLOSE_FINGERPRINT_MISMATCH", "The frozen input differs from the preceding plan's capture ID")
    if not captured_plan_matches(frozen, saved["plan"]):
        raise PlanningRefused("PRIOR_CLOSE_PLAN_FINGERPRINT_MISMATCH", "The plan differs from the preceding capture")

    prior = source.prior
    dividends = dividend_claims(prior, source.snapshot.corporate_actions)
    with localcontext() as context:
        context.prec = 64
        if plan.pending_dividends != dividends or plan.shadow_receivables != sum(dividends.values(), Decimal(0)):
            raise PlanningRefused("PRIOR_CLOSE_DIVIDEND_MISMATCH", "Saved claims must match the frozen ex-date holdings and terms")
    funded_prior = settle_dividend_cash(prior)
    prior_positions = prior.positions
    if opening_prices and plan.shadow_cash != shadow_cash_after_sales(funded_prior, opening_prices):
        raise PlanningRefused("PRIOR_CLOSE_CASH_MISMATCH", "Saved shadow cash must include the frozen sale proceeds exactly once")
    if recorded_buy is not None:
        symbol = recorded_buy.security_id
        prices = source.snapshot.closes.get(symbol)
        fill = shadow_admission(funded_prior.cash, recorded_buy.intended_dollars, recorded_buy.raw_open, prices.signal) if prices is not None else None
        if fill is None or fill.cash != plan.shadow_cash:
            raise PlanningRefused("PRIOR_CLOSE_CASH_MISMATCH", "Saved shadow cash must include the frozen buy cost exactly once")
        holding = plan.holdings[symbol]
        if (holding.shares, holding.peak_signal_close, holding.sessions_held) != (
                fill.position.shares, fill.position.peak_signal_close, fill.position.sessions_held):
            raise PlanningRefused("PRIOR_CLOSE_INVALID", "The saved admission holding differs from the frozen opening")
        prior_positions = {**prior_positions, symbol: fill.position}
    if (not opening_prices and recorded_buy is None and (dividends or prior.pending_dividends)
            and plan.shadow_cash != funded_prior.cash):
        raise PlanningRefused("PRIOR_CLOSE_CASH_MISMATCH", "Saved shadow cash must include only settled dividends")

    opening_symbols = tuple(sorted(plan.exits))
    opening_buy = None
    paper_balances = source.paper_share_balances.copy()
    if plan.buys:
        if paper_coordinator_dsn is None or plan.exits:
            raise PlanningRefused("UNSUPPORTED_OPENING_BUY", "The handoff requires one PAPER buy without an exit")
        symbol, notional = next(iter(plan.buys.items()))
        prices = source.snapshot.closes.get(symbol)
        intended = intended_admission(plan.shadow_nav, plan.shadow_cash, prices.raw) if prices is not None else None
        if symbol in plan.holdings or intended is None or admission_notional(intended, plan.shadow_cash) != notional:
            raise PlanningRefused("PRIOR_CLOSE_INVALID", "The buy must match the selected admission and frozen plan")
        if isinstance(opened, dict) and opened.get("status") == "no_trade":
            raise PlanningRefused("OPENING_BUY_UNCONFIRMED", "A no-trade receipt conflicts with the planned buy")
        paper_balances[symbol] = require_paper_buy(connection, paper_coordinator_dsn, session, saved, account_id, symbol, notional)
        opening_buy = AdmissionIntent(security_id=symbol, intended_dollars=decimal_text(intended))
    elif plan.exits:
        if not paper and len(plan.exits) != 1:
            raise PlanningRefused("UNSUPPORTED_OPENING_EXIT", "The simulator handoff supports one full exit")
        for symbol, shares in plan.exits.items():
            holding = plan.holdings.get(symbol)
            if holding is None or shares != holding.shares or shares != prior_positions[symbol].shares:
                raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "The exit plan must cover each entire shadow holding")
        if isinstance(opened, dict) and opened.get("status") == "no_trade":
            raise PlanningRefused("OPENING_EXIT_UNCONFIRMED", "A no-trade receipt conflicts with the planned sell")
        if paper_coordinator_dsn is None:
            symbol = opening_symbols[0]
            require_reconciled_exit(connection, session, plan_id, symbol, plan.exits[symbol])
        else:
            require_paper_exits(connection, paper_coordinator_dsn, session, saved, account_id, source.paper_exit_sizes(plan.exits))
            paper_balances = {symbol: shares for symbol, shares in paper_balances.items() if symbol not in plan.exits}
    else:
        if has_opening_intents(connection, session, plan_id, paper=paper):
            raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Resolve opening orders before carrying the shadow state forward")
        if opened is None:
            raise PlanningRefused("OPENING_RESULT_MISSING", "The preceding plan needs a recorded opening outcome")
        if not isinstance(opened, dict) or opened.get("status") != "no_trade" or opened.get("target_session") != session.isoformat():
            raise PlanningRefused("OPENING_NO_TRADE_REQUIRED", "Carry-forward requires a no-trade opening for the preceding plan")
        if paper_coordinator_dsn is not None:
            paper_account = require_paper_account(account_id)
            if opened.get("paper_account_id") != str(paper_account) or opened.get("plan_request_id") != plan_id:
                raise PlanningRefused("PAPER_OPEN_RECEIPT_MISMATCH", "The opening receipt must match the PAPER plan and account")
            require_paper_approval(connection, paper_coordinator_dsn, session, saved, paper_account, opened.get("plan_approval_id"))

    marked = prior.model_copy(update={
        "session": previous, "cash": plan.shadow_cash, "peak_nav": max(prior.peak_nav, plan.shadow_nav),
        "receivables": plan.shadow_receivables, "pending_dividends": plan.pending_dividends,
        "positions": {symbol: prior_positions[symbol].model_copy(update=holding.model_dump())
                      for symbol, holding in plan.holdings.items()},
    })
    return plan_id, marked, opening_symbols, opening_buy, source.rank_history, paper_balances
