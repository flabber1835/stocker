"""Publication-owned sparse action evidence, independent of rolling prices.

No broker state is read here. The execution reader remains the sole interpreter
of scalar and material events; this module preserves its evidence and outputs.
"""
from sentinel.feed.normalized_layout import predecessor_prices, query_router
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sentinel.feed import calendar, rolling_store, rolling_work
from sentinel.feed.rolling_contract import canonical_json, digest

SCHEMA = "sentinel.retained-action-history/1"


def _event(value):
    from sentinel.execution.reconcile import CorporateActionEvent
    value = dict(value, session=date.fromisoformat(value["session"]))
    if "canonical_multiplier" in value:
        value["canonical_multiplier"] = Decimal(value["canonical_multiplier"])
    return CorporateActionEvent(**value)


def _economics(value, symbol):
    return {kind: sorted([(e["security_id"], e["ticker"], e["action"],
                          e.get("canonical_multiplier"), e.get("canonical_numerator"),
                          e.get("canonical_denominator")) for e in (value or {}).get(kind, [])
                         if e['ticker'] == symbol], key=str)
            for kind in ("scalar", "unsupported", "unresolved")}


def _source_covered(refs, symbol, day):
    if refs.manifest.provider != 'ALPACA_OPENFIGI':
        return True
    if not str(refs.manifest.window.start) < day <= str(refs.manifest.window.end):
        return False
    if symbol == 'BIL':
        return True
    bounds = getattr(refs, '_action_source_bounds', None)
    if bounds is None:
        bounds = defaultdict(list)
        for row in refs.tickers:
            bounds[row['ticker']].append((
                row.get('firstpricedate') or str(refs.manifest.window.start),
                row.get('lastpricedate') or str(refs.manifest.window.end)))
        refs._action_source_bounds = bounds
    return any(first <= day <= last for first, last in bounds.get(symbol, ()))


def _read_window(conn, *, version, start=None, end=None, with_records=False):
    """One statement snapshot, with each complete parent and requested child returned once."""
    from sentinel.feed import action_coverage_material as material, store
    proofs = material.snapshot()
    # The dated catalog comes from authenticated coverage, so missing child
    # rows remain visible. Never infer the expected days from surviving history.
    children = """
        (SELECT jsonb_agg(jsonb_build_array(d.key,h.payload,h.payload_sha256,d.value))
           FROM jsonb_each_text(c.payload->'added') d
           LEFT JOIN sentinel_action_history h ON h.session=d.key::date
                AND h.publication_version=c.publication_version
          WHERE d.key::date>%s AND d.key::date<=%s)
    """ if with_records else "NULL"
    params = (version, version, list(proofs), start, end) if with_records else (version, version, list(proofs))
    statement = (
        "WITH parents AS MATERIALIZED ("
        " SELECT p.version,p.evidence ? 'action_history' AS declared,p.evidence->'action_history' AS commitment,"
        " c.*,encode(sha256(convert_to(c.payload::text,'UTF8')),'hex') AS wire_sha"
        " FROM sentinel_corpus_publications p LEFT JOIN sentinel_action_coverage c"
        " ON c.publication_version=p.version WHERE p.version<=%s"
        " AND (p.evidence ? 'action_history' OR c.publication_version IS NOT NULL))"
        " SELECT c.version,c.declared,c.commitment,"
        " CASE WHEN c.declared AND c.version<>%s AND c.wire_sha=ANY(%s::text[])"
        " THEN NULL ELSE c.payload END,c.payload_sha256,c.basis,c.through," + children +
        ",c.wire_sha FROM parents c")
    current = None
    result = {}
    versions = {}
    # Stream one wide parent at a time, without a server sort or an eager list
    # of every decoded predecessor. Explicit precedence preserves the old
    # ascending-publication interpretation independently of physical row order.
    with store.streaming_cursor(conn, statement, params, batch=1) as rows:
        for number, declared, commitment, payload, sha, basis, through, days, wire_sha in rows:
            if declared:
                proof = proofs.get(wire_sha) if number != version else None
                if payload is None and proof is not None:
                    checked_sha, payload = material.restore(proof)
                elif payload is not None:
                    checked_sha = digest(payload)
                else:
                    raise ValueError("RETAINED_ACTION_COVERAGE_MISSING: " + str(number))
                if (checked_sha != sha or commitment != sha
                        or payload['basis'] != str(basis) or payload['through'] != str(through)):
                    raise ValueError("RETAINED_ACTION_COVERAGE_CORRUPT: " + str(number))
                material.remember(wire_sha, checked_sha, payload)
            if number == version:
                current = (declared, payload, sha, basis, through)
            for day, record, record_sha, expected in days or ():
                if not declared or record is None or digest(record) != record_sha or record_sha != expected:
                    raise ValueError("RETAINED_ACTION_EVIDENCE_CORRUPT")
                if number >= versions.get(day, -1):
                    versions[day], result[day] = number, record
    return current, dict(sorted(result.items()))


def _checked_coverage(current, pub, start, end):
    if current is None:
        if pub.evidence.get('action_history'):
            raise ValueError("RETAINED_ACTION_COVERAGE_MISSING")
        return None
    declared, payload, sha, basis, through = current
    if (pub.evidence.get('action_history') != sha or (not declared and
            (digest(payload) != sha or payload['basis'] != str(basis) or payload['through'] != str(through)))):
        raise ValueError("RETAINED_ACTION_COVERAGE_CORRUPT")
    if start < basis or end < start or str(end) > calendar.next_session(str(through)):
        from sentinel.execution.feed_inputs import ExecutionInputsRefused
        raise ExecutionInputsRefused("ROLLING_ACTION_HISTORY_UNAVAILABLE")
    return payload


def verify_coverage_chain(conn, *, version):
    _read_window(conn, version=version)


def records(conn, *, version, start, end):
    return _read_window(conn, version=version, start=start, end=end, with_records=True)[1]


def coverage(conn, pub, *, start, end):
    current, _ = _read_window(conn, version=pub.version)
    return _checked_coverage(current, pub, start, end)


def coverage_and_records(conn, pub, *, start, end, record_start=None, coverage_only_if_records=False):
    current, values = _read_window(conn, version=pub.version,
        start=start if record_start is None else record_start, end=end, with_records=True)
    if coverage_only_if_records and not values:
        return None, values
    return _checked_coverage(current, pub, start, end), values


def _dated_sources(refs, *, start, end):
    """Bound raw dates before calendar conversion; coverage is (start, end].

    Both endpoints are sessions. A date on/before the lower session cannot
    roll forward past it; weekend/holiday dates after it must still be mapped.
    Full vendor references may precede the supported calendar by decades.
    """
    lo, hi = str(start), str(end)
    sessions = {}
    for index, (source, payload, _) in enumerate(refs.actions):
        if index % 1024 == 0:
            rolling_work.checkpoint()
        raw = payload['date']
        if not lo < raw <= hi or payload['action'].lower() in {'listed', 'relation'}:
            continue
        if raw not in sessions:
            sessions[raw] = calendar.session_on_or_after(raw)
        yield sessions[raw], dict(payload, source_row_id=source)


def _material(conn, refs, pub):
    from sentinel.execution.feed_actions import snapshot_lookup
    lo, hi = refs.manifest.window.start, refs.manifest.window.end
    lookup = snapshot_lookup(conn, refs=refs, pub=pub, start=lo, end=hi)
    query = query_router(conn)
    rolling_work.checkpoint()
    material = defaultdict(lambda: dict(scalar=[], unsupported=[], unresolved=[],
                                        sources=[], bars=[], predecessors=[], dispositions=[], defensive=None))
    for name, events in (("scalar", lookup.scalar_events), ("unsupported", lookup.unsupported_events),
                         ("unresolved", lookup.unresolved_events)):
        for event in events:
            material[str(event.session)][name].append(event.to_dict())
    for day, payload in _dated_sources(refs, start=lo, end=hi):
        material[day]["sources"].append(payload)
    # Store only action/dividend coordinates and their actual predecessors.
    coordinates = {}
    for day, item in material.items():
        rolling_work.checkpoint()
        symbols = sorted({p["ticker"] for p in item["sources"]}
                         | {p["ticker"] for k in ("scalar", "unsupported", "unresolved") for p in item[k]})
        identities = {e['security_id'] for k in ('scalar', 'unsupported', 'unresolved') for e in item[k]}
        identities.update(refs.resolver.resolve(symbol, day) for symbol in symbols if symbol != 'BIL')
        item['identity_rows'] = [row for row in refs.tickers if row['permaticker'] in identities]
        item['identity_aliases'] = [row for row in refs.projection.alias_rows if row['permaticker'] in identities]
        identity_symbols = set(symbols) | {row['ticker'] for row in item['identity_rows'] + item['identity_aliases']}
        item['identity_actions'] = [dict(payload, source_row_id=source) for source, payload, _ in refs.actions
            if payload['ticker'] in identity_symbols and payload['action'].lower() in {'tickerchangeto', 'tickerchangefrom', 'listed', 'delisted'}]
        item['identity_policy'] = refs.projection.applied_alias_rejections
        rows = conn.execute(
            query("SELECT security_id,ticker,close_signal,close_unadjusted,dividend_per_share,split_ratio "
            "FROM sentinel_snapshot_bars WHERE candidate_id=%s AND session=%s AND ticker=ANY(%s) "
            "ORDER BY security_id"), (refs.candidate_id, day, symbols)).fetchall()
        item["bars"] = [list(row) for row in rows]
        coordinates[day] = [row[0] for row in rows]
        pair = conn.execute(query("SELECT session,bil_close_signal,bil_close_unadjusted "
            "FROM sentinel_snapshot_benchmarks WHERE candidate_id=%s AND session<=%s "
            "ORDER BY session DESC LIMIT 2"), (refs.candidate_id, day)).fetchall()
        item["defensive"] = [[str(r[0]), *r[1:]] for r in reversed(pair)]
    for day, prices in predecessor_prices(conn, refs.candidate_id, coordinates, query=query).items():
        material[day]["predecessors"] = prices
    validation_sha = conn.execute("SELECT validation_sha256 FROM sentinel_snapshot_validations "
                                  "WHERE candidate_id=%s", (refs.candidate_id,)).fetchone()[0]
    validation = rolling_store.load_evidence(conn, validation_sha)
    for value in validation["split_dispositions"]:
        if value["session"] in material:
            material[value["session"]]["dispositions"].append(value)
    return dict(material)


def append(conn, *, candidate, version, previous):
    """Caller owns the corpus lock and publication transaction. Never commits."""
    from types import SimpleNamespace
    from sentinel.core.rolling_inputs import SnapshotReferences
    from sentinel.feed import store
    store._assert_corpus_locked(conn)
    manifest = rolling_store.manifest(conn, candidate)
    refs = SnapshotReferences(conn, candidate_id=candidate, snapshot_id=manifest.snapshot_id)
    pub = SimpleNamespace(version=version, run_id=None, window_end=str(manifest.window.end))
    prior = (conn.execute("SELECT basis,through,payload FROM sentinel_action_coverage WHERE publication_version=%s",
                         (previous.version,)).fetchone() if previous else None)
    basis = prior[0] if prior else manifest.window.start
    if prior and manifest.window.start > prior[1]:
        raise ValueError("RETAINED_ACTION_COVERAGE_GAP")
    old = records(conn, version=version - 1, start=basis, end=manifest.window.end)
    new = _material(conn, refs, pub)
    current_sources = defaultdict(list)
    # Daily correction detection must include the whole retained coverage,
    # which can begin before the current rolling price window.
    for day, payload in _dated_sources(refs, start=basis, end=manifest.window.end):
        current_sources[day].append(payload)
    corrections, correction_evidence, added = [], {}, {}
    if prior:
        for event in prior[2]['corrections']:
            if not _source_covered(refs, event['ticker'], event['session']):
                corrections.append(event)
                if event['session'] in prior[2].get('correction_evidence', {}):
                    correction_evidence[event['session']] = prior[2]['correction_evidence'][event['session']]
    for day in sorted(set(old) | set(new) | {d for d in current_sources if str(basis) < d <= str(prior[1] if prior else basis)}):
        rolling_work.checkpoint()
        existing, observed = old.get(day), new.get(day)
        historical = prior is not None and day <= str(prior[1])
        sources = sorted(current_sources.get(day, []), key=lambda p: p["source_row_id"])
        prior_sources = sorted((existing or {}).get("sources", []), key=lambda p: p["source_row_id"])
        events = [e for item in (existing, observed) if item for k in ("scalar", "unsupported", "unresolved") for e in item[k]]
        symbols = {p['ticker'] for p in sources + prior_sources + events}
        changed = {symbol for symbol in symbols if historical and _source_covered(refs, symbol, day) and (
            [p for p in sources if p['ticker'] == symbol] != [p for p in prior_sources if p['ticker'] == symbol]
            or (str(manifest.window.start) < day <= str(manifest.window.end)
                and _economics(observed, symbol) != _economics(existing, symbol)))}
        if changed:
            correction_evidence[day] = dict(sources=sources, observed=observed,
                                           snapshot_id=manifest.snapshot_id)
            identities = {(e["security_id"], e["ticker"]) for e in events if e['ticker'] in changed}
            identities.update(("SENTINEL:BIL" if p["ticker"] == "BIL" else refs.resolver.resolve(p["ticker"], day),
                               p["ticker"]) for p in sources + prior_sources if p['ticker'] in changed)
            for sid, symbol in sorted(identities, key=str):
                corrections.append(dict(security_id=sid, ticker=symbol, session=day, action="historycorrection",
                    value=None, contraticker=None, source_row_id=digest(sources),
                    reason="RETAINED_ACTION_MEANING_CHANGED", evidence_kind="retained_action_correction",
                    publication_version=version))
        if existing is None and observed is not None and not historical:
            payload = dict(observed, snapshot_id=manifest.snapshot_id,
                           reference_sha256=manifest.reference_sha256,
                           source_evidence_sha256=manifest.source_evidence_sha256,
                           publication_version=version)
            conn.execute("INSERT INTO sentinel_action_history VALUES (%s,%s,%s,%s::jsonb)",
                         (day, version, digest(payload), canonical_json(payload)))
            added[day] = digest(payload)
    payload = dict(schema=SCHEMA, basis=str(basis), through=str(manifest.window.end),
                   candidate_id=candidate, corrections=corrections,
                   correction_evidence=correction_evidence, added=added)
    sha = digest(payload)
    conn.execute("INSERT INTO sentinel_action_coverage VALUES (%s,%s,%s,%s,%s::jsonb)",
                 (version, basis, manifest.window.end, sha, canonical_json(payload)))
    return sha


def lookup(conn, pub, *, start, end):
    covered, values = coverage_and_records(conn, pub, start=start, end=end)
    return _lookup_from_window(covered, values, start=start, end=end)


def _lookup_from_window(covered, values, *, start, end):
    from sentinel.execution.reconcile import CorpusActionLookup
    if covered is None:
        return None
    buckets = {k: tuple(_event(e) for p in values.values() for e in p[k])
               for k in ("scalar", "unsupported", "unresolved")}
    corrections = tuple(_event(e) for e in covered["corrections"] if str(start) < e["session"] <= str(end))
    events = defaultdict(list)
    for e in buckets["scalar"]:
        events[e.security_id].append((e.session, e.canonical_multiplier))
    return CorpusActionLookup(start=start, events={k: tuple(v) for k, v in events.items()},
        scalar_events=buckets["scalar"], unsupported_events=buckets["unsupported"],
        unresolved_events=buckets["unresolved"] + corrections)
