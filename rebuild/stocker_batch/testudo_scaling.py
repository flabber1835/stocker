"""Offline Testudo projection onto confirmed uninvested cash. No execution plan."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter

from . import rc1_fractional_sizing
from .alpaca_paper import ClosingEquity
from .paper_orders import valid_paper_symbol
from .planning import Contract, closing_calendar
from .sentinel_replay import Decision
from .testudo import Portfolio
from .v3_allocation import BILL

_EQUITY = TypeAdapter(ClosingEquity)


class Mark(Contract):
    model_config = ConfigDict(strict=True, revalidate_instances="always")
    session: date
    symbol: str
    asset_id: UUID
    raw_close: Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=9, allow_inf_nan=False)]


@dataclass(frozen=True)
class Scale:
    shadow_nav: Decimal
    exposure: Decimal
    stocks: Decimal
    bills: Decimal
    unallocated: Decimal
    budgets: dict[str, Decimal]
    entry_slots: dict[str, int]


def _check_close(portfolio: Portfolio, decision: Decision) -> None:
    book, state = portfolio.book, decision.checkpoint
    elapsed = portfolio.elapsed
    if not book.initialized or elapsed < 126:
        raise ValueError("require a mature Testudo book")
    target = Decimal("0.55") if state.divergence or state.owned_cap else Decimal(1)
    if state.recovering:
        target = Decimal(0)
    if (state.session != book.session or type(state.closes) is not int or state.closes != elapsed + 1
            or decision.next_open != closing_calendar(book.session).next_session(book.session).date()
            or any(type(flag) is not bool for flag in (state.divergence, state.owned_cap, state.recovering))
            or state.stress.defensive and not state.recovering
            or not isinstance(decision.target, Decimal) or not decision.target.is_finite()
            or decision.target != target):
        raise ValueError("inconsistent Testudo decision")
    if portfolio.band is not None and target != 0:
        raise ValueError("positive exposure requires no pending opening adjustment")


def scale(portfolio: Portfolio, decision: Decision, *, cash: Decimal, marks: dict[str, Mark]) -> Scale:
    """Use a caller-verified archive-to-asset mapping and the original fractional resize."""
    _check_close(portfolio, decision)
    if not isinstance(cash, Decimal):
        raise ValueError("require exact account cash")
    cash = _EQUITY.validate_python(str(cash))
    book = portfolio.book
    lots = (*book.holdings, *book.entries)
    ids = {lot.security_id for lot in lots}
    if (len(ids) != len(lots) or len({lot.issuer_id for lot in lots}) != len(lots)
            or BILL in ids or marks.keys() != ids | {BILL}):
        raise ValueError("ambiguous holdings or incomplete Testudo valuation")
    marks = {sid: Mark.model_validate(mark) for sid, mark in marks.items()}
    if (marks[BILL].symbol != BILL or len({m.symbol for m in marks.values()}) != len(marks)
            or len({m.asset_id for m in marks.values()}) != len(marks)
            or any(m.session != book.session or not m.asset_id.int or not valid_paper_symbol(m.symbol)
                   for m in marks.values())):
        raise ValueError("inconsistent Testudo marks")
    prices = {sid: mark.raw_close for sid, mark in marks.items()}
    with localcontext() as ctx:
        ctx.prec = 64
        nav = book.cash + sum(claim.amount for claim in book.claims)
        for lot in book.holdings:
            nav += lot.shares * prices[lot.security_id]
        allocation = rc1_fractional_sizing.allocate(
            book, nav, decision.target, cash=cash, balances={}, quotes=prices, resize=True, carry={})
        budgets = {marks[sid].symbol: amount for sid, amount in allocation.budgets.items() if amount}
        slots = {marks[sid].symbol: slot for sid, slot in allocation.entry_slots.items()}
        bills = budgets.get(BILL, Decimal(0))
        stocks = sum(budgets.values(), Decimal(0)) - bills
        core = cash * decision.target
        if allocation.retain or not (0 <= stocks <= core and 0 <= bills <= cash - core):
            raise ValueError("Testudo projection exceeds its allocation")
        return Scale(nav, decision.target, stocks, bills, cash - stocks - bills, budgets, slots)
