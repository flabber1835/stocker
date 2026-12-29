"""Common account rebalance arithmetic. The research book remains independent."""

from decimal import Decimal
from fractions import Fraction


def split(band, positions):
    mean = sum(band.weights) / len(band.weights)
    sales, deficits = {}, {}
    for sid, weight in zip(band.order, band.weights, strict=True):
        if weight > mean:
            fraction = Decimal(str((weight - mean) / weight))
            sale = ((positions[sid] * fraction * 10**9) // 1).scaleb(-9)
            if sale:
                sales[sid] = sale
        elif weight < mean:
            deficits[sid] = Decimal(str(mean - weight))
    return sales, deficits


def deferred(band, amounts):
    """Keep pre-band obligations separate. A trim reduces even an unfunded lot."""
    mean = sum(band.weights) / len(band.weights)
    pending = amounts.copy()
    for sid, weight in zip(band.order, band.weights, strict=True):
        if weight > mean and sid in pending:
            trim = Fraction(str((weight - mean) / weight))
            remaining = Fraction(pending[sid]) * (1 - trim)
            pending[sid] = Decimal(f"{remaining * 100 // 1}e-2")
    return pending


def budgets(cash, deficits):
    weights = {sid: Fraction(value) for sid, value in deficits.items()}
    if not weights or min(weights.values()) <= 0 or cash < 0:
        raise ValueError("invalid rebalance funding")
    total = sum(weights.values())
    return {sid: Decimal(f"{Fraction(cash) * weights[sid] * 100 // total}e-2") for sid in sorted(weights)}
