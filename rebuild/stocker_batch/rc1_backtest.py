"""Consecutive historical strategy decisions over a verified panel. No account input."""

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

from pydantic import TypeAdapter

from . import rc1_event_history, rc1_formation_inputs as inputs, rc1_formation_leaders as leaders
from . import rc1_signals, sentinel_replay, v3_warmup, wealth_v3
from .planning import closing_calendar


@dataclass(frozen=True)
class Close:
    index: int
    prior: wealth_v3.Book
    market: wealth_v3.Market
    current: wealth_v3.Day
    measurements: rc1_signals.Start | rc1_signals.Window
    state: rc1_signals.State
    peak: Decimal
    observation: sentinel_replay.Observation
    decision: sentinel_replay.Decision
    continued: list[dict]


def _validate(panel, cash):
    days = panel.days
    if len(days) < 300 or not isinstance(cash, Decimal) or not cash.is_finite() or cash <= 0:
        raise inputs.invalid()
    calendar = closing_calendar(days[-1])
    if (tuple(calendar.sessions_in_range(days[0], days[-1]).date) != days
            or set(panel.spy) != set(days)):
        raise inputs.invalid()
    symbols = set()
    for key, stock in panel.stocks.items():
        if (not stock.asset.asset_id.int or str(stock.asset.asset_id) != key or stock.asset.ticker in symbols
                or len(stock.bars) != len(days)
                or any(bar and bar.session != day for day, bar in zip(days, stock.bars))):
            raise inputs.invalid()
        symbols.add(stock.asset.ticker)
    if any(day not in panel.spy or key not in panel.stocks for day, key in panel.events):
        raise inputs.invalid()
    return calendar


def sessions(panel, cash: Decimal, *, plan=None, histories=None, restart=False) -> Iterator[Close]:
    """Drain to completion. Optional study evidence has already been verified for this panel."""
    calendar = _validate(panel, cash)

    def market(panel, end, rows, book, state):
        return rc1_event_history.market(panel, end, rows, book, state, plan, histories=histories)

    yield from _walk(panel, cash, calendar, market, restart=restart)


def origin_reader(panel, rows, continued):
    # A screen can only discard a prefix. A row still covering the first
    # observation cannot have lost any of its history to a later break.
    affected = [key for key, row in rows.items()
                if row.first > panel.days[259] and panel.stocks[key].first <= panel.days[259]]

    def rank_at(end, previous):
        dated = rows
        if affected and end < 299:
            dated = rows | panel.histories(end, keys=affected)
        ranked, prices = v3_warmup.ranking(dated, end)
        if previous:
            rc1_event_history.check_interval(panel, end, previous.prices)
            leaders.require_trades(dated, end, panel.days[end], previous.prices, prices)
            if not previous.prices.keys() <= prices.keys():
                prices, used = leaders.complete_prices(panel, end, previous.prices, prices, set())
                continued.extend(dict(item, session=str(panel.days[end])) for item in used)
        return ranked, prices

    return rank_at


def _walk(panel, cash, calendar, market_reader, *, restart=False, legacy_origin=False, testudo_mode=False):
    """Only the verifier of existing formation reports supplies the previous market reader."""
    codec = TypeAdapter(sentinel_replay.Checkpoint) if restart else None
    peak = cash
    state = checkpoint = None
    if testudo_mode:
        from . import testudo
    for end in range(299, len(panel.days)):
        session = panel.days[end]
        rows = panel.histories(end)
        continued = []
        if end == 299:
            spy = {d: panel.spy[d] for d in panel.days[:300]}
            reader = None if legacy_origin else origin_reader(panel, rows, continued)
            seed, _ = v3_warmup.warmup(session, spy, rows, cash, native=True, rank_at=reader)
            prior, market, measurements = seed.prior, seed.market, seed.signals
            if testudo_mode:
                portfolio = testudo.Portfolio.seed(prior)
        else:
            if restart:
                restored = (wealth_v3.Book.model_validate_json(prior.model_dump_json()),
                            rc1_signals.State.model_validate_json(state.model_dump_json()),
                            codec.validate_json(codec.dump_json(checkpoint)), Decimal(str(peak)))
                if restored != (prior, state, checkpoint, peak):
                    raise inputs.invalid()
                prior, state, checkpoint, peak = restored
            market, measurements = market_reader(panel, end, rows, prior, state)
            measurements, continued = leaders.complete(panel, end, state, measurements, prior)
        if testudo_mode:
            if restart:
                saved = testudo.Portfolio.model_validate_json(portfolio.model_dump_json())
                if saved != portfolio:
                    raise inputs.invalid()
                portfolio = saved
            if portfolio.book != prior:
                raise inputs.invalid()
            result = testudo.advance(portfolio, market, testudo.tracks(measurements))
            current, portfolio = result.day, result.portfolio
        else:
            current = wealth_v3.advance(prior, market)
        signals, state = rc1_signals.measure(current, market, measurements, state)
        peak = max(peak, current.nav)
        observation = sentinel_replay.Observation.from_marks(signals, float(current.nav), float(peak))
        decision = sentinel_replay.advance(calendar, checkpoint, observation)
        close = Close(end, prior, market, current, measurements, state, peak, observation, decision, continued)
        yield testudo.Frame(close, portfolio, result.hits) if testudo_mode else close
        checkpoint, prior = decision.checkpoint, current.book
