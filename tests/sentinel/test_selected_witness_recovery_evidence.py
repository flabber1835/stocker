"""A marked recovery remains selectable after a later source frontier advances."""
from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from sentinel import rolling_reconstruction_evidence as evidence, strategy
from sentinel.core.cash_distributions import POLICY as CASH_POLICY
from sentinel.feed import calendar, operational_snapshot, rolling_jobs
from sentinel.feed.rolling_contract import PriceWindow, digest


SESSION = '2026-11-23'
CURSOR = '2026-11-20'
PRIOR_STATE = 'a' * 64
STRATEGY = {'selected_witness_recovery_test': 1}
PRIOR_STRATEGY = {**STRATEGY, 'cash_distribution_policy': CASH_POLICY,
                  'data_semantics_source_sha256': 'a' * 64}
ADMITTED_STRATEGY = {**PRIOR_STRATEGY, 'data_semantics_source_sha256': 'b' * 64}


def _case(monkeypatch, *, edge=False, marked_recoveries=1, newer_unmarked=False):
    opened, _ = calendar.session_window(calendar.next_session(SESSION))
    request = rolling_jobs.PreparationRequest(
        window=PriceWindow.through(SESSION),
        expected_publication_version=21 + 2 * (marked_recoveries - 1),
        cursor=date.fromisoformat(CURSOR),
        strategy_sha256=digest(STRATEGY),
        dependencies_sha256='d' * 64,
        price_completion_intent={'security_id': 'selected-id',
                                 'prior_state_sha256': PRIOR_STATE},
    )
    recovery_evidence = {'operational_recovery': {'policy': 'CURRENT_INFORMATION_RECOVERY_V1'}}
    if edge:
        recovery_evidence['operational_supersession'] = {'schema': 'recovery-edge'}
    # A later frontier separates each marked recovery from the next one.
    publications = [(20, 19, SESSION, {}), (21, 20, '2026-11-24', {})]
    for index in range(marked_recoveries):
        version = 22 + 2 * index
        publications.extend(((version, version - 1, SESSION, recovery_evidence),
            (version + 1, version,
             (date(2026, 11, 25) + timedelta(days=index)).isoformat(), {})))
    newest_recovery = 22 + 2 * (marked_recoveries - 1)

    class Connection:
        def execute(self, statement, params):
            if statement.startswith('SELECT 1 FROM sentinel_corpus_publications'):
                assert params == (SESSION, newest_recovery)
                return SimpleNamespace(fetchone=lambda: (1,) if newer_unmarked else None)
            assert "p.evidence ? 'operational_recovery'" in statement
            assert 'ORDER BY p.version DESC LIMIT 1' in statement
            assert params == (SESSION, 19)
            rows = [
                (version, previous, None, '2025-09-15', session, payload,
                 opened + timedelta(minutes=1))
                for version, previous, session, payload in publications
                if session == params[0] and version > params[1]
                and 'operational_recovery' in payload
            ]
            return SimpleNamespace(fetchall=lambda: sorted(rows, reverse=True)[:1])

    monkeypatch.setattr(strategy, 'production_strategy', lambda: (None, STRATEGY))
    monkeypatch.setattr(rolling_jobs, 'status', lambda _conn, job_id: {
        'request': request.model_dump(mode='json') if job_id == 'recovery-job' else None})
    monkeypatch.setattr(evidence, 'require_inputs', lambda _conn, pub: (
        {'job_id': 'recovery-job'} if pub.version == newest_recovery
        else pytest.fail('wrong recovery selected')))
    return Connection()


def test_lost_reply_reselects_recovery_behind_later_frontier(monkeypatch):
    conn = _case(monkeypatch)
    monkeypatch.setattr(operational_snapshot, 'require_supersession',
                        lambda *_args: pytest.fail('no correction edge exists'))
    for _ in range(2):
        pub, binding = evidence.select_recovery(
            conn, session=SESSION, previous_version=19,
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
            prior_strategy=STRATEGY)
        assert pub.version == 22
        assert pub.previous_version == 21
        assert binding == {'job_id': 'recovery-job'}


def test_newest_recovery_remains_selectable_after_nine_marked_publications(monkeypatch):
    conn = _case(monkeypatch, marked_recoveries=9)
    pub, binding = evidence.select_recovery(
        conn, session=SESSION, previous_version=19,
        cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
        prior_strategy=STRATEGY)
    assert pub.version == 38
    assert binding == {'job_id': 'recovery-job'}


def test_recovery_selection_replays_signed_same_session_edge(monkeypatch):
    conn = _case(monkeypatch, edge=True)
    checked = []
    monkeypatch.setattr(operational_snapshot, 'require_supersession',
                        lambda _conn, pub: checked.append(pub.version))
    pub, _ = evidence.select_recovery(
        conn, session=SESSION, previous_version=19,
        cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
        prior_strategy=STRATEGY)
    assert pub.version == 22
    assert checked == [22]


def test_damaged_recovery_edge_refuses_before_using_candidate(monkeypatch):
    conn = _case(monkeypatch, edge=True)

    def reject(_conn, _pub):
        raise operational_snapshot.OperationalSnapshotRefused(
            'OPERATIONAL_SUPERSESSION_CHANGED')

    monkeypatch.setattr(operational_snapshot, 'require_supersession', reject)
    monkeypatch.setattr(evidence, 'require_inputs',
                        lambda *_args: pytest.fail('candidate was used before edge proof'))
    with pytest.raises(operational_snapshot.OperationalSnapshotRefused,
                       match='OPERATIONAL_SUPERSESSION_CHANGED'):
        evidence.select_recovery(conn, session=SESSION, previous_version=19,
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
            prior_strategy=STRATEGY)


def test_newer_unmarked_target_refuses_before_using_marked_candidate(monkeypatch):
    conn = _case(monkeypatch, newer_unmarked=True)
    monkeypatch.setattr(evidence, 'require_inputs',
                        lambda *_args: pytest.fail('shadowed candidate was used'))
    with pytest.raises(evidence.InputsUnavailable,
                       match='CURRENT_INFORMATION_RECOVERY_NEWER_TARGET_PUBLICATION'):
        evidence.select_recovery(conn, session=SESSION, previous_version=19,
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
            prior_strategy=STRATEGY)


def _stale_strategy_case(monkeypatch):
    conn = _case(monkeypatch)
    request = rolling_jobs.PreparationRequest(
        window=PriceWindow.through(SESSION),
        expected_publication_version=21,
        cursor=date.fromisoformat(CURSOR),
        strategy_sha256=digest(PRIOR_STRATEGY),
        dependencies_sha256='d' * 64)
    monkeypatch.setattr(strategy, 'production_strategy',
                        lambda: (None, ADMITTED_STRATEGY))
    monkeypatch.setattr(rolling_jobs, 'status', lambda _conn, _job_id: {
        'request': request.model_dump(mode='json')})
    return conn


def test_authenticated_prior_strategy_recovery_requires_reacquisition(monkeypatch):
    conn = _stale_strategy_case(monkeypatch)
    validated = []

    def require(_conn, _pub, *, expected_strategy_sha256=None):
        validated.append(expected_strategy_sha256)
        if expected_strategy_sha256 is None:
            raise evidence.InputsUnavailable('CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED')
        assert expected_strategy_sha256 == digest(PRIOR_STRATEGY)
        return {'job_id': 'recovery-job'}

    monkeypatch.setattr(evidence, 'require_inputs', require)
    with pytest.raises(evidence.InputsUnavailable,
                       match='CURRENT_INFORMATION_RECOVERY_STALE_STRATEGY'):
        evidence.select_recovery(conn, session=SESSION, previous_version=19,
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
            prior_strategy=PRIOR_STRATEGY)
    assert validated == [None, digest(PRIOR_STRATEGY)]


def test_malformed_newest_prior_strategy_recovery_still_refuses(monkeypatch):
    conn = _stale_strategy_case(monkeypatch)
    validated = []

    def require(_conn, _pub, *, expected_strategy_sha256=None):
        validated.append(expected_strategy_sha256)
        raise evidence.InputsUnavailable('CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED')

    monkeypatch.setattr(evidence, 'require_inputs', require)
    with pytest.raises(evidence.InputsUnavailable,
                       match='CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED'):
        evidence.select_recovery(conn, session=SESSION, previous_version=19,
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE,
            prior_strategy=PRIOR_STRATEGY)
    assert validated == [None, digest(PRIOR_STRATEGY)]


def test_stale_marked_tip_cannot_fall_back_to_older_dated_publication(monkeypatch):
    from sentinel import rolling_initialization, rolling_recovery, rolling_runtime, shadow_budget
    from sentinel.core import window_policy
    from sentinel.feed import preparation_wait, price_completion

    class Connection:
        def __init__(self):
            self.rollbacks = 0
            self.commits = 0

        def rollback(self):
            self.rollbacks += 1

        def commit(self):
            self.commits += 1

    @contextmanager
    def pinned(_conn, *, commit):
        assert commit is False
        yield None, None

    prior = SimpleNamespace(state=SimpleNamespace(data_version=19,
        state_hash=PRIOR_STATE, strategy_identity=PRIOR_STRATEGY))
    checkpoint = SimpleNamespace(session=CURSOR, snapshot={'candidate_id': 'prior'})
    attempts = []
    monkeypatch.setattr(window_policy, 'enabled', lambda _strategy: True)
    monkeypatch.setattr(operational_snapshot, 'pinned', pinned)
    monkeypatch.setattr(rolling_runtime, '_closure', lambda _conn, _context:
                        (checkpoint, None, prior, object(), None))
    monkeypatch.setattr(operational_snapshot, '_current',
                        lambda _conn: SimpleNamespace(version=22))
    monkeypatch.setattr(price_completion, '_recovery_predecessor',
                        lambda *_args, **_kwargs: SimpleNamespace(version=22))
    monkeypatch.setattr(price_completion, 'recovery_gap',
                        lambda *_args, **_kwargs: set())
    def stale_recovery(*_args, **_kwargs):
        raise evidence.InputsUnavailable('CURRENT_INFORMATION_RECOVERY_STALE_STRATEGY')

    monkeypatch.setattr(evidence, 'select_recovery', stale_recovery)
    monkeypatch.setattr(evidence, 'select',
                        lambda *_args, **_kwargs: (
                            SimpleNamespace(version=20), {'candidate_id': 'older-dated'}))
    monkeypatch.setattr(operational_snapshot, 'enqueue_reconstruction',
                        lambda *_args, **kwargs: attempts.append(kwargs) or 'fresh-job')
    monkeypatch.setattr(rolling_initialization, '_context',
                        lambda *_args: {'strategy': ADMITTED_STRATEGY})
    monkeypatch.setattr(shadow_budget, 'cutoff', lambda: None)
    monkeypatch.setattr(preparation_wait, 'run',
                        lambda _conn, job, **_kwargs: attempts.append(job))

    conn = Connection()
    rolling_recovery._prepare_missing(conn,
        context={'strategy': ADMITTED_STRATEGY, 'observation_id': 'obs',
                 'starting_cash': 1}, through=SESSION)
    assert attempts == [{
        'session': SESSION, 'cursor': CURSOR,
        'strategy_sha256': digest(ADMITTED_STRATEGY),
        'dependencies_sha256': digest('operational-recovery/1'),
        'absolute_deadline': None, 'price_completion_intent': None}, 'fresh-job']
    assert conn.rollbacks == 1 and conn.commits == 1
