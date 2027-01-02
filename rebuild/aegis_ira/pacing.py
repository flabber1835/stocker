"""Serial reservations for one simulated exchange opening. No clock or broker access."""

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import guard


_LIMIT = 150
ROTATION_POLLS = 4
_MINUTE = timedelta(minutes=1)


def read_cost(assets: int, pages: int, *, bulk: bool) -> int:
    """Two full inventory batches with equal page budgets, then one clock."""
    if not (type(assets) is int and 1 <= assets <= 41 and type(pages) is int and 1 <= pages <= 16
            and type(bulk) is bool):
        raise ValueError("Invalid inventory request budget")
    return 2 * (4 + pages + (1 if bulk else assets)) + 1


class Pacer:
    """Charge each group through a full minute after its last possible call."""

    def __init__(self, close: date, opening: date, *, restart_at: datetime | None = None):
        if type(close) is not date or type(opening) is not date:
            raise ValueError("Invalid opening dates")
        try:
            self._free, self._cutoff = guard.opening_window(close, opening)
        except guard._Hold:
            raise ValueError("Invalid opening dates") from None
        if restart_at is not None:
            if not (guard._utc(restart_at) and self._free <= restart_at < self._cutoff):
                raise ValueError("Invalid opening restart")
            self._free = restart_at
        # Treat earlier traffic as a full burst at the opening boundary or restart.
        self._reserved = deque([(self._free + _MINUTE, _LIMIT)])

    def reserve(self, earliest: datetime, calls: int, duration: timedelta) -> datetime:
        """Return when to begin fresh reads. The caller must honor the full reserved duration."""
        if not (guard._utc(earliest) and self._free <= earliest < self._cutoff
                and type(calls) is int and 1 <= calls <= _LIMIT
                and type(duration) is timedelta and duration > timedelta(0)):
            raise ValueError("Invalid opening reservation")

        # Work on a copy so a rejected future request cannot release any earlier budget.
        active = deque((expiry, n) for expiry, n in self._reserved if expiry > earliest)
        total = calls + sum(n for _, n in active)
        start = earliest
        while total > _LIMIT:
            start, released = active.popleft()
            total -= released
        if duration >= self._cutoff - start:
            raise ValueError("Insufficient opening time")
        self._free = start + duration
        active.append((self._free + _MINUTE, calls))
        self._reserved = active
        return start


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    pages: int
    assets: int
    bulk: bool
    calls: int


def _groups(plan: guard.Plan, assets: int, pages: int, bulk: bool, fill_polls: int) -> tuple[tuple[int, ...], ...]:
    cost = read_cost(assets, pages, bulk=bulk)
    if type(fill_polls) is not int or not 1 <= fill_polls <= _LIMIT - cost - 2:
        raise ValueError("Invalid fill poll budget")
    order_cost = cost + 2 + fill_polls  # Inventory, lookup, submission and all polls.
    symbols = {line.symbol for line in plan.lines}
    if (assets != len(symbols | {guard.BILL}) or len(symbols) != len(plan.lines)
            or len({line.asset for line in plan.lines}) != len(plan.lines)
            or any(not line.asset.int or not guard.valid_paper_symbol(line.symbol)
                   or line.sell > line.start or line.sell and line.buy for line in plan.lines)):
        raise ValueError("Invalid opening universe")
    sales = sum(line.sell > 0 for line in plan.lines)
    buys = sum(line.buy > 0 for line in plan.lines)
    stages = (sales, buys) if sales and buys else (sales + buys,)
    # Even an idle stage requires both a claim and an independent confirmation.
    return tuple((cost,) + (order_cost,) * legs + (cost,) for legs in stages)


def schedule(plan: guard.Plan, earliest: datetime, *, assets: int, pages: int, bulk: bool,
             duration: timedelta, fill_polls: int = 1, paired=False) -> tuple[Window, ...]:
    """Preflight all stages. Each group's duration must include every planned poll and wait."""
    plan = guard.Plan.model_validate(plan)
    if type(paired) is not bool or (paired and (not bulk or pages > 2)):
        raise ValueError("Invalid paired schedule")
    groups = _groups(plan, assets, pages, bulk, fill_polls)
    pacer = Pacer(plan.close, plan.opening)
    windows = []
    for stage in groups:
        for calls in stage:
            if paired:
                calls += 2
            start = pacer.reserve(earliest, calls, duration)
            earliest = start + duration
            windows.append(Window(start, earliest, pages, assets, bulk, calls))
    return tuple(windows)


def rotation_cutoff(plan: guard.Plan, *, remaining_sales: int | None = None, paired=False) -> datetime:
    """Exclusive veto for a simulated claim or sale. This reserves no actual capacity."""
    plan = guard.Plan.model_validate(plan)
    assets = len({line.symbol for line in plan.lines} | {guard.BILL})
    groups = _groups(plan, assets, pages=2, bulk=True, fill_polls=ROTATION_POLLS)
    if len(groups) != 2:
        raise ValueError("Expected a rotation")
    sales, buys = groups
    if remaining_sales is not None:
        if type(remaining_sales) is not int or not 1 <= remaining_sales <= len(sales) - 2:
            raise ValueError("Invalid remaining sales")
        # Drop the claim and completed sales. Keep the current sale and the confirmation.
        sales = sales[-(remaining_sales + 1):]
    pacer = Pacer(plan.close, plan.opening)
    start = finish = pacer._free
    duration = timedelta(seconds=7)
    for calls in sales + buys:
        # Each paired inventory adds two separate all-status order histories.
        finish = pacer.reserve(finish, calls + (2 if paired else 0), duration) + duration
    # All waits are relative, including a full minute for unknown preceding traffic.
    return pacer._cutoff - (finish - start)
