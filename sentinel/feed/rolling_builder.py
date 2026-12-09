"""Canonical normalization into immutable private candidates. No provider I/O."""
from __future__ import annotations
from sentinel import archive_identifiers

import hashlib
from contextlib import closing
from itertools import islice

from sentinel.feed import (
    action_quarantine, actions_map, calendar, coherence, domains, progress, rolling_jobs as jobs, rolling_store,
    source_aliases, symbol_identity,
)
from sentinel.feed.rolling_contract import CanonicalBar, CanonicalBenchmark, RestartRequirement, digest
from sentinel.feed.source_authority import SeedCoverageAccumulator, SeedListingProjection
from sentinel.feed.canonical_transforms import benchmarks, alpaca_bar, source_bar

NORMALIZATION_VERSION = archive_identifiers.FEED['ROLLING_COMPARISON']
CHUNK = "rolling-window"
# SFP transports this vendor field; it remains forbidden for SEP equity signals.
# Reuse the feed's column spelling without depending on the controller's sensor.
_SFP_TOTAL_RETURN_COLUMN = domains.SEP_FORBIDDEN_COLUMNS[0]


def _rows(conn, lease, *, tickers=None, verifier=None):
    from sentinel.feed.acquisition_parts import price_rows
    return price_rows(conn, lease.job_id, tickers=tickers, verifier=verifier)


def _coverage(identity, source_digest):
    projection = SeedListingProjection((*identity.rows, *identity.alias_rows),
                                       source_digest=identity.digest(source_digest))
    return SeedCoverageAccumulator(projection, identity.resolver().resolve)


def _populate(conn, lease, coverage, *, pulse, subphase, tickers=None, verifier=None):
    counts = {}
    with progress.phase("rolling_identity", subphase=subphase, job_id=lease.job_id) as counter, \
            closing(_rows(conn, lease, tickers=tickers, verifier=verifier)) as rows:
        for index, row in enumerate(rows, 1):
            counter[0] = index
            resolved = coverage.add(row)
            day = row["date"]
            counts[day] = counts.get(day, coherence.SeedSessionCounts()).add(row, resolved=resolved)
            if index % 5000 == 0:
                pulse()
                progress.emit("rolling_identity", "working", subphase=subphase,
                              rows=index, job_id=lease.job_id)
    return counts


def build(conn, lease, request, source):
    if getattr(source, "provider", None) == "ALPACA_OPENFIGI":
        return build_alpaca(conn, lease, request, source)
    from sentinel.feed import source_corrections
    with source_corrections.using(source.corrections):
        return _build(conn, lease, request, source)


def _build(conn, lease, request, source):
    """Caller holds common writer/backup authority and owns one transaction."""
    pulse = lambda: jobs.heartbeat(conn, lease, lease_seconds=600)
    from sentinel.strategy import production_strategy
    from sentinel.core import window_policy
    _, strategy = production_strategy()
    current_window = window_policy.enabled(strategy) and request.strategy_sha256 == digest(strategy)
    native = digest(source.tickers)
    identity = symbol_identity.SymbolProjection(source.tickers, source.actions,
                                                 through=str(request.window.end))
    symbols = source_aliases.discovery_symbols(identity)
    if symbols:
        with closing(_coverage(identity, native)) as discovery:
            _populate(conn, lease, discovery, pulse=pulse, subphase="alias_discovery",
                      tickers=symbols)
            aliases = source_aliases.discover(discovery, identity)
    else:
        aliases = source_aliases.evidence()
        progress.emit("rolling_identity", "completed", subphase="alias_discovery",
                      reason="NO_INFERRED_ALIASES", rows=0, job_id=lease.job_id)
    source_aliases.apply(identity, aliases)
    source_aliases.require_current(identity, aliases)
    lo, hi = calendar.action_date_window(request.window.start, request.window.end)
    actions = [row for row in source.actions if lo <= row["date"] <= hi]
    sessions = [str(day) for day in request.window.sessions]
    if current_window:
        quarantine = action_quarantine.classify(
            identity, actions, sessions,
            prior=action_quarantine.prior_ids(conn, request.expected_publication_version))
        economic_actions = action_quarantine.safe_actions(actions, identity, quarantine, sessions)
    else:
        quarantine = []
        economic_actions = actions
    splits, ambiguous = actions_map.split_rows_from_actions(economic_actions, sessions)
    if ambiguous or actions_map.unusable_dividend_rows(economic_actions):
        raise ValueError("ambiguous split or unusable dividend source evidence")
    dividends = actions_map.dividends_from_actions(economic_actions, sessions)
    bounds = {"date_from": str(request.window.start), "date_to": str(request.window.end)}
    with closing(_coverage(identity, native)) as coverage:
        from sentinel.feed.acquisition_parts import PricePartVerifier
        manifests = getattr(source, "price_manifests", None)
        verifier = PricePartVerifier(manifests) if manifests is not None and manifests else None
        counts = _populate(conn, lease, coverage, pulse=pulse,
                           subphase="independent_coverage", verifier=verifier)
        coverage_proof = coverage.require_complete(**bounds, current_window=current_window)
        coherence.assert_seed_history(counts, **bounds)
        reference = rolling_store.put_evidence(conn, source.reference_payload())
        source_sha = rolling_store.put_evidence(conn, source.source_payload())
        candidate = rolling_store.begin(
            conn, window=request.window, reference_sha256=reference,
            source_evidence_sha256=source_sha,
            expected_publication_version=request.expected_publication_version,
            dependencies_sha256=request.dependencies_sha256)
        jobs.advance(conn, lease, "STAGING", candidate_id=candidate)
        report = domains.NormalisationReport()
        no_events, no_event_hash = 0, hashlib.sha256()
        with progress.phase("rolling_normalization", job_id=lease.job_id) as counter, \
                closing(_rows(conn, lease)) as rows:
            normalized = domains.normalise_sep_rows(
                rows, resolve_identity=identity.resolver().resolve, dividends=dividends,
                authoritative_splits=splits, report=report)
            while batch := list(islice(normalized, rolling_store.BATCH_SIZE)):
                bars = [source_bar(item) for item in batch]
                rolling_store.write_bars(conn, candidate, bars)
                for key in sorted(report.split_no_event_evidence):
                    rolling_store._fold(no_event_hash, key)
                no_events += len(report.split_no_event_evidence)
                report.split_no_event_evidence.clear()
                jobs.progress(conn, lease, rows=report.bars, bytes_=0)
                pulse()
                counter[0] = report.bars
                progress.emit("rolling_normalization", "working", rows=report.bars, job_id=lease.job_id)
        if (report.dropped_no_raw_close or actions_map.split_disagreements(report, splits)
                or any(item["disposition"] == actions_map.SPLIT_UNRESOLVED
                       for item in report.split_dispositions.values())):
            raise ValueError("normalization has missing raw prices or unresolved split evidence")
        rolling_store.write_benchmarks(conn, candidate, benchmarks(request.window, source.sfp))
        jobs.advance(conn, lease, "VALIDATING")
        with progress.phase("rolling_seal", job_id=lease.job_id) as counter, \
                closing(coverage.observed_keys()) as expected_keys:
            manifest = rolling_store.seal(
                conn, candidate, expected_keys=expected_keys,
                normalization_version=window_policy.NORMALIZATION if current_window else NORMALIZATION_VERSION,
                requirements=RestartRequirement())
            counter[0] = manifest.bar_count
        validation = rolling_store.put_evidence(conn, {
            "schema": "sentinel.rolling-comparison-validation/1", "scope": "COMPARISON_ONLY",
            "snapshot_id": manifest.snapshot_id, "request_sha256": request.request_sha256,
            "coverage": coverage_proof, "alias_rejections": aliases,
            "action_quarantine": quarantine,
            "rows": report.rows, "bars": report.bars,
            "dropped_no_identity": report.dropped_no_identity,
            "rejections": report.rejections, "rejections_truncated": report.rejections_truncated,
            "split_dispositions": [{"ticker": k[0], "session": k[1], **v}
                                   for k, v in sorted(report.split_dispositions.items())],
            "ordinary_no_split_count": no_events,
            "ordinary_no_split_sha256": no_event_hash.hexdigest(),
        })
        with conn.cursor() as cur:
            cur.execute("INSERT INTO sentinel_snapshot_validations VALUES (%s,%s)",
                        (candidate, validation))
        jobs.advance(conn, lease, "READY")
        return candidate


ALPACA_NORMALIZATION_HISTORICAL = (
    "sentinel.alpaca-openfigi-dividend-current-window/2",
    "sentinel.alpaca-openfigi-dividend-current-window/3",
)
ALPACA_NORMALIZATION = "sentinel.alpaca-openfigi-dividend-current-window/4"
ALPACA_EXPECTED_KEYS_DDL = (
    'CREATE TEMP TABLE alpaca_expected_keys(session date,'
    'security_id text COLLATE "C",PRIMARY KEY(session,security_id)) ON COMMIT DROP'
)
MIN_ADMITTED_COMMON_STOCKS = 500
MIN_ALPACA_ADMITTED_PERCENT = 95


def require_alpaca_population(*, selected: int, admitted: int,
                             deliberate_exclusions: int = 0) -> None:
    if not 0 <= deliberate_exclusions <= selected - admitted:
        raise ValueError('Alpaca population exclusion accounting is invalid')
    if admitted < MIN_ADMITTED_COMMON_STOCKS:
        raise ValueError("Alpaca/OpenFIGI admitted common-stock population is below "
                         + str(MIN_ADMITTED_COMMON_STOCKS))
    if admitted * 100 < (selected - deliberate_exclusions) * MIN_ALPACA_ADMITTED_PERCENT:
        raise ValueError("Alpaca/OpenFIGI admitted common-stock population is below "
                         + str(MIN_ALPACA_ADMITTED_PERCENT) + "% of selected candidates")


def _alpaca_rows(conn, lease, *, verifier=None):
    """Read one session at a time in the original global bytewise key order."""
    yield from bound_price_rows(conn, lease.job_id, verifier=verifier)


def bound_price_rows(conn, job_id, *, verifier=None):
    import heapq
    import json
    from sentinel.feed import compact_prices
    from sentinel.feed.acquisition_parts import PartCorrupt

    bindings_sql = ("SELECT b.part_id,COALESCE(l.payload_part_id,b.part_id),a.manifest->>'schema',b.component "
        "FROM sentinel_acquisition_bindings b LEFT JOIN sentinel_acquisition_price_links l USING(part_id) "
        "LEFT JOIN sentinel_acquisition_parts a ON a.part_id=b.part_id "
        "WHERE b.job_id=%s AND b.component LIKE 'SEP.%%' ORDER BY b.component")
    bindings = conn.execute(bindings_sql, (job_id,)).fetchall()
    legacy = [(bound, payload) for bound, payload, schema, _ in bindings if schema != compact_prices.SCHEMA]

    def packed_rows():
        for bound, payload, schema, component in bindings:
            if schema != compact_prices.SCHEMA:
                continue
            part = conn.execute("SELECT manifest,canonical_reference FROM sentinel_acquisition_parts "
                                "WHERE part_id=%s", (bound,)).fetchone()
            if part is None or bound != payload or part[0].get('component') != component:
                raise PartCorrupt("compact acquisition binding changed")
            manifest, encoded = part
            data = compact_prices.document(bound, manifest, encoded)
            yield from compact_prices.rows(bound, manifest, data)

    previous = None
    with closing(_legacy_alpaca_rows(conn, legacy)) as old, closing(packed_rows()) as new:
        for part_id, session, ticker, encoded in heapq.merge(old, new, key=lambda row: (row[1], row[2])):
            row = verifier.add(part_id, encoded, session, ticker) if verifier else json.loads(encoded)
            key = (row["date"], row["ticker"])
            if (previous is not None and key <= previous) or key != (str(session), ticker):
                raise PartCorrupt("Alpaca retained price key is duplicate or corrupt")
            previous = key
            yield row
    if conn.execute(bindings_sql, (job_id,)).fetchall() != bindings:
        raise PartCorrupt("Alpaca retained price bindings changed during traversal")
    if verifier:
        verifier.finish()


def _legacy_alpaca_rows(conn, bindings):
    from sentinel.feed import store

    if not bindings:
        return
    base_ids = [bound for bound, _ in bindings]
    payload_ids = [payload for _, payload in bindings]
    next_session_sql = ("SELECT min(next.session) FROM unnest(%s::text[]) AS refs(part_id) "
        "CROSS JOIN LATERAL (SELECT p.session FROM sentinel_acquisition_prices p "
        "WHERE p.part_id=refs.part_id {after} ORDER BY p.session LIMIT 1) next")
    query = ("SELECT refs.bound,p.session,p.ticker,p.payload "
        "FROM unnest(%s::text[],%s::text[]) AS refs(bound,payload) "
        "JOIN sentinel_acquisition_prices p ON p.part_id=refs.payload WHERE p.session=%s "
        'ORDER BY p.ticker COLLATE "C"')
    day = conn.execute(next_session_sql.format(after=""), (payload_ids,)).fetchone()[0]
    while day is not None:
        with store.streaming_cursor(conn, query, (base_ids, payload_ids, day), batch=5000) as cur:
            yield from cur
        day = conn.execute(next_session_sql.format(after="AND p.session>%s"), (payload_ids, day)).fetchone()[0]


def build_alpaca(conn, lease, request, source):
    """Seal current-information prices without Source semantics."""
    from sentinel.feed.acquisition_parts import PricePartVerifier
    from sentinel.feed.openfigi import reference_row
    from sentinel.feed.alpaca_observation import admissible_history

    pulse = lambda: jobs.heartbeat(conn, lease, lease_seconds=600)
    from sentinel.feed.alpaca_identity import canonical_assets
    selected = {row["ticker"]: row for row in canonical_assets(source.selected, source.identity_bindings)}
    axis = [str(day) for day in request.window.sessions]
    dividend_dates = {}
    for event in source.dividends:
        dividend_dates.setdefault(event["ticker"], set()).add(event["date"])
    verifier = PricePartVerifier(source.price_manifests) if source.price_manifests else None
    with progress.phase("rolling_identity", subphase="alpaca_admission",
                        selected=len(selected), job_id=lease.job_id) as counter:
        def admission_rows():
            with closing(_alpaca_rows(conn, lease, verifier=verifier)) as rows:
                for row in rows:
                    counter[0] += 1
                    if counter[0] % rolling_store.BATCH_SIZE == 0:
                        pulse()
                        progress.emit('rolling_identity', 'working', subphase='alpaca_admission',
                                      rows=counter[0], selected=len(selected), job_id=lease.job_id)
                    yield row

        with closing(admission_rows()) as rows:
            continuity_only = {}
            admitted, exclusions = admissible_history(
                rows, axis=axis,
                symbols=set(selected), action_affected=source.action_affected,
                pair_absent=source.pair_absent, dividend_dates=dividend_dates,
                reset_after=source.reset_after, split_terms=source.split_terms(),
                continuity_only=continuity_only)
        pulse()
    # Quarantined economic ambiguities are explicitly observed exclusions.
    # Absent or stale prices remain unexpected coverage loss and cannot dilute
    # the collapse denominator. The broad admitted floor always still applies.
    deliberate = sum(exclusions.get(reason, 0) for reason in (
        'reported_corporate_action', 'adjustment_discontinuity',
        'split_predecessor_missing'))
    require_alpaca_population(selected=len(selected), admitted=len(admitted),
                             deliberate_exclusions=deliberate)
    retained = {**admitted, **continuity_only}
    source.admitted_count = len(admitted)
    source.tickers = [reference_row(selected[symbol], first_session=first,
                                    last_session=axis[-1])
                      for symbol, first in sorted(retained.items())]
    dividends = source.dividend_totals(retained)
    splits = source.split_terms()
    reference = rolling_store.put_evidence(conn, source.reference_payload())
    source_sha = rolling_store.put_evidence(conn, source.source_payload())
    candidate = rolling_store.begin(
        conn, window=request.window, reference_sha256=reference,
        source_evidence_sha256=source_sha,
        expected_publication_version=request.expected_publication_version,
        dependencies_sha256=request.dependencies_sha256)
    jobs.advance(conn, lease, "STAGING", candidate_id=candidate)
    from sentinel.feed.normalized_layout import SessionBlockWriter
    writer = SessionBlockWriter(conn, candidate, normalization_version=ALPACA_NORMALIZATION,
                                calendar_version=calendar.calendar_version())
    count = 0
    with progress.phase("rolling_normalization", job_id=lease.job_id) as counter, \
            closing(_alpaca_rows(conn, lease)) as rows:
        canonical = (alpaca_bar(row,asset_id=selected[row["ticker"]]["asset_id"],
            split_ratio=splits.get((row['ticker'],row['date']),'1'),
            dividend_per_share=dividends.get((row['ticker'],row['date']),'0'))
            for row in rows if row["ticker"] in retained
            and row["date"] >= retained[row["ticker"]])
        def advanced(rows):
            jobs.progress(conn, lease, rows=rows, bytes_=0)
            pulse()
            counter[0] = rows
        count = writer.write_bars(canonical, progress=advanced)
    writer.write_benchmarks(benchmarks(request.window, source.sfp))
    jobs.advance(conn, lease, "VALIDATING")
    # Derive expected keys from retained provider prices and the exact reference
    # tail map, never from candidate bars. Materialize via SQL: a server-side
    # price cursor cannot be consumed while the same connection is in COPY.
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE alpaca_retained(ticker text PRIMARY KEY,"
                    "security_id text UNIQUE,first_session date) ON COMMIT DROP")
        with cur.copy("COPY alpaca_retained(ticker,security_id,first_session) FROM STDIN") as copy:
            for symbol in sorted(retained):
                copy.write_row((symbol, selected[symbol]["asset_id"], retained[symbol]))
        cur.execute(ALPACA_EXPECTED_KEYS_DDL)
        cur.execute("INSERT INTO alpaca_expected_keys "
                    "SELECT p.session,a.security_id FROM sentinel_acquisition_bindings b "
                    "LEFT JOIN sentinel_acquisition_price_links l USING(part_id) "
                    "JOIN sentinel_acquisition_prices p ON p.part_id=COALESCE(l.payload_part_id,b.part_id) "
                    "JOIN alpaca_retained a ON a.ticker=p.ticker "
                    "WHERE b.job_id=%s AND b.component LIKE 'SEP.%%' "
                    "AND p.session>=a.first_session", (lease.job_id,))
    from sentinel.feed import compact_prices
    compact_prices.copy_expected_keys(conn, lease.job_id, selected, retained)
    from sentinel.feed import store
    with store.streaming_cursor(conn,
            'SELECT session,security_id FROM alpaca_expected_keys ORDER BY session,security_id COLLATE "C"',
            batch=5000, withhold=True) as cur:
        manifest = rolling_store.seal(
            conn, candidate, expected_keys=((str(day), sid) for day, sid in cur),
            normalization_version=ALPACA_NORMALIZATION,
            requirements=RestartRequirement(), provider="ALPACA_OPENFIGI")
    validation = rolling_store.put_evidence(conn, {
        "schema": "sentinel.alpaca-openfigi-validation/1", "scope": "COMPARISON_ONLY",
        "snapshot_id": manifest.snapshot_id, "request_sha256": request.request_sha256,
        "admitted": len(admitted), "excluded": exclusions,
        "action_evidence": source.action_evidence, "rows": count,
        "alias_rejections": source_aliases.evidence(), "action_quarantine": [],
        "split_dispositions": [{"ticker":event['ticker'],"session":event['date'],
            "disposition":actions_map.SPLIT_CORROBORATED_DIRECT,
            "applied_ratio":float(event['ratio'])} for event in source.splits
            if event['ticker'] in retained and event['date'] >= retained[event['ticker']]]})
    with conn.cursor() as cur:
        cur.execute("INSERT INTO sentinel_snapshot_validations VALUES (%s,%s)",
                    (candidate, validation))
    jobs.advance(conn, lease, "READY")
    return candidate
