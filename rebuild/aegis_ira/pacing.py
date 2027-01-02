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


def _request_span(plan, groups, paired):
    """The independent seven-second veto, including a fresh quiet minute."""
    pacer = Pacer(plan.close, plan.opening)
    start = finish = pacer._free
    duration = timedelta(seconds=7)
    for calls in groups:
        # Each paired inventory adds two separate all-status order histories.
        finish = pacer.reserve(finish, calls + (2 if paired else 0), duration) + duration
    return pacer._cutoff, finish - start


# December 29 PAPER intent-to-fill intervals in milliseconds. This is a
# reproducible simulator scenario, never a prediction of a broker response.
_FILL_MS = (19129, 62288, 4098, 860, 925, 1057, 3175, 2322, 1225, 1752,
            599, 2859, 931, 2019, 1718, 6459, 1019, 4577, 546, 1520)


def _paired_trace(plan, *stages, watch=0):
    """Project one continuous run, recording the selected stage's claim and handoffs."""
    pacer = Pacer(plan.close, plan.opening)
    read = timedelta(milliseconds=1500)
    posting = timedelta(seconds=4)
    preflight = timedelta(milliseconds=500)
    spacing = timedelta(milliseconds=10409)
    finish = earliest = pacer._free
    checks = []
    order = 0
    for stage, groups in enumerate(stages):
        finish = pacer.reserve(finish, groups[0] + 2, read) + read
        if stage == watch:
            checks.append(finish)
        finish += timedelta(seconds=7)  # Publish and check this stage before its first order.
        for calls in groups[1:-1]:
            fill = timedelta(milliseconds=_FILL_MS[order % len(_FILL_MS)])
            order += 1
            begin = max(finish, earliest) + preflight
            handoff = pacer.reserve(begin, calls + 2, read + fill + posting) + read
            if stage == watch:
                checks.append(handoff)
            finish = handoff + fill + posting
            earliest = handoff + fill + spacing - read
        finish = pacer.reserve(finish, groups[-1] + 2, read) + read
    return checks, finish


def _limits(plan, stages, first_index):
    """Each deadline must also leave room for every later request veto."""
    checks, finish = _paired_trace(plan, *stages)
    calls = sum(stages, ())
    deadlines = []
    for i in range(len(checks) - 1, first_index - 1, -1):
        cutoff, floor = _request_span(plan, calls[i:], True)
        finish = max(finish, checks[i] + floor)
        deadlines.append(cutoff - (finish - checks[i]))
    return tuple(reversed(deadlines)), checks[0]


class _Purchases:
    _handoffs: tuple[datetime, ...]

    def handoff_before(self, remaining_buys: int) -> datetime:
        if type(remaining_buys) is not int or not 1 <= remaining_buys <= len(self._handoffs):
            raise ValueError("Invalid purchase or formation suffix")
        return self._handoffs[-remaining_buys]


@dataclass(frozen=True)
class FormationWindow(_Purchases):
    start_before: datetime
    claim_before: datetime
    _handoffs: tuple[datetime, ...]


def formation_window(plan: guard.Plan) -> FormationWindow:
    """Exclusive vetoes for the whole initial purchase stage, including confirmation."""
    plan = guard.Plan.model_validate(plan)
    if not all(line.start == line.sell == 0 and line.buy > 0 for line in plan.lines):
        raise ValueError("Expected initial purchases")
    assets = len({line.symbol for line in plan.lines} | {guard.BILL})
    stages = _groups(plan, assets, pages=2, bulk=True, fill_polls=ROTATION_POLLS)
    deadlines, claim = _limits(plan, stages, 0)
    start, _ = guard.opening_window(plan.close, plan.opening)
    return FormationWindow(deadlines[0] - (claim - start), deadlines[0], deadlines[1:])


@dataclass(frozen=True)
class ReplacementWindow(_Purchases):
    claim_before: datetime
    _handoffs: tuple[datetime, ...]


def replacement_window(plan: guard.Plan) -> ReplacementWindow:
    """Keep the original fill indices and request history across a confirmed sale."""
    plan = guard.Plan.model_validate(plan)
    assets = len({line.symbol for line in plan.lines} | {guard.BILL})
    stages = _groups(plan, assets, pages=2, bulk=True, fill_polls=ROTATION_POLLS)
    if len(stages) != 2:
        raise ValueError("Expected a rotation")
    checks, finish = _paired_trace(plan, *stages, watch=1)
    _, cutoff = guard.opening_window(plan.close, plan.opening)
    return ReplacementWindow(cutoff - (finish - checks[0]), tuple(cutoff - (finish - t) for t in checks[1:]))


def rotation_cutoff(plan: guard.Plan, *, remaining_sales: int | None = None, paired=False) -> datetime:
    """Exclusive veto for a simulated claim or sale. This reserves no actual capacity."""
    plan = guard.Plan.model_validate(plan)
    assets = len({line.symbol for line in plan.lines} | {guard.BILL})
    groups = _groups(plan, assets, pages=2, bulk=True, fill_polls=ROTATION_POLLS)
    if len(groups) != 2:
        raise ValueError("Expected a rotation")
    sales, buys = groups
    index = 0
    if remaining_sales is not None:
        if type(remaining_sales) is not int or not 1 <= remaining_sales <= len(sales) - 2:
            raise ValueError("Invalid remaining sales")
        index = len(sales) - 1 - remaining_sales
    if not paired:
        cutoff, span = _request_span(plan, sales[index:] + buys, False)
        return cutoff - span

    deadlines, _ = _limits(plan, groups, index)
    return deadlines[0]
