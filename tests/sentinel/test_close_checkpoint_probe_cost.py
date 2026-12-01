"""A negative native session probe never becomes an authenticated close proof."""
from datetime import timedelta, timezone
import inspect
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.types.json import Jsonb

from sentinel import rolling_authority as authority, rolling_daily_checkpoint as daily
from sentinel.feed import calendar, publication
from sentinel.feed.rolling_contract import digest
from sentinel.panel import readiness_handoff as handoff
from tests.sentinel.test_opening_checkpoint_read_work import checkpoints  # noqa: F401
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg  # noqa: F401


def timing(session, observed, *, committed=False):
    execution = calendar.next_session(session)
    opened = calendar.session_window(execution)[0].astimezone(timezone.utc)
    observed = observed.astimezone(timezone.utc)
    value = dict(schema='sentinel.shadow-activation-timing/1', decision_session=session,
        execution_session=execution, execution_open_at=opened.isoformat().replace('+00:00','Z'),
        observed_at=observed.isoformat(), status='BEFORE_NEXT_OPEN')
    if committed:
        value['candidate_committed_at'] = (observed+timedelta(seconds=1)).isoformat()
    return value


@pytest.fixture
def candidate(conn, checkpoints):
    _, old = checkpoints
    session = calendar.next_session(old.session)
    closed = calendar.session_window(session)[1].astimezone(timezone.utc)
    observed = closed+timedelta(seconds=10)
    pub = publication.Publication(2, 1, None, old.session, session, {})
    binding = dict(job_id='job', candidate_id='candidate', snapshot_id='snapshot')
    prior = authority.Authority(observation_id='primary', session=old.session,
        checkpoint_sha256='a'*64, record_sha256='b'*64, state_sha256='c'*64,
        input_sha256='d'*64, runtime_sha256='e'*64, publication_sha256='f'*64,
        previous_authority_sha256=None, previous_record_sha256=None, readiness_sha256='a'*64,
        timing=timing(old.session, calendar.session_window(old.session)[1]+timedelta(seconds=1), committed=True), pitr={})
    authority.append(conn, prior)
    conn.commit()
    new = old.model_copy(update=dict(session=session, publication=pub.to_dict(),
        snapshot=dict(data_version=2, scope='DATA_ONLY', operational_go=False, **binding),
        history_anchor=dict(prior_data_version=1, previous_record_sha256=prior.record_sha256),
        precommit_timing=timing(session, observed)))
    def publish():
        previous = daily.read(conn)
        daily.archive_input(conn, new)
        daily.write(conn, new, previous=previous)
        conn.commit()
    return SimpleNamespace(pub=pub, binding=binding, closed=closed, now=observed+timedelta(seconds=1),
                           new=new, publish=publish)


def full_reads(monkeypatch):
    calls = []
    canonical = daily.read
    def counted(conn):
        calls.append(True)
        return canonical(conn)
    monkeypatch.setattr(daily, 'read', counted)
    return calls


def read(conn, candidate):
    return handoff._checkpoint_bound(conn, pub=candidate.pub, binding=candidate.binding,
                                     closed=candidate.closed, now=candidate.now)


@pytest.mark.parametrize('header', ['prior','absent','future'])
def test_negative_session_probes_do_not_fetch_complete_archives(conn, candidate, monkeypatch, header):
    if header == 'absent':
        conn.execute('DELETE FROM sentinel_processed_sessions WHERE cursor_name=%s', (daily.CURSOR,))
    elif header == 'future':
        conn.execute('UPDATE sentinel_processed_sessions SET session=%s WHERE cursor_name=%s',
                     (calendar.next_session(candidate.pub.window_end), daily.CURSOR))
    calls = full_reads(monkeypatch)
    memo = handoff.CandidateMemo()
    for _ in range(3):
        assert memo.read(conn, subject='a'*64, pub=candidate.pub, binding=candidate.binding,
                         closed=candidate.closed, now=candidate.now) is None
    assert calls == [] and memo.entry is None


def test_matching_header_still_authenticates_checkpoint_archive_and_prior_authority(conn, candidate, monkeypatch):
    candidate.publish()
    calls = full_reads(monkeypatch)
    assert read(conn, candidate) == (digest(candidate.new.model_dump(by_alias=True)),
                                    candidate.now-timedelta(seconds=1))
    assert len(calls) == 1


@pytest.mark.parametrize('damage', ['signature','shape','header-only','archive','authority','publication','timing'])
def test_matching_native_header_cannot_replace_complete_authentication(conn, candidate, monkeypatch, damage):
    candidate.publish()
    if damage == 'signature':
        conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{hmac_sha256}',%s) WHERE cursor_name=%s",
                     (Jsonb('0'*64), daily.CURSOR))
    elif damage == 'shape':
        conn.execute("UPDATE sentinel_processed_sessions SET state=state||'{\"extra\":true}'::jsonb WHERE cursor_name=%s", (daily.CURSOR,))
    elif damage == 'header-only':
        conn.execute("UPDATE sentinel_processed_sessions SET state='{}'::jsonb WHERE cursor_name=%s", (daily.CURSOR,))
    elif damage == 'archive':
        conn.execute("UPDATE sentinel_processed_sessions SET state='{}'::jsonb WHERE cursor_name=%s",
                     (daily.input_name('primary', candidate.pub.window_end),))
    elif damage == 'authority':
        conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{hmac_sha256}',%s) WHERE cursor_name LIKE %s",
                     (Jsonb('0'*64), authority.prefix('primary')+'%'))
    elif damage == 'publication':
        candidate.pub = publication.Publication(3, 2, None, candidate.pub.window_start, candidate.pub.window_end, {})
    else:
        candidate.now = candidate.closed
    calls = full_reads(monkeypatch)
    assert read(conn, candidate) is None and len(calls) == 1


def test_missing_candidate_is_reobserved_after_a_new_checkpoint_commits(conn, candidate):
    memo = handoff.CandidateMemo()
    def observed():
        with psycopg.connect(conn.info.dsn) as peer:
            peer.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            return memo.read(peer, subject='a'*64, pub=candidate.pub, binding=candidate.binding,
                             closed=candidate.closed, now=candidate.now)
    assert observed() is None and observed() is None
    candidate.publish()
    assert observed() == digest(candidate.new.model_dump(by_alias=True))


def test_repeatable_read_miss_cannot_cross_a_peer_checkpoint_commit(conn, candidate):
    with psycopg.connect(conn.info.dsn) as peer:
        peer.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        assert read(peer, candidate) is None
        candidate.publish()
        assert read(peer, candidate) is None
        peer.rollback()
        peer.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        assert read(peer, candidate) is not None


def test_negative_probe_omission_falsifier(conn, candidate, monkeypatch):
    source = inspect.getsource(handoff._checkpoint_bound)
    guard = 'if session is None or str(session[0]) != pub.window_end:'
    assert guard in source
    scope = dict(handoff.__dict__)
    exec(source.replace(guard, 'if False:'), scope)
    monkeypatch.setattr(handoff, '_checkpoint_bound', scope['_checkpoint_bound'])
    with pytest.raises(AssertionError):
        test_negative_session_probes_do_not_fetch_complete_archives(conn, candidate, monkeypatch, 'prior')
