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


def deferred(proposal):
    """Reprove the starting episodes and both sides of the adjustment from its original weights."""
    from . import rc1_fractional_continuation, rc1_fractional_history, testudo_band

    account = proposal["account"]
    if account.get("fractional_history") is None:
        _require("max_band_basis" not in proposal)
        return {}
    prior = rc1_fractional_history.MaxHistory.model_validate(account["fractional_history"])
    _require(proposal.get("aegis_paper") == "continuation/1" and prior.exposure == proposal["exposure"])
    target = Decimal(prior.exposure)
    owners = proposal["ownership"]
    amounts = rc1_fractional_continuation._continued(prior.remaining, prior.ownership, owners, target, target)
    band = testudo_band.Band.model_validate(proposal["max_band_basis"])
    names = {row["security_id"]: name for name, row in owners.items()}
    _require(amounts == prior.remaining and set(band.order) == names.keys() - {BILL}
             and all(owners[name]["asset_id"] == account["assets"][name] for name in amounts))
    balances = account["balances"]
    _require(owners.keys() - {BILL} <= balances.keys() | amounts.keys())
    held = {sid: Decimal(balances.get(names[sid], "0")) for sid in band.order}
    with localcontext() as ctx:
        ctx.prec = 64
        sales, weights = testudo_funding.split(band, held)
    _require({names[sid]: decimal_text(w) for sid, w in weights.items()} == proposal["testudo_band"]
             and {names[sid]: decimal_text(q) for sid, q in sales.items()} ==
             {leg["symbol"]: leg["shares"] for leg in proposal["legs"] if "shares" in leg})
    budgets = testudo_funding.deferred(band, {owners[name]["security_id"]: q for name, q in amounts.items()})
    return {names[sid]: q for sid, q in budgets.items()}


def _legs(proposal):
    account, weights = proposal["account"], proposal["testudo_band"]
    holdings, assets = account["balances"], account["assets"]
    sales = [leg for leg in proposal["legs"] if "shares" in leg]
    sold = {leg["symbol"] for leg in sales}
    if proposal.get("aegis_paper") == "continuation/1":
        _require(all(re.fullmatch("[0-9a-f]{64}", proposal[k])
                     for k in ("testudo_origin", "aegis_series", "aegis_parent"))
                 and "testudo" not in proposal and 0 < Decimal(proposal["exposure"]) <= 1)
    else:
        _require(re.fullmatch("[0-9a-f]{64}", proposal["testudo"]) and proposal["exposure"] in ("0.55", "1"))
    pending = deferred(proposal)
    _require(not proposal["entry_slots"]
             and not proposal.get("fractional_residuals") and "deficits" not in proposal
             and isinstance(weights, dict) and weights and sold and len(sales) == len(sold)
             and sold.isdisjoint(weights) and BILL not in sold | weights.keys())
    for name in sold | weights.keys():
        owner = proposal["ownership"][name]
        _require((name in holdings and Decimal(holdings[name]) > 0
                  or name not in holdings and name in pending and name in weights)
                 and owner["asset_id"] == assets[name] and owner["episodes"])
    for leg in sales:
        name = leg["symbol"]
        _require(leg["asset_id"] == assets[name] and leg["starting_shares"] == holdings[name]
                 and "notional" not in leg and Decimal(leg["retain"]) > 0
                 and Fraction(leg["shares"]) + Fraction(leg["retain"]) == Fraction(holdings[name]))
    caps = _budgets(proposal, Decimal(account["prior_equity"]))
    buys = [dict(symbol=name, asset_id=assets[name], starting_shares=holdings.get(name, "0"),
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
