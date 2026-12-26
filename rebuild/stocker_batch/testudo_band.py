"""Testudo's one-opening adjustment of the existing shadow lots."""

from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Annotated

from pydantic import Field, model_validator

from .planning import Contract, SHADOW_ENTRY_FACTOR, SHADOW_SALE_FACTOR, V5_SLOTS
from .ranking import Name, RankedSecurity
from .v3_actions import Settlement
from .v3_entries import Holding, Quote

if TYPE_CHECKING:
    from .wealth_v3 import Book


Weight = Annotated[float, Field(strict=True, gt=0, le=1, allow_inf_nan=False)]


def _triggered(weights):
    mean = sum(weights) / len(weights)
    return sum(w - mean for w in weights if w > mean) > 0.075 + 1e-9


class Band(Contract):
    order: tuple[Name, ...] = Field(min_length=2, max_length=V5_SLOTS)
    weights: tuple[Weight, ...]

    @model_validator(mode="after")
    def check_weights(self):
        if (len(set(self.order)) != len(self.order) or len(self.order) != len(self.weights)
                or sum(self.weights) > 1 + 1e-12 or not _triggered(self.weights)):
            raise ValueError("invalid Testudo closing weights")
        return self

    def execute(self, held: tuple[Holding, ...], quotes: dict[str, Quote],
                settled: Settlement) -> tuple[tuple[Holding, ...], Decimal]:
        """Spend only the proceeds of these trims. The caller consumes the instruction once."""
        if (settled.released or set(self.order).intersection(settled.terminal)
                or tuple(h.security_id for h in held) != self.order
                or any(h.exit_reason or h.security_id not in quotes for h in held)):
            return held, Decimal(0)

        # Preserve the study's binary float arithmetic up to the sizing boundary.
        mean = sum(self.weights) / len(self.weights)
        lots = list(held)
        deficits = {}
        with localcontext() as ctx:
            ctx.prec = 64
            sold = cost = Decimal(0)
            for i, (lot, weight) in enumerate(zip(held, self.weights)):
                if weight > mean:
                    fraction = Decimal(str((weight - mean) / weight))
                    shares = ((lot.shares * fraction * 10**9) // 1).scaleb(-9)
                    sold += shares * quotes[lot.security_id].raw_open
                    lots[i] = lot.model_copy(update={"shares": lot.shares - shares})
                elif weight < mean:
                    deficits[i] = Decimal(str(mean - weight))

            net = sold * SHADOW_SALE_FACTOR / SHADOW_ENTRY_FACTOR
            total = sum(deficits.values())
            for i, deficit in deficits.items():
                lot = held[i]
                price = quotes[lot.security_id].raw_open
                budget = net * deficit / total
                shares = ((budget * 10**9) // price).scaleb(-9)
                cost += shares * price
                lots[i] = lot.model_copy(update={"shares": lot.shares + shares})
            dust = sold * SHADOW_SALE_FACTOR - cost * SHADOW_ENTRY_FACTOR
            if dust < 0:
                raise ValueError("Testudo adjustment exceeded sale proceeds")
            return tuple(lots), dust


def propose(book: "Book", securities: dict[str, RankedSecurity], nav: Decimal, elapsed: int) -> Band | None:
    if (elapsed < 126 or not book.initialized or book.entries or book.preference or book.pending
            or len(book.holdings) < 2 or any(h.exit_reason for h in book.holdings)):
        return None
    order = tuple(h.security_id for h in book.holdings)
    if len(set(order)) != len(order):
        return None
    if not nav.is_finite() or nav <= 0:
        raise ValueError("invalid Testudo NAV")
    weights = []
    with localcontext() as ctx:
        ctx.prec = 64
        for lot in book.holdings:
            row = securities.get(lot.security_id)
            if row is None or row.raw_close is None or row.issuer_id != lot.issuer_id:
                raise ValueError("missing or mismatched Testudo valuation")
            weights.append(float(lot.shares * row.raw_close / nav))
    if sum(weights) > 1 + 1e-12:
        raise ValueError("Testudo holdings exceed NAV")
    return Band(order=order, weights=tuple(weights)) if _triggered(weights) else None
