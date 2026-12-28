"""Advance the reviewed Aegis Max market inputs from one dated observation."""

from collections import deque
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from math import isfinite
import re
from statistics import stdev
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from .planning import adjacent_sessions, closing_calendar

Positive = Annotated[float, Field(gt=0)]


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False,
                              revalidate_instances="always")


class State(_Input):
    session: date
    spy_close: Positive
    bil_close: Positive
    levels: tuple[Positive, ...] = Field(min_length=20, max_length=20)


class Observation(_Input):
    session: date
    prior_spy_close: Positive
    prior_bil_close: Positive
    spy_close: Positive
    spy_cash: float = Field(ge=0)
    bil_open: Positive
    bil_close: Positive
    bil_cash: float = Field(ge=0)
    bil_ratio: Positive


class Market(_Input):
    state: State
    gap: Positive
    safe: Positive
    spy: float
    vol: float
    spy_index: Positive
    rates: bool
    rate_asof: date
    prior_asof: date
    rise_bp: int


def seed(rows) -> State:
    """Read the tail of inputs/benchmark-raw.csv from the caller's verified archive."""
    tail = deque(rows, maxlen=20)
    if len(tail) != 20:
        raise ValueError("Incomplete SPY market seed")
    prior = None
    for row in tail:
        session = date.fromisoformat(row["session"])
        adjacent_sessions(closing_calendar(session), session, prior)
        prior = session
    return State(session=session, spy_close=float(row["spy_ohlc"]), bil_close=float(row["bil_close"]),
                 levels=tuple(float(r["spy_level"]) for r in tail))


def treasury_csv(raw: bytes) -> dict[date, int]:
    """Parse one retained annual Treasury par yield curve file into basis points."""
    reader = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    try:
        return _treasury_rows(reader)
    except csv.Error as error:
        raise ValueError("Malformed Treasury CSV") from error


def _treasury_rows(reader):
    fields = reader.fieldnames or []
    if len(set(fields)) != len(fields) or not {"Date", "2 Yr"} <= set(fields):
        raise ValueError("Missing or duplicate Treasury columns")
    seen, rates = set(), {}
    for row in reader:
        if None in row or None in row.values():
            raise ValueError("Malformed Treasury row")
        day = datetime.strptime(row["Date"], "%m/%d/%Y").date()
        if day in seen or day.weekday() > 4:
            raise ValueError("Duplicate or invalid Treasury date")
        seen.add(day)
        value = row["2 Yr"]
        if value in ("", "N/A"):
            continue
        if not re.fullmatch(r"-?[0-9]{1,3}(?:\.[0-9]{1,2})?", value):
            raise ValueError("Expected whole basis points in Treasury yield")
        rates[day] = int(Decimal(value) * 100)
    if not rates:
        raise ValueError("Missing Treasury observations")
    return rates


def asof(day: date, treasury: dict[date, int]) -> date:
    """Require the dated rate or its authorized Treasury holiday predecessor."""
    # XNYS trades on these Treasury holidays. Other missing endpoints need review.
    monday = day.weekday() == 0
    holiday = (day.month == 10 and monday and 8 <= day.day <= 14
               or day.month == 11 and (day.day == 11 or monday and day.day == 12))
    if day not in treasury and holiday:
        day -= timedelta(days=3 if monday else 1)
    if type(treasury.get(day)) is not int:
        raise ValueError(f"Missing or invalid Treasury basis points for {day}")
    return day


def advance(state: State, observation: Observation, treasury: dict[date, int]) -> Market:
    """Compute one new close without rewriting prior levels or consuming future rates."""
    prior, obs = State.model_validate(state), Observation.model_validate(observation)
    calendar = closing_calendar(obs.session)
    adjacent_sessions(calendar, obs.session, prior.session)
    if (obs.prior_spy_close, obs.prior_bil_close) != (prior.spy_close, prior.bil_close):
        raise ValueError("Previous raw SPY or BIL close conflicts with retained market state")
    recent = asof(calendar.session_offset(obs.session, -2).date(), treasury)
    earlier = asof(calendar.session_offset(obs.session, -128).date(), treasury)
    rise = treasury[recent] - treasury[earlier]

    index = prior.levels[-1] * ((obs.spy_close + obs.spy_cash) / prior.spy_close)
    current = State(session=obs.session, spy_close=obs.spy_close, bil_close=obs.bil_close,
                    levels=prior.levels[1:] + (index,))
    changes = [b / a - 1 for a, b in zip(prior.levels, current.levels, strict=True)]
    if not all(map(isfinite, changes)):
        raise ValueError("Invalid SPY return")
    long_vol = stdev(changes)
    if not long_vol:
        raise ValueError("Undefined SPY volatility ratio")
    return Market(state=current, gap=obs.bil_ratio * (obs.bil_open + obs.bil_cash) / prior.bil_close,
                  safe=obs.bil_close / obs.bil_open, spy=index / prior.levels[0] - 1,
                  vol=stdev(changes[-5:]) / long_vol - 1, spy_index=index,
                  rates=rise >= 75, rate_asof=recent, prior_asof=earlier, rise_bp=rise)
