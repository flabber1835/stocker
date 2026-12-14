"""Build one native origin or advance a dated RC1 price panel."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from . import figi_cache, rc1_history, rc1_prices, rc1_signals, rc1_universe, v3_warmup
from .figi import Identity
from .planning import PlanningRefused, closing_calendar
from .ranking import RankedSecurity
from .rc1_universe import Series
from .v3_entries import Quote
from .wealth_v3 import Market


def _invalid():
    return PlanningRefused("RC1_PANEL_INCOMPLETE", "Verify consecutive sessions, dated listings and held marks")


@dataclass(frozen=True)
class History:
    catalog: figi_cache.Catalog
    series: dict[UUID, Series]
    spy: dict[date, float]


@dataclass(frozen=True)
class Panel(History):
    prices: rc1_prices.Prices

    def origin(self, cash: Decimal, account: UUID):
        return rc1_universe.warmup(self.catalog.session, self.catalog, self.series, self.spy, cash,
                                   account=account, native=True)[0]

    def closing_inputs(self, held: dict[str, str]):
        session = self.catalog.session
        histories = rc1_universe.histories(session, self.catalog, self.series, held=held)
        days = v3_warmup.validate_panel(session, histories)
        ranked, marks = v3_warmup.ranking(histories, len(days) - 1)
        quotes, signals = {}, {}
        for sid, ticker in held.items():
            history = histories[sid]
            last = history.bars[-1]
            live = self.prices.equities[ticker]
            if (not last or not live.raw_open or not live.signal_open or not last.volume
                    or history.first == session or last.session != session or sid not in marks):
                raise _invalid()
            if sid not in ranked:
                ranked[sid] = RankedSecurity(ticker=ticker, issuer_id=history.issuer, raw_close=last.raw_close)
            quotes[sid] = Quote(raw_open=live.raw_open, signal_open=live.signal_open)
            signals[sid] = Decimal(str(marks[sid]))
        market = Market(session=session, securities=ranked, quotes=quotes, signals=signals)
        return market, rc1_signals.capture(market, self.spy, histories, marks)


def assemble(catalog: figi_cache.Catalog, prices: rc1_prices.Prices, actions: dict, *,
             previous: History | None = None, verified: dict[UUID, tuple[Identity, date, date]] | None = None):
    day = catalog.session
    days = tuple(closing_calendar(day).sessions_window(day, -300).date)
    if catalog.missing or len(days) != 300 or days[-1] != day:
        raise _invalid()
    verified = dict(verified or {})
    if previous is None:
        if prices.sessions != days or set(prices.spy) != set(days):
            raise _invalid()
        spy = prices.spy
    else:
        if (verified or prices.sessions != (day,) or previous.catalog.session != days[-2]
                or set(prices.spy) != set(days[-2:]) or not set(days[:-1]) <= previous.spy.keys()):
            raise _invalid()
        spy = {d: previous.spy[d] for d in days[:-1]}
        spy[day] = spy[days[-2]] * (prices.spy[day] / prices.spy[days[-2]])
    index = rc1_history.action_index(actions)
    series = {}
    for key, item in catalog.entries.items():
        if item.decision.status != "eligible":
            continue
        asset = item.asset
        observed = prices.equities.get(asset.ticker)
        if key != asset.asset_id or not observed or len(observed.bars) != len(prices.sessions):
            raise _invalid()
        if not previous:
            if key in verified:
                identity, first, through = verified.pop(key)
                if identity != asset or not first <= day == through:
                    raise _invalid()
                row = Series(asset, first, day, observed.bars)
            else:
                row = rc1_universe.observed_series(catalog, asset, observed.bars)
        else:
            old = previous.series.get(key)
            old_entry = previous.catalog.entries.get(key)
            if (old and old_entry and old.asset == asset and item.since and item.since == old_entry.since
                    and item.since <= days[-2]):
                # Only today's boundary is new. Earlier split steps were already screened.
                pair = Series(asset, days[-2], day, (old.bars[-1], *observed.bars))
                latest = {asset.ticker: tuple(a for a in index.get(asset.ticker, ()) if a.session == day)}
                checked = rc1_history.screen(pair, latest, day)
                if checked.bars[-1] is None and (observed.bars[-1] or latest[asset.ticker]):
                    series[key] = Series(asset, day, day, (None,) * 300)
                else:
                    series[key] = Series(asset, max(old.valid_from, days[0]), day,
                                         (*old.bars[1:], *observed.bars))
                continue
            row = Series(asset, day, day, (None,) * 299 + observed.bars)
        series[key] = rc1_history.screen(row, index, day)
    if verified or not series:
        raise _invalid()
    return Panel(catalog, series, spy, prices)
