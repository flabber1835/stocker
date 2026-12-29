"""Aegis Max v1. Sequential research decisions only, never broker plans."""

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from math import isfinite, sqrt

from pydantic import BaseModel, ConfigDict, Field

from . import sentinel_replay as sentinel
from .planning import adjacent_sessions, closing_calendar

START = date(2016, 7, 11)
SEATS = 60
MATURITY = 60
SEED = 50_000.


class Marks(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)

    op: float = Field(gt=0)
    nav: float = Field(gt=0)


class Close(Marks):
    session: date
    gap: float = Field(gt=0)
    safe: float = Field(gt=0)
    dam: float = Field(ge=0, le=1)
    green: float = Field(ge=0, le=1)
    stops: int = Field(ge=0)
    spy: float
    vol: float
    l20: float | None
    l40: float | None
    spy_index: float = Field(gt=0)
    rates: bool
    helpers: dict[date, Marks]


@dataclass
class Recovery:
    """State of the Aurora exception to Sentinel's defensive period."""

    fast: bool = False
    slow: bool = False
    age: int = 0
    good: int = 0
    health: int = 0
    positive: int = 0
    pending: bool = False
    active: bool = False
    blocked: bool = False

    def step(self, target, fast, slow, core20, damage, green, spy20, leaders20):
        if target not in (0., .55, 1.) or ((fast or slow) and target):
            raise ValueError("Inconsistent Sentinel state")
        healthy = core20 is not None and core20 > 0 and damage <= .63 and green >= .20
        restart = (fast and not self.fast) or (slow and not self.slow)
        self.age = self.age + 1 if slow else 0
        self.good = self.good + 1 if healthy and slow and self.slow else 0
        self.fast, self.slow = fast, slow
        if target:
            self.health = self.positive = 0
            self.pending = self.active = self.blocked = False
            return target
        self.health = self.health + 1 if healthy else 0
        self.positive = self.positive + 1 if leaders20 > 0 else 0
        if restart and (self.active or self.pending):
            self.pending = self.active = False
            self.blocked = True
        if self.blocked:
            return 0.
        if self.pending:
            self.active, self.pending = True, False
        clear = not fast and (not slow or (self.age >= 20 and self.good >= 3))
        self.pending = bool(not self.active and clear and self.positive >= 8 and self.health >= 3
                            and core20 is not None and 0 < core20 <= min(spy20, leaders20))
        return .55 if self.active else 0.


def quorum(affected: int, voters: int) -> bool:
    return voters >= 5 and 3 * affected >= 2 * voters


def risk_target(aurora, previous, warned, drawdown, gross):
    if len(gross) < 20:
        return aurora
    recent = gross[-20:]
    mean = sum(recent) / 20
    risk = sqrt(sum((v - mean) ** 2 for v in recent) / 19) * 1.645 * sqrt(42)
    if not risk:
        return aurora
    desired = min(aurora, .55) if warned else aurora
    if drawdown >= (.15 if warned else .20):
        cap = max(.04, 1 - .75 / (1 - drawdown)) / risk
        if not warned and drawdown < .25:
            cap = max(cap, .55)
        desired = min(desired, cap)
    return min(previous, aurora) if abs(desired - previous) < .05 else desired


@dataclass(frozen=True)
class Helper:
    start: date
    prior: int = 0
    nav: float = SEED
    gaps: tuple[Fraction, ...] = ()

    @property
    def affected(self):
        return sum(self.gaps) < Fraction(-1, 50)

    def mark(self, marks: Marks):
        if self.prior == 0 and (marks.op != SEED or marks.nav != SEED):
            raise ValueError("Helper must launch from the research cash seed")
        if not isfinite(marks.op / self.nav):
            raise ValueError("Invalid gap")
        # Compare the published decimal marks. 49000 / 50000 - 1 in binary
        # floats would turn exactly -2% into a warning.
        gaps = (*self.gaps[-4:], Fraction(str(marks.op)) / Fraction(str(self.nav)) - 1)
        return Helper(self.start, self.prior + 1, marks.nav, gaps)


def roster(helpers, session, previous):
    ready = [h for h in helpers if h.prior >= MATURITY][-SEATS:]
    warming = [h for h in helpers if h.prior < MATURITY]
    if previous is not None and session.month != previous.month:
        warming.append(Helper(session))
    return (*ready, *warming)


@dataclass(frozen=True)
class Reading:
    session: date
    next_open: date
    voters: int
    affected: int
    gated: bool
    peer_active: bool
    warned: bool
    exposure: float
    target: float
    level: float
    drawdown: float


class Controller:
    """Replay a complete stream from the launch close. Failed closes leave state intact."""

    def __init__(self, spy_history):
        self.index = tuple(spy_history)
        if len(self.index) != 251 or not all(isfinite(x) and x > 0 for x in self.index):
            raise ValueError("Expected 251 preceding SPY index closes")
        self.native = None
        self.recovery = Recovery()
        self.helpers = ()
        self.navs = ()
        self.nav_peak = SEED
        self.level = self.high = self.weight = self.target = 1.
        self.remaining = 0

    def expected(self, session):
        previous = self.native.session if self.native else None
        if previous is None and session != START:
            raise ValueError("Missing launch close")
        adjacent_sessions(closing_calendar(session), session, previous)
        return roster(self.helpers, session, previous)

    def advance(self, close: Close) -> Reading:
        requested = self.expected(close.session)
        if set(close.helpers) != {h.start for h in requested}:
            raise ValueError("Missing or unexpected helper marks")
        marked = tuple(h.mark(close.helpers[h.start]) for h in requested)
        voting = [h for h in marked if h.prior > MATURITY]
        count = sum(h.affected for h in voting)
        index = (*self.index, close.spy_index)
        gated = quorum(count, len(voting)) and 10 * Fraction(str(close.spy_index)) > 9 * Fraction(str(max(index)))
        remaining = 20 if gated else max(0, self.remaining - 1)
        warned = bool(remaining or close.rates)

        if not self.navs and (close.op != SEED or close.nav != SEED):
            raise ValueError("Unexpected initial shadow capital")
        peak = max(self.nav_peak, close.nav)
        observation = sentinel.Observation(
            session=close.session, shadow_nav=close.nav, shadow_drawdown=close.nav / peak - 1,
            damaged_breadth=close.dam, green_breadth=close.green, stops20=close.stops,
            spy_r20=close.spy, spy_vol_ratio=close.vol, recent_r20=close.l20, recent_r40=close.l40,
            **{f"shadow_r{n}": close.nav / self.navs[-n] - 1 if len(self.navs) >= n else None
               for n in (5, 10, 20, 40)})
        native = sentinel.advance(closing_calendar(close.session), self.native, observation)
        stress = native.checkpoint.stress
        recovery = replace(self.recovery)
        if close.l20 is None and not native.target:
            raise ValueError("Missing leadership in recovery")
        aurora = recovery.step(float(native.target), bool(stress.fast), bool(stress.slow),
                               observation.shadow_r20, close.dam, close.green, close.spy, close.l20 or 0.)
        navs = (*self.navs, close.nav)
        gross = tuple(v / u for u, v in zip(navs, navs[1:]))
        w = self.target
        if not gross:
            factor = 1.
        elif w == self.weight:
            factor = w * gross[-1] + (1 - w) * close.gap * close.safe
        else:
            overnight = self.weight * (close.op / self.navs[-1]) + (1 - self.weight) * close.gap
            intraday = w * (close.nav / close.op) + (1 - w) * close.safe
            factor = overnight * (1 - .001 * abs(w - self.weight)) * intraday
        level = self.level * factor
        high = max(self.high, level)
        dd = 1 - level / high
        if not isfinite(level) or not 0 <= dd < 1 or not all(map(isfinite, gross)):
            raise ValueError("Invalid research value")
        target = risk_target(aurora, w, warned, dd, gross)
        result = Reading(close.session, native.next_open, len(voting), count, gated, remaining > 0,
                         warned, w, target, level, dd)
        self.native, self.recovery = native.checkpoint, recovery
        self.helpers, self.index, self.remaining = marked, index[1:], remaining
        self.navs, self.nav_peak = navs[-40:], peak
        self.level, self.high, self.weight, self.target = level, high, w, target
        return result
