"""Deterministic fractional Testudo account in memory. No broker or journal access."""

from datetime import date
from decimal import Decimal, localcontext
from typing import Annotated

from pydantic import ConfigDict, Field

from . import rc1_fractional_funding as funding, rc1_fractional_sizing as sizing
from . import testudo_band, testudo_funding, v3_actions
from .planning import Contract, SHADOW_ENTRY_FACTOR, SHADOW_SALE_FACTOR
from .ranking import Name
from .testudo_daily import Snapshot
from .v3_allocation import BILL
from .wealth_v3 import Market

_ZERO = Decimal(0)
_BILL_ID = "SENTINEL:BIL"
_Units = Annotated[Decimal, Field(gt=0, max_digits=24, decimal_places=9)]
_Budget = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]


class Account(Contract):
    model_config = ConfigDict(strict=True, allow_inf_nan=False, revalidate_instances="always")
    cash: Decimal = Field(ge=0)
    session: date | None = None
    exposure: Decimal | None = None
    positions: dict[Name, _Units] = Field(default_factory=dict)
    carry: dict[Name, _Budget] = Field(default_factory=dict)
    receivable: Decimal = Field(default=_ZERO, ge=0)


class Fill(Contract):
    security_id: Name
    shares: Decimal  # Positive for purchase, negative for sale
    price: Decimal
    fee: Decimal


class Result(Contract):
    account: Account
    fills: tuple[Fill, ...]
    fees: Decimal
    equity_open: Decimal


def _scope(book, account):
    owned = {lot.security_id for lot in book.holdings}
    if account.session is None:
        if (account.exposure is not None or account.cash <= 0 or account.positions
                or account.carry or account.receivable):
            raise ValueError("start from uninvested simulated cash")
        return
    if account.session != book.session or account.exposure not in (0, Decimal(".55"), 1):
        raise ValueError("inconsistent prior simulated opening")
    required = owned if account.exposure else set()
    if account.exposure < 1:
        required.add(BILL)
    if (account.positions.keys() | account.carry.keys()) != required:
        raise ValueError("unreconciled prior holdings")


def _proposals(prior, account, prices, nav, opens, market):
    portfolio = prior.portfolio
    book = portfolio.book
    target = prior.decision.target
    resize = target != account.exposure
    if portfolio.band and target:
        if resize or account.carry:
            raise ValueError("cannot combine pending adjustment with resize or deferred funding")
        band = portfolio.band
        if tuple(h.security_id for h in book.holdings) != band.order or any(h.exit_reason for h in book.holdings):
            raise ValueError("inconsistent band holdings")
        sales, deficits = testudo_funding.split(band, account.positions)
        changes = [(sid, -q) for sid, q in sales.items()]
        proceeds = sum((q * opens[sid] * SHADOW_SALE_FACTOR for sid, q in sales.items()), _ZERO)
        budgets = testudo_funding.budgets(proceeds, deficits)
        _purchase(changes, budgets, {}, proceeds, opens)
        return changes, {}, account.cash

    continuing = {lot.security_id for lot in book.holdings if not lot.exit_reason} | {BILL}
    carry = {k: v for k, v in account.carry.items() if k in continuing}
    allocation = sizing.allocate(
        book, nav, target, cash=account.cash, balances=account.positions, quotes=prices,
        resize=resize, carry={} if resize else carry,
        omitted=frozenset() if resize else account.carry.keys() - continuing - account.positions.keys())
    changes = [(sid, keep - account.positions[sid]) for sid, keep in allocation.retain.items()]
    cash = account.cash - sum(q * opens[sid] * SHADOW_SALE_FACTOR for sid, q in changes)
    budgets = {_BILL_ID if k == BILL else k: v for k, v in allocation.budgets.items()}
    return changes, _purchase(changes, budgets, allocation.entry_slots, cash, opens), None


def _purchase(changes, budgets, slots, cash, opens):
    purchases = funding.allocate(budgets, slots, account_cash=cash,
                                 buying_power=cash, pending_credit=_ZERO, reserved_debit=_ZERO)
    remaining = {}
    for item in purchases:
        sid = BILL if item.security_id == _BILL_ID else item.security_id
        if item.notional is not None:
            units = ((item.notional * 10**9) // (opens[sid] * SHADOW_ENTRY_FACTOR)).scaleb(-9)
            if not units:
                raise ValueError("unrepresentable simulated purchase")
            changes.append((sid, units))
        if item.obligation_if_filled or item.notional is None:
            remaining[sid] = item.obligation_if_filled or item.budget
    return remaining


def simulate(prior: Snapshot, close_market: Market, market: Market, account: Account, *,
             bill_close: Decimal, bill_open: Decimal, bill_per_share: Decimal) -> Result:
    """Simulate one next opening at raw prices, holding unposted amounts separately."""
    prior = Snapshot.model_validate_json(prior.model_dump_json())
    account = Account.model_validate(account)
    book = prior.portfolio.book
    _scope(book, account)
    if (close_market.session != book.session or market.session != prior.decision.next_open
            or prior.portfolio.elapsed < 126 or not book.initialized or market.miss):
        raise ValueError("require a mature close and its consecutive opening")
    if (any(not isinstance(p, Decimal) or not p.is_finite() or p < 0
            for p in (bill_close, bill_open, bill_per_share)) or not bill_close or not bill_open):
        raise ValueError("invalid raw bill evidence")
    if (book.pending or any(not isinstance(e, v3_actions.Dividend) or e.security_id == BILL
                            for e in market.events)):
        raise ValueError("unsupported distribution requires review")

    prices, opens = {BILL: bill_close}, {BILL: bill_open}
    issuers, tickers = set(), {BILL}
    for lot in (*book.holdings, *book.entries):
        sid = lot.security_id
        row = close_market.securities.get(sid)
        if (sid in prices or sid == _BILL_ID or not row or not row.raw_close
                or row.issuer_id != lot.issuer_id or row.issuer_id in issuers or row.ticker in tickers):
            raise ValueError("ambiguous or missing prior marks")
        prices[sid] = row.raw_close
        issuers.add(row.issuer_id)
        tickers.add(row.ticker)
        if sid in account.positions or (prior.decision.target and not getattr(lot, "exit_reason", None)):
            if sid not in market.quotes or sid in market.unavailable:
                raise ValueError("missing simulated open")
            opens[sid] = market.quotes[sid].raw_open

    with localcontext() as ctx:
        ctx.prec = 64
        nav = book.cash + sum(c.amount for c in book.claims)
        nav += sum(l.shares * prices[l.security_id] for l in book.holdings)
        if float(nav) != prior.signals.navs[-1]:
            raise ValueError("shadow close valuation mismatch")
        if testudo_band.propose(book, close_market.securities, nav, prior.portfolio.elapsed) != prior.portfolio.band:
            raise ValueError("inconsistent simulated adjustment evidence")
        held = tuple(lot.model_copy(update={"shares": account.positions[lot.security_id]})
                     for lot in book.holdings if lot.security_id in account.positions)
        dividends = v3_actions.settle(held, (), market.events).claims
        accrued = account.receivable + bill_per_share * account.positions.get(BILL, _ZERO)
        accrued += sum(c.amount for c in dividends)
        changes, carry, band_cash = _proposals(prior, account, prices, nav, opens, market)
        cash, balances, fills = account.cash, account.positions.copy(), []
        equity = cash + sum(q * opens[k] for k, q in balances.items())
        for sid, qty in changes:
            if not qty:
                continue
            gross = qty * opens[sid]
            factor = SHADOW_SALE_FACTOR if qty < 0 else SHADOW_ENTRY_FACTOR
            fee = gross * (factor - 1)
            cash -= gross + fee
            balances[sid] = balances.get(sid, _ZERO) + qty
            if cash < 0 or balances[sid] < 0:
                raise ValueError("unfunded opening or short position")
            if not balances[sid]:
                del balances[sid]
            fills.append(Fill(security_id=sid, shares=qty, price=opens[sid], fee=fee))
        fees = sum((f.fee for f in fills), _ZERO)
        if ((band_cash is not None and cash < band_cash)
                or cash + sum(q * opens[k] for k, q in balances.items()) + fees != equity):
            raise ValueError("unreconciled simulated opening")
        # The allocator emits no leg at all for a sub-cent or exhausted admission.
        target = prior.decision.target
        expected = {lot.security_id for lot in book.holdings if not lot.exit_reason} if target else set()
        if target:
            expected.update(entry.security_id for entry in book.entries)
        if target < 1:
            expected.add(BILL)
        for sid in sorted(expected - balances.keys()):
            carry.setdefault(sid, _ZERO)
        after = Account(cash=cash, positions=balances, session=market.session,
                        exposure=prior.decision.target, carry=carry, receivable=accrued)
        return Result(account=after, fills=tuple(fills), fees=fees, equity_open=equity - fees)
