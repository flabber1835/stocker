"""Attribution of an approved RC1 opening at one common set of raw prices."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from pydantic import TypeAdapter

from .planning import Positive, decimal_text
from .rc1_targets import Account
from .v3_allocation import BILL

ZERO = Decimal(0)
CENT = Decimal(".01")
VIEWS = ("intended", "permitted", "achieved")
_AMOUNT = TypeAdapter(Positive)


class Incomplete(ValueError):
    """Safe fixed reason for an unmeasured session."""


@dataclass(frozen=True)
class Opening:
    account: Account
    prices: dict[str, Decimal]
    proposal: dict
    permitted: dict[str, dict]
    cash: Decimal
    balances: dict[str, Decimal]
    reviewed_cash: bool
    resize: bool
    shadow_exits: frozenset[str] = frozenset()
    before_funding: bool = False

    @property
    def previous_cash(self):
        review = self.proposal.get("account", {}).get("cash_review")
        return Decimal(review["previous_cash"]) if review else self.account.cash

    @property
    def reference_reset(self):
        # A reversal can cancel an unfilled resize without moving actual shares.
        basis = self.proposal.get("basis")
        return self.resize or (basis is not None and Decimal(basis["exposure"]) != Decimal(self.proposal["exposure"]))


@dataclass(frozen=True)
class Basis:
    opening: Opening
    intended: dict[str, Decimal]
    permitted: dict[str, Decimal]
    reference_cash: tuple[Decimal, Decimal]
    wealth_gap: Decimal | None
    gap_sessions: int


def _text(value):
    rounded = round(value, 18)
    return decimal_text(rounded) if rounded else "0"


def _value(shares, prices):
    return sum((round(qty * prices[name], 18) for name, qty in sorted(shares.items())), ZERO)


def _reference(opening, before, legs, omitted):
    shares = dict(before)
    for name in omitted:
        shares.pop(name, None)
    for name, leg in legs.items():
        if "shares" in leg:
            shares[name] = Decimal(leg["retain"])
        elif Decimal(leg["notional"]):
            # An explicit zero funds no change to the prior reference shares.
            # A notional has no specified share count. Only use equivalent
            # units at this reference open to measure later price effects.
            shares[name] = Decimal(leg["starting_shares"]) + Decimal(leg["notional"]) / opening.prices[name]
    return {name: qty for name, qty in shares.items() if qty}


def _carry(opening, previous):
    account = opening.account
    if not previous:
        return account.balances, account.balances, ZERO
    old = previous.opening
    if (old.balances != account.balances or old.cash != opening.previous_cash
            or any(old.account.assets[s] != account.assets[s] for s in old.account.assets.keys() & account.assets.keys())):
        raise Incomplete("ACCOUNT_CONTINUITY_UNKNOWN")

    # A prior difference in units earns the price change up to this open.
    # A changed allocation resets the reference quantities, never past P&L.
    gap = previous.wealth_gap
    if gap is not None:
        for name in sorted(old.balances.keys() | previous.intended.keys()):
            if name not in opening.prices:
                gap = None
                break
            qty = old.balances.get(name, ZERO) - previous.intended.get(name, ZERO)
            gap += qty * (opening.prices[name] - old.prices[name])
    if opening.reference_reset:
        return account.balances, account.balances, gap
    return previous.intended, previous.permitted, gap


def _row(kind, name, amounts, equities, *, units=None, mark=None, reason=None):
    weights = [value * 100 / total for value, total in zip(amounts, equities, strict=True)]
    row = dict(kind=kind, symbol=name, usd=dict(zip(VIEWS, map(_text, amounts))),
               percent=dict(zip(VIEWS, (_text(round(v, 8)) for v in weights))),
               gap_usd=_text(amounts[2] - amounts[0]), gap_pp=_text(round(weights[2] - weights[0], 8)))
    if units is not None:
        row.update(shares=dict(zip(VIEWS, map(_text, units))), raw_open=_text(mark), reason=reason)
    return row


def measure(opening: Opening, previous: Basis | None):
    with localcontext() as ctx:
        ctx.prec = 64
        return _measure(opening, previous)


def _deferred(opening, original):
    """Restore only original, unexecutable dollar terms for the intended view."""
    account = opening.account
    result = {}
    for leg in opening.proposal.get("deferred_buys", []):
        name = leg["symbol"]
        if (not opening.proposal["account"].get("reduce_only") or name in result or name in original
                or name not in account.assets or leg["asset_id"] != str(account.assets[name])
                or leg["starting_shares"] != _text(account.balances.get(name, ZERO)) or "shares" in leg):
            raise Incomplete("DEFERRED_IDENTITY_MISMATCH")
        if not leg.get("notional"):
            raise Incomplete("DEFERRED_BUDGET_UNKNOWN")
        _AMOUNT.validate_python(leg["notional"])
        result[name] = leg
    return result


def _measure(opening, previous):
    account, prices, proposal = opening.account, opening.prices, opening.proposal
    allowed = opening.permitted
    intended, permitted, wealth = _carry(opening, previous)
    # The previous units still contribute to this opening's reference cash.
    if (intended.keys() | permitted.keys()) - prices.keys():
        raise Incomplete("REFERENCE_MARK_MISSING")
    policy = proposal.get("issuer_admission", {})
    excluded = policy.get("omitted", {})
    withheld = {r["leg"]["symbol"]: r["leg"] for r in policy.get("withheld", [])}
    if excluded.keys() - withheld.keys() - intended.keys():
        raise Incomplete("OMISSION_BASIS_UNKNOWN")
    original = {leg["symbol"]: leg for leg in proposal["legs"]} | withheld
    deferred = _deferred(opening, original)
    original.update(deferred)
    # Repair has no sale leg for a rejected or omitted purchase that never filled.
    absent = (opening.shadow_exits - account.balances.keys() - opening.balances.keys()
              - original.keys() - excluded.keys())
    retired = policy.get("previous", {}).keys() - excluded.keys() - original.keys()
    intended = _reference(opening, intended, original, retired | absent)
    permitted = _reference(opening, permitted, allowed, excluded.keys() | absent)
    views = intended, permitted, opening.balances
    if any(q.keys() - prices.keys() for q in views):
        raise Incomplete("REFERENCE_MARK_MISSING")
    initial = account.cash + _value(account.balances, prices)
    holdings = [_value(q, prices) for q in views]
    budgets = [initial, initial]
    if previous and not opening.reference_reset:
        posted = account.cash - opening.previous_cash
        budgets = [cash + posted + _value(units, prices) for cash, units in zip(
            previous.reference_cash, (previous.intended, previous.permitted), strict=True)]
    funds = [budgets[0] - holdings[0], budgets[1] - holdings[1], opening.cash]
    equities = [amount + max(ZERO, cash) for amount, cash in zip(holdings, funds, strict=True)]
    if min(equities) <= 0:
        raise Incomplete("EQUITY_UNKNOWN")
    if wealth is not None:
        wealth += equities[2] - initial
        if opening.reviewed_cash or funds[0] < 0:
            wealth = None

    stocks = [ZERO, ZERO, ZERO]
    rows = []
    for name in sorted(set().union(*views, original, {BILL})):
        units = [q.get(name, ZERO) for q in views]
        amounts = [round(qty * prices[name], 18) for qty in units]
        reason = None
        if name in excluded:
            reason = "issuer exclusion"
        elif name in deferred:
            reason = "reduction only"
        elif name in original and name not in allowed:
            reason = "funding not recorded" if opening.before_funding else "sales incomplete"
        elif name in allowed and allowed[name].get("notional") != original[name].get("notional"):
            reason = "funding limit"
            if ("group_limit" in allowed[name] and Decimal(allowed[name]["notional"]) > 0
                    and Decimal(original[name]["notional"]) - Decimal(allowed[name]["notional"]) == 1):
                reason = "order reserve"
        elif amounts[2] != amounts[0]:
            reason = "execution difference" if name in original else "carried difference"
        if name != BILL:
            stocks = [a + b for a, b in zip(stocks, amounts, strict=True)]
        rows.append(_row("BIL" if name == BILL else "stock", name, amounts, equities,
                         units=units, mark=prices[name], reason=reason))
    rows.append(_row("cash", "USD", [max(ZERO, v) for v in funds], equities))
    core = _row("stocks", "Stocks", stocks, equities)
    gap = any(abs(Decimal(row["gap_usd"])) >= CENT for row in [core, *rows])
    elapsed = previous.gap_sessions if previous else 0
    sessions = elapsed + 1 if gap else 0
    item = dict(session=str(account.session), status="gap" if gap else "aligned",
                controller_percent=_text(Decimal(proposal["exposure"]) * 100),
                stocks=core, positions=rows, equity_usd=dict(zip(VIEWS, map(_text, equities))),
                shortfall_usd=dict(zip(VIEWS, (_text(max(ZERO, -v)) for v in funds))),
                wealth_gap_usd=_text(wealth) if wealth is not None else None, gap_sessions=sessions,
                sessions_to_alignment=elapsed if elapsed and not gap else None)
    return item, Basis(opening, intended, permitted, (funds[0], funds[1]), wealth, sessions)
