"""Replay RC1 shadow decisions against the shared research panel, without a journal."""

from dataclasses import asdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

from stocker_batch import rc1_formation as formation
from stocker_batch import rc1_formation_leaders, rc1_signals, sentinel_replay, v3_warmup, wealth_v3
from stocker_batch.planning import PlanningRefused, closing_calendar, decimal_text


CAPITAL = Decimal("50000")
FIRST = date(2025, 2, 6)
LAST = date(2026, 12, 17)


def _validate(panel, calendar):
    days = tuple(calendar.sessions_in_range(FIRST, LAST).date)
    if panel.days != days or set(panel.spy) != set(days):
        raise ValueError("Require the complete paired XNYS calendar and benchmark")
    symbols = set()
    for key, stock in panel.stocks.items():
        if str(stock.asset.asset_id) != key or stock.asset.ticker in symbols:
            raise ValueError("Ambiguous stock identity")
        symbols.add(stock.asset.ticker)
        if len(stock.bars) != len(days) or any(
                bar and bar.session != day for day, bar in zip(days, stock.bars)):
            raise ValueError("Misaligned stock history")


def _record(panel, digest, current, market, peak, observation, decision, continued):
    book = current.book
    controller = asdict(decision.checkpoint)
    controller["session"] = str(decision.checkpoint.session)

    def ticker(key):
        return panel.stocks[key].asset.ticker

    exits = {ticker(h.security_id): h.exit_reason for h in book.holdings if h.exit_reason}
    intended = {ticker(e.security_id): decimal_text(e.intended) for e in book.entries}
    return dict(
        session=str(book.session), exposure=decimal_text(decision.target),
        holdings={ticker(h.security_id): decimal_text(h.shares) for h in book.holdings},
        entries=sorted(intended), exits=sorted(exits),
        cash=decimal_text(book.cash), nav=decimal_text(current.nav),
        details=dict(
            inputs=digest, opening=str(decision.next_open), peak=decimal_text(peak),
            book=sha256(book.model_dump_json().encode()).hexdigest(),
            rank=[ticker(key) for key in book.history[-1].order],
            intended=intended, exit_reasons=exits,
            bought=sorted(ticker(h.security_id) for h in current.bought),
            sold=sorted(ticker(h.security_id) for h in current.sold),
            actions=len(market.events), continued=continued,
            observation=observation.model_dump(mode="json"), controller=controller,
        ),
    )


def run(panel: formation.Panel, benchmark, digest: str):
    """Keep one book and controller from the first eligible close through the last."""
    # RC1 consumes the total-return SPY series in the panel. The extra benchmark
    # input serves the legacy adapter only.
    calendar = closing_calendar(LAST)
    _validate(panel, calendar)
    peak = CAPITAL
    state = checkpoint = None
    bought = False
    for end in range(299, len(panel.days)):
        session = panel.days[end]
        rows = panel.histories(end)
        if end == 299:
            spy = {d: panel.spy[d] for d in panel.days[:300]}
            seed, _ = v3_warmup.warmup(session, spy, rows, CAPITAL, native=True)
            prior, market, measurements = seed.prior, seed.market, seed.signals
            continued = []
        else:
            market, measurements = formation._market(panel, end, rows, prior)
            measurements, continued = rc1_formation_leaders.complete(panel, end, state, measurements, prior)

        current = wealth_v3.advance(prior, market)
        signals, state = rc1_signals.measure(current, market, measurements, state)
        peak = max(peak, current.nav)
        observation = sentinel_replay.Observation.from_marks(signals, float(current.nav), float(peak))
        decision = sentinel_replay.advance(calendar, checkpoint, observation)
        checkpoint, prior = decision.checkpoint, current.book
        bought = bought or bool(current.bought)
        if end == 425 and not (prior.initialized and prior.formation_started and bought):
            raise PlanningRefused("RC1_FORMATION_EMPTY", "Require ownership before the October decision")
        yield _record(panel, digest, current, market, peak, observation, decision, continued)
