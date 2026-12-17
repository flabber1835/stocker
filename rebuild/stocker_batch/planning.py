"""Advance one shadow book using a frozen closing snapshot."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_DOWN, localcontext
from functools import cache
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, model_validator

from .ranking import RankCooldown, RankHistory

VERSION = "held-close-v2"
ALPACA_CLOSE_SOURCE = "alpaca-sip-close-v2"
CALENDAR_START = date(1997, 1, 1)
CALENDAR_END = date(2100, 12, 31)
STOP_FRACTION = Decimal("0.70")
REVIEW_AGE = 119
STRESS_BOUNDARY = Decimal("0.90")
WEIGHT_UNIT = Decimal("0.000000000001")
SHADOW_SALE_FACTOR = Decimal("0.999")  # The canonical 10 basis point sale cost.
SHADOW_ENTRY_FACTOR = Decimal("1.001")
ADMISSION_RESERVE = Decimal("0.001")
ADMISSION_CASH_EPSILON = Decimal("0.000000000001")
V5_SLOTS = 20


def decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def decimal_input(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("use a string for decimal values")
    return value


def session_input(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError("use an ISO date for exchange sessions")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("use YYYY-MM-DD for exchange sessions")
    return day


Session = Annotated[date, BeforeValidator(session_input)]
DECIMAL_JSON = PlainSerializer(lambda value: decimal_text(value) if value else "0", return_type=str, when_used="json")
Positive = Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=9),
                     BeforeValidator(decimal_input), DECIMAL_JSON]
# A sale multiplies two nine-place decimals and the three-place cost factor.
ShadowCash = Annotated[Decimal, Field(ge=0, max_digits=45, decimal_places=21),
                       BeforeValidator(decimal_input), DECIMAL_JSON]
DividendAmount = Annotated[ShadowCash, Field(gt=0)]
NetAssetValue = Annotated[Decimal, Field(gt=0, max_digits=45, decimal_places=21),
                          BeforeValidator(decimal_input), DECIMAL_JSON]
SecurityID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,63}$")]
IntendedDollars = Annotated[Decimal, Field(gt=0, max_digits=48, decimal_places=23),
                            BeforeValidator(decimal_input), DECIMAL_JSON]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MarkedPosition(Contract):
    shares: Positive
    peak_signal_close: Positive
    sessions_held: Annotated[int, Field(strict=True, ge=0)]


class Position(MarkedPosition):
    review_completed: Annotated[bool, Field(strict=True)]


@dataclass(frozen=True)
class AdmissionFill:
    cash: Decimal
    position: Position


def intended_admission(nav: Decimal, cash: Decimal, raw_close: Decimal) -> Decimal | None:
    with localcontext() as context:
        context.prec = 64
        if cash - nav * ADMISSION_RESERVE <= ADMISSION_CASH_EPSILON or cash + ADMISSION_CASH_EPSILON < raw_close * SHADOW_ENTRY_FACTOR:
            return None
        return nav / V5_SLOTS


def admission_notional(intended: Decimal, cash: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 64
        return min(intended, cash).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def stop_triggered(signal: Decimal, peak: Decimal) -> bool:
    # The legacy kernel compares decimal strings after float ingestion.
    return Decimal(str(float(signal))) <= Decimal(str(float(peak))) * STOP_FRACTION


def shadow_admission(cash: Decimal, intended: Decimal, raw_open: Decimal, signal_close: Decimal) -> AdmissionFill | None:
    with localcontext() as context:
        context.prec = 64
        unit_cost = raw_open * SHADOW_ENTRY_FACTOR
        shares = min(intended, cash) // unit_cost
        if shares == 0:
            return None
        position = Position(shares=decimal_text(shares), peak_signal_close=decimal_text(signal_close),
                            sessions_held=0, review_completed=False)
        return AdmissionFill(cash - shares * unit_cost, position)


class ClosingPrice(Contract):
    raw: Positive
    signal: Positive


class CashDividend(Contract):
    kind: Literal["cash_dividend"]
    security_id: SecurityID
    cash_per_share: Positive


class AlpacaDividend(CashDividend):
    announcement_id: UUID
    cusip: Annotated[str, Field(pattern=r"^[A-Z0-9@#*]{9}$")]
    payable_date: Session


class Snapshot(Contract):
    session: Session
    source: Literal["synthetic", "alpaca-sip-close-v2"]
    corporate_actions: tuple[AlpacaDividend | CashDividend, ...]
    closes: dict[SecurityID, ClosingPrice]

    @model_validator(mode="after")
    def check_dividend_actions(self):
        symbols = {event.security_id for event in self.corporate_actions}
        if len(symbols) != len(self.corporate_actions) or not symbols <= self.closes.keys():
            raise ValueError("Provide one dividend per marked security")
        for action in self.corporate_actions:
            if self.source == ALPACA_CLOSE_SOURCE:
                if not isinstance(action, AlpacaDividend) or action.payable_date < self.session or not action.announcement_id.int:
                    raise ValueError("An Alpaca dividend requires current announcement evidence")
            elif isinstance(action, AlpacaDividend):
                raise ValueError("Alpaca announcement evidence requires the Alpaca source")
        return self


class PriorState(Contract):
    session: Session
    cash: ShadowCash
    receivables: ShadowCash
    pending_dividends: dict[SecurityID, DividendAmount] = Field(default_factory=dict, exclude_if=lambda pending: not pending)
    peak_nav: NetAssetValue
    controller_mode: Literal["full-risk-no-episode"]
    pending_intents: tuple[()]
    positions: Annotated[dict[SecurityID, Position], Field(max_length=20)]

    @model_validator(mode="after")
    def check_opening_state(self):
        if not self.positions and not self.cash and not self.pending_dividends:
            raise ValueError("An empty shadow book requires cash or a dividend receivable")
        if self.pending_dividends:
            with localcontext() as context:
                context.prec = 64
                if sum(self.pending_dividends.values()) != self.receivables:
                    raise ValueError("Dividend claims do not match the previous close's receivables")
        return self


class OpeningExit(Contract):
    security_id: SecurityID
    raw_open: Positive


class AdmissionIntent(Contract):
    security_id: SecurityID
    intended_dollars: IntendedDollars


class OpeningBuy(AdmissionIntent):
    raw_open: Positive


@dataclass(frozen=True)
class ShadowOpening:
    cash: Decimal
    positions: dict[str, Position]
    entered: str | None = None


class BootstrapBinding(Contract):
    package_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    account_id: UUID


class CloseInput(Contract):
    schema_id: Literal["stocker.offline-close/1"] = Field(alias="schema")
    snapshot: Snapshot
    prior: PriorState
    prior_plan_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    opening_exit: OpeningExit | None = None
    opening_exits: dict[SecurityID, Positive] = Field(default_factory=dict)
    admission_candidate: SecurityID | None = None
    opening_buy: OpeningBuy | None = None
    paper_share_balances: dict[SecurityID, Positive] = Field(default_factory=dict)
    ranking: Annotated[str, Field(strict=True, min_length=1)] | None = None
    rank_history: RankHistory | None = None
    rank_cooldown: RankCooldown | None = None
    bootstrap: BootstrapBinding | None = None
    plan_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None

    @model_validator(mode="after")
    def check_exit_format(self):
        if self.opening_exit is not None and self.opening_exits:
            raise ValueError("Use one opening exit representation")
        if (self.snapshot.source == ALPACA_CLOSE_SOURCE and (self.snapshot.corporate_actions or self.prior.pending_dividends)
                and self.prior_plan_id is None):
            raise ValueError("Alpaca dividends require a resumed PAPER capture")
        if (self.ranking is not None or self.plan_digest is not None) and self.snapshot.source != ALPACA_CLOSE_SOURCE:
            raise ValueError("This capture metadata requires an Alpaca snapshot")
        if self.rank_history is not None and (self.ranking is None
                                             or self.rank_history.orders[-1].session != self.snapshot.session.isoformat()):
            raise ValueError("Rank history must end at its ranked close")
        if self.rank_cooldown is not None and self.ranking is None:
            raise ValueError("A rank cooldown requires a ranked close")
        if self.bootstrap is not None and (self.ranking is None or self.prior_plan_id is not None):
            raise ValueError("A bootstrap binding requires a first ranked close")
        if self.paper_share_balances:
            held = self.prior.positions.keys() - self.opening_prices().keys()
            if self.opening_buy is not None:
                held.add(self.opening_buy.security_id)
            if self.snapshot.source != ALPACA_CLOSE_SOURCE or self.prior_plan_id is None or not self.paper_share_balances.keys() <= held:
                raise ValueError("PAPER balances must cover positions remaining after an opening")
        return self

    def opening_prices(self) -> dict[str, Decimal]:
        if self.opening_exit is not None:
            return {self.opening_exit.security_id: self.opening_exit.raw_open}
        return self.opening_exits

    def paper_exit_sizes(self, exits: dict[str, Decimal]) -> dict[str, Decimal]:
        return {symbol: self.paper_share_balances.get(symbol, size) for symbol, size in exits.items()}


class PlanningRefused(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason


def closing_calendar(session: date):
    if not CALENDAR_START < session < CALENDAR_END:
        raise PlanningRefused("INVALID_SESSION", "Closing session is outside the supported XNYS calendar")

    return _xnys()


@cache
def _xnys():
    """Keep our fixed range even if another consumer requests a different XNYS span."""
    from exchange_calendars import get_calendar

    return get_calendar("XNYS", start=CALENDAR_START.isoformat(), end=CALENDAR_END.isoformat())


def adjacent_sessions(calendar, session: date, prior_session: date | None = None) -> tuple[date, date]:
    try:
        previous = calendar.previous_session(session.isoformat()).date()
        target = calendar.next_session(session.isoformat()).date()
    except ValueError as error:
        raise PlanningRefused("INVALID_SESSION", "Closing session must be on the XNYS calendar") from error
    if prior_session is not None and previous != prior_session:
        raise PlanningRefused("SESSION_GAP", "Starting state must be from the previous exchange session")
    return previous, target


def next_trading_session(inputs: CloseInput) -> date:
    session = inputs.snapshot.session
    _, target = adjacent_sessions(closing_calendar(session), session, inputs.prior.session)
    return target


def require_settled(prior: PriorState) -> None:
    if prior.receivables:
        raise PlanningRefused("UNSUPPORTED_RECEIVABLE", "This replay requires settled cash")


def settle_dividend_cash(prior: PriorState) -> PriorState:
    if not prior.pending_dividends:
        require_settled(prior)
        return prior
    with localcontext() as context:
        context.prec = 64
        return prior.model_copy(update={"cash": prior.cash + prior.receivables,
                                        "receivables": Decimal(0), "pending_dividends": {}})


def dividend_claims(prior: PriorState, actions: tuple[CashDividend, ...]) -> dict[str, Decimal]:
    with localcontext() as context:
        context.prec = 64
        return {event.security_id: prior.positions[event.security_id].shares * event.cash_per_share
                for event in actions if event.security_id in prior.positions}


def shadow_cash_after_sale(cash: Decimal, shares: Decimal, raw_open: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 64
        return cash + shares * raw_open * SHADOW_SALE_FACTOR


def shadow_cash_after_sales(prior: PriorState, opening_prices: dict[str, Decimal]) -> Decimal:
    cash = prior.cash
    for symbol, raw_open in opening_prices.items():
        cash = shadow_cash_after_sale(cash, prior.positions[symbol].shares, raw_open)
    return cash


def apply_opening(
    prior: PriorState, opening_prices: dict[str, Decimal], opening_buy: OpeningBuy | None,
    *, prior_plan_id: str | None, buy_signal_close: Decimal | None,
) -> ShadowOpening:
    cash, positions = prior.cash, prior.positions
    if opening_prices:
        if prior_plan_id is None or not opening_prices.keys() <= positions.keys():
            raise PlanningRefused("UNSUPPORTED_OPENING_EXIT", "The opening exits must match holdings in the preceding plan")
        cash = shadow_cash_after_sales(prior, opening_prices)
        positions = {security: holding for security, holding in positions.items() if security not in opening_prices}
    if opening_buy is not None:
        entered = opening_buy.security_id
        if (prior_plan_id is None or opening_prices or buy_signal_close is None
                or entered in positions or len(positions) >= V5_SLOTS):
            raise PlanningRefused("UNSUPPORTED_OPENING_BUY", "The opening buy requires one new holding and a preceding plan")
        fill = shadow_admission(cash, opening_buy.intended_dollars, opening_buy.raw_open, buy_signal_close)
        if fill is None:
            raise PlanningRefused("UNAFFORDABLE_AT_OPEN", "The shadow admission could not buy one modeled share")
        return ShadowOpening(fill.cash, {**positions, entered: fill.position}, entered)
    return ShadowOpening(cash, positions)


@dataclass(frozen=True)
class MarkedClose:
    book: dict
    nav: Decimal
    continuing: dict[str, Decimal]

    def allocation(self, exposure: Decimal, *, include_entries: bool) -> dict:
        with localcontext() as context:
            context.prec = 64
            values = self.continuing
            if include_entries and "buys" in self.book:
                values = {**values, **{symbol: Decimal(amount) for symbol, amount in self.book["buys"].items()}}
            weights = {
                security: (exposure * value / self.nav).quantize(WEIGHT_UNIT, rounding=ROUND_DOWN)
                for security, value in values.items() if exposure
            }
            return {
                "target_core_exposure": decimal_text(exposure),
                "target_weights": {security: format(weight, "f") for security, weight in weights.items()},
                "cash_weight": f"{exposure - sum(weights.values()):.12f}",
            }


def plan_close(inputs: CloseInput, *, target_session: date | None = None, opening: ShadowOpening | None = None) -> dict:
    marked = mark_close(inputs, target_session=target_session, opening=opening, full_risk_only=True)
    return {**marked.book, **marked.allocation(Decimal(1), include_entries=False)}


def mark_close(inputs: CloseInput, *, target_session: date | None, full_risk_only: bool,
               opening: ShadowOpening | None = None) -> MarkedClose:
    snapshot, prior = inputs.snapshot, inputs.prior
    if full_risk_only != (prior.controller_mode == "full-risk-no-episode"):
        raise PlanningRefused("CONTROLLER_MODE_MISMATCH", "Use the matching planner for Sentinel inputs")
    target = target_session if target_session is not None else next_trading_session(inputs)
    candidate = inputs.admission_candidate
    opening_buy = inputs.opening_buy
    opening_prices = inputs.opening_prices()
    expected_symbols = set(prior.positions)
    if candidate is not None:
        expected_symbols.add(candidate)
    if opening_buy is not None:
        expected_symbols.add(opening_buy.security_id)
    if snapshot.closes.keys() != expected_symbols:
        raise PlanningRefused("INPUT_COVERAGE", "Closing prices must cover the owned and selected securities")
    if opening_buy is not None and candidate is not None and inputs.ranking is None:
        raise PlanningRefused("UNSUPPORTED_OPENING_BUY", "A new admission after an opening buy requires a frozen ranking")
    if opening is None:
        buy_signal_close = snapshot.closes[opening_buy.security_id].signal if opening_buy is not None else None
        opening = apply_opening(settle_dividend_cash(prior), opening_prices, opening_buy, prior_plan_id=inputs.prior_plan_id,
                                buy_signal_close=buy_signal_close)
    cash, positions, entered = opening.cash, opening.positions, opening.entered

    with localcontext() as context:
        context.prec = 64
        marked_values = {
            security: holding.shares * snapshot.closes[security].raw
            for security, holding in positions.items()
        }
        dividends = dividend_claims(prior, snapshot.corporate_actions)
        receivables = sum(dividends.values(), Decimal(0))
        nav = cash + sum(marked_values.values()) + receivables
        if full_risk_only and nav <= prior.peak_nav * STRESS_BOUNDARY:
            raise PlanningRefused("UNSUPPORTED_EXPOSURE",
                                  "This replay requires full exposure above the stress threshold")

        holdings, exits = {}, {}
        for security, holding in sorted(positions.items()):
            signal = snapshot.closes[security].signal
            peak = max(holding.peak_signal_close, signal)
            age = holding.sessions_held + (security != entered)
            holdings[security] = {
                "shares": decimal_text(holding.shares),
                "peak_signal_close": decimal_text(peak),
                "sessions_held": age,
            }
            if stop_triggered(signal, peak):
                exits[security] = decimal_text(holding.shares)
            elif not holding.review_completed and age >= REVIEW_AGE:
                raise PlanningRefused("UNSUPPORTED_REVIEW", f"Rank review is due for {security}")

        result = {
            "close_session": snapshot.session.isoformat(),
            "target_session": target.isoformat(),
            "shadow_cash": decimal_text(cash),
            "shadow_nav": decimal_text(nav),
            "holdings": holdings,
            "exits": exits,
        }
        if snapshot.corporate_actions or prior.pending_dividends:
            result["shadow_receivables"] = decimal_text(receivables)
            result["pending_dividends"] = {symbol: decimal_text(amount) for symbol, amount in dividends.items()}
        if candidate is not None:
            occupied = len(positions) + len(opening_prices)
            if candidate in positions or candidate in opening_prices or occupied >= V5_SLOTS or exits:
                raise PlanningRefused("UNSUPPORTED_ADMISSION", "The selected admission requires a vacant slot and a buy-only plan")
            intended = intended_admission(nav, cash, snapshot.closes[candidate].raw)
            if intended is None or (notional := admission_notional(intended, cash)) <= 0:
                raise PlanningRefused("ADMISSION_UNAFFORDABLE", "The selected candidate requires one affordable share and available cash")
            result["buys"] = {candidate: decimal_text(notional)}
        continuing = {security: marked_values[security] for security in holdings if security not in exits}
        return MarkedClose(result, nav, continuing)
