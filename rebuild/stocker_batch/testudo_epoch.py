"""Qualify a separately adopted reconstruction without minting a trading approval."""

from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from math import isclose, isfinite
from uuid import UUID

from . import rc1_panel, testudo, testudo_band, testudo_batch, testudo_collection as source, testudo_daily as daily
from .json_fields import unique_keys
from . import v3_warmup
from .planning import closing_calendar
from .postgres import canonical_json
from .ranking import durable_leadership

# The 2026-12-24 research receipt inherited SEC filing dates compared as text.
_RETIRED_2016_RECEIPT = "89c32e17d0ad3f9599a523e2f20625ad25e6e106580d1fa6b7365fdd55d95b0d"


def _require(ok):
    if not ok:
        raise ValueError("Testudo epoch evidence mismatch")


def _same(left, right):
    return isclose(float(left), float(right), rel_tol=1e-12)


def _rankings(state, observation, history, items, count):
    series = {}
    for sid, link in items.items():
        row = history.series[link.asset.asset_id]
        series[sid] = v3_warmup.History(link.asset.ticker, link.issuer_id, "RC1 Common Stock Candidate",
                                        row.valid_from, row.bars)
    axis = v3_warmup.validate_panel(state.signals.session, series)
    retained, prices = v3_warmup.ranking(series, len(axis) - 1)
    _require(len(retained) == count)
    original = {k: v for k, v in observation.market.securities.items() if v.signals}
    for ranking, marks in ((original, observation.window.prices), (retained, prices)):
        _require(ranking.keys() <= marks.keys()
                 and durable_leadership(ranking) == state.portfolio.book.history[-1].order
                 and v3_warmup.follow(None, ranking, marks).prices.keys() == state.signals.prices.keys())


def _owned(window, row, link):
    track = window.owned.get(link.security_id)
    start = window.dates[0]
    _require(track and track.issuer == link.issuer_id and track.ticker == link.asset.ticker
             and max(track.first, start) == max(row.valid_from, start))
    for d, value, bar in zip(window.dates, track.closes, row.bars[-len(window.dates):], strict=True):
        if d >= track.first:
            marked = bar.signal_close if bar else None
            _require((marked is None and value is None) or (marked is not None and value is not None
                     and _same(Decimal(str(marked)) * link.signal_scale, value)))


def _match(state, observation, history, links, count):
    market, window = observation.market, observation.window
    book = state.portfolio.book
    day = book.session
    axis = tuple(closing_calendar(day).sessions_window(day, -300).date)
    _require(market.session == day and market.miss is None and history.catalog is None
             and len(axis) == 300 and sorted(history.spy) == list(axis)
             and all(isfinite(x) and x > 0 for x in history.spy.values())
             and window.session == day and tuple(window.dates) == axis[-254:]
             and all(_same(history.spy[d], level) for d, level in zip(window.dates, window.spy, strict=True))
             and len({row.permanent_id or k for k, row in history.series.items()}) == len(history.series)
             and links.keys() == history.series.keys() and not book.pending)
    items = {}
    for key, link in links.items():
        row = history.series[key]
        _require(key.int and key == link.asset.asset_id and row.asset == link.asset
                 and row.valid_from <= day == row.valid_through and link.security_id not in items)
        items[link.security_id] = link

    def mark(sid):
        link = items[sid]
        bar = history.series[link.asset.asset_id].bars[-1]
        _require(bar and bar.session == day and bar.volume and bar.signal_close and link.previous_signal
                 and _same(Decimal(str(bar.signal_close)) * link.signal_scale, link.previous_signal))
        row = market.securities[sid]
        _require(row.issuer_id == link.issuer_id and row.ticker == link.asset.ticker
                 and bar.raw_close == row.raw_close and _same(window.prices[sid], link.previous_signal))
        return link, bar

    _rankings(state, observation, history, items, count)
    for sid, value in state.signals.prices.items():
        link, _ = mark(sid)
        _require(_same(link.previous_signal, value) and _same(window.prices[sid], value))
    with localcontext() as ctx:
        ctx.prec = 64
        nav = book.cash + sum(c.amount for c in book.claims)
        for lot in (*book.holdings, *book.entries):
            sid = lot.security_id
            link, bar = mark(sid)
            _require(lot.issuer_id == link.issuer_id)
            if lot in book.holdings:
                _owned(window, history.series[link.asset.asset_id], link)
                nav += lot.shares * bar.raw_close
        _require(float(nav) == state.signals.navs[-1])
        _require(testudo_band.propose(book, market.securities, nav, state.portfolio.elapsed) == state.portfolio.band)


def qualify(baseline: bytes, comparison: bytes, checkpoint: bytes, tape: bytes,
            history: rc1_panel.History, links: dict[UUID, source.Link], *,
            adopted: str, compared: str, market_pin: str) -> bytes:
    """Return a reproducible candidate record for an isolated shadow only."""
    _require(sha256(baseline).hexdigest() == adopted and sha256(comparison).hexdigest() == compared
             and sha256(tape).hexdigest() == market_pin)
    if adopted == _RETIRED_2016_RECEIPT:
        raise ValueError("Testudo baseline retired due to misordered SEC filing dates")
    for data in (checkpoint, tape):
        json.loads(data, object_pairs_hook=unique_keys)
    base = json.loads(baseline, object_pairs_hook=unique_keys)
    review = json.loads(comparison, object_pairs_hook=unique_keys)
    state = daily.Snapshot.model_validate_json(checkpoint)
    book = state.portfolio.book
    day, opening = book.session, state.decision.next_open
    strategy, checks, result, past = (base[k] for k in ("strategy", "checks", "result", "history"))
    _require(base["schema"] == "testudo-research-baseline/1" and base["scope"] == "offline research"
             and all(base[k] is False for k in ("authorizes_trading", "certified_for_trading", "broker_state_imported"))
             and past["provider_history_verified"] is False and past["classification"] == "reconstructed"
             and past["originals_unchanged"] is True and past["scenario"] == "prior_wide")
    _require(strategy["profile"] == state.portfolio.profile and strategy["origin"] == str(testudo.ORIGIN)
             and strategy["initial_usd"] == str(testudo.CASH) and strategy["rebalance_drift"] == "0.075"
             and strategy["controller"] == "original Sentinel" and strategy["shared_stops"] == "selective volatility-adjusted"
             and book.initialized and state.portfolio.elapsed >= 126)
    cal = closing_calendar(day)
    last = date.fromisoformat(past["archive_eligibility_through"])
    start = cal.next_session(last).date()
    _require(testudo.ORIGIN <= last < day and str(start) == past["reconstruction_start"]
             and checks["sessions"] == state.decision.checkpoint.closes
             and checks["reconstructed_signals"] == len(cal.sessions_in_range(start, day))
             and checks["target_differences_vs_adopted_scenario"] == 0)
    digest = sha256(checkpoint).hexdigest()
    _require(review["baseline"] == adopted and review["expected_sha256"] == digest
             and review["trading"] is False and review["orders"] == 0
             and review["history_sha256"] == testudo_batch.history_digest(history)
             and review["links_sha256"] == source.link_digest(links)
             and all(review[k] is True for k in ("equal_cash", "equal_positions", "equal_nav",
                                                 "equal_decision", "same_leaders", "history_matches"))
             and review["epoch"] == strategy["origin"] and review["session"] == result["close"] == str(day)
             and review["next"] == str(opening) and result["stock_positions"] == review["held"] == len(book.holdings)
             and Decimal(review["decision"]) == state.decision.target == Decimal(result["next_stock_target"]))
    observation = daily.Tape.model_validate_json(tape)
    _require(all(type(review[n]) is int and review[n] >= len(state.signals.prices)
                 for n in ("original_ranking", "new_ranking"))
             and review["original_ranking"] == len(observation.market.securities))
    _match(state, observation, history, links, review["new_ranking"])
    return canonical_json(dict(schema="testudo-candidate/1", session=str(day), next_open=str(opening),
                               reconstructed_since=str(start), baseline=adopted, comparison=compared,
                               original_ranking=review["original_ranking"], retained_ranking=review["new_ranking"],
                               market=market_pin, snapshot=digest, trading_authorized=False))
