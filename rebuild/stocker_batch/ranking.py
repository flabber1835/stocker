"""Select V5 admissions from an already certified Median-5 cross-section."""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from decimal import Decimal
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

MINIMUM_LEADERS = 25
COOLDOWN_SESSIONS = 21
Name = Annotated[str, Field(strict=True, min_length=1, max_length=80)]
DateText = Annotated[str, Field(strict=True, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
Finite = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class FrozenInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CertifiedSignals(FrozenInput):
    momentum: Finite
    recent: Finite
    volatility: Annotated[Finite, Field(gt=0)]
    score: Finite


class RankedSecurity(FrozenInput):
    ticker: Name
    issuer_id: Name
    raw_close: Annotated[Decimal, Field(gt=0, max_digits=20, decimal_places=9)] | None = None
    signals: CertifiedSignals | None = None
    cooling_down: StrictBool = False

    @model_validator(mode="after")
    def check_eligible_close(self):
        if self.signals is not None and (self.raw_close is None or self.raw_close < 1):
            raise ValueError("An eligible security requires its certified raw close")
        return self


class RankDay(FrozenInput):
    session: DateText
    order: tuple[Name, ...]

    @model_validator(mode="after")
    def check_unique_order(self):
        if len(set(self.order)) != len(self.order):
            raise ValueError("A leadership order cannot repeat a security")
        return self


class RankHistory(FrozenInput):
    formation_started: StrictBool
    orders: Annotated[tuple[RankDay, ...], Field(min_length=4, max_length=4)]

    @model_validator(mode="after")
    def check_dates(self):
        days = [day.session for day in self.orders]
        if days != sorted(set(days)):
            raise ValueError("Rank history requires distinct sessions in order")
        return self


class RankCooldown(FrozenInput):
    tickers: tuple[Name, ...] = ()
    security_ids: tuple[Name, ...] = ()
    fallback_tickers: tuple[Name, ...] = ()


class FrozenRanking(FrozenInput):
    schema_id: Literal["stocker.v5-ranking/1"] = Field(alias="schema")
    session: DateText
    formation_started: StrictBool
    previous: Annotated[tuple[RankDay, ...], Field(max_length=4)]
    held_issuers: dict[Name, Name]
    securities: dict[Name, RankedSecurity]

    @model_validator(mode="after")
    def check_frame(self):
        days = [day.session for day in self.previous]
        if days != sorted(set(days)) or any(day >= self.session for day in days):
            raise ValueError("Rank history must contain distinct earlier sessions in order")
        tickers = {row.ticker: row.issuer_id for row in self.securities.values()}
        if len(tickers) != len(self.securities):
            raise ValueError("The frozen cross-section cannot repeat a ticker")
        if any(ticker in tickers and tickers[ticker] != issuer for ticker, issuer in self.held_issuers.items()):
            raise ValueError("The frozen issuer identity must agree with the held book")
        return self


@dataclass(frozen=True)
class RankedOrders:
    durable_order: tuple[str, ...]
    fresh_order: tuple[str, ...]
    rejected: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Selection(RankedOrders):
    selected: str | None


@dataclass(frozen=True)
class CohortSelection(RankedOrders):
    selected: tuple[str, ...]


def durable_leadership(securities: dict[str, RankedSecurity]) -> tuple[str, ...]:
    eligible = {sid: row for sid, row in securities.items() if row.signals is not None}
    count = max(MINIMUM_LEADERS, (len(eligible) + 9) // 10)
    leaders = sorted(eligible, key=lambda sid: (-eligible[sid].signals.momentum, sid))[:count]
    return tuple(sorted(leaders, key=lambda sid: (-eligible[sid].signals.score, sid)))


def select_candidate(frame: FrozenRanking, *, affordable: Callable[[Decimal], bool] | None = None,
                     sold_tickers: Collection[str] = (), cooling_ids: Collection[str] = (), admit: bool = True) -> Selection:
    decision = select_candidates(frame, limit=1 if admit else 0, affordable=affordable,
                                 sold_tickers=sold_tickers, cooling_ids=cooling_ids)
    return Selection(decision.durable_order, decision.fresh_order, decision.rejected, next(iter(decision.selected), None))


def select_candidates(frame: FrozenRanking, *, limit: int, affordable: Callable[[Decimal], bool] | None = None,
                      sold_tickers: Collection[str] = (), cooling_ids: Collection[str] = (),
                      priority_id: str | None = None, blocked_ids: Collection[str] = (),
                      occupied_issuers: Collection[str] = ()) -> CohortSelection:
    durable = durable_leadership(frame.securities)
    if limit <= 0:
        return CohortSelection(durable, (), (), ())
    history = (*[day.order for day in frame.previous], durable)
    positions = [{sid: index for index, sid in enumerate(order)} for order in history]
    front = sorted(durable[:3], key=lambda sid: median([p.get(sid, len(p) + 1000) for p in positions]))
    fresh = tuple(sid for sid in (*front, *durable[3:]) if frame.securities[sid].signals.recent >= 0)
    if not frame.formation_started and len(durable) < MINIMUM_LEADERS:
        return CohortSelection(durable, fresh, (), ())

    held_issuers = set(frame.held_issuers.values()).union(occupied_issuers)
    selected = []
    rejected = []
    candidates = fresh
    if priority_id is not None and priority_id in fresh:
        candidates = (priority_id, *(sid for sid in fresh if sid != priority_id))
    for sid in candidates:
        row = frame.securities[sid]
        if sid in blocked_ids:
            reason = "REJECT_UNAVAILABLE"
        elif row.ticker in frame.held_issuers:
            reason = "REJECT_ALREADY_HELD"
        elif row.issuer_id in held_issuers:
            reason = "ISSUER_CONFLICT"
        elif row.cooling_down or row.ticker in sold_tickers or sid in cooling_ids:
            reason = "REJECT_SECURITY_COOLDOWN"
        elif affordable is not None and not affordable(row.raw_close):
            reason = "REJECT_INSUFFICIENT_CASH"
        else:
            selected.append(sid)
            held_issuers.add(row.issuer_id)
            if len(selected) == limit:
                break
            continue
        rejected.append((sid, reason))
    return CohortSelection(durable, fresh, tuple(rejected), tuple(selected))
