"""Explicit supervised sales for the current decision. Never initiate a purchase."""

from decimal import Decimal

from .paper_orders import valid_paper_symbol
from .planning import PlanningRefused, decimal_text
from .v3_allocation import BILL
from .wealth_v3 import Book


def _invalid():
    return PlanningRefused("RC1_REDUCTIONS_UNCONFIRMED", "Require a proven set of current Core sales")


def sales(plan, account, identities):
    """The caller verifies the current publication, lack of events and prior PAPER evidence."""
    from . import rc1_targets

    book = Book.model_validate(plan["shadow_book"])
    prior, target = plan["prior_exposure"], Decimal(plan["target_core_exposure"])
    tickers = plan["action_tickers"]
    held = {lot.security_id for lot in book.holdings}
    names = held | {entry.security_id for entry in book.entries}
    if (account.reduce_only is not True or not account.account.int or not book.initialized
            or plan["target_session"] != str(account.session) or "formation" in plan or plan.get("deferred")
            or prior not in (1, Decimal("0.55")) or target not in (0, Decimal("0.55"), 1) or target > prior
            or (plan["resize_snapshot"] is not None) != (prior != target)
            or len(held) != len(book.holdings) or BILL in names or names != tickers.keys()
            or len(account.assets) != len(names) + 1 or set(tickers.values()) | {BILL} != account.assets.keys()
            or any(not valid_paper_symbol(t) or not uid.int for t, uid in account.assets.items())
            or len(set(account.assets.values())) != len(account.assets)
            or not account.quotes.keys() <= account.assets.keys()
            or any(str(account.assets[t]) != sid or identities.get(sid, sid) != sid for sid, t in tickers.items())):
        raise _invalid()
    owned = {tickers[sid] for sid in held}
    if account.balances.keys() != (owned if prior == 1 else owned | {BILL}):
        raise _invalid()

    if not target and account.quotes.keys() != account.assets.keys():
        # The controller's zero target fixes every sale in shares. No price
        # is needed or invented for the suppressed BIL purchase.
        legs = [dict(symbol=s, asset_id=str(account.assets[s]), starting_shares=decimal_text(account.balances[s]),
                     shares=decimal_text(account.balances[s]), retain="0") for s in sorted(owned)]
        purchases = [dict(symbol=BILL, asset_id=str(account.assets[BILL]),
                          starting_shares=decimal_text(account.balances.get(BILL, Decimal(0))))]
    else:
        if target != prior and account.quotes.keys() != account.assets.keys():
            raise _invalid()
        ordinary = rc1_targets._size(plan, account, identities=identities)
        legs = [leg for leg in ordinary if "shares" in leg]
        purchases = [leg for leg in ordinary if "notional" in leg]
    if not legs or any(leg["symbol"] not in owned for leg in legs):
        raise _invalid()
    return legs, [dict(leg, reason="supervised_reductions_only") for leg in purchases]
