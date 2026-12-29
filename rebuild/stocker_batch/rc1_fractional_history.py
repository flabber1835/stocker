"""Reconstruct unspent fractional budgets after the caller proves the opening."""

from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import Field, TypeAdapter

from . import execution, rc1_fractional_continuation as continuation, rc1_funding, rc1_posted
from .paper_orders import FillDecimal
from .planning import Contract, ShadowCash, decimal_text

_FILL = TypeAdapter(FillDecimal)


class _History(Contract):
    approval_id: str = Field(pattern=r"^\S+$")
    exposure: Literal["0", "0.55", "1"]
    ownership: dict
    remaining: dict[str, ShadowCash] = Field(min_length=1)


class MaxHistory(_History):
    """Kept separate so a continuous exposure cannot enter an RC1 continuation."""
    exposure: str = Field(pattern=r"^(?:1|0(?:\.[0-9]{1,28})?)$")
    policy: Literal["max-recurring/1"]


def _require(ok):
    if not ok:
        raise ValueError("unproven fractional purchase history")


def evidence(db, selected, approval_id: str) -> dict | None:
    """Read only after verification or reviewed resolution, in the same journal snapshot."""
    try:
        proposal = selected.saved["proposal"]
        residuals = proposal.get("fractional_residuals", {})
        active = rc1_posted.active(selected)
        if not active and residuals == {}:
            _require("funding" not in proposal or proposal["funding"] == rc1_funding.POLICY)
            _require("ownership" not in proposal or not selected.plan.buys)
            return None
        buys = selected.plan.buys
        _require(active == bool(buys) and (active or "funding" not in proposal)
                 and isinstance(residuals, dict) and all(value == "0" for value in residuals.values())
                 and residuals.keys().isdisjoint(buys))
        if sold := residuals.keys() & selected.plan.exits.keys():
            _require(sold <= {leg["symbol"] for leg in proposal["legs"] if leg.get("retain") == "0"})
        budgets = buys | dict.fromkeys(residuals, Decimal(0))
        owners = proposal["ownership"]
        assets = proposal["account"]["assets"]
        omitted = proposal["issuer_admission"]["omitted"] if "issuer_admission" in proposal else {}
        _require(isinstance(omitted, dict) and budgets.keys().isdisjoint(omitted)
                 and all(owner["asset_id"] == assets[name] for name, owner in owners.items()))
        # Check every original budget, even when no dollars survive a full fill.
        prior = Decimal(proposal["exposure"])
        recurring = (proposal.get("aegis_paper") in ("formation/1", "continuation/1")
                     and "aegis_series" in proposal)
        if recurring:
            _require(decimal_text(prior) == proposal["exposure"])
            continuation._continued(budgets, owners, owners, prior, prior)
        else:
            continuation.continued(budgets, owners, owners, prior_exposure=prior, exposure=prior)
        receipts, gross = {}, {}
        key = selected.saved["request_id"]
        for name, row in db.execute(f"""
            SELECT security_id, result FROM {execution.INTENTS}
            WHERE plan_request_id=%s AND kind='paper_entry'
        """, (key,)):
            _require(name in buys and name not in receipts and row["plan_request_id"] == key
                     and row["plan_approval_id"] == approval_id and row["asset_id"] == assets[name]
                     and row["approved_notional"] == decimal_text(buys[name]))
            receipts[name] = row
            if "filled_shares" in row:
                # Reconciliation must prove identical rounded and ceiling cents
                # against native activities before using this product.
                gross[name] = (Fraction(_FILL.validate_python(row["filled_shares"]))
                               * Fraction(_FILL.validate_python(row["fill_price"])))
        left = continuation.remaining(budgets, receipts, gross, skipped=budgets.keys() - receipts.keys())
        if "testudo_band" in proposal:
            from . import testudo_posted
            testudo_posted.validate(proposal)
            # Contingent ceilings expire. Only a previous verified obligation may survive.
            left = testudo_posted.deferred(proposal)
        if not left:
            return None
        fields = dict(approval_id=approval_id, exposure=proposal["exposure"], ownership=owners,
                      remaining={name: decimal_text(value) for name, value in left.items()})
        history = MaxHistory(**fields, policy="max-recurring/1") if recurring else _History(**fields)
        return history.model_dump(mode="json")
    except (AttributeError, KeyError, TypeError, ArithmeticError, ValueError):
        raise ValueError("unproven fractional purchase history") from None


def verified(db, selected, approval_id):
    """Translate invalid prior evidence into an execution hold."""
    from .alpaca_paper import PaperReadBlocked

    try:
        return evidence(db, selected, approval_id)
    except ValueError:
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY") from None


def carried(evidence: dict | None, current_ownership: dict, exposure: str | Decimal) -> dict[str, Decimal]:
    """Translate surviving episodes to the allocator's permanent security IDs."""
    if evidence is None:
        return {}
    history = _History.model_validate(evidence)
    _require(isinstance(exposure, Decimal) or exposure in ("0", "0.55", "1"))
    balances = continuation.continued(history.remaining, history.ownership, current_ownership,
                                      prior_exposure=Decimal(history.exposure), exposure=Decimal(exposure))
    return {current_ownership[name]["security_id"]: amount for name, amount in balances.items()}
