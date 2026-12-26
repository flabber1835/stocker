"""Bound a Testudo rebalance before sales and price only the posted proceeds."""

from decimal import Decimal, localcontext
from fractions import Fraction
import re

from . import rc1_posted, testudo_funding
from .planning import decimal_text
from .v3_allocation import BILL


def _require(ok):
    if not ok:
        raise ValueError("invalid Testudo rebalance")


def _budgets(proposal, amount):
    weights, owners = proposal["testudo_band"], proposal["ownership"]
    names = {owners[name]["security_id"]: name for name in weights}
    _require(len(names) == len(weights))
    budgets = testudo_funding.budgets(amount, {sid: weights[name] for sid, name in names.items()})
    return {names[sid]: value for sid, value in budgets.items()}


def _legs(proposal):
    account, weights = proposal["account"], proposal["testudo_band"]
    holdings, assets = account["balances"], account["assets"]
    sales = [leg for leg in proposal["legs"] if "shares" in leg]
    sold = {leg["symbol"] for leg in sales}
    _require(re.fullmatch("[0-9a-f]{64}", proposal["testudo"]) and proposal["exposure"] in ("0.55", "1")
             and not proposal["entry_slots"] and not account.get("fractional_history")
             and not proposal.get("fractional_residuals") and "deficits" not in proposal
             and isinstance(weights, dict) and weights and sold and len(sales) == len(sold)
             and sold.isdisjoint(weights) and BILL not in sold | weights.keys())
    for name in sold | weights.keys():
        owner = proposal["ownership"][name]
        _require(Decimal(holdings[name]) > 0 and owner["asset_id"] == assets[name] and owner["episodes"])
    for leg in sales:
        name = leg["symbol"]
        _require(leg["asset_id"] == assets[name] and leg["starting_shares"] == holdings[name]
                 and "notional" not in leg and Decimal(leg["retain"]) > 0
                 and Fraction(leg["shares"]) + Fraction(leg["retain"]) == Fraction(holdings[name]))
    caps = _budgets(proposal, Decimal(account["prior_equity"]))
    buys = [dict(symbol=name, asset_id=assets[name], starting_shares=holdings[name],
                 notional=decimal_text(cap)) for name, cap in caps.items() if cap]
    _require(buys)
    return sales + buys


def attach(proposal):
    """Convert a verified trim preview into one approval with contingent buys."""
    if "deficits" not in proposal:
        return
    _require("testudo_band" not in proposal and "funding" not in proposal
             and all("shares" in leg for leg in proposal["legs"]))
    proposal["testudo_band"] = proposal.pop("deficits")
    proposal["legs"] = _legs(proposal)
    proposal["funding"] = rc1_posted.POLICY


def validate(proposal):
    _require(proposal["funding"] == rc1_posted.POLICY and _legs(proposal) == proposal["legs"])


def price(proposal, buys, cash, power):
    validate(proposal)
    account = proposal["account"]
    with localcontext() as ctx:
        ctx.prec = 64
        _require(power >= 0 and abs(cash - power) <= 1)
        limit = max(Decimal(0), min(cash, power) - Decimal(account["cash"]))
        limit = min(limit, Decimal(account["prior_equity"]))
        split = _budgets(proposal, limit)
        budgets = {name: split[name] for name in buys}
        _require(all(budgets[name] <= cap for name, cap in buys.items()))
        rows = rc1_posted._decisions(proposal, budgets, limit, limit)
        for row in rows:
            row["approved_notional"] = decimal_text(buys[row["symbol"]])
        return dict(purchases=rows, band_limit=decimal_text(limit))
