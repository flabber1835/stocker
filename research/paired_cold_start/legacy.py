"""Feed legacy-paper-v1 (1b965da16) an in-memory research snapshot."""

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite

from sentinel.core.formation import Formation, FormationPlan
from sentinel.core.formation_inputs import _benchmark_fields
from sentinel.core.history import FormationWindowProof
from sentinel.core.input_domains import _vendor
from sentinel.core.kernel import advance_session
from sentinel.core.loader import CorpusWindow
from sentinel.core.session import PublishedSession
from sentinel.core.window_material import Signal, WindowFeatures, protected
from sentinel.feed import calendar
from sentinel.feed.rolling_contract import CanonicalBar, CanonicalBenchmark, digest as fingerprint
from sentinel.strategy import production_strategy
from stock_strategy_shared.wealth_core.feed import SecurityMeta, SecuritySeries, VendorBar
from stock_strategy_shared.wealth_core.window_signals import feature
from stocker_batch import rc1_formation, rc1_history, rc1_prices


def _metadata(panel):
    meta = {}
    symbols = set()
    for sid, stock in sorted(panel.stocks.items()):
        ticker = stock.asset.ticker
        if sid != str(stock.asset.asset_id) or ticker in symbols:
            raise ValueError("Ambiguous stock identity")
        if (len(stock.bars) != len(panel.days) or any(
                bar and bar.session != day for bar, day in zip(stock.bars, panel.days))):
            raise ValueError("Misaligned stock history")
        symbols.add(ticker)
        meta[sid] = SecurityMeta(sid, ticker, category="RC1 Common Stock Candidate",
                                 permaticker=sid, first_session=str(stock.first))
    return meta


def _benchmarks(panel, benchmark):
    result = []
    bil = benchmark["BIL"]
    for day in panel.days:
        spy = float(benchmark["SPY"]["all"][day]["c"])
        if panel.spy[day] != spy:
            raise ValueError(f"Mismatched SPY series on {day}")
        result.append(CanonicalBenchmark(
            session=day, spy_total_return=spy,
            bil_open_signal=float(bil["split"][day]["o"]),
            bil_close_signal=float(bil["split"][day]["c"]),
            bil_close_adjusted=float(bil["all"][day]["c"]),
            bil_close_unadjusted=float(bil["raw"][day]["c"])))
    return result


class _Prices:
    def __init__(self, panel):
        self.panel = panel
        self.splits = {(ticker, event.session): float(event.ratio)
                       for ticker, events in panel.boundaries.items()
                       for event in events if event.ratio is not None}
        self.dividends = {}

    def bar(self, sid, bar):
        stock = self.panel.stocks[sid]
        ticker = stock.asset.ticker
        opening = stock.opens.get(bar.session)
        if not opening or not opening[0]:
            raise ValueError(f"Missing raw opening price for {sid} on {bar.session}")
        return CanonicalBar(
            security_id=sid, session=bar.session, ticker=ticker,
            close_signal=bar.signal_close, close_unadjusted=float(bar.raw_close),
            open_unadjusted=float(opening[0]), volume=bar.volume,
            split_ratio=self.splits.get((ticker, bar.session), 1.),
            dividend_per_share=self.dividends.get((sid, bar.session), 0.))

    def check_actions(self, day, sid, row):
        stock = self.panel.stocks[sid]
        opening = stock.opens.get(day)
        if (not row or row.first >= day or not row.bars[-1] or not row.bars[-1].volume
                or not opening or not all(opening)):
            raise ValueError(f"Missing required market evidence for {sid} on {day}")
        rc1_prices.check_opening(*opening, row.bars[-1])
        # Validate only financial events affecting this book's own positions
        # and queued orders. No decisions or state are taken from RC1.
        actions = rc1_formation._actions(self.panel, day, sid)
        split = 1.
        for action in actions:
            if action.kind == "dividend":
                self.dividends[sid, day] = float(action.per_share)
            elif action.kind == "split":
                split *= float(action.ratio)
            else:
                raise ValueError(f"Unsupported action for {sid} on {day}")
        if split != self.splits.get((stock.asset.ticker, day), 1.):
            raise ValueError(f"Split evidence disagrees for {sid} on {day}")
        return len(actions)


class _Warmup(Mapping):
    """Stream the first 299 daily batches to keep only one copy of the panel."""

    def __init__(self, prices, axis, meta):
        self.prices = prices
        self.indices = {s: i for i, s in enumerate(axis[:299])}
        self.meta = meta

    def __len__(self):
        return len(self.indices)

    def __iter__(self):
        return iter(self.indices)

    def __getitem__(self, day):
        index = self.indices[day]
        stocks = self.prices.panel.stocks
        return [_vendor(self.prices.bar(sid, bar)) for sid in self.meta
                if (bar := stocks[sid].bars[index]) and bar.signal_close
                and bar.session >= stocks[sid].first]


def _signal(meta, history, day):
    # Same relative coordinates and tail lengths as FormationFeatures.load.
    tail = [(i, bar) for i, bar in enumerate(history[-127:], 173) if bar]
    series = SecuritySeries(
        meta.security_id, meta.ticker, f"SID:{meta.security_id}",
        session_indices=[i for i, bar in tail],
        signal_closes=[bar.signal_close for i, bar in tail],
        raw_closes=[float(bar.raw_close) for i, bar in tail[-20:]],
        volumes=[bar.volume for i, bar in tail[-20:]])
    return Signal.from_feature(feature(series, meta, index=299, session=day))


def _continuing(panel, index, sid, previous):
    day = panel.days[index]
    before, today = panel.stocks[sid].bars[index-1:index+1]
    if (not panel.continuing.get((day, sid)) or not before or not today
            or not before.volume or not today.volume or not today.signal_close
            or before.signal_close != previous):
        raise ValueError(f"Unproven continuing leader {sid} on {day}")
    factor = (today.signal_close / float(today.raw_close)) / (before.signal_close / float(before.raw_close))
    if not isfinite(factor) or abs(factor - 1) > rc1_history.TOLERANCE:
        raise ValueError(f"Unproven leader price basis {sid} on {day}")
    return today


def _publish(prices, benchmarks, axis, meta, digest, index, prior):
    panel = prices.panel
    day = panel.days[index]
    rows = panel.histories(index)
    occupied = {e["security_id"] for e in prior.wealth_core["episodes"].values()}
    occupied.update(item["security_id"] for item in prior.pending)
    count = sum(prices.check_actions(day, sid, rows.get(sid)) for sid in sorted(occupied))
    leaders = prior.median5["selected_closes"]
    live = protected(prior)
    anchors, histories = {}, {}
    bars, signals, continued = [], [], []
    for sid, info in meta.items():
        row = rows.get(sid)
        history = row.bars if row else ()
        if sid in live:
            anchor = prior.feed["series"][sid]["signal_basis_anchor"]
            if not anchor or not axis[index-299] <= anchor[0] < axis[index]:
                raise ValueError(f"Missing legacy anchor for {sid} on {day}")
            original = panel.stocks[sid].bars[axis.index(anchor[0])]
            if not original or not original.signal_close:
                raise ValueError(f"Missing legacy anchor quote for {sid} on {day}")
            anchors[sid] = VendorBar(anchor[0], sid, info.ticker, float(original.raw_close),
                                     None, None, signal_close=original.signal_close)
            histories[sid] = tuple(prices.bar(sid, b) for b in history[-261:-1] if b)
        if not history or not history[-1]:
            if sid not in leaders:
                continue
            # A proven unheld continuation can contribute a close to the
            # previous leadership basket, but cannot re-enter the ranking.
            current = _continuing(panel, index, sid, leaders[sid])
            history = (None,) * 299 + (current,)
            continued.append(dict(security=sid, action=panel.continuing[day, sid],
                                  signal=current.signal_close))
        bars.append(_vendor(prices.bar(sid, history[-1])))
        signals.append(_signal(info, history, axis[index]))
    snapshot = WindowFeatures(
        snapshot_sha256=digest, prior_state_sha256=prior.state_hash, publication_version=1,
        sessions=tuple(axis[index-299:index+1]), signals=tuple(signals), histories=histories)
    proof = None
    if prior.last_processed_session:
        proof = FormationWindowProof(
            prior_version=prior.data_version, publication_version=1,
            prior_session=prior.last_processed_session, session=axis[index],
            prior_state_sha256=prior.state_hash, snapshot_sha256=digest,
            features_sha256=snapshot.sha256,
            protected_economics_sha256=fingerprint({"immutable_snapshot": digest}),
        ).model_dump(by_alias=True)
    published = PublishedSession(
        session=axis[index], data_version=1, bars=tuple(bars), meta=meta,
        sectors=dict.fromkeys(meta), **_benchmark_fields(benchmarks[index-253:index+1]),
        signal_basis_anchors=anchors, history_proof=proof,
        window_features=snapshot.model_dump(mode="json", by_alias=True))
    return published, count, continued


def _number(value):
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError("Nonfinite legacy result")
    return format(n, "f")


def _record(state, meta, digest, count, continued):
    day = state.last_processed_session
    book = state.wealth_core
    holdings = {meta[e["security_id"]].ticker: _number(e["current_shares"])
                for e in book["episodes"].values()}
    if len(holdings) != len(book["episodes"]):
        raise ValueError(f"Duplicate legacy position on {day}")
    entries = {meta[p["security_id"]].ticker: _number(p["intended_dollars"]) for p in state.pending
               if p["operation"] == "OPEN_SLOT_POSITION"}
    exits = {meta[p["security_id"]].ticker: p["reason"] for p in state.pending
             if p["operation"] == "CLOSE_POSITION"}
    if len(entries) + len(exits) != len(state.pending):
        raise ValueError(f"Unrecognized legacy intent on {day}")
    events = [e for e in state.ledger["events"] if e["session"] == day]
    evidence = state.last_evidence
    if evidence["wealth_core"].get("blocked"):
        raise ValueError(f"Blocked legacy decision on {day}")
    return dict(
        session=day, exposure=_number(state.last_decision["target_core_exposure"]),
        holdings=holdings, entries=sorted(entries), exits=sorted(exits),
        cash=_number(book["cash"]), nav=_number(state.shadow_nav_history[-1]),
        details=dict(
            inputs=digest, book=state.state_hash, intended=entries, exit_reasons=exits,
            rank=[meta[sid].ticker for sid in book["median5"]["rank_history"][-1]],
            bought=sorted(e["ticker"] for e in events if e["event_type"] == "BUY"),
            sold=sorted(e["ticker"] for e in events if e["event_type"] == "SELL"),
            actions=count, continued=continued,
            observation={**evidence["observation"], **evidence["recent_leadership"]},
            controller=dict(owned=state.owned_impairment["active"],
                            divergence=state.median5["latched"], recovering=state.median5["episode"])))


def run(panel: rc1_formation.Panel, benchmark, digest: str):
    """Run the legacy feature warm-up, 126-session formation and 44 further closes."""
    axis = list(map(str, panel.days))
    if axis != calendar.previous_sessions("2026-12-17", 469):
        raise ValueError("Require the complete paired XNYS calendar")
    controller, strategy = production_strategy()
    plan = FormationPlan(
        end=axis[424], capital="50000", warmup_sessions=299, strategy=strategy,
        source_sha256=digest, metadata_policy="CURRENT_INFORMATION_INITIALIZATION_V1")
    meta = _metadata(panel)
    benchmarks = _benchmarks(panel, benchmark)
    prices = _Prices(panel)
    window = CorpusWindow(axis[:299], _Warmup(prices, axis, meta), meta)
    window.median5_spy_closes = {str(b.session): b.spy_total_return for b in benchmarks[:299]}
    window.median5_terminals = {}
    formation = Formation(plan, window, data_version=1)
    state = formation.state
    for i in range(299, len(axis)):
        published, count, continued = _publish(prices, benchmarks, axis, meta, digest, i, state)
        if i < 425:
            state = formation.advance(published)
        else:
            state = advance_session(state, published, controller_config=controller, strategy_identity=strategy)
        yield _record(state, meta, digest, count, continued)
