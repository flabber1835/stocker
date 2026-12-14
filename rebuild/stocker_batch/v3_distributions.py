"""Reviewed stock, mixed consideration and spin-off terms for V3."""

from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import model_validator

from .planning import SHADOW_SALE_FACTOR, Contract
from .ranking import Name
from .v3_entries import Amount, Count, Holding, Quote


class Distribution(Contract):
    security_id: Name
    ratio: Amount
    residual_price: Amount | None = None

    def delivery(self, shares: Fraction) -> tuple[int, Decimal]:
        entitlement = shares * Fraction(self.ratio)
        whole = int(entitlement)
        remainder = entitlement - whole
        if remainder and self.residual_price is None:
            raise ValueError("fractional consideration requires reviewed cash-in-lieu terms")
        return whole, Decimal(remainder.numerator) * (self.residual_price or 0) / remainder.denominator


class Spin(Distribution):
    kind: Literal["spin"] = "spin"
    child: Name


class Conversion(Distribution):
    kind: Literal["conversion"] = "conversion"
    delivered: Name
    issuer_id: Name
    source_scale: Amount
    cash_per_share: Amount | None = None
    rounding: Literal["floor", "half_up"] = "floor"
    credit: Literal["close", "open"] = "close"
    delay: Count = 0

    def delivery(self, shares: Fraction) -> tuple[int, Decimal]:
        if self.rounding == "half_up":
            return int(shares * Fraction(self.ratio) + Fraction(1, 2)), Decimal(0)
        return super().delivery(shares)

    @model_validator(mode="after")
    def check_terms(self):
        if self.credit == "open" and self.delay:
            raise ValueError("opening consideration cannot also be delayed")
        if self.rounding == "half_up" and self.residual_price is not None:
            raise ValueError("rounded delivery cannot also pay a residual")
        return self


def opening(quotes: dict[str, Quote], sid: str) -> Quote:
    if sid not in quotes:
        raise ValueError("distribution requires opening evidence")
    return quotes[sid]


def rebase(lot: Holding, factor: Decimal, **changes) -> Holding:
    return Holding(**{**lot.model_dump(), **changes, "entry_signal": lot.entry_signal * factor,
                      "peak": None if lot.peak is None else lot.peak * factor})


def convert(lots: list[Holding], event: Conversion, quotes: dict[str, Quote]):
    """Round once across episodes, then apportion the delivered equity."""
    target = opening(quotes, event.delivered)
    owned = sum(Fraction(h.shares) for h in lots)
    total = Decimal(owned.numerator) / owned.denominator
    units, residual = event.delivery(owned)
    cash = residual + total * (event.cash_per_share or 0)
    if not units:
        return [], cash

    if cash:
        package = cash + units * target.raw_open
        factor = total * target.signal_open / (package * event.source_scale)
    else:
        # A stock-only exchange changes price units at the contractual ratio.
        factor = target.signal_open / (target.raw_open * event.ratio * event.source_scale)
    left = Decimal(units)
    delivered = []
    for i, lot in enumerate(lots):
        allocation = left if i == len(lots) - 1 else units * lot.shares / total
        delivered.append(rebase(lot, factor, shares=allocation, security_id=event.delivered,
                                issuer_id=event.issuer_id))
        left -= allocation
    return delivered, cash


def liquidate_children(lots: list[Holding], events: list[Spin], quotes: dict[str, Quote]):
    parent_open = opening(quotes, lots[0].security_id).raw_open
    total = sum(Fraction(h.shares) for h in lots)
    proceeds = value = Decimal(0)
    for event in sorted(events, key=lambda item: item.child):
        price = opening(quotes, event.child).raw_open
        units, residual = event.delivery(total)
        proceeds += units * price * SHADOW_SALE_FACTOR + residual
        value += event.ratio * price
    factor = parent_open / (parent_open + value)
    return [rebase(lot, factor) for lot in lots], proceeds
