"""Authenticated pre-open completion of one selected witness's missing bar."""
from __future__ import annotations

from sentinel.feed import calendar, rolling_jobs as jobs, rolling_store
from sentinel.feed.rolling_contract import digest

SCHEMA = 'sentinel.selected-witness-price-completion/1'


class PriceCompletionRefused(RuntimeError):
    pass


def _refuse(reason):
    raise PriceCompletionRefused(reason)


def _adjacent(prior, session):
    try:
        return calendar.next_session(prior) == session
    except (TypeError, ValueError):
        return False


def _publication_at(conn, version):
    from sentinel.feed import publication

    row = conn.execute(
        'SELECT version,previous_version,run_id,window_start,window_end,evidence '
        'FROM sentinel_corpus_publications WHERE version=%s', (version,)).fetchone()
    if row is None:
        _refuse('PRICE_COMPLETION_PREDECESSOR_MISSING')
    value = publication.Publication(int(row[0]), row[1], str(row[2]) if row[2] else None,
                                    str(row[3]), str(row[4]), row[5])
    publication._validate_publication(conn, value, allow_snapshot=True)
    return value


def _prior_day_publication(conn, previous, session):
    """Walk the bounded same-session correction chain to its prior-day root."""
    from sentinel.feed import operational_snapshot

    cursor = previous
    corrections = 0
    while cursor.window_end == session:
        if cursor.previous_version is None:
            _refuse('PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID')
        predecessor = _publication_at(conn, cursor.previous_version)
        if predecessor.version >= cursor.version:
            _refuse('PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID')
        if predecessor.window_end == session:
            if cursor.evidence.get('operational_supersession') is None:
                _refuse('PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID')
            corrections += 1
            if corrections > operational_snapshot.MAX_SAME_SESSION_CORRECTION_EDGES:
                _refuse('PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID')
        cursor = predecessor
    return cursor


def _shadow_record(conn, *, observation_id, session, state_sha256, record_sha256,
                   security_id, prior_publication):
    from sentinel import shadow_observation as shadow
    from sentinel.core.session import SessionState, _price_dependent_security_ids

    store = shadow.PostgresShadowObservationStore(
        conn, observation_id=observation_id, commit_genesis=False, stream_state=True)
    row = store._streamed_row(store._name(session), 'state')
    if row is None or str(row[0]) != session:
        _refuse('PRICE_COMPLETION_SHADOW_RECORD_MISSING')
    raw = row[1]
    payload = {key: value for key, value in raw.items() if key != 'record_sha256'}
    if (raw.get('observation_id') != observation_id or raw.get('session') != session
            or raw.get('record_sha256') != record_sha256
            or shadow._sha256(payload) != record_sha256
            or raw.get('state_sha256') != state_sha256
            or not isinstance(raw.get('publication'), dict)
            or raw['publication'].get('publication') != prior_publication.to_dict()):
        _refuse('PRICE_COMPLETION_SHADOW_RECORD_CHANGED')
    try:
        state = SessionState.from_dict(raw['state'])
    except (KeyError, TypeError, ValueError) as exc:
        raise PriceCompletionRefused('PRICE_COMPLETION_SHADOW_STATE_INVALID') from exc
    if (state.state_hash != state_sha256 or state.last_processed_session != session
            or security_id not in (state.median5 or {}).get('selected', ())
            or security_id in _price_dependent_security_ids(state.wealth_core, state.pending)):
        _refuse('PRICE_COMPLETION_SELECTED_WITNESS_UNPROVEN')
    return state


def _checkpoint_proof(conn, previous, request):
    from sentinel import rolling_checkpoint, rolling_daily_checkpoint
    from sentinel.feed import operational_snapshot

    intent = request.price_completion_intent
    if intent is None or request.cursor is not None:
        _refuse('PRICE_COMPLETION_INTENT_REQUIRED')
    checkpoint = rolling_daily_checkpoint.read(conn) or rolling_checkpoint.read(conn)
    if (checkpoint is None
            or not _adjacent(checkpoint.session, str(request.window.end))
            or checkpoint.state_sha256 != intent.prior_state_sha256):
        _refuse('PRICE_COMPLETION_CHECKPOINT_CHANGED')
    prior_day = _prior_day_publication(conn, previous, str(request.window.end))
    if (checkpoint.publication != prior_day.to_dict()
            or checkpoint.snapshot != operational_snapshot._bound(conn, prior_day)):
        _refuse('PRICE_COMPLETION_PRIOR_PUBLICATION_CHANGED')
    _shadow_record(conn, observation_id=checkpoint.observation_id,
        session=checkpoint.session, state_sha256=checkpoint.state_sha256,
        record_sha256=checkpoint.record_sha256, security_id=intent.security_id,
        prior_publication=prior_day)
    return {
        'observation_id': checkpoint.observation_id,
        'checkpoint_session': checkpoint.session,
        'checkpoint_sha256': digest(checkpoint.model_dump(mode='json', by_alias=True)),
        'checkpoint_record_sha256': checkpoint.record_sha256,
        'checkpoint_publication_sha256': digest(checkpoint.publication),
    }


def _recheck_shadow(conn, previous, request, edge):
    """Replay the receipt-signed proof; the checkpoint may since have advanced."""
    intent = request.price_completion_intent
    if intent is None or request.cursor is not None or not isinstance(edge, dict):
        _refuse('PRICE_COMPLETION_INTENT_REQUIRED')
    prior_day = _prior_day_publication(conn, previous, str(request.window.end))
    if (edge.get('checkpoint_session') != prior_day.window_end
            or edge.get('checkpoint_publication_sha256') != digest(prior_day.to_dict())
            or edge.get('selected_security_id') != intent.security_id
            or edge.get('prior_state_sha256') != intent.prior_state_sha256
            or not isinstance(edge.get('observation_id'), str)
            or not edge['observation_id']
            or any(not isinstance(edge.get(name), str) or len(edge[name]) != 64
                   for name in ('checkpoint_sha256', 'checkpoint_record_sha256'))):
        _refuse('PRICE_COMPLETION_CHECKPOINT_EDGE_CHANGED')
    return {name: edge[name] for name in (
        'observation_id', 'checkpoint_session', 'checkpoint_sha256',
        'checkpoint_record_sha256', 'checkpoint_publication_sha256')}


def _candidate_completion(conn, *, old_candidate, new_candidate,
                          old_manifest, new_manifest, security_id, session):
    from sentinel.feed import normalized_layout, operational_snapshot

    expected = operational_snapshot._MERGER_ALPACA_POLICY
    if (operational_snapshot._alpaca_policy(conn, old_manifest) != expected
            or operational_snapshot._alpaca_policy(conn, new_manifest) != expected
            or old_manifest.window != new_manifest.window
            or old_manifest.calendar_version != new_manifest.calendar_version
            or old_manifest.reference_sha256 != new_manifest.reference_sha256
            or old_manifest.benchmarks_sha256 != new_manifest.benchmarks_sha256):
        _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
    old_source = rolling_store.load_evidence(conn, old_manifest.source_evidence_sha256)
    new_source = rolling_store.load_evidence(conn, new_manifest.source_evidence_sha256)
    ignored = {'components', 'admitted_count'}
    if ({k: v for k, v in old_source.items() if k not in ignored}
            != {k: v for k, v in new_source.items() if k not in ignored}):
        _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
    reference = rolling_store.load_evidence(conn, new_manifest.reference_sha256)
    active = [row for row in reference['tickers']
              if row['permaticker'] == security_id
              and row['firstpricedate'] <= session <= row['lastpricedate']]
    if len(active) != 1:
        _refuse('SAME_SESSION_PRICE_COMPLETION_IDENTITY_CHANGED')

    normalized_layout.require_layout(conn, old_candidate, old_manifest)
    normalized_layout.require_layout(conn, new_candidate, new_manifest)
    def blocks(candidate):
        rows = conn.execute('SELECT kind,session,block_sha256 FROM sentinel_candidate_blocks '
                            'WHERE candidate_id=%s ORDER BY kind,session', (candidate,)).fetchall()
        return {(kind, str(day)): sha for kind, day, sha in rows}
    before, after = blocks(old_candidate), blocks(new_candidate)
    target = ('BARS', session)
    if (not before or before.keys() != after.keys()
            or {key: sha for key, sha in before.items() if key != target}
               != {key: sha for key, sha in after.items() if key != target}):
        _refuse('SAME_SESSION_PRICE_COMPLETION_HISTORY_CHANGED')
    prior_rows = list(rolling_store.read_bars(conn, old_candidate, start=session, end=session))
    successor_rows = list(rolling_store.read_bars(conn, new_candidate, start=session, end=session))
    old_bars = {bar.security_id: bar for bar in prior_rows}
    new_bars = {bar.security_id: bar for bar in successor_rows}
    if (len(old_bars) != len(prior_rows)
            or len(new_bars) != len(successor_rows)
            or any(new_bars.get(sid) != bar for sid, bar in old_bars.items())):
        _refuse('SAME_SESSION_PRICE_COMPLETION_HISTORY_CHANGED')
    added = sorted(new_bars.keys() - old_bars.keys())
    if security_id not in added:
        _refuse('SAME_SESSION_PRICE_COMPLETION_REQUIRED')
    old_count, new_count = old_source.get('admitted_count'), new_source.get('admitted_count')
    if (type(old_count) is not int or type(new_count) is not int
            or new_count - old_count != len(added)):
        _refuse('SAME_SESSION_PRICE_COMPLETION_ADMISSION_CHANGED')
    if any(new_bars[sid].close_signal is None or new_bars[sid].close_signal <= 0
           or new_bars[sid].close_unadjusted <= 0 for sid in added):
        _refuse('SAME_SESSION_PRICE_COMPLETION_INVALID_PRICE')
    def components(source):
        values = source.get('components')
        if not isinstance(values, list):
            _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
        by_name = {}
        target = None
        for item in values:
            if not isinstance(item, dict) or not isinstance(item.get('component'), str):
                _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
            name = item['component']
            if name in by_name:
                _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
            by_name[name] = item
            parts = name.split('.')
            if len(parts) == 3 and parts[0] == 'SEP' and parts[1] <= session <= parts[2]:
                if target is not None:
                    _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
                target = name
        if target is None:
            _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
        return by_name, target
    old_components, old_target = components(old_source)
    new_components, new_target = components(new_source)
    stable = lambda item: (item.get('content_sha256'), item.get('rows'))
    if (old_target != new_target or old_components.keys() != new_components.keys()
            or any(stable(old_components[key]) != stable(new_components[key])
                   for key in old_components if key != old_target)):
        _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED')
    old_sep = old_components[old_target].get('content_sha256')
    new_sep = new_components[new_target].get('content_sha256')
    if (old_manifest.source_evidence_sha256 == new_manifest.source_evidence_sha256
            or old_sep == new_sep):
        _refuse('SAME_SESSION_PRICE_COMPLETION_SOURCE_EVIDENCE_UNCHANGED')
    return {'added': added, 'old_block': before[target], 'new_block': after[target],
            'old_sep': old_sep, 'new_sep': new_sep}


def _replay_completion(conn, *, old_candidate, new_candidate, old_manifest,
                       new_manifest, session, edge):
    """Validate receipt-bound immutable tips without rescanning target rows."""
    from sentinel.feed import operational_snapshot

    policy = operational_snapshot._MERGER_ALPACA_POLICY
    if (operational_snapshot._alpaca_policy(conn, old_manifest) != policy
            or operational_snapshot._alpaca_policy(conn, new_manifest) != policy
            or old_manifest.window != new_manifest.window
            or old_manifest.calendar_version != new_manifest.calendar_version
            or old_manifest.reference_sha256 != new_manifest.reference_sha256
            or old_manifest.benchmarks_sha256 != new_manifest.benchmarks_sha256
            or type(edge.get('added_bar_count')) is not int
            or edge['added_bar_count'] < 1
            or not isinstance(edge.get('added_bar_keys_sha256'), str)
            or len(edge['added_bar_keys_sha256']) != 64
            or any(not isinstance(edge.get(name), str) or len(edge[name]) != 64
                   for name in ('prior_target_block_sha256', 'successor_target_block_sha256',
                                'prior_sep_component_sha256', 'successor_sep_component_sha256'))):
        _refuse('PRICE_COMPLETION_REPLAY_CHANGED')
    for candidate, name in ((old_candidate, 'prior_target_block_sha256'),
                            (new_candidate, 'successor_target_block_sha256')):
        row = conn.execute('SELECT block_sha256 FROM sentinel_candidate_blocks '
            'WHERE candidate_id=%s AND kind=%s AND session=%s',
            (candidate, 'BARS', session)).fetchone()
        if (row is None or row[0] != edge.get(name)):
            _refuse('PRICE_COMPLETION_REPLAY_BLOCK_CHANGED')
    return {'added_bar_keys_sha256': edge['added_bar_keys_sha256'],
            'added_bar_count': edge['added_bar_count'],
            'prior_target_block_sha256': edge['prior_target_block_sha256'],
            'successor_target_block_sha256': edge['successor_target_block_sha256'],
            'prior_sep_component_sha256': edge['prior_sep_component_sha256'],
            'successor_sep_component_sha256': edge['successor_sep_component_sha256']}


def edge_fields(conn, previous, candidate, request, *, older, old_manifest,
                new_manifest, edge=None):
    """Create or replay an edge while both immutable price payloads exist."""
    from sentinel.feed import operational_snapshot

    intent = request.price_completion_intent
    if intent is None or request.cursor is not None:
        _refuse('PRICE_COMPLETION_INTENT_REQUIRED')
    proof = (_checkpoint_proof(conn, previous, request) if edge is None
             else _recheck_shadow(conn, previous, request, edge))
    completion = (_candidate_completion(conn, old_candidate=older['candidate_id'],
        new_candidate=candidate, old_manifest=old_manifest, new_manifest=new_manifest,
        security_id=intent.security_id, session=previous.window_end) if edge is None
        else _replay_completion(conn, old_candidate=older['candidate_id'],
            new_candidate=candidate, old_manifest=old_manifest, new_manifest=new_manifest,
            session=previous.window_end, edge=edge))
    old_request = jobs.PreparationRequest.model_validate(
        jobs.status(conn, older['job_id'])['request'])
    return {
        'schema': SCHEMA,
        'session': previous.window_end,
        'superseded_version': previous.version,
        'superseded_publication_sha256': digest(previous.to_dict()),
        'superseded_snapshot_id': old_manifest.snapshot_id,
        'superseded_source_sha256': old_manifest.source_evidence_sha256,
        'superseded_source_schema': operational_snapshot._MERGER_ALPACA_POLICY[0],
        'successor_candidate_id': candidate,
        'successor_snapshot_id': new_manifest.snapshot_id,
        'successor_source_sha256': new_manifest.source_evidence_sha256,
        'successor_source_schema': operational_snapshot._MERGER_ALPACA_POLICY[0],
        'superseded_strategy_sha256': old_request.strategy_sha256,
        'successor_strategy_sha256': request.strategy_sha256,
        'selected_security_id': intent.security_id,
        'prior_state_sha256': intent.prior_state_sha256,
        **({'added_bar_keys_sha256': digest([[previous.window_end, sid]
                                              for sid in completion['added']]),
            'added_bar_count': len(completion['added']),
            'prior_target_block_sha256': completion['old_block'],
            'successor_target_block_sha256': completion['new_block'],
            'prior_sep_component_sha256': completion['old_sep'],
            'successor_sep_component_sha256': completion['new_sep']}
           if edge is None else completion),
        **proof,
    }


def retired_edge_fields(conn, previous, candidate, request, edge, *, older,
                        old_manifest, new_manifest, old_retired, new_retired):
    """Check all surviving bytes; the signed edge retains retired comparison proof."""
    from sentinel.feed import operational_snapshot

    intent = request.price_completion_intent
    policy = operational_snapshot._MERGER_ALPACA_POLICY
    if (not isinstance(edge, dict) or not (old_retired or new_retired)
            or intent is None or request.cursor is not None
            or edge.get('schema') != SCHEMA
            or edge.get('selected_security_id') != intent.security_id
            or edge.get('prior_state_sha256') != intent.prior_state_sha256
            or edge.get('checkpoint_session') is None
            or not _adjacent(edge['checkpoint_session'], previous.window_end)
            or type(edge.get('added_bar_count')) is not int
            or edge['added_bar_count'] < 1
            or not isinstance(edge.get('added_bar_keys_sha256'), str)
            or len(edge['added_bar_keys_sha256']) != 64
            or any(not isinstance(edge.get(name), str) or len(edge[name]) != 64
                   for name in ('checkpoint_sha256', 'checkpoint_record_sha256',
                                'checkpoint_publication_sha256',
                                'prior_target_block_sha256', 'successor_target_block_sha256',
                                'prior_sep_component_sha256', 'successor_sep_component_sha256'))
            or not isinstance(edge.get('observation_id'), str)
            or previous.version != request.expected_publication_version
            or previous.window_end != str(request.window.end)
            or old_manifest.window != new_manifest.window
            or old_manifest.provider != 'ALPACA_OPENFIGI'
            or new_manifest.provider != 'ALPACA_OPENFIGI'
            or old_manifest.normalization_version != policy[2]
            or new_manifest.normalization_version != policy[2]
            or old_manifest.calendar_version != new_manifest.calendar_version
            or old_manifest.reference_sha256 != new_manifest.reference_sha256
            or old_manifest.benchmarks_sha256 != new_manifest.benchmarks_sha256):
        _refuse('PRICE_COMPLETION_RETIRED_EDGE_CHANGED')
    for retired, manifest in ((old_retired, old_manifest), (new_retired, new_manifest)):
        if not retired and operational_snapshot._alpaca_policy(conn, manifest) != policy:
            _refuse('PRICE_COMPLETION_RETIRED_SOURCE_CHANGED')
    for retired, candidate_id, name in (
            (old_retired, older['candidate_id'], 'prior_target_block_sha256'),
            (new_retired, candidate, 'successor_target_block_sha256')):
        if not retired:
            row = conn.execute('SELECT block_sha256 FROM sentinel_candidate_blocks '
                'WHERE candidate_id=%s AND kind=%s AND session=%s',
                (candidate_id, 'BARS', previous.window_end)).fetchone()
            if row is None or row[0] != edge[name]:
                _refuse('PRICE_COMPLETION_RETIRED_BLOCK_CHANGED')
    prior_day = _prior_day_publication(conn, previous, previous.window_end)
    if edge.get('checkpoint_publication_sha256') != digest(prior_day.to_dict()):
        _refuse('PRICE_COMPLETION_RETIRED_CHECKPOINT_CHANGED')
    old_request = jobs.PreparationRequest.model_validate(
        jobs.status(conn, older['job_id'])['request'])
    return {
        'schema': SCHEMA,
        'session': previous.window_end,
        'superseded_version': previous.version,
        'superseded_publication_sha256': digest(previous.to_dict()),
        'superseded_snapshot_id': old_manifest.snapshot_id,
        'superseded_source_sha256': old_manifest.source_evidence_sha256,
        'superseded_source_schema': policy[0],
        'successor_candidate_id': candidate,
        'successor_snapshot_id': new_manifest.snapshot_id,
        'successor_source_sha256': new_manifest.source_evidence_sha256,
        'successor_source_schema': policy[0],
        'superseded_strategy_sha256': old_request.strategy_sha256,
        'successor_strategy_sha256': request.strategy_sha256,
        'selected_security_id': intent.security_id,
        'prior_state_sha256': intent.prior_state_sha256,
        'added_bar_keys_sha256': edge['added_bar_keys_sha256'],
        'added_bar_count': edge['added_bar_count'],
        'prior_target_block_sha256': edge['prior_target_block_sha256'],
        'successor_target_block_sha256': edge['successor_target_block_sha256'],
        'prior_sep_component_sha256': edge['prior_sep_component_sha256'],
        'successor_sep_component_sha256': edge['successor_sep_component_sha256'],
        **{name: edge[name] for name in (
            'observation_id', 'checkpoint_session', 'checkpoint_sha256',
            'checkpoint_record_sha256', 'checkpoint_publication_sha256')},
    }


def recovery_gap(conn, state, pub, *, previous_binding):
    """Selected-only identities with neither a target close nor a terminal."""
    from sentinel.core.rolling_inputs import SnapshotReferences
    from sentinel.core.session import _price_dependent_security_ids
    from sentinel.feed import operational_snapshot

    selected = set((state.median5 or {}).get('selected', ()))
    selected -= _price_dependent_security_ids(state.wealth_core, state.pending)
    if not selected:
        return set()
    binding = operational_snapshot._bound(conn, pub)
    refs = SnapshotReferences(conn, candidate_id=binding['candidate_id'],
                              snapshot_id=binding['snapshot_id'])
    previous = SnapshotReferences(conn, candidate_id=previous_binding['candidate_id'],
                                  snapshot_id=previous_binding['snapshot_id'])
    cursor = state.last_processed_session
    selected = {sid for sid in selected
                if (ticker := previous.resolver.ticker_for_security(sid, cursor)) is not None
                and previous.resolver.resolve(ticker, cursor) == sid}
    bars = {bar.security_id: bar for bar in rolling_store.read_bars(
        conn, refs.candidate_id, start=pub.window_end, end=pub.window_end)}
    priced = {sid for sid, bar in bars.items()
              if bar.close_unadjusted > 0 and bar.close_signal is not None
              and bar.close_signal > 0}
    terminal = {event.security_id for event in refs.terminals(
        start=pub.window_end, end=pub.window_end).events}
    terminal.update(row.old_security_id for row in refs.merger_conversions
                    if row.effective_session == pub.window_end
                    and row.successor_security_id in bars
                    and bars[row.successor_security_id].ticker == row.successor_symbol
                    and bars[row.successor_security_id].close_unadjusted > 0)
    return selected - priced - terminal


def _recovery_predecessor(conn, *, session, lower, upper):
    """Find the latest authenticated target source before reconstruction."""
    from sentinel.feed import operational_snapshot

    row = conn.execute(
        'SELECT version FROM sentinel_corpus_publications WHERE window_end=%s '
        'AND version>%s AND version<=%s ORDER BY version DESC LIMIT 1',
        (session, lower, upper)).fetchone()
    if row is None:
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_PREDECESSOR_MISSING')
    pub = _publication_at(conn, row[0])
    if pub.evidence.get('operational_supersession') is not None:
        operational_snapshot.require_supersession(conn, pub)
    return pub


def _recovery_bar_delta(conn, *, old_candidate, new_candidate, session,
                        conversion, selected, added_ids):
    """Merge two sorted immutable streams with bounded memory."""
    from contextlib import closing, nullcontext

    added_now, target_bars = set(), {}
    old_count = 0
    old_stream = rolling_store.read_bars(conn, old_candidate)
    new_stream = rolling_store.read_bars(conn, new_candidate)
    old_scope = closing(old_stream) if hasattr(old_stream, 'close') else nullcontext(old_stream)
    new_scope = closing(new_stream) if hasattr(new_stream, 'close') else nullcontext(new_stream)
    with old_scope as old_rows, new_scope as new_rows:
        old, new = next(old_rows, None), next(new_rows, None)
        while old is not None or new is not None:
            old_key = (old.session, old.security_id) if old is not None else None
            new_key = (new.session, new.security_id) if new is not None else None
            if old is not None and (new is None or old_key < new_key):
                old_count += 1
                if not conversion or old.security_id not in selected:
                    _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_HISTORY_CHANGED')
                old = next(old_rows, None)
            elif new is not None and (old is None or new_key < old_key):
                if (str(new.session) < session and new.security_id not in added_ids
                        or new.close_unadjusted <= 0 or new.close_signal is None
                        or new.close_signal <= 0):
                    _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_HISTORY_CHANGED')
                if str(new.session) == session:
                    added_now.add(new.security_id)
                    target_bars[new.security_id] = new
                new = next(new_rows, None)
            else:
                old_count += 1
                if old != new:
                    _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_HISTORY_CHANGED')
                if str(new.session) == session:
                    target_bars[new.security_id] = new
                old, new = next(old_rows, None), next(new_rows, None)
    if old_count == 0:
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_HISTORY_CHANGED')
    return added_now, target_bars


def _recovery_price_change(conn, *, old_candidate, new_candidate,
                           old_manifest, new_manifest, session, selected):
    """Current information may add bars but cannot rewrite published old bars."""
    from sentinel.feed import operational_snapshot

    policy = operational_snapshot._MERGER_ALPACA_POLICY
    if (operational_snapshot._alpaca_policy(conn, old_manifest) != policy
            or operational_snapshot._alpaca_policy(conn, new_manifest) != policy
            or old_manifest.window != new_manifest.window
            or old_manifest.calendar_version != new_manifest.calendar_version
            or old_manifest.benchmarks_sha256 != new_manifest.benchmarks_sha256):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_SOURCE_CHANGED')
    old_ref = rolling_store.load_evidence(conn, old_manifest.reference_sha256)
    new_ref = rolling_store.load_evidence(conn, new_manifest.reference_sha256)
    old_source = rolling_store.load_evidence(conn, old_manifest.source_evidence_sha256)
    new_source = rolling_store.load_evidence(conn, new_manifest.source_evidence_sha256)
    old_conversions = old_ref.get('merger_conversions', [])
    new_conversions = new_ref.get('merger_conversions', [])
    conversion = old_conversions != new_conversions
    if conversion:
        before = {row['old_security_id']: row for row in old_conversions}
        after = {row['old_security_id']: row for row in new_conversions}
        if (len(before) != len(old_conversions) or len(after) != len(new_conversions)
                or set(after) - set(before) != selected
                or any(after.get(sid) != row for sid, row in before.items())
                or not operational_snapshot.merger_correction(
                    old_conversions, new_conversions, session=session)):
            _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_CONVERSION_CHANGED')
    old_tickers = {row['permaticker']: row for row in old_ref['tickers']}
    new_tickers = {row['permaticker']: row for row in new_ref['tickers']}
    if (len(old_tickers) != len(old_ref['tickers'])
            or len(new_tickers) != len(new_ref['tickers'])
            or any(new_tickers.get(sid) != row for sid, row in old_tickers.items()
                   if not conversion or sid not in selected)
            or {k: v for k, v in old_ref.items()
                if k not in ({'tickers', 'actions', 'merger_conversions'} if conversion
                             else {'tickers', 'actions'})}
               != {k: v for k, v in new_ref.items()
                   if k not in ({'tickers', 'actions', 'merger_conversions'} if conversion
                                else {'tickers', 'actions'})}):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_REFERENCE_CHANGED')
    old_actions = {digest(row) for row in old_ref['actions']}
    new_actions = {digest(row) for row in new_ref['actions']}
    old_symbol = next((old_tickers[sid]['ticker'] for sid in selected
                       if sid in old_tickers), None)
    if (len(old_actions) != len(old_ref['actions'])
            or len(new_actions) != len(new_ref['actions'])
            or any(digest(row) not in new_actions
                   and not (conversion and row.get('ticker') == old_symbol)
                   for row in old_ref['actions'])):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_ACTION_CHANGED')
    added_ids = new_tickers.keys() - old_tickers.keys()
    added_now, target_bars = _recovery_bar_delta(conn,
        old_candidate=old_candidate, new_candidate=new_candidate,
        session=session, conversion=conversion, selected=selected,
        added_ids=added_ids)
    if conversion:
        for row in new_conversions:
            if row.get('old_security_id') not in selected:
                continue
            successor = target_bars.get(row.get('successor_security_id'))
            if (successor is None or successor.close_unadjusted <= 0
                    or successor.close_signal is None
                    or successor.close_signal <= 0):
                _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_PENDING')
    converted_successors = {
        row['old_security_id']: row['successor_security_id']
        for row in new_conversions
        if row.get('old_security_id') in selected
        and row.get('effective_session') == session
        and isinstance(row.get('successor_security_id'), str)}
    selected_completed = all(
        sid in added_now or converted_successors.get(sid) in added_now
        for sid in selected)
    if ((not conversion and not selected_completed)
            or not added_ids <= added_now
            or type(old_source.get('admitted_count')) is not int
            or type(new_source.get('admitted_count')) is not int
            or new_source['admitted_count'] - old_source['admitted_count']
               != len(added_now)
            or old_manifest.source_evidence_sha256 == new_manifest.source_evidence_sha256):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_PENDING')
    added_symbols = {new_tickers[sid]['ticker'] for sid in added_ids}
    if any(row.get('ticker') not in added_symbols
           for row in new_ref['actions'] if digest(row) not in old_actions):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_ACTION_CHANGED')
    old_components = {row['component']: row for row in old_source['components']}
    new_components = {row['component']: row for row in new_source['components']}
    if conversion and old_source.get('identity_breaks') != new_source.get('identity_breaks'):
        from sentinel.feed.alpaca_source import source_breaks

        old_breaks = [row.model_dump(mode='json') for row in source_breaks(old_source)]
        new_breaks = [row.model_dump(mode='json') for row in source_breaks(new_source)]
        removed = [row for row in old_breaks if row not in new_breaks]
        added_breaks = [row for row in new_breaks if row not in old_breaks]
        term = next(row for row in new_conversions
                    if row.get('old_security_id') in selected)
        if (len(removed) != 1 or added_breaks or removed[0]['split'] is not None
                or term.get('old_symbol') != term.get('successor_symbol')
                or (removed[0]['ticker'], removed[0]['old_provider_asset_id'],
                    removed[0]['new_provider_asset_id'], removed[0]['origin_snapshot_id'],
                    removed[0]['origin_session'], removed[0]['first_affected_session'])
                   != (term.get('old_symbol'), term.get('old_provider_asset_id'),
                       term.get('successor_provider_asset_id'), term.get('origin_snapshot_id'),
                       calendar.previous_sessions(session, 2)[0], session)):
            _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_IDENTITY_BREAK_CHANGED')
    target = [name for name in old_components if name.startswith('SEP.')
              and name.split('.')[1] <= session <= name.split('.')[2]]
    stable = lambda row: (row.get('content_sha256'), row.get('rows'))
    allowed_change = ({name for name in old_components
                       if name == 'ACTIONS' or name.startswith('SEP.')}
                      if conversion else {target[0]} if len(target) == 1 else set())
    ignored_source = ({'components', 'admitted_count', 'merger_conversions_sha256',
                       'action_quarantine', 'post_event_reset_sha256', 'identity_breaks'}
                      if conversion
                      else {'components', 'admitted_count'})
    if (len(old_components) != len(old_source['components'])
            or len(new_components) != len(new_source['components'])
            or 'TICKERS' not in old_components or 'TICKERS' not in new_components
            or {name for name in old_components if not name.startswith('TICKERS')}
               != {name for name in new_components if not name.startswith('TICKERS')}
            or len(target) != 1
            or any(stable(old_components[name]) != stable(new_components[name])
                   for name in old_components
                   if name not in allowed_change and not name.startswith('TICKERS'))
            or (not conversion and stable(old_components[target[0]])
                == stable(new_components[target[0]]))
            or (conversion and stable(old_components.get('ACTIONS', {}))
                == stable(new_components.get('ACTIONS', {})))
            or {k: v for k, v in old_source.items()
                if k not in ignored_source}
               != {k: v for k, v in new_source.items()
                   if k not in ignored_source}
            or (conversion and new_source.get('merger_conversions_sha256')
                != digest(new_conversions))):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_SOURCE_CHANGED')


def recovery_proof(conn, request, candidate, manifest):
    """One-time selected-witness proof before an after-open source publication."""
    from types import SimpleNamespace
    from sentinel import rolling_checkpoint, rolling_daily_checkpoint
    from sentinel.core import window_continuity
    from sentinel.feed import operational_snapshot

    intent = request.price_completion_intent
    session = str(request.window.end)
    checkpoint = rolling_daily_checkpoint.read(conn) or rolling_checkpoint.read(conn)
    if (intent is None or request.cursor is None or checkpoint is None
            or checkpoint.session != str(request.cursor)
            or not _adjacent(checkpoint.session, session)
            or checkpoint.state_sha256 != intent.prior_state_sha256
            or request.expected_publication_version is None):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_CHECKPOINT_CHANGED')
    prior_day = _publication_at(conn, checkpoint.publication['version'])
    if (checkpoint.publication != prior_day.to_dict()
            or checkpoint.snapshot != operational_snapshot._bound(conn, prior_day)):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_PRIOR_CHANGED')
    state = _shadow_record(conn, observation_id=checkpoint.observation_id,
        session=checkpoint.session, state_sha256=checkpoint.state_sha256,
        record_sha256=checkpoint.record_sha256, security_id=intent.security_id,
        prior_publication=prior_day)
    old_pub = _recovery_predecessor(conn, session=session,
        lower=prior_day.version, upper=request.expected_publication_version)
    if intent.security_id not in recovery_gap(conn, state, old_pub,
                                             previous_binding=checkpoint.snapshot):
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_GAP_CHANGED')
    old_binding, old_manifest = operational_snapshot._bound_and_manifest(conn, old_pub)
    _recovery_price_change(conn, old_candidate=old_binding['candidate_id'],
        new_candidate=candidate, old_manifest=old_manifest, new_manifest=manifest,
        session=session, selected={intent.security_id})
    material, _, _ = window_continuity.prepare(conn, prior=state,
        previous_binding=checkpoint.snapshot,
        publication=SimpleNamespace(version=request.expected_publication_version + 1,
                                    window_end=session),
        binding={'candidate_id': candidate, 'snapshot_id': manifest.snapshot_id})
    priced = {bar.security_id for bar in material.bars
              if bar.raw_close is not None and bar.raw_close > 0
              and bar.signal_close is not None and bar.signal_close > 0}
    terminal = {event.security_id for event in material.terminal_events}
    if intent.security_id not in priced | terminal:
        _refuse('CURRENT_INFORMATION_SELECTED_WITNESS_PENDING')
    return {'selected_security_id': intent.security_id,
            'prior_state_sha256': intent.prior_state_sha256,
            'checkpoint_record_sha256': checkpoint.record_sha256,
            'source_predecessor_version': old_pub.version}
