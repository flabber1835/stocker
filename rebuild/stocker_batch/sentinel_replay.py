"""Offline compact-champion exposure decisions from shadow observations only."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isfinite
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .planning import adjacent_sessions

Fraction = Annotated[float, Field(ge=0, le=1)]
DEEP_DRAWDOWN, IMPAIRED_DRAWDOWN, REARM_DRAWDOWN = DRAWDOWN_LIMITS = (-.155, -.10, -.06)


class _ShadowMark(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    session: date
    shadow_nav: float = Field(gt=0)
    shadow_drawdown: float = Field(ge=-1, le=0)


class Measurements(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)

    shadow_r5: float | None
    shadow_r10: float | None
    shadow_r20: float | None
    shadow_r40: float | None
    damaged_breadth: Fraction
    green_breadth: Fraction
    stops20: int = Field(ge=0)
    spy_r20: float
    spy_vol_ratio: float
    recent_r20: float | None
    recent_r40: float | None

    @model_validator(mode="after")
    def disjoint_holdings(self):
        if self.damaged_breadth + self.green_breadth > 1:
            raise ValueError("Damaged and green holdings exceed the book")
        return self


def research_drawdown(mark: float, peak: float) -> float:
    """Preserve the reference order of operations at strict decision boundaries."""
    if not 0 < mark <= peak or not isfinite(peak):
        raise ValueError("Require a positive mark and updated finite peak")
    return mark / peak - 1.0


class Observation(Measurements, _ShadowMark):
    """Keep the original mark-first field order for existing checkpoint IDs."""

    @classmethod
    def from_marks(cls, signals: Measurements, nav: float, peak: float) -> "Observation":
        return cls(**vars(signals), shadow_nav=nav, shadow_drawdown=research_drawdown(nav, peak))


@dataclass(frozen=True)
class Episode:
    closes: int
    healthy: int


def _episode(prior: Episode | None, enter: bool, healthy: bool, *, minimum: int, release: int) -> Episode | None:
    if prior is None:
        return Episode(1, 0) if enter else None
    closes = min(prior.closes + 1, minimum)
    streak = min(prior.healthy + 1, release) if healthy else 0
    if closes == minimum and streak >= release:
        return None
    return Episode(closes, streak)


@dataclass(frozen=True)
class Stress:
    ordinary: Episode | None = None
    ordinary_armed: bool = True
    base_fast: Episode | None = None
    base_armed: bool = True
    anchor: float | None = None
    duration: int = 0
    fast: Episode | None = None
    fast_armed: bool = True
    slow: Episode | None = None

    @property
    def defensive(self) -> bool:
        return self.fast is not None or self.slow is not None


@dataclass(frozen=True)
class Checkpoint:
    session: date
    closes: int
    damage_history: tuple[float, ...]
    stress: Stress
    prior_defensive: bool
    recovering: bool
    positive_leadership: int
    healthy_leadership: int
    divergence: bool
    owned_cap: bool
    owned_streak: int

    def __post_init__(self):
        if self.closes < 1 or len(self.damage_history) != min(self.closes, 5):
            raise ValueError("Incomplete damage history in checkpoint")


@dataclass(frozen=True)
class Decision:
    checkpoint: Checkpoint
    next_open: date
    target: Decimal


def _accelerating(o: Observation, history: tuple[float, ...]) -> bool:
    # Match the recorded float subtraction, including its exact-boundary behavior.
    return (
        len(history) == 5 and o.damaged_breadth - history[0] >= .30
        and o.spy_vol_ratio >= .04
        and (
            (o.shadow_r5 is not None and o.shadow_r5 <= -.05)
            or (o.shadow_r10 is not None and o.shadow_r10 <= -.08)
        )
        and (o.spy_r20 <= -.01 or (o.shadow_r10 is not None and o.shadow_r10 <= -.10))
    )


def _stress(old: Stress, o: Observation, fast_trigger: bool, healthy: bool) -> Stress:
    # The two base stresses start the slow-loss clock. Only FAST and SLOW force zero.
    deep = o.shadow_drawdown <= DEEP_DRAWDOWN
    ordinary_entry = deep and old.ordinary_armed and old.ordinary is None
    stabilizing = o.shadow_r20 is not None and o.shadow_r20 > 0 and o.stops20 <= 2
    ordinary = _episode(old.ordinary, ordinary_entry, stabilizing, minimum=21, release=3)
    base_entry = fast_trigger and old.base_armed and old.base_fast is None and ordinary is None
    base = _episode(old.base_fast, base_entry, healthy, minimum=11, release=3)
    duration = min(30, old.duration + 1) if ordinary or base else 0
    anchor = (old.anchor or o.shadow_nav) if duration else None
    slow_trigger = (
        duration == 30 and anchor is not None and o.shadow_nav / anchor - 1 <= -.02
        and o.shadow_r40 is not None and o.shadow_r40 <= -.03
        and o.damaged_breadth >= .75 and o.green_breadth <= .25
    )
    fast_entry = fast_trigger and old.fast_armed and old.fast is None
    rearm = o.shadow_drawdown > REARM_DRAWDOWN
    return Stress(
        ordinary=ordinary, ordinary_armed=not deep or (old.ordinary_armed and not ordinary_entry),
        base_fast=base, base_armed=rearm or (old.base_armed and not base_entry),
        anchor=anchor, duration=duration,
        fast=_episode(old.fast, fast_entry, healthy, minimum=10, release=3),
        fast_armed=rearm or (old.fast_armed and not fast_entry),
        slow=_episode(old.slow, slow_trigger, healthy, minimum=20, release=6),
    )


def advance(calendar, prior: Checkpoint | None, o: Observation) -> Decision:
    """Advance one research close. None starts a fresh history without a lookback."""
    _, opening = adjacent_sessions(calendar, o.session, prior.session if prior else None)
    return advance_verified(prior, o, opening)


def advance_verified(prior: Checkpoint | None, o: Observation, opening: date) -> Decision:
    """Advance after verifying the adjacent exchange sessions for this observation."""
    closes = prior.closes + 1 if prior else 1
    for required, value in ((6, o.shadow_r5), (11, o.shadow_r10), (21, o.shadow_r20),
                            (41, o.shadow_r40), (20, o.recent_r20), (40, o.recent_r40)):
        if closes >= required and value is None:
            raise ValueError("Missing return after warmup")
    history = prior.damage_history if prior else ()
    impaired = o.shadow_drawdown <= IMPAIRED_DRAWDOWN and o.damaged_breadth >= .88 and o.green_breadth <= .20
    healthy = (o.shadow_r20 is not None and o.shadow_r20 > 0
               and o.damaged_breadth <= .63 and o.green_breadth >= .20)
    stress = _stress(prior.stress if prior else Stress(), o, impaired and _accelerating(o, history), healthy)

    # Leadership health runs continuously. Positive leadership for the alternate
    # release counts only while recovering and after native risk has cleared.
    leadership = 0
    positive_today = o.recent_r20 is not None and o.recent_r20 > 0
    if positive_today and o.recent_r40 is not None and o.recent_r40 > -.04:
        leadership = min(8, (prior.healthy_leadership if prior else 0) + 1)
    recovering = stress.defensive or (prior is not None and prior.recovering)
    positive = 0
    if prior and prior.recovering and not stress.defensive:
        if positive_today:
            positive = min(8, prior.positive_leadership + 1)
        concordant = (positive == 8 and o.shadow_r20 is not None and o.recent_r20 is not None
                      and 0 < o.shadow_r20 <= min(o.recent_r20, o.spy_r20))
        if leadership == 8 or concordant:
            recovering, positive = False, 0

    # The historical divergence test also consults native exposure two closes ago.
    divergence = prior is not None and prior.divergence and leadership < 8
    if (not stress.defensive and not (prior and prior.prior_defensive)
            and o.shadow_drawdown <= IMPAIRED_DRAWDOWN and o.recent_r20 is not None and o.recent_r20 <= -.085
            and o.spy_r20 >= 0):
        divergence = True

    owned = prior is not None and prior.owned_cap
    streak = 0
    qualifies = healthy if owned else impaired
    if qualifies:
        streak = (prior.owned_streak if prior else 0) + 1
        if streak == (8 if owned else 5):
            owned, streak = not owned, 0

    state = Checkpoint(
        session=o.session, closes=closes, damage_history=(*history[-4:], o.damaged_breadth), stress=stress,
        prior_defensive=prior is not None and prior.stress.defensive,
        recovering=recovering, positive_leadership=positive, healthy_leadership=leadership,
        divergence=divergence, owned_cap=owned, owned_streak=streak,
    )
    target = Decimal("0.55") if divergence or owned else Decimal(1)
    if recovering:
        target = Decimal(0)
    return Decision(state, opening, target)
