"""Fractional purchases in the offline Wealth Core V3 shadow book."""

from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from .planning import (ADMISSION_CASH_EPSILON, ADMISSION_RESERVE, SHADOW_ENTRY_FACTOR,
                       V5_SLOTS, Contract, admission_notional)
from .ranking import Name

Amount = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
Slot = Annotated[int, Field(strict=True, ge=0, lt=V5_SLOTS)]
Count = Annotated[int, Field(strict=True, ge=0)]


class Seat(Contract):
    slot: Slot
    security_id: Name
    issuer_id: Name


class Entry(Seat):
    intended: Amount


class Holding(Seat):
    shares: Amount
    entry_signal: Amount
    peak: Amount | None = None
    age: Count = 0
    reviewed: StrictBool = False
    exit_reason: Literal["stop", "review"] | None = None


class Quote(Contract):
    raw_open: Annotated[Amount, Field(max_digits=20, decimal_places=9)]
    signal_open: Amount


def target_dollars(nav: Decimal, spendable: Decimal) -> Decimal | None:
    """Current price and leadership are certified separately by ranking."""
    with localcontext() as ctx:
        ctx.prec = 64
        if not nav.is_finite() or not spendable.is_finite() or nav <= 0 or not 0 <= spendable <= nav:
            raise ValueError("invalid shadow capital")
        if spendable - nav * ADMISSION_RESERVE <= ADMISSION_CASH_EPSILON:
            return None
        return nav / V5_SLOTS


def fill_entries(cash: Decimal, entries: tuple[Entry, ...],
                 quotes: dict[str, Quote]) -> tuple[Decimal, tuple[Holding, ...]]:
    """Apply priced, uncancelled opening admissions to post-sale settled cash."""
    if not cash.is_finite() or cash < 0:
        raise ValueError("invalid available cash")
    for key in ("slot", "security_id", "issuer_id"):
        if len({getattr(order, key) for order in entries}) != len(entries):
            raise ValueError(f"duplicate admission {key}")
    purchases = []
    with localcontext() as ctx:
        ctx.prec = 64
        for order in sorted(entries, key=lambda item: item.slot):
            quote = quotes.get(order.security_id)
            if quote is None:
                raise ValueError("missing opening quote")
            budget = admission_notional(order.intended, cash)
            unit_cost = quote.raw_open * SHADOW_ENTRY_FACTOR
            # Integer division avoids rounding a near-boundary quantity up.
            shares = ((budget * 10**9) // unit_cost).scaleb(-9)
            if shares:
                purchases.append(Holding(slot=order.slot, security_id=order.security_id,
                                         issuer_id=order.issuer_id, shares=shares,
                                         entry_signal=quote.signal_open))
                cash -= shares * unit_cost
    return cash, tuple(purchases)
