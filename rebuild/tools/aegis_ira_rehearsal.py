"""Offline synthetic IRA funding exercises. No configuration, journal or broker input."""

from decimal import Decimal, localcontext
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from stocker_batch import rc1_fractional_funding as funding, rc1_posted

D = Decimal
ZERO = D(0)
Money = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2, allow_inf_nan=False)]
SYNTHETIC = UUID(int=1)


class Evidence(BaseModel):
    """Independent, simulated observations. No real account adapter is provided."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    account: UUID
    kind: Literal["traditional", "roth", "other", "unknown"]
    active_usd_unrestricted: bool
    all_assets_eligible: bool
    multiplier: Decimal
    open_orders: int = Field(ge=0)
    prior_result: Literal["none", "reconciled", "unknown", "partial"]
    existing_positions: int = Field(ge=0)
    cash: Money
    power: Money
    settled: Money | None
    # Already included in cash. Excludes deposits and proceeds still awaiting posting.
    posted_unsettled_sales: Money
    reuse_confirmed: bool = False
    commitments: Money
    capital_limit: Money


def assess(evidence: Evidence, equities: tuple[Decimal, ...], bill: Decimal, *, formation: bool) -> str:
    """Assess a whole purchase group. A covered result only describes simulated funding."""
    if evidence.account != SYNTHETIC or evidence.kind not in ("traditional", "roth"):
        return "identity"
    if not evidence.active_usd_unrestricted or not evidence.all_assets_eligible or evidence.multiplier != 1:
        return "restriction"
    if evidence.open_orders or evidence.prior_result != ("none" if formation else "reconciled"):
        return "reconcile"
    if formation and (evidence.existing_positions or evidence.posted_unsettled_sales):
        return "starting_book"
    if len(equities) > 20 or any(
        type(value) is not Decimal or not value.is_finite() or value < 0 or value >= 10**16
        or value.as_tuple().exponent < -2 for value in (*equities, bill)
    ):
        return "budget"
    with localcontext() as ctx:
        ctx.prec = 32
        cash, power = evidence.cash, evidence.power
        if abs(cash - power) > 1 or evidence.settled is None:
            return "funds_unknown"
        if evidence.settled + evidence.posted_unsettled_sales > cash:
            return "inconsistent"
        # Unclassified cash is unavailable. The same sale must never count twice.
        eligible = evidence.settled
        if evidence.reuse_confirmed:
            eligible += evidence.posted_unsettled_sales
        capacity = max(ZERO, min(eligible, cash, power) - evidence.commitments)
        slots = {f"slot-{i}": i for i, value in enumerate(equities) if value}
        buys = {key: equities[i] for key, i in slots.items()}
        if bill:
            buys["sleeve"] = bill
        if not buys:
            return "idle"
        if sum(buys.values()) > evidence.capital_limit:
            return "capital_limit"
        rounding = rc1_posted.rounding_buffer(buys, capacity)
        # Exercise the same whole-cent allocator and per-leg headroom as PAPER.
        result = funding.allocate(
            buys, slots, account_cash=cash, buying_power=power,
            pending_credit=ZERO, reserved_debit=cash - capacity + rounding,
        )
        if len(result) != len(buys) or any(p.status != "funded" or p.notional is None for p in result):
            return "defer_group"
        gross = sum(p.notional + D(funding.HEADROOM_CENTS).scaleb(-2) for p in result)
        if gross != sum(buys.values()) or gross + rounding > capacity:
            return "unsafe"
        return "covered"


def example(**changes) -> Evidence:
    fields = dict(account=SYNTHETIC, kind="traditional", active_usd_unrestricted=True,
                  all_assets_eligible=True, multiplier=D(1), existing_positions=0, open_orders=0,
                  prior_result="none", cash=D("10000.10"), power=D("10000.10"),
                  settled=D("10000.10"), posted_unsettled_sales=ZERO, commitments=ZERO,
                  capital_limit=D(10000))
    return Evidence.model_validate(fields | changes)


def rehearse() -> dict[str, str]:
    rotation = dict(prior_result="reconciled", settled=ZERO, posted_unsettled_sales=D("10000.10"))
    slots = (D(500),) * 20
    return {
        "cash_formation": assess(example(), (D(275),) * 20, D(4500), formation=True),
        "idle": assess(example(prior_result="reconciled"), (), ZERO, formation=False),
        "equities_to_bil": assess(example(prior_result="reconciled"), (), D(10000), formation=False),
        "bil_to_equities": assess(example(prior_result="reconciled"), slots, ZERO, formation=False),
        "unsettled_default": assess(example(**rotation), slots, ZERO, formation=False),
        "reuse_confirmed": assess(example(**rotation, reuse_confirmed=True), slots, ZERO, formation=False),
        "delayed_power": assess(example(power=ZERO), slots, ZERO, formation=True),
        "unknown_submission": assess(example(prior_result="unknown"), (), D(10), formation=False),
        "missing_permission": assess(example(all_assets_eligible=False), slots, ZERO, formation=True),
        "unverified_settlement": assess(example(settled=None), slots, ZERO, formation=True),
        "wrong_account": assess(example(account=UUID(int=2)), slots, ZERO, formation=True),
        "unposted_credit": assess(example(settled=D(9000)), slots, ZERO, formation=True),
        "one_cent_short": assess(example(commitments=D("0.01")), slots, ZERO, formation=True),
    }


if __name__ == "__main__":
    print(json.dumps({"synthetic": True, "trading_enabled": False, "cases": rehearse()}, sort_keys=True))
