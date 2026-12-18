"""Historical shadow formation only. This module has no execution or order path."""

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from . import alpaca_paper, rc1_actions, rc1_evidence, rc1_history, rc1_prices, rc1_reference
from . import rc1_signals, sentinel_replay, v3_feed, v3_warmup, wealth_v3
from . import rc1_formation_inputs as inputs, rc1_formation_dividends as dividends
from . import rc1_formation_leaders as leaders
from .figi import Decision, Identity
from .planning import PlanningRefused, closing_calendar, decimal_text, session_input
from .ranking import RankedSecurity
from .ranking_window import Observation
from .rc1_universe import Series
from .v3_entries import Quote


@dataclass(frozen=True)
class Stock:
    asset: Identity
    first: date
    bars: tuple[Observation | None, ...]
    opens: dict[date, tuple[Decimal, Decimal]]


@dataclass(frozen=True)
class Panel:
    days: tuple[date, ...]
    spy: dict[date, float]
    stocks: dict[str, Stock]
    boundaries: dict
    events: dict
    classifications: dict[UUID, Decision] = field(default_factory=dict, kw_only=True)
    foreign: dict = field(default_factory=dict)
    domestic_special: dict = field(default_factory=dict)
    continuing: dict = field(default_factory=dict)
    bill: Decimal | None = None
    grouped: dict = field(default_factory=dict)

    def histories(self, end):
        session = self.days[end]
        rows = {}
        for key, stock in self.stocks.items():
            if stock.first > session:
                continue
            series = Series(stock.asset, stock.first, session, stock.bars[end - 299:end + 1])
            checked = rc1_history.screen(series, self.boundaries, session)
            rows[key] = v3_warmup.History(stock.asset.ticker, f"SID:{key}", "RC1 Common Stock Candidate",
                                           checked.valid_from, checked.bars)
        return rows


def _distributions(root, days, universe, groups, verified, source, client):
    by_symbol = defaultdict(list)
    for kind in ("cash_dividends", "forward_splits", "reverse_splits"):
        for row in groups.get(kind, []):
            ex = row.get("ex_date")
            if ex and str(days[300]) <= ex <= str(days[-1]):
                by_symbol[row["symbol"]].append((kind, row))

    reader = rc1_reference.Reader(root / "event-links", days[-1], source, client)
    result = defaultdict(list)
    for _, stocks in inputs.batches(root, universe):
        for ticker in sorted(stocks.keys() & verified.keys()):
            asset = stocks[ticker]
            for kind, row in by_symbol[ticker]:
                if session_input(row["ex_date"]) not in days:
                    raise PlanningRefused("RC1_ACTION_DATE_INVALID", "Require a trading session for each ex-date")
                code = row.get("old_cusip" if kind == "reverse_splits" else "cusip")
                matched = rc1_evidence.valid_cusip(code) and rc1_evidence.matches(
                    reader.read(alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + code, None), asset, code)
                ex = session_input(row["ex_date"])
                result[(ex, str(asset.asset_id))].append((kind, row, matched))
    inputs.freeze(root / "event-proof", reader.digest.hexdigest().encode(), source is not None)
    return result


def panel(root, day, universe, source=None, client=None, *, evidence=None):
    days, close = inputs.axis(day)
    actions = rc1_actions.capture(root / "actions", source, days[0], day)
    boundaries = rc1_history.action_index(actions.groups)
    verified = inputs.evidence(root, days, close, universe, actions, source, client)
    events = _distributions(root, days, universe, actions.groups, verified, source, client)
    market = inputs.Bars(root, day, source)
    benchmarks = inputs.benchmarks(market, days, close)
    stocks, classifications = {}, {}
    for asset, quotes, raw, split, decision in inputs.equities(root, market, universe, days, close):
        name = asset.ticker
        if name not in verified:
            continue
        classifications[asset.asset_id] = decision
        opens = {d: (raw[d].get("o"), split[d].get("o")) for d in days[300:] if d in raw}
        stocks[str(asset.asset_id)] = Stock(asset, verified[name], quotes.bars, opens)
    if len(stocks) != len(verified):
        raise inputs.invalid()
    foreign = dividends.capture(root, days, close, stocks, events, source)
    grouped = dividends.capture(root, days, close, stocks, events, source, ordinary_groups=True)
    where, provider, binding = evidence if evidence is not None else (root, source, client)
    special = dividends.capture(where, days, close, stocks, events, provider, domestic_special=True)
    result = Panel(days, {k: float(v) for k, v in benchmarks["SPY"].items()}, stocks, boundaries,
                   events, foreign, special, bill=benchmarks["BIL"][day], grouped=grouped)
    result.continuing.update(leaders.capture(where, result, actions.groups, provider, binding))
    result.classifications.update(classifications)
    return result


def _actions(panel, session, key):
    records = panel.events.get((session, key), ())
    if len(records) > 1 and any(kind == "cash_dividends" for kind, _, _ in records):
        return dividends.review_group(panel, session, key)
    seen = set()
    result = []
    for kind, row, matched in records:
        if not matched or kind in seen:
            raise PlanningRefused("RC1_FORMATION_ACTION_UNRESOLVED", "Review dated action identity and terms")
        seen.add(kind)
        if kind == "cash_dividends" and (row.get("foreign") is True or row.get("special") is True):
            result.append(dividends.review(panel, session, key))
            continue
        stock = panel.stocks[key]
        code = row.get("old_cusip" if kind == "reverse_splits" else "cusip")
        listing = v3_feed.Listing(session=str(session), asset_id=stock.asset.asset_id,
                                  issuer_id=f"SID:{key}", ticker=stock.asset.ticker, cusip=code)
        evidence = v3_feed._terms(key, kind, row, session, listing, UUID(row["id"]), None)
        result.append(evidence.event)
    return result


def _market(panel, end, rows, book, *, actions=None):
    # Only the frozen comparison reader omits the current interpretation policy.
    interpret = _actions if actions is None else actions
    session = panel.days[end]
    ranked, marks = v3_warmup.ranking(rows, 299)
    quotes, signals, events = {}, {}, []
    for key in sorted({lot.security_id for lot in (*book.holdings, *book.entries)}):
        row = rows.get(key)
        opening = panel.stocks[key].opens.get(session) if row else None
        if (not row or not opening or not all(opening) or row.first >= session or key not in marks
                or not row.bars[-1] or not row.bars[-1].volume):
            raise PlanningRefused("RC1_FORMATION_MARK_REQUIRED", "Review the historical listing and prices")
        if key not in ranked:
            ranked[key] = RankedSecurity(ticker=row.ticker, issuer_id=row.issuer, raw_close=row.bars[-1].raw_close)
        rc1_prices.check_opening(*opening, row.bars[-1])
        quotes[key] = Quote(raw_open=opening[0], signal_open=opening[1])
        signals[key] = Decimal(str(marks[key]))
        events.extend(interpret(panel, session, key))
    market = wealth_v3.Market(session=session, securities=ranked, quotes=quotes, signals=signals,
                               events=tuple(events))
    return market, rc1_signals.capture(market, panel.spy, rows, marks)


def replay(panel, cash):
    """The first close forms pending admissions. The following 126 apply modeled opens."""
    calendar = closing_calendar(panel.days[-1])
    if (not cash.is_finite() or cash <= 0 or panel.days != tuple(
            calendar.sessions_window(panel.days[-1], -inputs.SESSIONS).date)
            or set(panel.spy) != set(panel.days)):
        raise inputs.invalid()
    state = checkpoint = None
    trail = []
    for end in range(299, inputs.SESSIONS):
        session = panel.days[end]
        rows = panel.histories(end)
        continued = []
        if end == 299:
            spy = {d: panel.spy[d] for d in panel.days[:300]}
            seed, _ = v3_warmup.warmup(session, spy, rows, cash, native=True)
            prior, market, measurements, peak = seed.prior, seed.market, seed.signals, cash
        else:
            market, measurements = _market(panel, end, rows, prior)
            measurements, continued = leaders.complete(panel, end, state, measurements, prior)
        current = wealth_v3.advance(prior, market)
        signals, state = rc1_signals.measure(current, market, measurements, state)
        peak = max(peak, current.nav)
        nav = float(current.nav)
        observation = sentinel_replay.Observation.from_marks(signals, nav, float(peak))
        decision = sentinel_replay.advance(calendar, checkpoint, observation)
        checkpoint, prior = decision.checkpoint, current.book
        payments = [row for sid in {event.security_id for event in market.events}
                    for kind, row, _ in panel.events[session, sid] if kind == "cash_dividends"]
        trail.append(dict(session=str(session), opening=str(decision.next_open),
                          exposure=decimal_text(decision.target), nav=decimal_text(current.nav),
                          cash=decimal_text(prior.cash), peak=decimal_text(peak),
                          holdings=len(prior.holdings), entries=len(prior.entries),
                          buys=len(current.bought), sales=len(current.sold), actions=len(market.events),
                          foreign=sum(row.get("foreign") is True for row in payments),
                          special=sum(row.get("special") is True for row in payments),
                          continued=continued, observation=observation.model_dump(mode="json"),
                          book=sha256(prior.model_dump_json().encode()).hexdigest(),
                          owned=checkpoint.owned_cap, recovering=checkpoint.recovering,
                          divergence=checkpoint.divergence))
    if not prior.initialized or not prior.formation_started or not sum(item["buys"] for item in trail):
        raise PlanningRefused("RC1_FORMATION_EMPTY", "Require simulated ownership before the decision")
    final = asdict(checkpoint)
    final["session"] = str(checkpoint.session)
    return dict(version="rc1-formation-3", capital=decimal_text(cash), trail=trail,
                book=prior.model_dump(mode="json"), controller=final,
                measurements=state.model_dump(mode="json"))
