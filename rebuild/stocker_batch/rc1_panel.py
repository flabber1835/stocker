"""Build one native origin or advance a dated RC1 price panel."""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from . import rc1_actions, rc1_event_parser, v3_feed
from . import figi_cache, rc1_history, rc1_prices, rc1_signals, rc1_universe, v3_warmup
from .figi import Identity
from .planning import PlanningRefused, closing_calendar
from .ranking import RankedSecurity
from .ranking_window import Observation
from .rc1_universe import Series
from .v3_distributions import Conversion
from .v3_entries import Quote
from .wealth_v3 import Market


def _invalid():
    return PlanningRefused("RC1_PANEL_INCOMPLETE", "Verify consecutive sessions, dated listings and held marks")


@dataclass(frozen=True)
class History:
    catalog: figi_cache.Catalog | None
    series: dict[UUID, Series]
    spy: dict[date, float]


@dataclass(frozen=True)
class OriginHistory:
    first: date
    bars: tuple[Observation | None, ...] = ()
    boundaries: tuple[rc1_history.Boundary, ...] = ()


@dataclass(frozen=True)
class Panel(History):
    prices: rc1_prices.Prices
    origin_history: dict[UUID, OriginHistory] = field(default_factory=dict)

    def origin(self, cash: Decimal, account: UUID):
        from . import rc1_backtest, rc1_formation

        day = self.catalog.session
        rows = rc1_universe.histories(day, self.catalog, self.series, held={})
        days = tuple(sorted(self.spy))
        if len(days) != 300 or days[-1] != day:
            raise _invalid()
        late = {UUID(k) for k, row in rows.items() if row.first > days[259]}
        if late != self.origin_history.keys():
            raise PlanningRefused("RC1_ORIGIN_HISTORY_REQUIRED", "Collect the original warm-up history")
        stocks, boundaries = {}, {}
        for key, saved in self.origin_history.items():
            screened = self.series[key]
            asset = screened.asset
            if saved.first > screened.valid_from:
                raise _invalid()
            if saved.first <= days[259]:
                if len(saved.bars) != 300 or any(b and b.session != d for b, d in zip(saved.bars, days)):
                    raise _invalid()
                boundaries[asset.ticker] = saved.boundaries
                original = Series(asset, saved.first, day, saved.bars)
                if rc1_history.screen(original, boundaries, day) != screened:
                    raise _invalid()
            elif saved.bars or saved.boundaries:
                raise _invalid()
            stocks[str(key)] = rc1_formation.Stock(asset, saved.first, saved.bars, {})
        # This direct import has no verified survivor marks or simulated ownership.
        origin = rc1_formation.Panel(days, self.spy, stocks, boundaries, {})
        return v3_warmup.warmup(day, self.spy, rows, cash, account=account, native=True,
                                rank_at=rc1_backtest.origin_reader(origin, rows, []))[0]

    def closing_inputs(self, held: dict[str, str], events=(), *, terminal=None):
        session = self.catalog.session
        retired = {e.security_id for e in events if e.kind == "cash"}
        held = {sid: ticker for sid, ticker in held.items() if sid not in retired}
        if terminal and terminal.keys() & held.keys():
            raise _invalid()
        conversions = {e.security_id: e for e in events if isinstance(e, Conversion)}
        held = {sid: ticker for sid, ticker in held.items() if sid not in conversions}
        histories = rc1_universe.histories(session, self.catalog, self.series, held=held)
        days = v3_warmup.validate_panel(session, histories)
        if retired & histories.keys():
            raise _invalid()
        ranked, marks = v3_warmup.ranking(histories, len(days) - 1)
        if terminal:
            if terminal.keys() & histories.keys():
                raise _invalid()
            marks.update(terminal)
        scales = {str(s.permanent_id or k): s.signal_scale for k, s in self.series.items() if s.signal_scale != 1}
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
            quotes[sid] = Quote(raw_open=live.raw_open, signal_open=live.signal_open * scales.get(sid, 1))
            signals[sid] = Decimal(str(marks[sid]))
        for sid, event in conversions.items():
            if sid in histories or event.delivered not in signals:
                raise _invalid()
            package = (event.cash_per_share or 0) + event.ratio * ranked[event.delivered].raw_close
            marks[sid] = float(package * event.source_scale)
        market = Market(session=session, securities=ranked, quotes=quotes, signals=signals)
        return market, rc1_signals.capture(market, self.spy, histories, marks)


def _split_proof(opening, event, change, actions, day):
    """A separately collected split must reproduce the approved opening terms."""
    sid = event["security_id"]
    ids = [r["action"] for r in opening.get("terms", ()) if r.get("event") == event]
    if len(ids) != 1:
        raise _invalid()
    family = "reverse_splits" if Decimal(event["ratio"]) < 1 else "forward_splits"
    rows = [r for r in actions.get(family, ()) if r.get("id") == ids[0]]
    listing = v3_feed.Listing.model_validate(opening["listings"][sid])
    review = v3_feed.SplitChange.model_validate(change) if change else None
    if (len(rows) != 1 or review and review.previous.ticker != listing.ticker
            or rc1_history.split_identity_conflict(rows[0], new_code=listing.cusip)):
        raise _invalid()
    matched = rows[0].get("symbol") == listing.ticker and (not review or review.current == listing)
    group = rc1_event_parser.parse(sid, day, listing, [(family, rows[0], matched)], change=review)
    term, = group.evidence()
    if term.event.ratio != Decimal(event["ratio"]):
        raise _invalid()
    return rc1_actions.fingerprint(family, rows[0])


def _split_terms(opening, actions, day):
    changes = {r["security_id"]: r for r in opening.get("split_changes", ())}
    terms = {}
    for event in opening["events"]:
        if event["kind"] != "split":
            continue
        sid = event["security_id"]
        listing = opening["listings"][sid]
        before = changes[sid]["previous"] if sid in changes else listing
        proof = _split_proof(opening, event, changes.get(sid), actions, day)
        terms[UUID(listing["asset_id"])] = (UUID(before["asset_id"]), UUID(sid), Decimal(event["ratio"]), proof)
    return terms


def _renames(previous, opening, catalog, actions):
    result = {}
    for rename in opening.get("renames", ()):
        sid = rename["security_id"]
        listing = opening["listings"][sid]
        key = UUID(listing["asset_id"])
        old = previous.series.get(key)
        item = catalog.entries.get(key)
        rows = [r for r in actions.get("name_changes", ()) if r.get("id") == rename["provider_id"]]
        if (not previous.catalog or key not in previous.catalog.entries or not old or not item
                or str(old.permanent_id or key) != sid or old.asset.ticker != rename["previous"]
                or item.since != catalog.session or item.observed != catalog.session
                or old.asset.model_copy(update={"ticker": listing["ticker"]}) != item.asset
                or any(e.asset.ticker == listing["ticker"] for e in previous.catalog.entries.values())
                or any(e.asset.ticker == rename["previous"] for e in catalog.entries.values())
                or len(rows) != 1 or rows[0]["old_symbol"] != rename["previous"]
                or rows[0]["new_symbol"] != listing["ticker"] or key in result):
            raise _invalid()
        result[key] = rc1_actions.fingerprint("name_changes", rows[0])
    return result


def _acquisitions(previous, opening):
    acquisitions = {}
    for term in opening.get("terms", ()):
        event = term["event"]
        if event["kind"] != "conversion":
            continue
        sid = event["security_id"]
        key = UUID(opening["listings"][sid]["asset_id"])
        source = previous.series.get(key)
        if not source or str(source.permanent_id or key) != sid or not term.get("acquisition"):
            raise _invalid()
        acquisitions[event["delivered"]] = term["acquisition"]
    return acquisitions


def _continue_series(asset, old, observed, events, days, ratio, stable, acquisition, *, required, actions, reviewed):
    day = days[-1]
    retained = tuple(record for record in old.acquisitions if record[0] >= days[0])
    if acquisition:
        if sum(a.session == day and a.acquisition == acquisition and a.ratio is None for a in events) != 1:
            raise _invalid()
        retained += ((day, acquisition),)
    if retained:
        events = tuple(a for a in events if (a.session, a.acquisition) not in retained)
    rc1_history.confirm_retained(old, events)
    interval = tuple(event for event in events if days[-2] < event.session <= day)
    prior, bar = old.bars[-1], observed.bars[-1]
    scale = old.signal_scale
    if any(event.session < day for event in interval):
        if required or ratio or acquisition:
            raise PlanningRefused("RC1_ACTION_DATE_INVALID", "Review the non-session action before continuing")
        # Compare the two provider observations before discarding the old local scale.
        if prior and prior.signal_close and scale != 1:
            prior = prior.model_copy(update={"signal_close": float(Decimal(str(prior.signal_close)) / scale)})
        pair = Series(asset, days[-2], day, (prior, bar), stable)
        fresh = rc1_history.screen(pair, {asset.ticker: interval}, day)
        return replace(fresh, bars=(None,) * (len(days) - 2) + fresh.bars)
    latest = {asset.ticker: interval}
    # A single screened on-session split may preserve an ordinary ranking window.
    # Leave duplicates and disputed intervals to the existing whole-panel checks.
    candidate = (not required and not acquisition and ratio is None
                 and len(interval) == 1 and interval[0].ratio is not None)
    if candidate or ratio:
        # A legacy panel can also contain a provider-adjusted split with unit local scale.
        if not old.applied_splits and (scale != 1 or rc1_history.screen(old, {}, old.valid_through).bars != old.bars):
            raise PlanningRefused("RC1_ACTION_VERSION_CONFLICT", "Review the earlier split identity and scale")
        try:
            if candidate:
                if (stable or not interval[0].provider_id or old.valid_through != days[-2]
                        or not prior or prior.session != days[-2]
                        or not prior.volume or not bar or bar.session != day):
                    raise _invalid()
                ratio = _split_ratio(actions, asset, day, candidate=True)
            scale = _split_scale(prior, observed, interval, ratio, scale)
        except PlanningRefused:
            if not candidate:
                raise
            return Series(asset, day, day, (None,) * len(days))
    if bar and scale != 1 and bar.signal_close:
        bar = bar.model_copy(update={"signal_close": float(Decimal(str(bar.signal_close)) * scale)})
    pair = Series(asset, days[-2], day, (prior, bar))
    checked = rc1_history.screen(pair, latest, day, reviewed_split=reviewed)
    if not candidate and (ratio or acquisition) and checked.bars[-1] is None:
        raise _invalid()
    if not checked.bars[-1] and (bar or latest[asset.ticker]):
        return Series(asset, day, day, (None,) * 300)
    return Series(asset, max(old.valid_from, days[0]), day, (*old.bars[1:], bar), stable, scale, retained,
                  old.applied_splits + checked.applied_splits)


def _split_scale(prior, observed, interval, ratio, scale):
    bar = observed.bars[-1]
    if (not prior or not bar or not bar.signal_close or not prior.signal_close or not bar.volume
            or not observed.signal_open or not observed.raw_open
            or abs(float(observed.signal_open / observed.raw_open) * float(bar.raw_close)
                   / bar.signal_close - 1) > rc1_history.TOLERANCE
            or len(interval) != 1 or interval[0].ratio != float(ratio) or interval[0].acquisition is not None):
        raise _invalid()
    if (float(bar.raw_close) == bar.signal_close and observed.raw_open == observed.signal_open
            and prior.signal_close == float(prior.raw_close * scale)):
        return scale * ratio
    return scale


def _split_ratio(actions, asset, day, *, candidate=False):
    rows = [row for kind in ("forward_splits", "reverse_splits") for row in actions.get(kind, ())
            if row.get("symbol") == asset.ticker and (row.get("ex_date") or row.get("effective_date")) == str(day)]
    if not rows and not candidate:
        return None
    if len(rows) != 1 or rows[0].get("ex_date") != str(day) or rows[0].get("effective_date") not in (None, str(day)):
        raise _invalid()
    row = rows[0]
    try:
        old, new = Decimal(str(row["old_rate"])), Decimal(str(row["new_rate"]))
        if not old.is_finite() or not new.is_finite() or min(old, new) <= 0:
            raise _invalid()
        return new / old
    except (ArithmeticError, KeyError):
        raise _invalid() from None


def assemble(catalog: figi_cache.Catalog, prices: rc1_prices.Prices, actions: dict, *, opening=None,
             previous: History | None = None, leaders=None,
             verified: dict[UUID, tuple[Identity, date, date]] | None = None):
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
        prior_day = previous.catalog.session if previous.catalog else max(previous.spy, default=None)
        if (verified or prices.sessions != (day,) or prior_day != days[-2]
                or set(prices.spy) != set(days[-2:]) or not set(days[:-1]) <= previous.spy.keys()):
            raise _invalid()
        spy = {d: previous.spy[d] for d in days[:-1]}
        spy[day] = spy[days[-2]] * (prices.spy[day] / prices.spy[days[-2]])
    index = rc1_history.action_index(actions)
    if previous:
        rc1_history.verify_split_versions(previous.series, actions)
    splits = _split_terms(opening, actions, day) if opening else {}
    renames = _renames(previous, opening, catalog, actions) if opening else {}
    acquisitions = _acquisitions(previous, opening) if opening else {}
    remaining = dict(leaders or {})
    covered = opening.get("listings", {}) if opening else {}
    required = remaining.keys() | covered.keys()
    series, origin_history = {}, {}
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
            split = splits.pop(key, None)
            prior_key = split[0] if split else key
            old = previous.series.get(prior_key)
            old_entry = previous.catalog.entries.get(prior_key) if previous.catalog else None
            continuous = (old and old_entry and old_entry.asset == old.asset == asset
                          and old_entry.decision and old_entry.decision.status == "eligible"
                          and item.since and item.since == old_entry.since and item.since <= days[-2])
            if previous.catalog is None:
                continuous = (old and old.valid_through == days[-2] and old.asset == asset
                              and item.observed == item.since == day)
            if split and (not old or prior_key != key and not old_entry or prior_key == key and not continuous
                          or (old.permanent_id or prior_key) != split[1]
                          or old.asset.model_copy(update={"asset_id": key}) != asset
                          or prior_key != key and (prior_key in catalog.entries or key in previous.catalog.entries)):
                raise _invalid()
            rename = renames.pop(key, None)
            if split or continuous or rename:
                stable = old.permanent_id or (prior_key if prior_key != key else None)
                acquisition = acquisitions.pop(str(stable or key), None)
                if rename:
                    if split or acquisition or not old.bars[-1] or old.valid_through != days[-2]:
                        raise _invalid()
                    acquisition = rename
                ratio = split[2] if split else None
                sid = str(stable or key)
                events = index.get(asset.ticker, ())
                if sid in covered and not split and any(event.session == day and event.ratio for event in events):
                    raise _invalid()
                if sid in remaining:
                    prior = old.bars[-1]
                    if (split or not continuous or not prior or prior.session != days[-2]
                            or prior.signal_close != remaining.pop(sid) or not observed.bars[-1]
                            or observed.bars[-1].session != day or not observed.bars[-1].volume):
                        raise _invalid()
                    ratio = _split_ratio(actions, asset, day)
                series[key] = _continue_series(asset, old, observed, events, days,
                                               ratio, stable, acquisition, required=sid in required, actions=actions,
                                               reviewed=split[3] if split else None)
                continue
            row = Series(asset, day, day, (None,) * 299 + observed.bars)
        series[key] = rc1_history.screen(row, index, day)
        if previous is None and series[key].valid_from > days[259]:
            origin_history[key] = (OriginHistory(row.valid_from, row.bars, index.get(asset.ticker, ()))
                                   if row.valid_from <= days[259] else OriginHistory(row.valid_from))
    if remaining or verified or splits or renames or acquisitions or not series:
        raise _invalid()
    return Panel(catalog, series, spy, prices, origin_history)
