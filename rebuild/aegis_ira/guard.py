"""Offline Roth opening policy. A stage names a simulation, never an authorization."""

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, getcontext, localcontext
from hashlib import sha256
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from stocker_batch import rc1_fractional_funding as funding, rc1_posted
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.planning import V5_SLOTS, closing_calendar
from stocker_batch.postgres import canonical_json
from stocker_batch.v3_allocation import BILL


ZERO = Decimal(0)
_QUANTA = {2: Decimal("0.00"), 9: Decimal("0.000000000")}
EVIDENCE_AGE = timedelta(seconds=2)


def fixed(value: Decimal, places: int) -> Decimal:
    """Canonicalize exact amounts without rounding away any nonzero digits."""
    if type(value) is not Decimal or not value.is_finite() or value and value.adjusted() >= 16:
        raise ValueError("Invalid decimal")
    quantum = _QUANTA.get(places) if type(places) is int else None
    if quantum is not None and value.same_quantum(quantum):
        # At most 16 whole and 9 fractional digits fit the 64-digit context below.
        # Even an exact result can signal Subnormal or Clamped in a narrower range.
        ctx = getcontext()
        if not ctx.clamp and ctx.Emin <= -places and ctx.Emax >= 15:
            return value or quantum
    with localcontext() as ctx:
        ctx.prec = 64
        scaled = (value or ZERO).quantize(Decimal(1).scaleb(-places))
    if scaled != value:
        raise ValueError("Inexact decimal")
    return scaled


Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2, allow_inf_nan=False),
                  AfterValidator(lambda value: fixed(value, 2))]
Shares = Annotated[Decimal, Field(ge=0, max_digits=19, decimal_places=9, allow_inf_nan=False),
                   AfterValidator(lambda value: fixed(value, 9))]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DefensiveBill = Annotated[Literal["posted-v1"] | None, Field(exclude_if=lambda value: value is None)]
StockReturn = Annotated[Literal["proportional-v1", "fixed-sale-v1"] | None, Field(exclude_if=lambda value: value is None)]
EntryMode = Literal["settled-full-v1", "settled-cap-v1"]
OffsetNs = Annotated[int, Field(ge=-999, le=0, exclude_if=lambda n: n == 0)]


def fill_time(text: str) -> tuple[datetime, int]:
    """UTC ceiling for microsecond cursors, plus the exact signed difference in ns."""
    match = type(text) is str and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{1,9}))?(?:Z|\+00:00)", text, re.ASCII)
    if not match:
        raise ValueError("Invalid UTC fill timestamp")
    stamp = datetime.fromisoformat(text)
    tail = int((match[1] or "")[6:].ljust(3, "0"))
    if not tail:
        return stamp, 0
    try:
        return stamp + timedelta(microseconds=1), tail - 1000
    except OverflowError:
        raise ValueError("UTC fill timestamp out of range") from None


class Record(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", revalidate_instances="always")


class Asset(Record):
    asset: UUID
    symbol: str


class Line(Asset):
    raw_close: Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=9, allow_inf_nan=False),
                         AfterValidator(lambda value: fixed(value, 9))]
    start: Shares
    sell: Shares
    buy: Money  # Gross, including headroom. No sell and repurchase of one asset.


class EntryProof(Record):
    mode: EntryMode
    slot: Annotated[int, Field(ge=0, lt=V5_SLOTS)]
    receipt: Digest
    ceiling: Money


class Plan(Record):
    account: UUID
    close: date
    opening: date
    lineage: Digest
    capital: Money
    exposure: Annotated[Decimal, Field(ge=0, le=1, max_digits=20, decimal_places=19),
                        AfterValidator(lambda value: fixed(value, 19))]
    cash: Money
    power: Money
    settled: Money
    reuse_posted: bool
    # Historical fixed-cap archives have no pinned commitments field.
    commitments: Money | None = Field(default=None, exclude_if=lambda value: value is None)
    defensive_bill: DefensiveBill = None
    stock_return: StockReturn = None
    entry: EntryProof | None = Field(default=None, exclude_if=lambda value: value is None)
    lines: Annotated[tuple[Line, ...], Field(min_length=1, max_length=41)]

    @property
    def proceeds_policy(self):
        return self.defensive_bill or self.stock_return

    @field_validator("lines")
    @classmethod
    def _ordered(cls, lines):
        return tuple(sorted(lines, key=lambda line: (line.symbol == BILL, line.symbol, line.asset)))


class Holding(Asset):
    """Fresh account snapshot. All valuation comes from the pinned plan."""

    observed: datetime
    position: Shares
    eligible_fractional_us_equity: bool


class Sale(Record):
    asset: UUID
    broker: UUID
    quantity: Shares
    gross: Money
    fee: Money
    filled: datetime


class Evidence(Record):
    account: UUID
    plan_hash: Digest
    lineage: Digest
    approved_cap: Money
    observed: datetime
    market_open: bool
    held: bool
    trading: bool
    incident: bool
    independent_close: bool
    restored_lineage: Digest
    roth_active_unrestricted_usd: bool
    fractional: bool
    multiplier: int
    max_multiplier: int
    exclusive: bool
    reconciled: bool
    open_orders: Annotated[int, Field(ge=0)]
    pending_transfer: bool
    commitments: Money | None
    cash: Money
    power: Money
    settled: Money | None
    inventory: Annotated[tuple[Holding, ...], Field(min_length=1, max_length=41)]
    sales: Annotated[tuple[Sale, ...], Field(max_length=21)]


class Decision(Record):
    stage: Literal["hold", "sell", "buy", "idle"]
    reason: str
    held: Literal[True] = True
    trading: Literal[False] = False


class _Hold(Exception):
    pass


def _require(condition, reason):
    if not condition:
        raise _Hold(reason)


def fingerprint(plan: Plan) -> str:
    data = canonical_json(Plan.model_validate(plan).model_dump(mode="json"))
    return sha256(b"held-roth-5.15-prior-close-v1\0" + data).hexdigest()


def _utc(stamp):
    return type(stamp) is datetime and stamp.utcoffset() == timedelta(0)


def opening_window(close, session):
    cal = closing_calendar(close)
    _require(cal.is_session(close) and cal.next_session(close).date() == session, "session")
    opening = cal.session_open(session).to_pydatetime()
    return opening + timedelta(minutes=2), opening + timedelta(minutes=15)


def _window(plan, evidence, now):
    begin, end = opening_window(plan.close, plan.opening)
    _require(evidence.market_open and _utc(now) and begin <= now < end, "window")
    for stamp in (evidence.observed, *(q.observed for q in evidence.inventory)):
        _require(_utc(stamp) and begin <= stamp <= now and now - stamp <= EVIDENCE_AGE, "stale")
    return begin


def _preflight(plan, e):
    if plan.entry is not None:
        verify_entry(plan)
    _require(plan.stock_return is None or return_shape(plan), "direction")
    _require(plan.account.int and e.account == plan.account and e.plan_hash == fingerprint(plan)
             and plan.capital == e.approved_cap > 0, "mandate")
    _require(e.held and not e.trading and not e.incident and e.independent_close
             and e.restored_lineage == e.lineage == plan.lineage and int(plan.lineage, 16), "host")
    _require(e.roth_active_unrestricted_usd and e.fractional and e.multiplier == e.max_multiplier == 1,
             "restriction")
    _require(e.exclusive and e.reconciled and not e.open_orders, "reconcile")
    _require(not e.pending_transfer and e.commitments is not None and e.settled is not None
             and (plan.commitments is None or plan.commitments == e.commitments)
             and plan.settled <= plan.cash and abs(plan.cash - plan.power) <= 1, "funds")


def _inventory(plan, e, begin):
    inventory = {q.asset: q for q in e.inventory}
    _require(len(set(line.asset for line in plan.lines)) == len({line.symbol for line in plan.lines})
             == len(plan.lines) == len(inventory) == len(e.inventory), "asset")
    completed = {s.asset: s for s in e.sales}
    wanted = {line.asset for line in plan.lines if line.sell}
    _require(len({s.broker for s in e.sales}) == len(completed) == len(e.sales)
             and (not completed or completed.keys() == wanted), "sales")
    net = ZERO
    for s in e.sales:
        _require(s.broker.int and _utc(s.filled) and begin <= s.filled <= e.observed and s.gross > s.fee, "sales")
        net += s.gross - s.fee
    if completed:
        last = max(s.filled for s in e.sales)
        _require(all(q.observed >= last for q in e.inventory), "sales")
    marked = {True: ZERO, False: ZERO}
    prior = remaining = 0
    for line in plan.lines:
        q = inventory.get(line.asset)
        _require(q and q.asset.int and q.eligible_fractional_us_equity and valid_paper_symbol(line.symbol)
                 and q.symbol == line.symbol, "asset")
        _require(q.observed <= e.observed, "stale")
        _require(line.start >= line.sell and not (line.buy and line.sell), "direction")
        left = line.start - line.sell
        if completed and line.sell:
            _require(completed[line.asset].quantity == line.sell, "sales")
        _require(q.position == (left if completed else line.start), "inventory")
        core = line.symbol != BILL
        prior += int(core and line.start > 0)
        remaining += int(core and (left > 0 or line.buy > 0))
        marked[core] += left * line.raw_close
    _require(prior <= 20 and remaining <= 20, "slots")
    return marked, net, bool(wanted and not completed)


def check_exposure(buys, marked, ceiling, exposure):
    _check_limits(buys, marked, ceiling, exposure, ceiling)


def _check_limits(buys, marked, ceiling, exposure, bill_basis, *, retained_entry=False):
    sleeve = buys.get(BILL, ZERO) + marked[False]
    core = sum(buys.values()) - buys.get(BILL, ZERO) + marked[True]
    _require(core + sleeve <= ceiling and core <= ceiling * exposure
             and (retained_entry or sleeve <= bill_basis * (1 - exposure)), "capital")
    _require(all(amount >= Decimal(funding.MINIMUM_CENTS).scaleb(-2) for amount in buys.values()), "minimum")


def funded_group(buys, slots, *, cash, power, capacity):
    reserve = rc1_posted.rounding_buffer(buys, capacity)
    purchases = funding.allocate(buys, slots, account_cash=cash, buying_power=power,
                                 pending_credit=ZERO, reserved_debit=cash - capacity + reserve)
    headroom = Decimal(funding.HEADROOM_CENTS).scaleb(-2)
    _require(sum(buys.values()) + reserve <= capacity and len(purchases) == len(buys)
             and [p.security_id for p in purchases] == list(buys)
             and all(p.status == "funded" and p.notional is not None and p.notional >= 1
                     and p.notional + headroom == p.budget == buys[p.security_id]
                     and not p.obligation_if_filled for p in purchases), "funding")
    return purchases


def entry_shape(plan: Plan) -> bool:
    """One vacant stock slot. Nothing else may be purchased, resized or sold."""
    lines = plan.lines
    return (plan.exposure == Decimal("0.55") and not plan.proceeds_policy
            and len({q.asset for q in lines}) == len({q.symbol for q in lines}) == len(lines) <= V5_SLOTS + 1
            and any(q.symbol == BILL and q.start for q in lines)
            and sum(bool(q.buy) for q in lines) == 1
            and all(not q.sell and bool(q.start) != bool(q.buy) for q in lines))


def entry_budget(plan: Plan) -> Decimal:
    """Recompute the sole gross budget from the original admission and exact marks."""
    plan = Plan.model_validate(plan)
    proof = plan.entry
    if not (proof and int(proof.receipt, 16) and entry_shape(plan) and plan.commitments == 0
            and plan.cash == plan.settled == plan.power):
        raise ValueError("Invalid settled admission")
    with localcontext() as ctx:
        ctx.prec = 64
        stocks = sum((q.start * q.raw_close for q in plan.lines if q.symbol != BILL), ZERO)
        bill = next(q.start * q.raw_close for q in plan.lines if q.symbol == BILL)
        nav = stocks + bill + plan.cash
        core = nav * plan.exposure
        expected = min(core / V5_SLOTS, core - stocks).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        if proof.ceiling != expected:
            raise ValueError("Inconsistent original admission ceiling")
        limit = min(plan.capital, nav)
        room = min(proof.ceiling, plan.cash, limit * plan.exposure - stocks, limit - bill - stocks)
        gross = room.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        if (gross < Decimal(funding.MINIMUM_CENTS).scaleb(-2)
                or proof.mode == "settled-full-v1" and gross != proof.ceiling):
            raise ValueError("Insufficient settled admission capacity")
        return gross


def verify_entry(plan: Plan) -> None:
    budget = entry_budget(plan)
    if next(q.buy for q in plan.lines if q.buy) != budget:
        raise ValueError("Settled admission budget mismatch")


def defensive_shape(plan):
    """Only a pure reduction into one BIL purchase. Continuity proves the prior target."""
    return (plan.exposure in (ZERO, Decimal("0.55")) and plan.reuse_posted
            and plan.commitments is not None and any(line.sell for line in plan.lines)
            and [line.symbol for line in plan.lines if line.buy] == [BILL]
            and all(not line.sell if line.symbol == BILL else line.start > 0 for line in plan.lines))


def return_shape(plan):
    """A single BIL sale, followed only by fractional stock purchases."""
    bills = [line for line in plan.lines if line.symbol == BILL]
    return (plan.reuse_posted and plan.commitments is not None and plan.defensive_bill is None
            and len(bills) == 1 and not bills[0].buy and bills[0].sell > 0
            and ((plan.exposure == 1 and bills[0].start == bills[0].sell)
                 or (plan.exposure == Decimal("0.55") and bills[0].start > bills[0].sell
                     and (plan.stock_return != "fixed-sale-v1"
                          or all(not line.start for line in plan.lines if line.symbol != BILL))))
            and any(line.buy for line in plan.lines)
            and all(not line.sell for line in plan.lines if line.symbol != BILL))


def _proportional(buys, room):
    """Allocate principal in integer cents. Ties follow canonical plan order."""
    overhead = funding.HEADROOM_CENTS
    weights = [int(fixed(amount, 2).scaleb(2)) - overhead for amount in buys.values()]
    minimum = funding.MINIMUM_CENTS - overhead
    if not weights or min(weights) < minimum:
        raise ValueError("Invalid original allocation")
    total = sum(weights)
    allowed = min(total, int(fixed(room, 2).scaleb(2)) - len(weights) * overhead)
    if allowed < len(weights) * minimum:
        raise ValueError("Insufficient stock principal")
    parts = [divmod(weight * allowed, total) for weight in weights]
    left = allowed - sum(q for q, _ in parts)
    award = set(sorted(range(len(parts)), key=lambda i: -parts[i][1])[:left])
    principal = [q + (i in award) for i, (q, _) in enumerate(parts)]
    if min(principal) < minimum:
        raise ValueError("Reduced order below minimum")
    return {name: Decimal(value + overhead).scaleb(-2) for name, value in zip(buys, principal, strict=True)}


def _bill_basis(plan, revised):
    """Only the retained BIL shares in a fixed partial return keep their decision limit."""
    if plan.stock_return == "fixed-sale-v1" and plan.exposure == Decimal("0.55"):
        original = sum((line.start * line.raw_close for line in plan.lines), ZERO)
        return min(plan.capital, original + plan.cash - plan.commitments)
    return revised


def _return_budgets(plan, buys, net):
    if not return_shape(plan) or net is None or fixed(net, 2) <= 0:
        raise ValueError("Incomplete BIL sale")
    with localcontext() as ctx:
        ctx.prec = 64
        cash = plan.cash + net - plan.commitments
        capacity = min(plan.cash, plan.power, plan.settled) + net - plan.commitments
        stock = sum((l.start * l.raw_close for l in plan.lines if l.symbol != BILL), ZERO)
        bill = next((l.start - l.sell) * l.raw_close for l in plan.lines if l.symbol == BILL)
        limit = min(plan.capital, cash + stock + bill)
        if bill > _bill_basis(plan, limit) * (1 - plan.exposure):
            raise ValueError("Retained BIL exceeds sleeve")
        room = min(limit * plan.exposure, limit - bill) - stock
        equity = room.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        reserve = Decimal(len(buys) // 2).scaleb(-2)
        return _proportional(buys, min(capacity - reserve, equity, sum(buys.values())))


def _decision_limits(plan, buys, marked):
    """Check the original full budget at the sealed close, even after lower fills."""
    exits = sum((line.sell * line.raw_close for line in plan.lines), ZERO)
    value = sum(marked.values()) + exits + plan.cash - plan.commitments
    check_exposure(buys, marked, min(plan.capital, value), plan.exposure)
    estimate = min(plan.power, plan.settled) - plan.commitments + exits.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    _require(sum(buys.values()) + rc1_posted.rounding_buffer(buys, estimate) <= estimate, "funding")


def purchase_budgets(plan, net):
    """Gross ceilings from immutable inputs. Posting and permission are checked separately."""
    buys = {line.symbol: line.buy for line in plan.lines if line.buy}
    if plan.stock_return is not None:
        return _return_budgets(plan, buys, net)
    if plan.defensive_bill is not None:
        if not defensive_shape(plan) or net is None or net <= 0:
            raise ValueError("Incomplete defensive sale")
        with localcontext() as ctx:
            ctx.prec = 64
            capacity = min(plan.cash, plan.power, plan.settled) + net - plan.commitments
            buys[BILL] = fixed(min(buys[BILL], capacity), 2)
    return buys


def check_sales(plan, e, buys, marked, net, sold):
    if plan.defensive_bill is not None:
        _require(defensive_shape(plan), "direction")
        _decision_limits(plan, buys, marked)
        return
    # Include only unsold exits at the sealed close. Filled exits are already in
    # cash at their actual net amount. This ceiling can veto sales, never fund a buy.
    exits = sum((line.sell * line.raw_close for line in plan.lines if line.asset not in sold), ZERO)
    value = sum(marked.values()) + exits + e.cash - e.commitments
    check_exposure(buys, marked, min(plan.capital, value), plan.exposure)
    available = plan.settled + (net if plan.reuse_posted else ZERO)
    upper = min(e.cash, e.power, available) - e.commitments
    if plan.reuse_posted:
        upper += exits.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
    _require(sum(buys.values()) + rc1_posted.rounding_buffer(buys, upper) <= upper, "funding")


def _group(plan, e, marked, net, selling):
    # The observed balances must both have advanced by the exact net sale amount.
    # In particular, the allocator's $1 discrepancy tolerance cannot mask a lagged posting.
    _require(e.cash == plan.cash + net and e.power == plan.power + net and e.settled == plan.settled
             and e.settled + net <= e.cash, "posting")
    buys = {line.symbol: line.buy for line in plan.lines if line.buy}
    if plan.defensive_bill is not None:
        _require(defensive_shape(plan), "direction")
    if not buys:
        return "sell" if selling else "idle"
    if selling:
        check_sales(plan, e, buys, marked, net, ())
        return "sell"
    if plan.proceeds_policy:
        _decision_limits(plan, buys, marked)
        try:
            buys = purchase_budgets(plan, net)
        except ValueError:
            raise _Hold("funding") from None
    if plan.defensive_bill is None:
        value = sum(marked.values()) + e.cash - e.commitments
        limit = min(plan.capital, value)
        _check_limits(buys, marked, limit, plan.exposure, _bill_basis(plan, limit),
                      retained_entry=plan.entry is not None)
    available = e.settled + (net if plan.reuse_posted else ZERO)
    capacity = max(ZERO, min(e.cash, e.power, available) - e.commitments)
    slots = {key: i for i, key in enumerate(k for k in buys if k != BILL)}
    funded_group(buys, slots, cash=e.cash, power=e.power, capacity=capacity)
    return "buy"


def evaluate(plan: Plan, evidence: Evidence, now: datetime) -> Decision:
    """Pure simulation. A hold contains only a fixed reason, never the supplied data."""
    try:
        with localcontext() as context:
            context.prec = 64
            plan = Plan.model_validate(plan)
            e = Evidence.model_validate(evidence)
            _preflight(plan, e)
            begin = _window(plan, e, now)
            stage = _group(plan, e, *_inventory(plan, e, begin))
        return Decision(stage=stage, reason="simulated")
    except _Hold as exc:
        return Decision(stage="hold", reason=exc.args[0])
    except (ValueError, TypeError, ArithmeticError, KeyError):
        return Decision(stage="hold", reason="invalid")
