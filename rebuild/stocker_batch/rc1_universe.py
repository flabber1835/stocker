"""Build the offline RC1 ranking population from dated provider observations."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import psycopg
from pydantic import Field

from . import alpaca_paper, figi, figi_cache, v3_warmup
from .alpaca_data import MARKET_ZONE
from .planning import PlanningRefused
from .ranking_window import Observation


def _assets():
    client = alpaca_paper.client_from_environment()
    if isinstance(client, dict):
        raise alpaca_paper.PaperReadBlocked(client["reason"])
    client.account()
    return client.request("/v2/assets?status=active&asset_class=us_equity")


def observe(dsn: str, session: date) -> figi_cache.Catalog:
    return figi_cache.refresh(dsn, session, _assets, figi.Mapper(),
                              today=lambda: datetime.now(MARKET_ZONE).date())


def refresh_summary(dsn: str, session: date) -> dict:
    try:
        catalog = observe(dsn, session)
        counts = Counter(item.decision.status for item in catalog.entries.values())
        summary = dict(session=str(session), listings=len(catalog.entries), eligible=counts["eligible"],
                       excluded=counts["excluded"], unresolved=counts["unresolved"],
                       carried=sum(item.observed < session for item in catalog.entries.values()))
        if not counts["eligible"]:
            return dict(summary, status="blocked", reason="RC1_NO_ELIGIBLE_LISTINGS")
        return dict(summary, status="classified")
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except alpaca_paper.PaperReadBlocked as error:
        return dict(status="blocked", reason=str(error))
    except (psycopg.Error, ValueError):
        return dict(status="blocked", reason="RC1_INVENTORY_INVALID")


@dataclass(frozen=True)
class Series:
    """Independently established interval for this exact listing and symbol."""
    asset: figi.Identity
    valid_from: date
    valid_through: date
    bars: tuple[Observation | None, ...]
    permanent_id: UUID | None = None
    signal_scale: Decimal = Decimal(1)
    acquisitions: tuple[tuple[date, str], ...] = ()
    applied_splits: Annotated[tuple[tuple[date, UUID, str, str], ...], Field(exclude_if=lambda rows: not rows)] = ()


def histories(session: date, catalog: figi_cache.Catalog, panel: dict[UUID, Series],
              *, held: dict[str, str]) -> dict[str, v3_warmup.History]:
    if catalog.session != session or catalog.missing:
        raise PlanningRefused("RC1_CATALOG_INCOMPLETE", "Require the completed inventory for this date")
    result = {}
    for key, item in catalog.entries.items():
        if item.decision.status != "eligible":
            continue
        series = panel.get(key)
        if (not series or series.asset != item.asset or series.asset.asset_id != key
                or not series.valid_from <= session <= series.valid_through):
            raise PlanningRefused("RC1_LISTING_UNVERIFIED", "Require matching price and identity evidence")
        # The strategy category denotes candidate eligibility, not the legal instrument type.
        stable = series.permanent_id or key
        if str(stable) in result or (stable != key and stable in catalog.entries):
            raise PlanningRefused("RC1_LISTING_CONFLICT", "Ambiguous continuing security")
        result[str(stable)] = v3_warmup.History(item.asset.ticker, f"SID:{stable}", "RC1 Common Stock Candidate",
                                                series.valid_from, series.bars)
    if any(sid not in result or result[sid].ticker != ticker for sid, ticker in held.items()):
        raise PlanningRefused("RC1_HELD_IDENTITY_UNRESOLVED", "Verify the held listing before advancing")
    return result


def warmup(session: date, catalog: figi_cache.Catalog, panel: dict[UUID, Series],
           spy: dict[date, float], cash: Decimal, *, account: UUID | None = None, native: bool = False):
    rows = histories(session, catalog, panel, held={})
    return v3_warmup.warmup(session, spy, rows, cash, account=account, native=native)


def ranking(session: date, catalog: figi_cache.Catalog, panel: dict[UUID, Series], *, held: dict[str, str]):
    """Use the held security IDs and current symbols after reviewed corporate actions."""
    rows = histories(session, catalog, panel, held=held)
    days = v3_warmup.validate_panel(session, rows)
    return v3_warmup.ranking(rows, len(days) - 1)


def observed_series(catalog: figi_cache.Catalog, asset: figi.Identity,
                    bars: tuple[Observation | None, ...]) -> Series:
    """Bound an already aligned price panel by our own dated listing observations."""
    entry = catalog.entries.get(asset.asset_id)
    if (not entry or entry.asset != asset or not entry.since or entry.since > catalog.session
            or not bars or (bars[-1] is not None and bars[-1].session != catalog.session)):
        raise PlanningRefused("RC1_LISTING_UNVERIFIED", "Require the observed listing for this close")
    usable = tuple(bar if bar and bar.session >= entry.since else None for bar in bars)
    return Series(asset, entry.since, catalog.session, usable)
