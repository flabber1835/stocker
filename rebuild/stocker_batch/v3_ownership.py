"""V3 owned-close observations and full opening exits."""

from decimal import Decimal, localcontext

from .planning import REVIEW_AGE, STOP_FRACTION, shadow_cash_after_sale
from .ranking import COOLDOWN_SESSIONS
from .v3_choice import Cooldown
from .v3_entries import Holding, Quote


def observe(lot: Holding, signal: Decimal | None, *, qualified: bool, entered: bool = False) -> Holding:
    """Observe one owned close. An unavailable signal cannot pass a review."""
    age = lot.age if entered else lot.age + 1
    if signal is None:
        return lot.model_copy(update={"age": age})
    if not signal.is_finite() or signal <= 0:
        raise ValueError("invalid signal close")
    peak = max(lot.peak or signal, signal)
    reason = lot.exit_reason
    reviewed = lot.reviewed
    if not reason:
        with localcontext() as ctx:
            ctx.prec = max(64, len(peak.as_tuple().digits) + 2)
            if signal <= peak * STOP_FRACTION:
                reason = "stop"
            elif age >= REVIEW_AGE and not reviewed:
                if signal < lot.entry_signal and not qualified:
                    reason = "review"
                else:
                    reviewed = True
    return lot.model_copy(update={"age": age, "peak": peak, "reviewed": reviewed, "exit_reason": reason})


def sell(
    holdings: tuple[Holding, ...], quotes: dict[str, Quote], unavailable: tuple[str, ...],
) -> tuple[tuple[Holding, ...], tuple[Holding, ...], Decimal]:
    kept = []
    sold = []
    proceeds = Decimal(0)
    for lot in holdings:
        if not lot.exit_reason or lot.security_id in unavailable:
            kept.append(lot)
            continue
        quote = quotes.get(lot.security_id)
        if quote is None:
            raise ValueError("missing exit opening price")
        sold.append(lot)
        proceeds = shadow_cash_after_sale(proceeds, lot.shares, quote.raw_open)
    return tuple(kept), tuple(sold), proceeds


def tick(previous: tuple[Cooldown, ...], released: tuple[tuple[int, str], ...]) -> tuple[Cooldown, ...]:
    active = [item.model_copy(update={"age": item.age + 1}) for item in previous
              if item.age + 1 < COOLDOWN_SESSIONS]
    active.extend(Cooldown(slot=slot, security_id=sid) for slot, sid in released)
    return tuple(sorted(active, key=lambda item: item.slot))
