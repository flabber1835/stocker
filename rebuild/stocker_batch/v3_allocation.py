"""Size a change of Sentinel exposure against the independent simulator account."""

from decimal import Decimal, ROUND_DOWN, localcontext

from .planning import MarkedClose, PlanningRefused, decimal_text
from .simulator import SHARE_DECIMAL_PLACES
from .wealth_v3 import Book

BILL = "BIL"
SHARE_UNIT = Decimal(f"1e-{SHARE_DECIMAL_PLACES}")


def _positive(prices: dict, sid: str) -> Decimal:
    price = prices.get(sid)
    if price is None or not price.is_finite() or price <= 0:
        raise PlanningRefused("V3_PRICE_MISSING", "Require a positive valuation for every affected security")
    return price


def transition(book: Book, nav: Decimal, exposure: Decimal, marks: dict[str, Decimal], *,
               cash: Decimal, balances: dict[str, Decimal], quotes: dict[str, Decimal],
               cap_entries: bool = False, reviewed_outside: frozenset[str] = frozenset()) -> list[dict]:
    """Size one transition. A supervised handover may also identify held entrants and obsolete names."""
    owned = {h.security_id for h in book.holdings}
    entries = {e.security_id: e.intended for e in sorted(book.entries, key=lambda e: e.slot)}
    if (BILL in owned or BILL in entries or balances.keys() - owned - {BILL} != reviewed_outside
            or cash < 0 or any(q <= 0 for q in balances.values())):
        raise PlanningRefused("V3_ACCOUNT_MISMATCH", "Review the simulated account and sleeve identities")
    if nav <= 0 or exposure not in (0, Decimal("0.55"), 1):
        raise PlanningRefused("V3_ALLOCATION_INVALID", "Expected positive shadow NAV and a Sentinel target")
    with localcontext() as ctx:
        ctx.prec = 64
        values = {}
        for lot in book.holdings:
            if not lot.exit_reason and exposure:
                sid = lot.security_id
                values[sid] = values.get(sid, 0) + lot.shares * _positive(marks, sid)
        if cap_entries and exposure:
            remaining = nav - sum(values.values())
            for sid, limit in entries.items():
                if remaining <= 0:
                    raise PlanningRefused("V3_ALLOCATION_INVALID", "No Core budget remains for an admission")
                entries[sid] = min(limit, remaining)
                remaining -= entries[sid]
        close = MarkedClose({"buys": entries}, nav, dict(sorted(values.items())))
        allocation = close.allocation(exposure, include_entries=True)
        if Decimal(allocation["cash_weight"]) < 0:
            raise PlanningRefused("V3_ALLOCATION_INVALID", "Core targets exceed the available allocation")
        weights = {sid: Decimal(w) for sid, w in allocation["target_weights"].items()}
        if exposure < 1:
            weights[BILL] = 1 - exposure

        equity = cash + sum(q * _positive(quotes, sid) for sid, q in balances.items())
        if equity <= 0:
            raise PlanningRefused("V3_ACCOUNT_MISMATCH", "Expected a funded simulator account")
        sales, buys = [], []
        for sid in [*weights, *sorted(balances.keys() - weights.keys())]:
            price = _positive(quotes, sid)
            target = equity * weights.get(sid, 0)
            held = balances.get(sid, Decimal(0))
            delta = target - held * price
            leg = dict(security_id=sid, opening_price=decimal_text(price))
            if delta < 0:
                retain = (target / price).quantize(SHARE_UNIT, rounding=ROUND_DOWN)
                sales.append(dict(leg, shares=decimal_text(held - retain), retain=decimal_text(retain)))
            elif delta >= Decimal("0.01"):
                amount = delta.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
                buys.append(dict(leg, notional=decimal_text(amount), starting_shares=decimal_text(held)))
        return sorted(sales, key=lambda leg: leg["security_id"]) + buys
