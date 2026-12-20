"""Translate verified fractional allocations into proposed PAPER legs."""

from decimal import Decimal, localcontext

from . import rc1_fractional_continuation, rc1_fractional_sizing, rc1_posted
from .paper_orders import valid_paper_symbol
from .planning import PlanningRefused, decimal_text
from .v3_allocation import BILL
from .wealth_v3 import Book


def _require(ok):
    if not ok:
        raise PlanningRefused("RC1_ACCOUNT_TARGETS_UNRESOLVED", "Confirm account scope and prior positions")


def build(plan, account, tickers, *, carry, omitted, reviewed_outside):
    """The caller verifies asset mappings, prior balances and original obligations."""
    try:
        return _build(plan, account, tickers, carry, omitted, reviewed_outside)
    except PlanningRefused:
        raise
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError, IndexError):
        raise PlanningRefused("RC1_ACCOUNT_TARGETS_UNRESOLVED", "Confirm the fractional allocation") from None


def _build(plan, account, tickers, carry, omitted, reviewed_outside):
    book = Book.model_validate(plan["shadow_book"])
    exposure = Decimal(plan["target_core_exposure"])
    prior = plan["prior_exposure"]
    resize = plan["resize_snapshot"] is not None
    original = plan["action_tickers"] | {BILL: BILL}
    _require(account.account.int and not (account.recover_from or account.reduce_only or plan.get("deferred"))
             and account.price_session == book.session and str(account.session) == plan["target_session"]
             and isinstance(prior, Decimal) and prior in (0, Decimal("0.55"), 1)
             and resize == ("formation" in plan or exposure != prior)
             and original.items() <= tickers.items() and tickers.keys() == original.keys() | reviewed_outside
             and len(tickers) == len(account.assets) == len(set(account.assets.values()))
             and set(tickers.values()) == account.assets.keys() == account.quotes.keys()
             and all(valid_paper_symbol(name) and uid.int for name, uid in account.assets.items())
             and account.balances.keys() <= account.assets.keys())
    ownership = rc1_fractional_continuation.ownership(plan, account.assets)
    balances = {sid: account.balances[name] for sid, name in tickers.items() if name in account.balances}
    if account.migration:
        account.migration.confirm(plan, account)
    elif "formation" in plan:
        _require(not balances and account.prior_equity == account.cash == Decimal(plan["formation"]["cash"]))
    else:
        held = {lot.security_id for lot in book.holdings} if prior else set()
        if prior < 1:
            held.add(BILL)
        _require(balances.keys() <= held and omitted <= held - balances.keys())
    _require((account.migration or not reviewed_outside) and (not omitted or "formation" not in plan))

    allocation = rc1_fractional_sizing.allocate(
        book, Decimal(plan["shadow_nav"]), exposure, cash=account.cash, balances=balances,
        quotes={sid: account.quotes[name] for sid, name in tickers.items()}, resize=resize,
        carry=carry, omitted=frozenset() if resize else omitted, reviewed_outside=reviewed_outside)
    return _proposal(account, exposure, tickers, ownership, balances, allocation, set() if resize else omitted)


def _proposal(account, exposure, tickers, ownership, balances, allocation, omitted):
    from .rc1_targets import _legs

    orders = []
    with localcontext() as ctx:
        ctx.prec = 64
        for sid in sorted(allocation.retain, key=tickers.get):
            keep = allocation.retain[sid]
            _require(0 <= keep < balances[sid])
            orders.append(dict(security_id=sid, shares=decimal_text(balances[sid] - keep), retain=decimal_text(keep)))
    buys, residuals = {}, {}
    for sid, budget in allocation.budgets.items():
        name = tickers[sid]
        _require(name in ownership and sid not in allocation.retain)
        if budget:
            buys[name] = budget
            orders.append(dict(security_id=sid, notional=decimal_text(budget)))
        else:
            residuals[name] = "0"
    # An entry below one cent or a target rounded to zero has no buy leg.
    for name, owner in ownership.items():
        sid = owner["security_id"]
        eligible = exposure < 1 if sid == BILL else exposure > 0
        if (eligible and sid not in omitted and name not in buys
                and not allocation.retain.get(sid, balances.get(sid))):
            residuals[name] = "0"
    slots = {tickers[sid]: slot for sid, slot in allocation.entry_slots.items()}
    result = dict(legs=_legs(orders, tickers, account), ownership=ownership, entry_slots=slots)
    if residuals:
        result["fractional_residuals"] = residuals
    if buys:
        result["funding"] = rc1_posted.POLICY
    return result
