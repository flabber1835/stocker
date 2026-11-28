"""Selected-witness price corrections add evidence without revising old prices."""
from datetime import date
from types import SimpleNamespace

import pytest

from sentinel.feed import normalized_layout, operational_snapshot, price_completion
from sentinel.feed import rolling_jobs, rolling_store
from sentinel.feed.rolling_contract import CanonicalBar, PriceWindow, digest


SESSION = '2026-11-23'
CURSOR = '2026-11-20'
SELECTED = 'selected-id'


def test_prior_day_walk_allows_eight_corrections_and_refuses_ninth(monkeypatch):
    prior = SimpleNamespace(version=19, previous_version=18, window_end=CURSOR)
    publications = {19: prior}
    for version in range(20, 30):
        publications[version] = SimpleNamespace(
            version=version, previous_version=version - 1, window_end=SESSION,
            evidence={'operational_supersession': {'schema': 'edge'}}
            if version > 20 else {})
    monkeypatch.setattr(price_completion, '_publication_at',
                        lambda _conn, version: publications[version])

    assert price_completion._prior_day_publication(None, publications[28], SESSION) is prior
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID'):
        price_completion._prior_day_publication(None, publications[29], SESSION)

    publications[24].evidence = {}
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='PRICE_COMPLETION_PREDECESSOR_CHAIN_INVALID'):
        price_completion._prior_day_publication(None, publications[28], SESSION)


def _bar(sid, close=10., signal=10.):
    return CanonicalBar(security_id=sid, session=date.fromisoformat(SESSION),
        ticker=sid, close_signal=signal, close_unadjusted=close,
        open_unadjusted=close, volume=1_000_000, split_ratio=1.,
        dividend_per_share=0.)


def _case(monkeypatch):
    window = PriceWindow.through(SESSION)
    old = SimpleNamespace(window=window, provider='ALPACA_OPENFIGI',
        normalization_version=operational_snapshot._MERGER_ALPACA_POLICY[2],
        calendar_version='calendar', reference_sha256='r' * 64,
        source_evidence_sha256='o' * 64, benchmarks_sha256='b' * 64,
        snapshot_id='1' * 64)
    new = SimpleNamespace(**{**vars(old), 'source_evidence_sha256': 'n' * 64,
                             'snapshot_id': '2' * 64})
    request = rolling_jobs.PreparationRequest(window=window,
        expected_publication_version=20, strategy_sha256=digest('selected strategy'),
        dependencies_sha256='d' * 64,
        price_completion_intent={'security_id': SELECTED,
                                 'prior_state_sha256': 'a' * 64})
    previous = SimpleNamespace(version=20, window_end=SESSION,
        to_dict=lambda: {'version': 20, 'window': SESSION})
    prior_day = SimpleNamespace(window_end=CURSOR,
        to_dict=lambda: {'version': 19, 'window': CURSOR})
    source = {'schema': operational_snapshot._MERGER_ALPACA_POLICY[0],
              'selection_sha256': 'x' * 64, 'actions_sha256': 'y' * 64,
              'admitted_count': 24,
              'components': [{'component': 'SEP.2026-11-01.' + SESSION,
                              'content_sha256': 'p' * 64}]}
    sources = {'o' * 64: source, 'n' * 64: {**source,
               'admitted_count': 25,
               'components': [{'component': 'SEP.2026-11-01.' + SESSION,
                               'content_sha256': 'q' * 64}]},
               'r' * 64: {'tickers': [{'permaticker': SELECTED,
                    'ticker': 'SELECTED', 'firstpricedate': CURSOR,
                    'lastpricedate': SESSION}]}}
    bars = {'old-candidate': [_bar('other-id')],
            'new-candidate': [_bar('other-id'), _bar(SELECTED)]}
    dates = [str(day) for day in window.sessions]
    blocks = {candidate: {('BARS', day): 'h' * 64 for day in dates}
              | {('BENCHMARKS', day): 'b' * 64 for day in dates}
              for candidate in bars}
    blocks['new-candidate'][('BARS', SESSION)] = 'j' * 64

    class Connection:
        def execute(self, statement, params):
            if statement.startswith('SELECT kind,session,block_sha256 FROM sentinel_candidate_blocks'):
                return SimpleNamespace(fetchall=lambda: [(*key, sha)
                    for key, sha in sorted(blocks[params[0]].items())])
            assert statement.startswith('SELECT block_sha256 FROM sentinel_candidate_blocks')
            return SimpleNamespace(fetchone=lambda: (blocks[params[0]].get((params[1], params[2])),))

    monkeypatch.setattr(operational_snapshot, '_alpaca_policy',
                        lambda _conn, _manifest: operational_snapshot._MERGER_ALPACA_POLICY)
    monkeypatch.setattr(normalized_layout, 'require_layout', lambda *_args: None)
    monkeypatch.setattr(rolling_store, 'load_evidence', lambda _conn, sha: sources[sha])
    monkeypatch.setattr(rolling_store, 'read_bars',
                        lambda _conn, candidate, **_kwargs: iter(bars[candidate]))
    monkeypatch.setattr(rolling_jobs, 'status', lambda _conn, _job: {
        'request': rolling_jobs.PreparationRequest(window=window,
            expected_publication_version=19, strategy_sha256=digest('selected strategy'),
            dependencies_sha256='d' * 64).model_dump(mode='json')})
    monkeypatch.setattr(price_completion, '_checkpoint_proof', lambda *_args: {
        'observation_id': 'obs', 'checkpoint_session': CURSOR,
        'checkpoint_sha256': 'c' * 64, 'checkpoint_record_sha256': 'e' * 64,
        'checkpoint_publication_sha256': digest(prior_day.to_dict())})
    monkeypatch.setattr(price_completion, '_prior_day_publication',
                        lambda *_args: prior_day)
    kwargs = dict(older={'candidate_id': 'old-candidate', 'job_id': 'old-job'},
        old_manifest=old, new_manifest=new)
    return Connection(), previous, request, kwargs, bars, blocks, sources


def _edge(conn, previous, request, kwargs):
    return price_completion.edge_fields(
        conn, previous, 'new-candidate', request, **kwargs)


def test_exact_selected_bar_completion_creates_separate_authenticated_edge(monkeypatch):
    conn, previous, request, kwargs, _bars, _blocks, _sources = _case(monkeypatch)
    edge = _edge(conn, previous, request, kwargs)
    assert edge['schema'] == price_completion.SCHEMA
    assert edge['selected_security_id'] == SELECTED
    assert edge['prior_state_sha256'] == 'a' * 64
    assert edge['added_bar_keys_sha256'] == digest([[SESSION, SELECTED]])
    assert edge['added_bar_count'] == 1
    assert edge['prior_target_block_sha256'] == 'h' * 64
    assert edge['successor_target_block_sha256'] == 'j' * 64
    assert edge['superseded_snapshot_id'] == '1' * 64
    assert edge['successor_snapshot_id'] == '2' * 64


def test_price_completion_requires_stable_other_component_content(monkeypatch):
    conn, previous, request, kwargs, _bars, _blocks, sources = _case(monkeypatch)
    old_component = {'component': 'SFP', 'content_sha256': 'b' * 64,
                     'rows': 300, 'evidence': {'observed_at': 'before'}}
    sources['o' * 64]['components'].append(old_component)
    sources['n' * 64]['components'].append({**old_component,
        'evidence': {'observed_at': 'after'}})
    assert _edge(conn, previous, request, kwargs)['schema'] == price_completion.SCHEMA
    sources['n' * 64]['components'][-1] = {**old_component,
        'content_sha256': 'c' * 64}
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED'):
        _edge(conn, previous, request, kwargs)


def test_after_open_conversion_only_preserves_other_bars(monkeypatch):
    conn, _previous, _request, kwargs, bars, _blocks, sources = _case(monkeypatch)
    old = kwargs['old_manifest']
    new = kwargs['new_manifest']
    old.reference_sha256 = 'u' * 64
    new.reference_sha256 = 'v' * 64
    conversion = {'old_security_id': SELECTED,
                  'successor_security_id': 'successor-id',
                  'effective_session': SESSION,
                  'record_id': 'native-merger'}
    ticker = lambda sid: {'permaticker': sid, 'ticker': sid,
                          'firstpricedate': CURSOR, 'lastpricedate': SESSION}
    sources['u' * 64] = {'tickers': [ticker(SELECTED), ticker('other-id')],
                         'actions': [], 'merger_conversions': [],
                         'identity_bindings': []}
    sources['v' * 64] = {'tickers': [ticker('other-id'), ticker('successor-id')],
                         'actions': [], 'merger_conversions': [conversion],
                         'identity_bindings': []}
    sources['o' * 64]['merger_conversions_sha256'] = digest([])
    sources['n' * 64]['merger_conversions_sha256'] = digest([conversion])
    for key, action, sep in (('o' * 64, 'a' * 64, 'p' * 64),
                             ('n' * 64, 'z' * 64, 'q' * 64)):
        sources[key]['components'] = [
            {'component': 'TICKERS', 'content_sha256': 't' * 64, 'rows': 25},
            {'component': 'ACTIONS', 'content_sha256': action, 'rows': 1},
            {'component': 'SEP.2026-11-01.' + SESSION,
             'content_sha256': sep, 'rows': 25},
            {'component': 'SFP', 'content_sha256': 'b' * 64, 'rows': 300}]
    bars['old-candidate'] = [_bar('other-id'), _bar(SELECTED)]
    bars['new-candidate'] = [_bar('other-id'), _bar('successor-id')]
    assert price_completion._recovery_price_change(conn,
        old_candidate='old-candidate', new_candidate='new-candidate',
        old_manifest=old, new_manifest=new, session=SESSION,
        selected={SELECTED}) is None
    bars['new-candidate'] = [_bar('other-id', close=12.), _bar('successor-id')]
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='CURRENT_INFORMATION_SELECTED_WITNESS_HISTORY_CHANGED'):
        price_completion._recovery_price_change(conn,
            old_candidate='old-candidate', new_candidate='new-candidate',
            old_manifest=old, new_manifest=new, session=SESSION,
            selected={SELECTED})
    bars['new-candidate'] = [_bar('other-id')]
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='CURRENT_INFORMATION_SELECTED_WITNESS_PENDING'):
        price_completion._recovery_price_change(conn,
            old_candidate='old-candidate', new_candidate='new-candidate',
            old_manifest=old, new_manifest=new, session=SESSION,
            selected={SELECTED})


def test_after_open_recovery_allows_refreshed_identity_proof_but_not_actions(monkeypatch):
    conn, _previous, _request, kwargs, _bars, _blocks, sources = _case(monkeypatch)
    sources['r' * 64]['actions'] = []
    sources['r' * 64]['merger_conversions'] = []
    sources['o' * 64]['components'].insert(0, {
        'component': 'TICKERS', 'content_sha256': 'k' * 64, 'rows': 25})
    sources['n' * 64]['components'].insert(0, {
        'component': 'TICKERS', 'content_sha256': 'l' * 64, 'rows': 25})
    assert price_completion._recovery_price_change(conn,
        old_candidate='old-candidate', new_candidate='new-candidate',
        old_manifest=kwargs['old_manifest'], new_manifest=kwargs['new_manifest'],
        session=SESSION, selected={SELECTED}) is None
    sources['o' * 64]['components'].append({
        'component': 'ACTIONS', 'content_sha256': 'a' * 64, 'rows': 0})
    sources['n' * 64]['components'].append({
        'component': 'ACTIONS', 'content_sha256': 'z' * 64, 'rows': 1})
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='CURRENT_INFORMATION_SELECTED_WITNESS_SOURCE_CHANGED'):
        price_completion._recovery_price_change(conn,
            old_candidate='old-candidate', new_candidate='new-candidate',
            old_manifest=kwargs['old_manifest'], new_manifest=kwargs['new_manifest'],
            session=SESSION, selected={SELECTED})


def test_after_open_recovery_accepts_only_materialized_conversion_terminal(monkeypatch):
    from sentinel import rolling_checkpoint, rolling_daily_checkpoint
    from sentinel.core import window_continuity

    cursor_pub = SimpleNamespace(version=19,
        to_dict=lambda: {'version': 19, 'window_end': CURSOR})
    checkpoint = SimpleNamespace(session=CURSOR, state_sha256='a' * 64,
        publication=cursor_pub.to_dict(), snapshot={'candidate_id': 'prior',
        'snapshot_id': 'p' * 64}, observation_id='obs', record_sha256='e' * 64)
    state = SimpleNamespace(last_processed_session=CURSOR)
    target = SimpleNamespace(version=20)
    request = rolling_jobs.PreparationRequest(window=PriceWindow.through(SESSION),
        cursor=date.fromisoformat(CURSOR), expected_publication_version=20,
        strategy_sha256=digest('selected strategy'), dependencies_sha256='d' * 64,
        price_completion_intent={'security_id': SELECTED,
                                 'prior_state_sha256': 'a' * 64})
    monkeypatch.setattr(rolling_daily_checkpoint, 'read', lambda _conn: checkpoint)
    monkeypatch.setattr(rolling_checkpoint, 'read', lambda _conn: checkpoint)
    monkeypatch.setattr(price_completion, '_publication_at', lambda *_args: cursor_pub)
    monkeypatch.setattr(operational_snapshot, '_bound',
                        lambda _conn, _pub: checkpoint.snapshot)
    monkeypatch.setattr(price_completion, '_shadow_record', lambda *_a, **_k: state)
    monkeypatch.setattr(price_completion, '_recovery_predecessor',
                        lambda *_a, **_k: target)
    monkeypatch.setattr(price_completion, 'recovery_gap',
                        lambda *_a, **_k: {SELECTED})
    monkeypatch.setattr(operational_snapshot, '_bound_and_manifest',
                        lambda *_a: ({'candidate_id': 'old'}, object()))
    monkeypatch.setattr(price_completion, '_recovery_price_change',
                        lambda *_a, **_k: None)
    terminal = SimpleNamespace(security_id=SELECTED)
    monkeypatch.setattr(window_continuity, 'prepare', lambda *_a, **_k:
                        (SimpleNamespace(bars=(), terminal_events=(terminal,)), {}, {}))
    manifest = SimpleNamespace(snapshot_id='n' * 64)
    proof = price_completion.recovery_proof(None, request, 'new', manifest)
    assert proof['selected_security_id'] == SELECTED
    monkeypatch.setattr(window_continuity, 'prepare', lambda *_a, **_k:
                        (SimpleNamespace(bars=(), terminal_events=()), {}, {}))
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='CURRENT_INFORMATION_SELECTED_WITNESS_PENDING'):
        price_completion.recovery_proof(None, request, 'new', manifest)


def test_existing_conversion_recovers_when_successor_close_arrives(monkeypatch):
    conn, _previous, _request, kwargs, bars, _blocks, sources = _case(monkeypatch)
    conversion = {'old_security_id': SELECTED, 'successor_security_id': 'successor-id',
                  'effective_session': SESSION, 'record_id': 'native-merger'}
    sources['r' * 64]['actions'] = []
    sources['r' * 64]['merger_conversions'] = [conversion]
    for key in ('o' * 64, 'n' * 64):
        sources[key]['merger_conversions_sha256'] = digest([conversion])
        sources[key]['components'].insert(0, {
            'component': 'TICKERS', 'content_sha256': 't' * 64, 'rows': 25})
    bars['new-candidate'] = [_bar('other-id'), _bar('successor-id')]
    assert price_completion._recovery_price_change(conn,
        old_candidate='old-candidate', new_candidate='new-candidate',
        old_manifest=kwargs['old_manifest'], new_manifest=kwargs['new_manifest'],
        session=SESSION, selected={SELECTED}) is None
    kwargs['new_manifest'].reference_sha256 = 'z' * 64
    sources['z' * 64] = {**sources['r' * 64], 'merger_conversions': [
        {**conversion, 'record_id': 'changed-merger'}]}
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='CURRENT_INFORMATION_SELECTED_WITNESS_CONVERSION_CHANGED'):
        price_completion._recovery_price_change(conn,
            old_candidate='old-candidate', new_candidate='new-candidate',
            old_manifest=kwargs['old_manifest'], new_manifest=kwargs['new_manifest'],
            session=SESSION, selected={SELECTED})


def test_price_edge_replays_after_checkpoint_advances_without_shadow_state_scan(monkeypatch):
    conn, previous, request, kwargs, _bars, _blocks, _sources = _case(monkeypatch)
    edge = _edge(conn, previous, request, kwargs)
    monkeypatch.setattr(price_completion, '_checkpoint_proof',
                        lambda *_args: pytest.fail('current checkpoint was reread'))
    monkeypatch.setattr(price_completion, '_shadow_record',
                        lambda *_args, **_kwargs: pytest.fail('prior state was rescanned'))
    monkeypatch.setattr(price_completion, '_candidate_completion',
                        lambda *_args, **_kwargs: pytest.fail('target bars were rescanned'))
    assert price_completion.edge_fields(
        conn, previous, 'new-candidate', request, edge=edge, **kwargs) == edge


def test_pre_upgrade_missing_reference_cannot_broaden_price_completion_edge(monkeypatch):
    conn, previous, request, kwargs, _bars, _blocks, sources = _case(monkeypatch)
    sources['r' * 64] = {'tickers': [{'permaticker': 'other-id',
        'ticker': 'OTHER', 'firstpricedate': CURSOR, 'lastpricedate': SESSION}]}
    kwargs['new_manifest'] = SimpleNamespace(**{
        **vars(kwargs['new_manifest']), 'reference_sha256': 'z' * 64})
    sources['z' * 64] = {'tickers': [*sources['r' * 64]['tickers'],
        {'permaticker': SELECTED, 'ticker': 'SELECTED',
         'firstpricedate': CURSOR, 'lastpricedate': SESSION}]}
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED'):
        _edge(conn, previous, request, kwargs)


@pytest.mark.parametrize('fault,reason', [
    ('unchanged', 'SAME_SESSION_PRICE_COMPLETION_REQUIRED'),
    ('other_only', 'SAME_SESSION_PRICE_COMPLETION_REQUIRED'),
    ('changed_old', 'SAME_SESSION_PRICE_COMPLETION_HISTORY_CHANGED'),
    ('removed_old', 'SAME_SESSION_PRICE_COMPLETION_HISTORY_CHANGED'),
    ('older_block', 'SAME_SESSION_PRICE_COMPLETION_HISTORY_CHANGED'),
    ('changed_benchmark', 'SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED'),
    ('changed_reference', 'SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED'),
    ('changed_action', 'SAME_SESSION_PRICE_COMPLETION_SOURCE_CHANGED'),
    ('wrong_admission_delta', 'SAME_SESSION_PRICE_COMPLETION_ADMISSION_CHANGED'),
    ('unchanged_sep', 'SAME_SESSION_PRICE_COMPLETION_SOURCE_EVIDENCE_UNCHANGED'),
    ('invalid_signal', 'SAME_SESSION_PRICE_COMPLETION_INVALID_PRICE'),
])
def test_price_completion_refuses_changed_or_insufficient_source(
        monkeypatch, fault, reason):
    conn, previous, request, kwargs, bars, blocks, sources = _case(monkeypatch)
    if fault == 'unchanged':
        bars['new-candidate'] = list(bars['old-candidate'])
    elif fault == 'other_only':
        bars['new-candidate'] = [*bars['old-candidate'], _bar('another-id')]
    elif fault == 'changed_old':
        bars['new-candidate'][0] = _bar('other-id', close=11.)
    elif fault == 'removed_old':
        bars['new-candidate'] = [_bar(SELECTED)]
    elif fault == 'older_block':
        blocks['new-candidate'][('BARS', CURSOR)] = 'z' * 64
    elif fault == 'changed_benchmark':
        kwargs['new_manifest'] = SimpleNamespace(**{
            **vars(kwargs['new_manifest']), 'benchmarks_sha256': 'z' * 64})
    elif fault == 'changed_reference':
        kwargs['new_manifest'] = SimpleNamespace(**{
            **vars(kwargs['new_manifest']), 'reference_sha256': 'z' * 64})
    elif fault == 'changed_action':
        sources['n' * 64] = {**sources['n' * 64], 'actions_sha256': 'z' * 64}
    elif fault == 'wrong_admission_delta':
        sources['n' * 64] = {**sources['n' * 64], 'admitted_count': 24}
    elif fault == 'unchanged_sep':
        sources['n' * 64] = {**sources['n' * 64],
            'components': sources['o' * 64]['components']}
    elif fault == 'invalid_signal':
        bars['new-candidate'][1] = _bar(SELECTED, signal=None)
    with pytest.raises(price_completion.PriceCompletionRefused, match=reason):
        _edge(conn, previous, request, kwargs)


def test_retired_completion_edge_stays_bound_to_selected_intent(monkeypatch):
    conn, previous, request, kwargs, _bars, _blocks, _sources = _case(monkeypatch)
    edge = _edge(conn, previous, request, kwargs)
    assert price_completion.retired_edge_fields(
        conn, previous, 'new-candidate', request, edge,
        old_retired=True, new_retired=True, **kwargs) == edge
    for changed in ({'selected_security_id': 'stranger'},
                    {'added_bar_count': 0},
                    {'checkpoint_publication_sha256': 'z' * 64}):
        with pytest.raises(price_completion.PriceCompletionRefused):
            price_completion.retired_edge_fields(
                conn, previous, 'new-candidate', request, {**edge, **changed},
                old_retired=True, new_retired=True, **kwargs)


@pytest.mark.parametrize('role,accepted', [('selected_only', True),
                                           ('held_and_selected', False),
                                           ('not_selected', False)])
def test_shadow_record_proves_selected_only_role(monkeypatch, role, accepted):
    from sentinel import shadow_observation
    from sentinel.core.session import SessionState

    publication = SimpleNamespace(to_dict=lambda: {'version': 19, 'window': CURSOR})
    state = SimpleNamespace(state_hash='a' * 64, last_processed_session=CURSOR,
        median5={'selected': [SELECTED]} if role != 'not_selected' else {'selected': []},
        wealth_core={'episodes': {'0': {'security_id': SELECTED}}}
                    if role == 'held_and_selected' else {}, pending=[])
    monkeypatch.setattr(SessionState, 'from_dict', lambda _raw: state)
    payload = {'observation_id': 'obs', 'session': CURSOR,
        'state_sha256': 'a' * 64, 'state': {'fixture': 'state'},
        'publication': {'publication': publication.to_dict()}}
    record_sha = shadow_observation._sha256(payload)
    raw = {**payload, 'record_sha256': record_sha}

    class Store:
        def __init__(self, _conn, **_kwargs):
            pass

        def _name(self, session):
            return session

        def _streamed_row(self, name, _field):
            return name, raw

    monkeypatch.setattr(shadow_observation, 'PostgresShadowObservationStore', Store)
    proof = dict(observation_id='obs', session=CURSOR, state_sha256='a' * 64,
                 record_sha256=record_sha, security_id=SELECTED,
                 prior_publication=publication)
    if accepted:
        assert price_completion._shadow_record(None, **proof) is state
    else:
        with pytest.raises(price_completion.PriceCompletionRefused,
                           match='PRICE_COMPLETION_SELECTED_WITNESS_UNPROVEN'):
            price_completion._shadow_record(None, **proof)


def test_checkpoint_proof_rejects_state_hash_mismatch_before_source_comparison(monkeypatch):
    from sentinel import rolling_checkpoint, rolling_daily_checkpoint

    actual_checkpoint_proof = price_completion._checkpoint_proof
    conn, previous, request, _kwargs, _bars, _blocks, _sources = _case(monkeypatch)
    prior_day = SimpleNamespace(window_end=CURSOR,
        to_dict=lambda: {'version': 19, 'window': CURSOR})
    checkpoint = SimpleNamespace(session=CURSOR, state_sha256='wrong',
        publication=prior_day.to_dict(), snapshot={'candidate_id': 'prior'},
        observation_id='obs', record_sha256='e' * 64)
    monkeypatch.setattr(rolling_daily_checkpoint, 'read', lambda _conn: checkpoint)
    monkeypatch.setattr(rolling_checkpoint, 'read', lambda _conn: None)
    with pytest.raises(price_completion.PriceCompletionRefused,
                       match='PRICE_COMPLETION_CHECKPOINT_CHANGED'):
        actual_checkpoint_proof(conn, previous, request)
