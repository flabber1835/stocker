"""Held, one-way conversion from a verified Max projection and reconciled inventory."""

from datetime import date
from decimal import Decimal, ROUND_FLOOR, localcontext
from typing import Annotated
from uuid import UUID

from pydantic import Field

from stocker_batch import rc1_fractional_sizing as sizing
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json
from stocker_batch.testudo_scaling import Mark
from stocker_batch.v3_allocation import BILL
from stocker_batch.v3_entries import target_dollars

from . import execution, guard
from .sizing import _read, _reserve_rounding

ZERO = guard.ZERO


class Position(guard.Asset):
    security: str
    quantity: guard.Shares


class Inventory(guard.Record):
    account: UUID
    cash: guard.Money
    power: guard.Money
    settled: guard.Money
    commitments: guard.Money
    positions: Annotated[tuple[Position, ...], Field(max_length=21)]
    previous_exposure: Annotated[Decimal, Field(ge=0, le=1, decimal_places=19)] | None
    as_of: date
    reconciled: bool


def prepare(model: dict, inventory: Inventory, *, account: UUID, cap: Decimal,
            reuse_posted: bool = False) -> guard.Plan:
    """The standalone entry is only available for a clean formation."""
    require(inventory.previous_exposure is None)
    return _allocate(model, inventory, account=account, cap=cap, reuse_posted=reuse_posted)


def bound(db, binding: execution.Binding, model: dict, inventory: Inventory) -> guard.Plan:
    """Anchor resize to the last confirmed journal entry. No stale catch-up."""
    previous = execution.previous(db, binding)
    if previous is None:
        require(inventory.previous_exposure is None and str(binding.first) == model["next"])
    else:
        require(previous.opening == inventory.as_of and previous.exposure == inventory.previous_exposure)
    plan = _allocate(model, inventory, account=binding.account, cap=binding.capital,
                     reuse_posted=binding.reuse_posted, compound=binding.compound)
    if binding.compound:
        from . import capital

        policy = capital.bill_policy(binding, previous, plan)
        if policy:
            plan = plan.model_copy(update={"defensive_bill": policy})
        stock_return = capital.return_policy(binding, previous, plan)
        if stock_return:
            plan = plan.model_copy(update={"stock_return": stock_return})
        mode = capital.entry_policy(binding, previous, plan)
        if mode:
            plan = _settled_entry(plan, model, mode)
        capital.verify(binding, plan)
    return plan


def _settled_entry(plan: guard.Plan, model: dict, mode: guard.EntryMode) -> guard.Plan:
    # _allocate already validated the complete projection, marks and opening inventory.
    book = model["portfolio"]["book"]
    admission, = book["entries"]
    mark = model["marks"][admission["security_id"]]
    purchase, = (line for line in plan.lines if line.buy)
    require((str(purchase.asset), purchase.symbol) == (mark["asset_id"], mark["symbol"])
            and not any(lot.get("exit_reason") for lot in book["holdings"])
            and Decimal(admission["intended"]) == target_dollars(Decimal(model["nav"]), Decimal(book["cash"])))
    proof = guard.EntryProof(mode=mode, slot=admission["slot"], receipt=model["receipt"], ceiling=purchase.buy)
    candidate = plan.model_copy(update={"entry": proof})
    gross = guard.entry_budget(candidate)
    lines = tuple(q.model_copy(update={"buy": gross}) if q.buy else q for q in plan.lines)
    return candidate.model_copy(update={"lines": lines})


def _allocate(model, inventory, *, account, cap, reuse_posted, compound=False):
    """Pin the accepted close to every line. Recheck inventory and posted funds separately."""
    with localcontext() as ctx:
        ctx.prec = 64
        inv = Inventory.model_validate(inventory)
        cap = guard.fixed(cap, 2)
        book, nav, prices, exposure, equities = _read(model)
        require(account == inv.account and account.int and inv.reconciled and cap > 0
                and inv.as_of == book.session and inv.settled <= inv.cash
                and inv.commitments <= min(inv.settled, inv.power)
                and abs(inv.cash - inv.power) <= 1 and type(reuse_posted) is bool and type(compound) is bool)
        marks = {sid: Mark.model_validate_json(canonical_json(m))
                 for sid, m in model["marks"].items()}
        balances = {}
        for item in inv.positions:
            sid = item.security
            require(sid in marks and sid not in balances and item.quantity > 0
                    and (item.asset, item.symbol) == (marks[sid].asset_id, marks[sid].symbol))
            balances[sid] = item.quantity

        prior = inv.previous_exposure
        if prior is None:
            require(not balances)
        else:
            owned = {lot.security_id for lot in book.holdings} if prior else set()
            require(balances.keys() == owned | ({BILL} if prior < 1 else set()))

        value = sum((q * prices[s] for s, q in balances.items()), ZERO)
        available = inv.cash - inv.commitments
        if compound:
            if prior is None:
                require(cap == inv.cash == inv.power == inv.settled and not inv.commitments)
            else:
                from . import capital

                # A sub-cent mark may round the stored ceiling up. Never spend that difference.
                cap = capital.ceiling(value, inv.cash, inv.commitments)
        else:
            # A fixed cap cannot force the sale of an appreciated holding.
            available = min(cap - value, available)
        require(available >= 0)
        allocation = sizing._allocate(book, nav, exposure, cash=available, balances=balances,
                                      quotes=prices, resize=prior != exposure, carry={}, max_episodes=True)
        if compound and inv.cash == inv.power == inv.settled:
            # The pre-sale estimate is only a sizing ceiling. Dispatch still
            # requires the actual sale receipts, permissions and posted funds.
            estimate = available
            if reuse_posted and allocation.retain:
                exits = sum((balances[sid] - qty) * prices[sid] for sid, qty in allocation.retain.items())
                estimate += exits.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
            allocation = _reserve_rounding(allocation, estimate, model["marks"])
        lines = []
        for sid in sorted(balances.keys() | allocation.budgets.keys()):
            start = balances.get(sid, ZERO)
            retain = allocation.retain.get(sid, start)
            buy = allocation.budgets.get(sid, ZERO)
            require(0 <= retain <= start and (not buy or buy >= 2 and retain == start))
            lines.append(guard.Line(asset=marks[sid].asset_id, symbol=marks[sid].symbol,
                                    raw_close=prices[sid], start=start, sell=start - retain, buy=buy))
        required = equities | ({BILL} if exposure < 1 else set())
        require(required and {line.asset for line in lines if line.start > line.sell or line.buy}
                == {marks[s].asset_id for s in required})
        return guard.Plan(account=account, close=book.session, opening=date.fromisoformat(model["next"]),
                          lineage=model["lineage"], capital=cap, exposure=exposure,
                          cash=inv.cash, power=inv.power, settled=inv.settled,
                          commitments=inv.commitments if compound else None,
                          reuse_posted=reuse_posted, lines=tuple(lines))
