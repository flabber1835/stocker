"""Cash-only Max illustration. Return coarse group counts, never a purchase plan."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal, localcontext
import re

from stocker_batch import aegis_books as books, rc1_fractional_funding as funding
from stocker_batch import rc1_fractional_sizing as sizing, rc1_posted
from stocker_batch.aegis_books import require
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.planning import closing_calendar, decimal_text
from stocker_batch.postgres import canonical_json
from stocker_batch.testudo import Portfolio
from stocker_batch.testudo_scaling import Mark
from stocker_batch.v3_allocation import BILL


def _read(model):
    require(model["blocked"] is False and all(re.fullmatch("[0-9a-f]{64}", model[key])
                                              for key in ("lineage", "shared_sha256", "receipt")))
    portfolio = Portfolio.model_validate_json(canonical_json(model["portfolio"]))
    book = portfolio.book
    calendar = closing_calendar(book.session)
    opening = calendar.next_session(book.session).date()
    due = calendar.session_close(opening).to_pydatetime() + timedelta(minutes=45)
    require(model["close"] == str(book.session) and model["next"] == str(opening)
            and type(model["deadline"]) is int and model["deadline"] == int(due.timestamp() * 1000))
    require(isinstance(model["target"], str) and isinstance(model["nav"], str))
    target = Decimal(model["target"])
    require(target.is_finite() and 0 <= target <= 1 and decimal_text(target) == model["target"]
            and book.initialized and portfolio.elapsed >= 126 and not book.pending
            and not (target and portfolio.band))

    lots = books.lots(book)
    ids = {lot.security_id for lot in lots}
    marks = {sid: Mark.model_validate_json(canonical_json(m)) for sid, m in model["marks"].items()}
    require(not ids.intersection({BILL, "SENTINEL:BIL"}) and marks.keys() == ids | {BILL}
            and len({(lot.security_id, lot.issuer_id) for lot in lots}) == len(ids)
            and len({lot.issuer_id for lot in lots}) == len(ids)
            and marks[BILL].symbol == BILL and len({m.symbol for m in marks.values()}) == len(marks)
            and len({m.asset_id for m in marks.values()}) == len(marks)
            and all(m.session == book.session and m.asset_id.int and valid_paper_symbol(m.symbol)
                    for m in marks.values()))
    equities = {lot.security_id for lot in book.holdings if target and not lot.exit_reason}
    equities.update(item.security_id for item in book.entries if target)
    require(model["assets"] == [dict(id=str(marks[sid].asset_id), symbol=marks[sid].symbol)
                                for sid in [*sorted(equities), BILL]])
    prices = {sid: m.raw_close for sid, m in marks.items()}
    nav = books.value(book, {sid: {"raw": price} for sid, price in prices.items()})
    require(nav > 0 and nav == Decimal(model["nav"]))
    return book, nav, prices, target, equities


def _reserve_rounding(allocation: sizing.Allocation, capacity: Decimal, marks: dict) -> sizing.Allocation:
    """Before sealing only. Never cover an allocation or cash shortfall by clipping."""
    budgets = allocation.budgets
    minimum = Decimal(funding.MINIMUM_CENTS).scaleb(-2)
    if not budgets or any(amount < minimum for amount in budgets.values()):
        return allocation
    spare = capacity - sum(budgets.values(), Decimal(0))
    if spare < 0:
        return allocation
    missing = rc1_posted.rounding_buffer(budgets, capacity) - spare
    if missing <= 0:
        return allocation
    require(missing <= Decimal("0.10") and missing == missing.quantize(Decimal("0.01")))
    # Plan._ordered sorts unique stock symbols before BIL. Preserve the
    # allocator's own entry-slot iteration order for the separate preview.
    last = max(budgets, key=lambda sid: (sid == BILL, marks[sid]["symbol"]))
    if budgets[last] - missing < minimum:
        return allocation
    return replace(allocation, budgets={**budgets, last: budgets[last] - missing})


def _funded(allocation, capacity):
    # Preserve the opening allocator's permanent-ID priority, including its
    # distinct key for the defensive sleeve. Never spend pending proceeds.
    gross = {sizing._key(sid): amount for sid, amount in allocation.budgets.items()}
    reserve = rc1_posted.rounding_buffer(gross, capacity)
    group = funding.allocate(gross, allocation.entry_slots, account_cash=capacity, buying_power=capacity,
                             pending_credit=Decimal(0), reserved_debit=reserve)
    headroom = Decimal(funding.HEADROOM_CENTS).scaleb(-2)
    require([p.security_id for p in group] == list(gross))
    return (sum(gross.values()) + reserve <= capacity
            and all(p.status == "funded" and p.notional is not None and p.notional >= 1
                    and p.notional + headroom == p.budget == gross[p.security_id]
                    and not p.obligation_if_filled for p in group))


def rehearse(model: dict, capacity: Decimal) -> dict:
    """Use only the already floored, smaller observed cash and buying power."""
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            require(isinstance(capacity, Decimal) and capacity.is_finite() and capacity >= 0
                    and capacity == capacity.quantize(Decimal("0.01")))
            book, nav, prices, target, equities = _read(model)
            required = equities | ({BILL} if target < 1 else set())
            require(required)
            if not capacity:
                return dict(funding="unfunded", equities=0, sleeve=False)
            allocation = sizing._allocate(book, nav, target, cash=capacity, balances={}, quotes=prices,
                                          resize=True, carry={}, max_episodes=True)
            buys = allocation.budgets
            sleeve = buys.get(BILL, Decimal(0))
            core = capacity * target
            require(not allocation.retain and buys.keys() <= required
                    and 0 <= sum(buys.values()) - sleeve <= core and 0 <= sleeve <= capacity - core)
            # Flooring may omit an entire entrant or sleeve. Never count a
            # partial basket or distribute unused shadow cash to other names.
            if buys.keys() != required:
                return dict(funding="insufficient", equities=0, sleeve=False)
            allocation = _reserve_rounding(allocation, capacity, model["marks"])
            if not _funded(allocation, capacity):
                return dict(funding="insufficient", equities=0, sleeve=False)
            return dict(funding="illustrated", equities=len(equities), sleeve=BILL in required)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return dict(funding="model_blocked", equities=0, sleeve=False)
