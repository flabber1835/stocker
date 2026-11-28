"""A marked recovery remains selectable after a later source frontier advances."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from sentinel import rolling_reconstruction_evidence as evidence, strategy
from sentinel.feed import calendar, operational_snapshot, rolling_jobs
from sentinel.feed.rolling_contract import PriceWindow, digest


SESSION = '2026-11-23'
CURSOR = '2026-11-20'
PRIOR_STATE = 'a' * 64
STRATEGY = {'selected_witness_recovery_test': 1}


def _case(monkeypatch, *, edge=False, marked_recoveries=1):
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
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE)
        assert pub.version == 22
        assert pub.previous_version == 21
        assert binding == {'job_id': 'recovery-job'}


def test_newest_recovery_remains_selectable_after_nine_marked_publications(monkeypatch):
    conn = _case(monkeypatch, marked_recoveries=9)
    pub, binding = evidence.select_recovery(
        conn, session=SESSION, previous_version=19,
        cursor=CURSOR, prior_state_sha256=PRIOR_STATE)
    assert pub.version == 38
    assert binding == {'job_id': 'recovery-job'}


def test_recovery_selection_replays_signed_same_session_edge(monkeypatch):
    conn = _case(monkeypatch, edge=True)
    checked = []
    monkeypatch.setattr(operational_snapshot, 'require_supersession',
                        lambda _conn, pub: checked.append(pub.version))
    pub, _ = evidence.select_recovery(
        conn, session=SESSION, previous_version=19,
        cursor=CURSOR, prior_state_sha256=PRIOR_STATE)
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
            cursor=CURSOR, prior_state_sha256=PRIOR_STATE)
