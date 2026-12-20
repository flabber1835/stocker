"""Offline qualification of one fractional PAPER purchase group."""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from .planning import V5_SLOTS

HEADROOM_CENTS = 100
MINIMUM_CENTS = HEADROOM_CENTS + 100  # $1 minimum principal


@dataclass(frozen=True)
class Purchase:
    security_id: str
    budget: Decimal
    notional: Decimal | None
    obligation_if_filled: Decimal
    status: Literal["funded", "clipped", "cash_residual", "pending_credit", "insufficient_cash"]


def _cents(value: Decimal) -> Fraction:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("expected a nonnegative finite dollar amount")
    return Fraction(value) * 100


def _dollars(cents: int) -> Decimal:
    return Decimal(f"{cents}e-2")


def allocate(budgets: dict[str, Decimal], entry_slots: dict[str, int], *,
             account_cash: Decimal, buying_power: Decimal, pending_credit: Decimal,
             reserved_debit: Decimal) -> tuple[Purchase, ...]:
    """Price admitted buys within remaining gross budgets and one fresh posted cash limit."""
    if (any(not isinstance(sid, str) or not sid for sid in budgets.keys() | entry_slots.keys())
            or any(type(slot) is not int or not 0 <= slot < V5_SLOTS for slot in entry_slots.values())
            or len(set(entry_slots.values())) != len(entry_slots)):
        raise ValueError("invalid purchase identity or opening slot")
    cash, power = _cents(account_cash), _cents(buying_power)
    if abs(cash - power) > 100:
        raise ValueError("cash and buying power disagree by more than one dollar")
    posted = min(cash - _cents(reserved_debit), power)
    future = posted + _cents(pending_credit)
    waiting = posted < MINIMUM_CENTS <= future
    available = max(0, posted // 1)
    purchases = []
    for sid in sorted(budgets, key=lambda name: (entry_slots.get(name, V5_SLOTS), name)):
        gross = _cents(budgets[sid])
        if gross.denominator != 1:
            raise ValueError("gross purchase budget must be in whole cents")
        remaining = int(gross)
        notional = None
        if remaining < MINIMUM_CENTS:
            status = "cash_residual"
        elif available < MINIMUM_CENTS:
            status = "pending_credit" if waiting else "insufficient_cash"
        else:
            reserved = min(available, remaining)
            notional = _dollars(reserved - HEADROOM_CENTS)
            available -= reserved
            remaining -= reserved
            status = "clipped" if remaining else "funded"
        obligation = _dollars(remaining) if remaining >= MINIMUM_CENTS else Decimal(0)
        purchases.append(Purchase(sid, budgets[sid], notional, obligation, status))
    return tuple(purchases)
