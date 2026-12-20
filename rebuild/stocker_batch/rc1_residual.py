"""Compute current account differences. No broker, publication or order authority."""

from decimal import Decimal, localcontext

from . import v3_allocation, v3_history, v3_open
from .planning import PlanningRefused, V5_SLOTS, decimal_text
from .v3_allocation import BILL
from .wealth_v3 import Book


def invalid():
    return PlanningRefused("RC1_RECOVERY_UNPROVEN", "Review the prior opening, ownership and latest target")


def _exit(sid, shares):
    return dict(security_id=sid, shares=decimal_text(shares), retain="0")


def fractional(plan, account, marks, balances, quotes, *, resize, omitted, carry, spent):
    """Keep supervised opening marks and apply the continuing gross caps once."""
    from .rc1_fractional_sizing import Allocation

    book = Book.model_validate(plan["shadow_book"])
    exposure = Decimal(plan["target_core_exposure"])
    held = {h.security_id for h in book.holdings}
    current = {h.security_id for h in book.holdings if not h.exit_reason}
    entries = {e.security_id: e.slot for e in book.entries}
    wanted = current | entries.keys() if exposure else set()
    if exposure < 1:
        wanted.add(BILL)
    outside = balances.keys() - held - {BILL}
    if (plan.get("deferred") or len(held) != len(book.holdings) or held & entries.keys()
            or len(entries) != len(book.entries) or entries.keys() & balances.keys()
            or not carry.keys() <= wanted or omitted & (balances.keys() | carry.keys())
            or not spent <= balances.keys() or spent & carry.keys()
            or not omitted <= current or quotes.keys() != held | entries.keys() | outside | {BILL}):
        raise invalid()
    with localcontext() as ctx:
        ctx.prec = 64
        orders = v3_allocation.transition(book, Decimal(plan["shadow_nav"]), exposure, marks,
                                          cash=account.cash, balances=balances, quotes=quotes,
                                          cap_entries=True, reviewed_outside=frozenset(outside))
        targets = {o["security_id"]: Decimal(o["notional"]) for o in orders if "notional" in o}
        retain = {o["security_id"]: Decimal(o["retain"]) for o in orders if "shares" in o
                  and (resize or o["security_id"] not in wanted)}
        if resize:
            budgets = {sid: min(amount, carry.get(sid, amount)) for sid, amount in targets.items()
                       if sid not in omitted and sid not in spent}
        else:
            budgets = dict(carry)
            if BILL in targets and BILL not in balances and BILL not in carry:
                budgets[BILL] = targets[BILL]
            equity = account.cash + sum(q * quotes[sid] for sid, q in balances.items())
            held_value = sum(balances[sid] * quotes[sid] for sid in current & balances.keys())
            available = max(Decimal(0), equity * exposure - held_value - sum(carry.values()))
            missing = wanted - balances.keys() - omitted - carry.keys() - {BILL}
            slot = (v3_history.slot_budget(account.prior_equity) * exposure * 100 // 1) / 100
            for sid in sorted(missing, key=lambda s: (entries.get(s, V5_SLOTS), s)):
                amount = min(targets.get(sid, Decimal(0)), (available * 100 // 1) / 100)
                if sid in current:
                    amount = min(amount, slot)
                budgets[sid] = amount
                available -= amount
        slots = {sid: slot for sid, slot in entries.items() if budgets.get(sid)}
        priority = sorted(budgets, key=lambda s: (slots.get(s, V5_SLOTS), "SENTINEL:BIL" if s == BILL else s))
        return Allocation(retain, {sid: budgets[sid] for sid in priority}, slots)


def remaining(plan, account, marks, balances, quotes, *, resize, omitted, unfinished):
    """All mappings use permanent security IDs. The caller verifies the recovery basis."""
    with localcontext() as ctx:
        ctx.prec = 64
        book = Book.model_validate(plan["shadow_book"])
        exposure = Decimal(plan["target_core_exposure"])
        held = {h.security_id for h in book.holdings}
        current = {h.security_id for h in book.holdings if not h.exit_reason}
        entrants = {e.security_id for e in book.entries}
        wanted = current | entrants if exposure else set()
        if (exposure not in (0, Decimal("0.55"), 1) or plan.get("deferred")
                or len(held) != len(book.holdings) or held & entrants or entrants & balances.keys()
                or omitted & balances.keys() or BILL in held | entrants
                or any(q <= 0 for q in balances.values()) or account.cash < 0):
            raise invalid()

        # An obsolete security is absent from the current book. Its proceeds
        # count towards marked equity, never towards available purchase cash.
        outside = balances.keys() - held - {BILL}
        sells = [_exit(sid, balances[sid]) for sid in sorted(outside)]
        if exposure < 1 and (BILL not in balances or BILL in unfinished):
            resize = True
        if not exposure and not resize and not (balances.keys() - {BILL}):
            return []
        missing = current - balances.keys() - omitted if exposure else set()
        if resize or missing:
            if any(quotes.get(s, 0) <= 0 for s in balances.keys() | wanted | ({BILL} if exposure < 1 else set())):
                raise invalid()
            value = sum(balances[s] * quotes[s] for s in outside)
            orders = v3_allocation.transition(
                book, Decimal(plan["shadow_nav"]), exposure, marks, cash=account.cash + value,
                balances={s: q for s, q in balances.items() if s not in outside},
                quotes=quotes, cap_entries=True)
            if resize:
                # Explicit omissions persist until the caller establishes a
                # new exposure and sends every admission for a fresh check.
                return sells + [o for o in orders if o["security_id"] not in omitted]
            amounts = {o["security_id"]: Decimal(o["notional"]) for o in orders if "notional" in o}
        else:
            amounts = {}
        for sid in sorted(held & balances.keys() - wanted):
            sells.append(_exit(sid, balances[sid]))
        if exposure == 1 and BILL in balances:
            sells.append(_exit(BILL, balances[BILL]))
        if not exposure:
            return sells
        limit = Decimal(v3_open.dollars(v3_history.slot_budget(account.prior_equity), exposure))
        buys = []
        for lot in sorted((*book.holdings, *book.entries), key=lambda l: l.slot):
            sid = lot.security_id
            if sid not in wanted or sid in omitted:
                continue
            if sid in entrants:
                amount = limit
            elif sid in missing:
                amount = min(limit, amounts.get(sid, Decimal(0)), unfinished.get(sid, limit))
            elif sid in unfinished:
                amount = min(limit, unfinished[sid])
            else:
                continue
            if amount < Decimal(".01") or amount != round(amount, 2):
                raise invalid()
            buys.append(dict(security_id=sid, notional=decimal_text(amount)))
        return sells + buys
