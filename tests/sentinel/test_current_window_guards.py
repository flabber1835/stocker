"""Small falsifiers for candidate isolation and input ownership boundaries."""
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from datetime import date
import sys

import pytest

from sentinel.core.history import CurrentWindowProof, require_history_compatible
from sentinel.core.window_features import Signal, WindowFeatures, install, protected
from sentinel.core.window_material import (
    FEATURE_SCHEMA, LEGACY_FEATURE_SCHEMA, compile_rows)
from sentinel.core.session import FEED_DEPENDENCY_POLICY_V2, _path_dependent_security_ids
from sentinel.feed import calendar, source_authority
from sentinel.feed.rolling_contract import CanonicalBar
from sentinel.feed.source_wait import SourceCoveragePending
from stock_strategy_shared.wealth_core.feed import Feed, SecurityMeta, SecuritySeries, VendorBar
from stock_strategy_shared.wealth_core.window_signals import feature


DAY = '2026-09-14'


def coverage(missing, *, current_window=True):
    rows = [dict(table='SEP', permaticker=str(i), ticker=f'T{i}', category='Domestic Common Stock',
                 firstpricedate=DAY, lastpricedate=DAY) for i in range(100)]
    projection = source_authority.SeedListingProjection(rows, source_digest='a'*64)
    accumulator = source_authority.SeedCoverageAccumulator(projection, lambda t, d: t[1:], exceptions={})
    try:
        for row in rows[missing:]:
            accumulator.add(dict(ticker=row['ticker'], date=DAY, open=10., close=10., volume=1e6))
        return accumulator.require_complete(date_from=DAY, date_to=DAY, current_window=current_window)
    finally:
        accumulator.close()


def test_isolated_omission_needs_no_reviewed_ticker_exception():
    result = coverage(1)
    assert result['missing_eligible_total'] == 1
    assert result['reviewed_exceptions_applied_total'] == 0


@pytest.mark.parametrize('missing,current', [(2, True), (100, True), (1, False)])
def test_partial_export_and_legacy_gaps_refuse(missing, current):
    with pytest.raises(SourceCoveragePending):
        coverage(missing, current_window=current)


def test_gap_excludes_candidate_until_127_consecutive_closes_return():
    series = SecuritySeries('1', 'ABC', 'SID:1')
    meta = SecurityMeta('1', 'ABC', 'Domestic Common Stock', '1', first_session='2025-01-01')
    days = calendar.previous_sessions(DAY, 300)
    for i, day in enumerate(days):
        if i == 170:
            continue
        series.append(VendorBar(day, '1', 'ABC', 100.+i, 100.+i, 1e6, signal_close=100.+i),
                      i, published_signal=True)
        if i == 296:
            assert not feature(series, meta, index=i, session=day).eligible
        if i == 297:
            assert feature(series, meta, index=i, session=day).eligible


@pytest.mark.parametrize('missing', [None, 170, 180])
def test_compact_window_matches_full_series_and_keeps_exact_owned_history(monkeypatch, missing):
    from tests.sentinel.test_economic_implementation_boundary import window_predecessor_source

    reference = ModuleType('qualification_window_predecessor')
    monkeypatch.setitem(sys.modules, reference.__name__, reference)
    exec(compile(window_predecessor_source(), 'window-material-516c44e53.py.txt', 'exec'), reference.__dict__)

    days = calendar.previous_sessions(DAY, 300)
    prior = SimpleNamespace(state_hash='a'*64, wealth_core={}, pending=[], median5={'selected': ['1']})
    manifest = SimpleNamespace(window=SimpleNamespace(sessions=days), snapshot_id='b'*64)
    meta = SecurityMeta('1', 'XYZ', 'Domestic Common Stock', '1', first_session='2024-01-01')
    rows = []
    for index, day in enumerate(days):
        if index == missing:
            continue
        item = CanonicalBar(security_id='1', session=date.fromisoformat(day),
            ticker='ABC' if index < 200 else 'XYZ', close_signal=101 + index / 4,
            close_unadjusted=(101 + index / 4) / (1 if index < 200 else 2),
            open_unadjusted=40, volume=1_000_000, split_ratio=2 if index == 200 else 1,
            dividend_per_share=0)
        rows.append(item)
    extra = [row.model_copy(update={'security_id': '2', 'ticker': 'ALT', 'volume': None}) for row in rows]
    extra += [row.model_copy(update={'security_id': '3', 'ticker': 'DEL'}) for row in rows[:-1]]
    metadata = {'1': meta,
                '2': SecurityMeta('2', 'ALT', 'Domestic Common Stock', '2', first_session='2024-01-01'),
                '3': SecurityMeta('3', 'DEL', 'Domestic Common Stock', '3', first_session='2024-01-01')}
    inputs = dict(prior=prior, manifest=manifest, metadata=metadata,
        resolve_identity=lambda label, day: {'ALT': '2', 'DEL': '3'}.get(label, '1'),
        publication_version=2, session=DAY)
    expected = reference.compile_rows(**inputs, rows=rows + extra)
    by_session = sorted(rows + extra, key=lambda row: (row.session, row.security_id))
    actual = compile_rows(**inputs, rows=by_session)
    new_wire = actual.model_dump(mode='json', by_alias=True)
    old_wire = expected.model_dump(mode='json', by_alias=True)
    assert new_wire.pop('schema') == FEATURE_SCHEMA
    assert old_wire.pop('schema') == LEGACY_FEATURE_SCHEMA
    assert new_wire == old_wire
    assert actual.sha256 != expected.sha256
    assert actual.histories['1'] == tuple(row for row in rows if days[39] <= str(row.session) < days[-1])
    assert actual.signals[0].eligible == (missing != 180)
    assert [signal.security_id for signal in actual.signals] == ['1', '2']
    with pytest.raises(ValueError, match='CURRENT_WINDOW_PRICE_ORDER_CHANGED'):
        compile_rows(**inputs, rows=[by_session[0], *by_session])

    rows[0] = rows[0].model_copy(update={'close_signal': None})
    for compiler in (reference.compile_rows, compile_rows):
        with pytest.raises(ValueError, match='requires a published signal-domain close'):
            compiler(**inputs, rows=rows + extra)


def input_pair(*, schema=FEATURE_SCHEMA):
    axis = calendar.previous_sessions(DAY, 300)
    prior = SimpleNamespace(state_hash='a'*64, last_processed_session=axis[-2],
        wealth_core={}, pending=[], median5={})
    row = VendorBar(DAY, '1', 'ABC', 100., 100., 1e6, signal_close=50.)
    signal = Signal(security_id='1', ticker='ABC', issuer_id='SID:1', closes=(50.,), raw_close=100.,
        eligible=False, eligibility_reason='SNAPSHOT_INPUT_UNAVAILABLE', certified_signals=None)
    material = WindowFeatures(schema=schema, snapshot_sha256='b'*64, prior_state_sha256=prior.state_hash,
        publication_version=2, sessions=tuple(axis), signals=(signal,), histories={})
    proof = CurrentWindowProof(prior_version=1, publication_version=2, prior_session=axis[-2],
        session=DAY, prior_state_sha256=prior.state_hash, snapshot_sha256='b'*64,
        features_sha256=material.sha256, protected_economics_sha256='c'*64).model_dump(by_alias=True)
    published = SimpleNamespace(window_features=material.model_dump(mode='json', by_alias=True),
        data_version=2, session=DAY, history_proof=proof, bars=(row,), signal_basis_anchors={})
    return prior, published


def _bind_feature_hash(published):
    material = WindowFeatures.model_validate(published.window_features)
    published.history_proof['features_sha256'] = material.sha256


def test_legacy_feature_input_keeps_its_exact_cooldown_dependency_set():
    prior, published = input_pair(schema=LEGACY_FEATURE_SCHEMA)
    prior.wealth_core = {'security_cooldowns': {'EXITED': 3}}
    assert protected(prior, feature_schema=LEGACY_FEATURE_SCHEMA) == {'EXITED'}
    assert protected(prior) == set()

    feed = Feed({})
    feed._session_index = 298
    feed.series['EXITED'] = SecuritySeries('EXITED', 'OLD', 'SID:EXITED')
    published.window_features['histories'] = {'EXITED': []}
    _bind_feature_hash(published)
    install(feed, prior=prior, published=published)
    assert 'EXITED' in feed.series

    del published.window_features['histories']['EXITED']
    _bind_feature_hash(published)
    with pytest.raises(ValueError, match='CURRENT_WINDOW_LIVE_DEPENDENCIES_CHANGED'):
        install(feed, prior=prior, published=published)


def test_new_feature_input_rejects_cooldown_history_and_schema_swap():
    prior, published = input_pair()
    prior.wealth_core = {'security_cooldowns': {'EXITED': 3}}
    feed = Feed({})
    feed._session_index = 298
    published.window_features['histories'] = {'EXITED': []}
    _bind_feature_hash(published)
    with pytest.raises(ValueError, match='CURRENT_WINDOW_LIVE_DEPENDENCIES_CHANGED'):
        install(feed, prior=prior, published=published)

    published.window_features['histories'] = {}
    _bind_feature_hash(published)
    published.window_features['schema'] = LEGACY_FEATURE_SCHEMA
    with pytest.raises(ValueError, match='CURRENT_WINDOW_FEATURE_PROOF_CHANGED'):
        install(feed, prior=prior, published=published)


def test_cooldown_only_identity_ages_without_a_new_price_or_anchor():
    from stock_strategy_shared.wealth_core.state import PortfolioState
    from sentinel.core.kernel import _retained_state_inputs

    prior, published = input_pair()
    prior.wealth_core = {'security_cooldowns': {'EXITED': 3}}
    assert _path_dependent_security_ids(prior.wealth_core, prior.pending) == {'EXITED'}
    assert protected(prior) == set()

    # The published current session has no EXITED bar or price history. The
    # identity remains in canonical state, while current-window installation
    # need not reconcile a price basis for a security with no economic role.
    feed = Feed({})
    feed._session_index = 298
    install(feed, prior=prior, published=published)
    assert 'EXITED' not in feed.series

    # A newly committed current-window state discards the exited security's
    # cached price and mark even when the just-finished session still held it.
    exited = SecuritySeries('EXITED', 'OLD', 'SID:EXITED',
        sessions=[DAY], session_indices=[298], signal_closes=[10.],
        raw_closes=[10.], volumes=[1_000_000.])
    feed.series['EXITED'] = exited
    image, marks = _retained_state_inputs(feed, {'EXITED': 10.},
        prior.wealth_core, [], None, {'market_input_policy': 'CURRENT_WINDOW_V1'},
        FEED_DEPENDENCY_POLICY_V2)
    assert 'EXITED' not in image['series']
    assert 'EXITED' not in marks
    selected_image, _ = _retained_state_inputs(feed, {'EXITED': 10.},
        prior.wealth_core, [], {'selected': ['EXITED']},
        {'market_input_policy': 'CURRENT_WINDOW_V1'}, FEED_DEPENDENCY_POLICY_V2)
    assert 'EXITED' in selected_image['series']

    book = PortfolioState.fresh(1_000)
    book.security_cooldowns['EXITED'] = prior.wealth_core['security_cooldowns']['EXITED']
    book = PortfolioState.from_dict(book.to_dict())
    book.age_one_session({})
    assert book.security_cooldowns == {'EXITED': 4}


def test_selected_only_anchor_survives_two_current_window_state_images():
    from sentinel.core.kernel import _retained_state_inputs
    from sentinel.core.session import _feed_from_dict
    from stock_strategy_shared.wealth_core.eligibility import EligibilityConfig

    yesterday = calendar.previous_sessions(DAY, 2)[0]
    meta = SecurityMeta('WITNESS', 'WIT', 'Domestic Common Stock',
                        'WITNESS', first_session=yesterday)
    feed = Feed({'WITNESS': meta})
    feed._session_index = 298
    feed.series['WITNESS'] = SecuritySeries('WITNESS', 'WIT', 'SID:WITNESS',
        sessions=[yesterday], session_indices=[298], signal_closes=[10.],
        raw_closes=[10.], volumes=[1_000_000.],
        signal_basis_anchor=[yesterday, 10., 10.])
    identity = {'market_input_policy': 'CURRENT_WINDOW_V1'}
    first, marks = _retained_state_inputs(feed, {'WITNESS': 10.}, {}, [],
        {'selected': ['WITNESS']}, identity, FEED_DEPENDENCY_POLICY_V2)
    assert first['series']['WITNESS']['signal_basis_anchor'] == [yesterday, 10., 10.]
    assert marks == {}
    restored = _feed_from_dict(first, {'WITNESS': meta}, EligibilityConfig())
    second, second_marks = _retained_state_inputs(restored, marks, {}, [],
        {'selected': ['WITNESS']}, identity, FEED_DEPENDENCY_POLICY_V2)
    assert second['series']['WITNESS'] == first['series']['WITNESS']
    assert second_marks == {}


@pytest.mark.parametrize('role', ['held', 'reserved', 'pending', 'terminal', 'selected'])
def test_cooldown_identity_with_a_price_dependent_role_still_requires_history(role):
    prior, published = input_pair()
    prior.wealth_core = {'security_cooldowns': {'EXITED': 3}}
    if role == 'held':
        prior.wealth_core['episodes'] = {'0': {'security_id': 'EXITED'}}
    elif role == 'reserved':
        prior.wealth_core['slots'] = {'0': {'reserved_for': 'EXITED'}}
    elif role == 'pending':
        prior.pending = [{'security_id': 'EXITED'}]
    elif role == 'terminal':
        prior.wealth_core['sessions_since_valid_mark'] = {'EXITED': 1}
    else:
        prior.median5 = {'selected': ['EXITED']}
    assert protected(prior) == {'EXITED'}

    feed = Feed({})
    feed._session_index = 298
    with pytest.raises(ValueError, match='CURRENT_WINDOW_LIVE_DEPENDENCIES_CHANGED'):
        install(feed, prior=prior, published=published)


@pytest.mark.parametrize('fault', ['state', 'features', 'snapshot', 'keys', 'price'])
def test_window_install_refuses_unbound_or_inconsistent_inputs(fault):
    prior, published = input_pair()
    feed = Feed({})
    feed._session_index = 298
    if fault == 'state':
        prior.state_hash = 'd'*64
    elif fault == 'features':
        published.window_features['signals'][0]['eligible'] = True
    elif fault == 'snapshot':
        published.history_proof['snapshot_sha256'] = 'd'*64
    elif fault == 'keys':
        published.bars = ()
    else:
        published.bars = (replace(published.bars[0], raw_close=101.),)
    with pytest.raises(ValueError, match='CURRENT_WINDOW_'):
        install(feed, prior=prior, published=published)


def test_window_continuity_cannot_skip_or_replace_prior_state():
    prior, published = input_pair()
    args = dict(prior_version=1, last_processed_session=prior.last_processed_session,
        version=2, proof=published.history_proof, prior_state_sha256=prior.state_hash, session=DAY)
    require_history_compatible(**args)
    for change in ({'prior_state_sha256': 'd'*64}, {'version': 3}, {'session': calendar.next_session(DAY)}):
        with pytest.raises(ValueError, match='BINDING_CHANGED'):
            require_history_compatible(**{**args, **change})


def test_late_cash_is_forward_input_while_structural_history_still_refuses():
    from sentinel.core.window_continuity import protected_economics
    def execute(statement, params=()):
        # The direct mutation runner exercises the real optional-layout guard,
        # including the absence of installation markers and orphaned objects.
        if statement.startswith(('SELECT count(*) FROM pg_class ',
                                 'SELECT count(*) FROM pg_proc ',
                                 'SELECT count(*) FROM pg_trigger ',
                                 'SELECT count(*) FROM pg_event_trigger ')):
            return SimpleNamespace(fetchone=lambda: (0,))
        if statement == "SELECT to_regclass('public.sentinel_processed_sessions')":
            return SimpleNamespace(fetchone=lambda: (None,))
        if statement == "SELECT to_regprocedure('public.sentinel_operational_installation_guard()') IS NOT NULL":
            return SimpleNamespace(fetchone=lambda: (False,))
        assert statement.startswith('SELECT session,security_id,split_ratio,dividend_per_share ')
        assert 'FROM sentinel_snapshot_bars WHERE candidate_id=%s' in statement
        return SimpleNamespace(fetchall=lambda: [])

    conn = SimpleNamespace(execute=execute)
    resolver = SimpleNamespace(resolve=lambda ticker, day: '1' if ticker == 'ABC' else None)
    previous = SimpleNamespace(actions=[], resolver=resolver, candidate_id='old')
    current = SimpleNamespace(actions=[('source', {'ticker': 'ABC', 'date': DAY,
        'action': 'dividend', 'value': 1}, None)], resolver=resolver, candidate_id='new')
    # The same correction is immaterial to an unheld candidate.
    protected_economics(conn, previous=previous, current=current, live=set(), start=DAY, cursor=DAY)
    protected_economics(conn, previous=previous, current=current, live={'1'}, start=DAY, cursor=DAY)
    current.actions[0][1]['action'] = 'split'
    with pytest.raises(RuntimeError, match='RETAINED_ECONOMIC_EVENT_CHANGED'):
        protected_economics(conn, previous=previous, current=current, live={'1'}, start=DAY, cursor=DAY)


def test_snapshot_feature_override_cannot_skip_an_index():
    from stock_strategy_shared.wealth_core.median5 import fresh
    _, published = input_pair()
    feed = Feed({'1': SecurityMeta('1', 'ABC', 'Domestic Common Stock', '1', first_session=DAY)})
    feed.median5_state = fresh()
    feed._session_index = 8
    feed.snapshot_security_bars = {'1': Signal.model_validate(published.window_features['signals'][0]).bar()}
    with pytest.raises(ValueError, match='adjacent strategy index'):
        feed.advance(DAY, published.bars)


@pytest.mark.parametrize('fault', [None, 'old_schema', 'warmup_count', 'formed', 'first_session', 'controller'])
def test_observation_authority_requires_selected_fresh_window(fault):
    from unittest.mock import patch
    from sentinel import observation_startup
    from sentinel.authority import AuthorityRefused, canonical_sha256
    from sentinel.strategy import production_strategy
    config, strategy = production_strategy()
    strategy = {k:v for k,v in strategy.items() if k != 'startup_policy'}
    proof = dict(schema=observation_startup.WINDOW_SCHEMA, warmup_sessions=299,
        measured_sessions=300, decision_session=DAY,
        first_session=calendar.previous_sessions(DAY, 300)[0])
    controller = config.digest
    if fault == 'old_schema':
        proof['schema'] = observation_startup.COLD_SCHEMA
    elif fault == 'warmup_count':
        proof['warmup_sessions'] = 252
    elif fault == 'formed':
        proof['formation'] = {'sessions': 126}
    elif fault == 'first_session':
        proof['first_session'] = DAY
    elif fault == 'controller':
        controller = '0'*64
    args = dict(strategy_sha256=canonical_sha256(strategy), controller_sha256=controller)
    # The mutation campaign calls this witness directly, outside pytest fixtures.
    with patch('sentinel.strategy.production_strategy', return_value=(config, strategy)):
        if fault is None:
            observation_startup.require(proof, **args)
        else:
            with pytest.raises(AuthorityRefused):
                observation_startup.require(proof, **args)
