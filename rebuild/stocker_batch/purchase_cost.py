"""Pure PAPER principal and rounding rules shared by rehearsal and settlement."""

from decimal import Decimal
from fractions import Fraction

TERMINAL_WITHOUT_FULL_FILL = {"canceled", "expired", "rejected"}
FILL_TOLERANCE = Decimal("0.01")


def realized_buy_cost(shares: Decimal, price: Decimal) -> Fraction:
    return round(Fraction(shares) * Fraction(price), 2)


def full_buy_cost_matches(notional: Decimal, realized: Fraction) -> bool:
    return abs(realized - Fraction(notional)) <= Fraction(FILL_TOLERANCE)


def filled_buy_matches(notional: Decimal, shares: Decimal, price: Decimal) -> bool:
    if any(not value.is_finite() or value <= 0 for value in (shares, price)):
        return False
    return full_buy_cost_matches(notional, realized_buy_cost(shares, price))


def buy_cost_matches(notional, realized, broker, *, funded, approved=True, fractional=False):
    """Apply the same cent limits to acknowledgements and replayed fills."""
    if funded and fractional and approved and broker == "filled":
        return realized > 0 and Fraction(notional) - Fraction(realized) in (0, Fraction(1, 100))
    if funded and (realized > notional or broker == "filled" and realized != notional):
        return False
    if approved and broker in TERMINAL_WITHOUT_FULL_FILL and realized >= notional:
        return False
    if broker == "filled":
        return full_buy_cost_matches(notional, realized)
    return realized <= notional + FILL_TOLERANCE
