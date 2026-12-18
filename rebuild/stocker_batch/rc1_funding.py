"""Reconstruct RC1 buy terms from a signed maximum and the original sale receipts."""

from decimal import Decimal, localcontext

from .alpaca_paper import PaperReadBlocked
from .planning import decimal_text


POLICY = "posted-sales-v1"


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")


def funded_legs(selected, legs, receipts, *, opening=False):
    """Return a derived view only. An incomplete sale prefix can still be backed up."""
    proposal = selected.saved["proposal"]
    sales, buys = selected.plan.exits, selected.plan.buys
    if "funding" not in proposal or not opening and buys.keys().isdisjoint(receipts):
        return legs
    result = _allocation(selected, legs, receipts)
    if any(Decimal(result[name]["notional"]) <= 0 for name in buys):
        raise PaperReadBlocked("INSUFFICIENT_CASH")
    return result


def reviewed_caps(selected, legs, receipts, review):
    """Only verified wholly unattempted purchases may have a historical zero cap."""
    buys = selected.plan.buys.keys()
    if (review and buys.isdisjoint(receipts) and set(review["unattempted"].values()) == buys
            and not review.get("unsent") and not review.get("terminal")):
        return _allocation(selected, legs, receipts)
    return funded_legs(selected, legs, receipts, opening=True)


def cash_after_sales(selected, legs, receipts):
    """Start from approved cash, including only confirmed sales from this batch."""
    with localcontext() as ctx:
        ctx.prec = 64
        cash = Decimal(selected.saved["proposal"]["account"]["cash"])
        _require(cash.is_finite() and cash >= 0)
        for symbol, shares in selected.plan.exits.items():
            sale = receipts.get(symbol)
            _require(sale and sale["status"] == "reconciled" and sale["broker_status"] == "filled"
                     and sale["security_id"] == symbol and sale["asset_id"] == legs[symbol]["asset_id"]
                     and Decimal(sale["filled_shares"]) == shares and sale["remaining_shares"] == legs[symbol]["retain"])
            price = Decimal(sale["fill_price"])
            _require(price.is_finite() and price > 0)
            cash += round(shares * price, 2)
        return cash


def _allocation(selected, legs, receipts):
    buys = selected.plan.buys
    _require(selected.saved["proposal"]["funding"] == POLICY and selected.plan.exits and buys)
    with localcontext() as ctx:
        ctx.prec = 64
        cash = cash_after_sales(selected, legs, receipts)
        total = sum(buys.values()) * 100
        available = min(int(cash * 100), total)
        result = legs.copy()
        for symbol, maximum in buys.items():
            # Floor in integer cents, including at exact pro-rata boundaries.
            cents = maximum * 100
            _require(cents == int(cents))
            amount = (cents * available // total) / 100
            _require(amount >= 0)
            terms = dict(approved_notional=decimal_text(maximum), notional=decimal_text(amount),
                         cash_before=decimal_text(cash))
            if symbol in receipts:
                _require(all(receipts[symbol].get(k) == v for k, v in terms.items()))
            result[symbol] = legs[symbol] | terms
            cash -= amount
        return result
