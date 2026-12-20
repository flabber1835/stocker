"""Reconstruct RC1 buy terms from a signed maximum and the original sale receipts."""

from decimal import Decimal, localcontext

from .alpaca_paper import PaperReadBlocked
from .planning import decimal_text


POLICY = "posted-sales-v1"


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")


def applied(db, selected, approval_id, legs, receipts, *, opening=False):
    """Resolve the approval's original funding policy without a broker call."""
    from . import rc1_posted

    if not rc1_posted.active(selected):
        return funded_legs(selected, legs, receipts, opening=opening)
    terms = rc1_posted.funded(db, selected, approval_id, legs, receipts)
    if opening:
        _require(all("approved_notional" in terms[s] for s in selected.plan.buys))
    return terms


def funded_legs(selected, legs, receipts, *, opening=False, lookup_symbol=None):
    """Return a derived view only. An incomplete sale prefix can still be backed up."""
    buys = selected.plan.buys
    funded = "funding" in selected.saved["proposal"]
    if buys.keys().isdisjoint(receipts) and not (funded and opening):
        return legs
    cash = cash_after_sales(selected, legs, receipts)
    if funded:
        legs = _allocation(selected, legs, receipts, cash)
        if any(Decimal(legs[name]["notional"]) <= 0 for name in buys):
            raise PaperReadBlocked("INSUFFICIENT_CASH")
    _verify_prefix(buys, legs, receipts, cash, lookup_symbol, funded=funded)
    return legs


def reviewed_caps(selected, legs, receipts, review):
    """Only verified wholly unattempted purchases may have a historical zero cap."""
    buys = selected.plan.buys.keys()
    if (review and buys.isdisjoint(receipts) and set(review["unattempted"].values()) == buys
            and not review.get("unsent") and not review.get("terminal")):
        return _allocation(selected, legs, receipts, cash_after_sales(selected, legs, receipts))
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


def remaining_limit(limit, before, notional, gross):
    """Keep fractional costs and never spend more than the posted balance."""
    return (before if limit is None else min(before, limit)) - max(notional, gross)


def _verify_prefix(buys, legs, receipts, cash, lookup_symbol, *, funded):
    """Check the attempted purchase prefix, including its last unresolved intent."""
    attempted = buys.keys() & receipts.keys()
    if not attempted:
        return
    with localcontext() as ctx:
        ctx.prec = 64
        limit = cash
        required = None if funded else sum(buys.values())
        for symbol in buys:
            _require(symbol in attempted)
            notional = Decimal(legs[symbol]["notional"])
            result = receipts[symbol]
            _require(result.get("cash_before") == decimal_text(cash))
            attempted.remove(symbol)
            # A lookup can resolve an existing order without proving it was affordable.
            if not attempted and symbol == lookup_symbol and result.get("status") == "unknown":
                break
            _require(notional <= min(cash, limit))
            if required is not None:
                _require(required <= cash)
                required -= notional
            if not attempted:
                break
            _require(result.get("status") == "reconciled")
            gross = Decimal(result["filled_shares"]) * Decimal(result["fill_price"])
            _require(gross.is_finite() and gross > 0)
            limit = remaining_limit(limit, cash, notional, gross)
            cash -= round(gross, 2)


def _allocation(selected, legs, receipts, cash):
    buys = selected.plan.buys
    _require(selected.saved["proposal"]["funding"] == POLICY and selected.plan.exits and buys)
    with localcontext() as ctx:
        ctx.prec = 64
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
