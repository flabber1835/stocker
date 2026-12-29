"""Reconcile one offline opening. No transport, persistence or trading authority."""

from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID

from pydantic import Field

from . import rc1_fractional_continuation as carry, rc1_opening_cash, rc1_reconcile
from . import testudo_execution as execution, v3_broker
from .paper_orders import FillDecimal
from .planning import Contract, Positive, ShadowCash, decimal_text
from .postgres import canonical_json
from .rc1_targets import Account


class Command(Contract):
    identifier: str
    asset: UUID
    symbol: str
    side: Literal["sell", "buy"]
    amount: Positive


class Fill(Contract):
    command: Command
    order: UUID
    status: Literal["filled"]
    shares: Positive
    price: FillDecimal


class Progress(Contract):
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    fills: tuple[Fill, ...] = ()
    pending: Command | None = None
    funding_power: ShadowCash | None = None
    activities: dict[str, str] = Field(default_factory=dict)
    remaining: dict[str, ShadowCash] = Field(default_factory=dict)

    @property
    def complete(self):
        return self.pending is None and self.funding_power is not None


def require(valid):
    if not valid:
        raise ValueError("unverified Testudo settlement")


def _command(digest, index, account, name, side, amount):
    identifier = sha256(f"testudo-drill/1/{digest}/{index}".encode()).hexdigest()
    return Command(identifier=identifier, asset=account.assets[name], symbol=name, side=side,
                   amount=decimal_text(amount))


def _match(fill, rows, balance, cash):
    order = fill.command
    name, amount = order.symbol, decimal_text(order.amount)
    require(rows and all(row.get("client_order_id") == order.identifier for row in rows))
    start = balance.get(name, Decimal(0))
    leg = dict(symbol=name, asset_id=str(order.asset), starting_shares=decimal_text(start))
    receipt = dict(security_id=name, asset_id=str(order.asset), client_order_id=order.identifier,
                   filled_shares=decimal_text(fill.shares),
                   fill_price=decimal_text(fill.price), broker_status=fill.status, status="reconciled")
    if order.side == "sell":
        retain = decimal_text(start - order.amount)
        leg.update(shares=amount, retain=retain)
        receipt.update(shares=amount, remaining_shares=retain, retained_shares=retain)
    else:
        leg.update(notional=amount, approved_notional=amount, group_limit=amount)
        receipt.update(notional=amount, cash_before=decimal_text(cash), starting_shares=leg["starting_shares"])
    change = rc1_reconcile._match(leg, receipt, rows, balance)
    return cash + change, receipt


def settle(proposal: execution.Proposal, prior: Progress, observed: v3_broker.Snapshot, *,
           multiplier: Decimal, power: Decimal, fill: Fill | None = None) -> Progress:
    """Reverify every settled leg, then claim at most one new simulated command."""
    with localcontext() as ctx:
        ctx.prec = 64
        return _settle(proposal, prior, observed, multiplier, power, fill)


def _settle(proposal, prior, observed, multiplier, power, fill):
    terms = json.loads(proposal.payload)
    account = Account.model_validate(terms["account"])
    plan = proposal.plan
    require(proposal.digest == prior.digest and canonical_json(terms) == proposal.payload
            and account.account == observed.account and account.session == observed.session == plan.target_session
            and account.account.int and len(bytes.fromhex(terms["testudo"])) == 32)
    execution._power(observed, multiplier, power)
    v3_broker.require_long_positions(observed.positions)
    _, extra, trades = rc1_reconcile._activity(observed, set())
    events = {a.identifier: a.fingerprint for a in observed.activity}
    require(prior.activities.items() <= events.items())
    if account.cash_review:
        rc1_opening_cash.confirm(account, extra)
    else:
        require(not extra)
    fills = prior.fills
    if fill is not None:
        fill = Fill.model_validate_json(fill.model_dump_json())
        require(fill.command == prior.pending and fill.order.int and fill.order not in {f.order for f in fills})
        fills += (fill,)
    cash, balances = account.cash, account.balances.copy()
    receipts, gross = {}, {}
    frozen, pending, index = prior.funding_power, None, 0
    for side in ("sell", "buy"):
        if side == "sell":
            legs = plan.exits
        else:
            frozen = power if frozen is None else frozen
            posted = account.model_copy(update={"cash": cash, "balances": balances.copy()})
            legs = execution.funding(proposal, expected_digest=prior.digest, account=posted,
                                     multiplier=multiplier, buying_power=frozen).buys
        for name, amount in legs.items():
            item = _command(prior.digest, index, account, name, side, amount)
            if index == len(fills):
                pending = item
                break
            done = fills[index]
            require(done.command == item)
            cash, matched = _match(done, trades.pop(str(done.order), None), balances, cash)
            require(cash >= 0)
            if side == "buy":
                receipts[name] = matched
                gross[name] = Fraction(done.shares) * Fraction(done.price)
            index += 1
        if pending:
            break
    require(index == len(fills) and not trades and cash == observed.cash
            and {p.symbol: (p.asset_id, p.shares) for p in observed.positions}
            == {s: (account.assets[s], q) for s, q in balances.items()})
    if pending and pending.side == "buy":
        require(pending.amount <= min(cash, power))
    remaining = {}
    if not pending and "deficits" not in terms:
        budgets = plan.buys | dict.fromkeys(terms.get("fractional_residuals", {}), Decimal(0))
        left = carry.remaining(budgets, receipts, gross, skipped=budgets.keys() - receipts.keys())
        remaining = {name: decimal_text(amount) for name, amount in left.items()}
    result = Progress(digest=prior.digest, fills=fills, pending=pending, activities=events, remaining=remaining,
                      funding_power=None if frozen is None else decimal_text(frozen))
    if prior.complete or prior.pending and fill is None:
        require(prior == result)
    return result
