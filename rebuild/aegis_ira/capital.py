"""Capital checks for the opt-in, held, entire-account Roth exercise."""

from decimal import Decimal, ROUND_CEILING, localcontext
from typing import TYPE_CHECKING

from .guard import DefensiveBill, Plan, ZERO, defensive_shape, fixed
from .guard_journal import _require as require

if TYPE_CHECKING:
    from .execution import Binding


def ceiling(marked: Decimal, cash: Decimal, commitments: Decimal) -> Decimal:
    """Represent exact starting NAV in cents without trimming fractional holdings."""
    with localcontext() as ctx:
        ctx.prec = 64
        require(marked >= 0 and cash >= commitments >= 0)
        value = marked + cash - commitments
        require(value > 0)
        return fixed(value.quantize(Decimal("0.01"), rounding=ROUND_CEILING), 2)


def bill_policy(binding: "Binding", previous: Plan | None, plan: Plan) -> DefensiveBill:
    if (binding.defensive_bill and previous and previous.exposure > plan.exposure
            and defensive_shape(plan)):
        return binding.defensive_bill
    return None


def verify(binding: "Binding", plan: Plan) -> None:
    """Recheck the immutable basis. The journal separately proves the cash movements."""
    plan = Plan.model_validate(plan)
    require(binding.compound is True and binding.account == plan.account and plan.account.int
            and plan.reuse_posted is binding.reuse_posted and plan.opening >= binding.first
            and binding.capital > 0 and plan.commitments is not None
            and plan.commitments <= min(plan.power, plan.settled) and plan.settled <= plan.cash
            and abs(plan.cash - plan.power) <= 1)
    if plan.defensive_bill is not None:
        require(plan.opening > binding.first and plan.defensive_bill == binding.defensive_bill
                and defensive_shape(plan))
    if plan.opening == binding.first:
        require(plan.capital == binding.capital == plan.cash == plan.settled == plan.power
                and plan.commitments == 0
                and all(line.start == line.sell == 0 and line.buy > 0 for line in plan.lines))
    else:
        with localcontext() as ctx:
            ctx.prec = 64
            marked = sum((line.start * line.raw_close for line in plan.lines), ZERO)
            require(plan.capital == ceiling(marked, plan.cash, plan.commitments))
