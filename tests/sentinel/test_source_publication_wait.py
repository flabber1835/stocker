"""The operational publication proof owns only its finite read-only connection."""
from datetime import datetime, timedelta, timezone
import inspect

import pytest

from sentinel import source_publication_wait as waiting
from sentinel.feed import calendar
from sentinel.feed.publication import CORPUS_LOCK_KEY
from sentinel.feed.rolling_contract import PriceWindow, digest
from sentinel.feed.rolling_jobs import PreparationRequest

NOW = datetime(2026, 10, 26, 20, 50, tzinfo=timezone.utc)
END = NOW + timedelta(hours=1)


def record():
    request = PreparationRequest(window=PriceWindow.through('2026-10-26'),
        strategy_sha256='a' * 64, dependencies_sha256='b' * 64).model_dump(mode='json')
    return [request, digest(request), 'READY', NOW - timedelta(minutes=40), END,
            NOW - timedelta(minutes=15), NOW - timedelta(minutes=25), 'active', NOW, False]


class Connection:
    def __init__(self, rows, *, unreadable=False):
        self.rows, self.unreadable = rows, unreadable
        self.queries = []
        self.rolled_back = self.closed = False

    def execute(self, query, args=None):
        self.queries.append((query, args))
        if self.unreadable:
            raise RuntimeError('bounded proof unavailable')
        return self

    def cursor(self):
        from contextlib import nullcontext
        return nullcontext(self)

    def fetchall(self):
        return self.rows

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def observe(monkeypatch, rows, *, decision='2026-10-26', unreadable=False):
    owned = Connection(rows, unreadable=unreadable)
    calls = []
    def connect(dsn, **kwargs):
        calls.append((dsn, kwargs))
        return owned
    monkeypatch.setattr(waiting.store, 'connect', connect)
    result = waiting.observe('postgresql://isolated.invalid/proof',
                             decision_session=decision, now=NOW)
    assert calls == [('postgresql://isolated.invalid/proof', {
        'connect_timeout': 3, 'statement_timeout_ms': 3000})]
    assert owned.rolled_back and owned.closed
    assert owned.queries[0] == ('SET TRANSACTION READ ONLY', None)
    if not unreadable:
        assert owned.queries == [('SET TRANSACTION READ ONLY', None),
                                (waiting.PROOF_SQL, (CORPUS_LOCK_KEY,))]
    return result


def test_finite_owned_read_returns_original_and_bounded_deadlines(monkeypatch):
    proof = observe(monkeypatch, [record()])
    assert proof.decision_session == '2026-10-26'
    assert proof.publisher_deadline == END
    assert proof.deadline == END - timedelta(microseconds=1)
    assert proof.observed_at == NOW


def test_later_publisher_deadline_cannot_extend_the_following_open(monkeypatch):
    pending = record()
    pending[4] = NOW + timedelta(days=2)
    proof = observe(monkeypatch, [pending])
    assert proof.publisher_deadline == pending[4]
    assert proof.deadline == calendar.session_window('2026-10-27')[0] - timedelta(microseconds=1)


@pytest.mark.parametrize('rows,decision', [([], '2026-10-26'),
    ([record(), record()], '2026-10-26'), ([record()], '2026-10-23'),
    ([('malformed',)], '2026-10-26')])
def test_missing_conflicting_foreign_or_malformed_proof_cannot_quiet_a_failure(monkeypatch, rows, decision):
    assert observe(monkeypatch, rows, decision=decision) is None


def test_unreadable_proof_preserves_original_failure_and_closes_only_owned_connection(monkeypatch):
    caller_financial_connection = Connection([])
    assert observe(monkeypatch, [record()], unreadable=True) is None
    assert caller_financial_connection.queries == []
    assert not caller_financial_connection.rolled_back and not caller_financial_connection.closed


def test_expired_job_is_not_a_current_publication_explanation():
    expired = record()
    expired[4] = NOW
    assert waiting.deadline_from_record(expired, now=NOW) is None


def test_expiry_guard_removal_is_detected(monkeypatch):
    source = inspect.getsource(waiting.deadline_from_record)
    guard = 'or not created <= sampled < deadline or '
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, 'or '), '<publication-proof-expiry-falsifier>', 'exec'),
         waiting.__dict__, namespace)
    monkeypatch.setattr(waiting, 'deadline_from_record', namespace['deadline_from_record'])
    with pytest.raises(AssertionError):
        test_expired_job_is_not_a_current_publication_explanation()


def test_panel_public_aliases_share_operational_sql_and_record_validator():
    from sentinel.panel import publication_wait
    assert publication_wait.PROOF_SQL == waiting.PROOF_SQL
    assert publication_wait.deadline_from_record is waiting.deadline_from_record

# Real driver/queue counterparts: mocked proof rows cannot establish these boundaries.
from types import SimpleNamespace
from threading import Event
import time

import psycopg

from tests.sentinel.test_corpus_writer_scheduling import (
    conn as queue_conn, pg, lease as queue_lease, _spawn, _queued,
)


@pytest.mark.parametrize('autocommit', [False, True])
@pytest.mark.parametrize('entry', ['publication_proof', 'shadow_status', 'retention_probe'])
def test_owned_read_entry_enforces_read_only_without_notices(pg, monkeypatch, autocommit, entry):
    from decimal import Decimal
    from sentinel.cli import status
    from sentinel.feed import store
    from sentinel import shadow_runtime, schema

    native = psycopg.connect(pg.sync_dsn, autocommit=autocommit)
    notices, modes, refused = [], [], []
    native.add_notice_handler(lambda notice: notices.append(notice.sqlstate))

    def guard(connection):
        mode = connection.execute('SHOW transaction_read_only').fetchone()[0]
        modes.append(mode)
        if mode == 'on':
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                connection.execute('CREATE TABLE close_read_only_tripwire(id integer)')
            refused.append(True)

    class Owned:
        def __getattr__(self, name):
            return getattr(native, name)

        def execute(self, sql, *args):
            if sql == waiting.PROOF_SQL:
                guard(native)
                return SimpleNamespace(fetchall=lambda: [])
            return native.execute(sql, *args)

    monkeypatch.setattr(store, 'connect', lambda *_, **__: Owned())
    try:
        if entry == 'publication_proof':
            assert waiting.observe(pg.sync_dsn) is None
        elif entry == 'retention_probe':
            from sentinel.feed import retention
            def progress(connection):
                guard(native)
                raise RuntimeError('private conservative hint refusal')
            monkeypatch.setattr(retention, '_read_progress', progress)
            with pytest.raises(RuntimeError, match='private conservative hint refusal'):
                retention._possible_work(native)
        else:
            from sentinel import automation_runtime
            monkeypatch.setattr(automation_runtime, 'shadow_config_from_env',
                                lambda: (True, 'private-close-entry', Decimal('50000')))
            monkeypatch.setattr(schema, 'require_runtime_schema', lambda _: None)
            monkeypatch.setattr(shadow_runtime, 'verified_shadow_status',
                                lambda connection, **_: guard(connection))
            assert status.cmd_shadow_status(SimpleNamespace(database_url=pg.sync_dsn)) != 0
        assert modes == ['on'], 'implicit BEGIN left a purported read-only operation writable'
        assert refused == [True]
        assert notices == [], 'read-only entry emitted a redundant-BEGIN notice'
    finally:
        if not native.closed:
            native.rollback()
            native.close()


@pytest.fixture
def queued_publication(queue_conn, monkeypatch):
    from sentinel.feed import calendar, rolling_contract

    c = queue_conn
    c.execute('ALTER TABLE sentinel_snapshot_jobs ADD COLUMN created_at timestamptz DEFAULT clock_timestamp()')
    c.execute('ALTER TABLE sentinel_snapshot_jobs ADD COLUMN request_sha256 text')
    c.execute('DROP TABLE IF EXISTS sentinel_operational_snapshot_jobs')
    c.execute('CREATE TABLE sentinel_operational_snapshot_jobs(job_id uuid PRIMARY KEY '
              'REFERENCES sentinel_snapshot_jobs)')
    c.commit()
    owned = queue_lease(c, seconds=60)
    raw = waiting.rolling_jobs.PreparationRequest(
        window=rolling_contract.PriceWindow.through('2026-12-04'),
        strategy_sha256='a'*64, dependencies_sha256='b'*64).model_dump(
            mode='json', exclude={'price_completion_intent'})
    c.execute('UPDATE sentinel_snapshot_jobs SET request=%s::jsonb,request_sha256=%s,'
              "deadline=clock_timestamp()+interval '180 seconds' WHERE job_id=%s",
              (__import__('json').dumps(raw), rolling_contract.digest(raw), owned.job_id))
    c.execute('INSERT INTO sentinel_operational_snapshot_jobs VALUES(%s)', (owned.job_id,))
    observed = c.execute('SELECT clock_timestamp()').fetchone()[0]
    c.commit()
    real_window = calendar.session_window
    monkeypatch.setattr(calendar, 'latest_closed_session', lambda now=None: '2026-12-04')
    monkeypatch.setattr(calendar, 'session_window', lambda session: (
        (observed-timedelta(hours=7), observed-timedelta(seconds=2))
        if str(session) == '2026-12-04' else
        (observed+timedelta(hours=1), observed+timedelta(hours=8))
        if str(session) == '2026-12-07' else real_window(session)))
    return c, owned


def test_real_queued_writer_has_a_finite_owned_explanation(queued_publication, pg):
    from sentinel.feed import writer_schedule
    c, owned = queued_publication
    reader = psycopg.connect(pg.sync_dsn)
    writer = psycopg.connect(pg.sync_dsn)
    entered, finish = Event(), Event()
    reader.execute('SELECT pg_advisory_lock_shared(%s)', (CORPUS_LOCK_KEY,))
    reader.commit()

    def publish():
        with writer_schedule.turn(writer, owned):
            entered.set()
            assert finish.wait(8)

    thread, outcome = _spawn(publish)
    try:
        _queued(c, writer.info.backend_pid, outcome)
        proof = waiting.observe(pg.sync_dsn, decision_session='2026-12-04')
        assert proof is not None, 'the exact registered publisher disappeared while queued'
        lease_until, deadline = c.execute('SELECT lease_until,deadline FROM sentinel_snapshot_jobs '
                                          'WHERE job_id=%s', (owned.job_id,)).fetchone()
        c.rollback()
        assert proof.publisher_deadline == lease_until < deadline
        assert proof.observed_at < proof.deadline < lease_until
        from sentinel.automation import closing_data_notifications as policy, outbox
        closed = calendar.session_window('2026-12-04')[1]
        opened, ended = calendar.session_window('2026-12-07')
        cycle = SimpleNamespace(decision_session='2026-12-04',effective_session='2026-12-07',
            decision_close_at=closed,prepare_at=closed,execution_open_at=opened,execute_at=opened,
            execution_close_at=ended)
        retry = proof.observed_at+timedelta(seconds=1)
        marker = policy.marker(cycle=cycle,observed_at=proof.observed_at,next_retry_at=retry,
                               publisher_deadline_at=proof.publisher_deadline)
        assert marker is not None
        detail = dict(failure_code='PreflightPublicationPinUnavailable',next_wake_at=retry.isoformat(),
            diagnostic=dict(notifier_action='RETRY_SCHEDULED',retry_phase='PREFLIGHT_RECOVER',
                callback_failure='TRANSIENT_INFRASTRUCTURE',exception_type=policy._PREFLIGHT_TYPE,
                latest_failure_at=proof.observed_at.isoformat(),next_retry_at=retry.isoformat(),
                closing_data_wait=marker))
        assert policy.quiet_event(detail,state='RETRY_WAIT')
        assert outbox._cycle_event_alert((1,'cycle','RETRY_WAIT',1,1,detail)) is None
        assert policy.marker(cycle=cycle,observed_at=proof.observed_at,next_retry_at=lease_until,
                             publisher_deadline_at=proof.publisher_deadline) is None
        assert not entered.is_set(), 'the proof must cover the queued phase, not only a granted lock'
    finally:
        finish.set()
        reader.close()
        thread.join(10)
        writer.close()
    assert not thread.is_alive()
    assert 'error' not in outcome, outcome


@pytest.mark.parametrize('fault', ['none', 'no_registration_lock', 'no_scope',
                                  'replaced_owner', 'expired_lease', 'no_fence'])
def test_queued_backend_requires_exact_current_registration(queued_publication, fault):
    from sentinel.feed import store
    c, owned = queued_publication
    dsn = c.info.dsn
    reader = psycopg.connect(dsn)
    writer = psycopg.connect(dsn)
    reader.execute('SELECT pg_advisory_lock_shared(%s)', (CORPUS_LOCK_KEY,))
    reader.commit()
    if fault == 'no_scope':
        c.execute('DELETE FROM sentinel_operational_snapshot_jobs'); c.commit()
    def queue():
        # This unrelated write provides an XID even without the registration lock.
        writer.execute('UPDATE corpus_schedule_marker SET value=2')
        if fault != 'no_registration_lock':
            writer.execute('SELECT owner FROM sentinel_snapshot_workers WHERE owner=%s FOR UPDATE',
                           (owned.owner,)).fetchone()
        writer.execute('SELECT pg_advisory_lock(%s)', (CORPUS_LOCK_KEY,)).fetchone()
    thread, result = _spawn(queue)
    try:
        _queued(c, writer.info.backend_pid, result)
        if fault == 'replaced_owner':
            c.execute('UPDATE sentinel_snapshot_jobs SET owner=gen_random_uuid(),fence=fence+1')
        elif fault == 'expired_lease':
            c.execute("UPDATE sentinel_snapshot_jobs SET lease_until=clock_timestamp()-interval '1 second'")
        elif fault == 'no_fence':
            c.execute('UPDATE sentinel_snapshot_jobs SET fence=0')
        c.commit()  # The queued worker must leave its job row available to this mutation.
        proof = waiting.observe(dsn)
        assert (proof is not None) == (fault == 'none'), 'unowned queue earned publication proof'
    finally:
        reader.execute('SELECT pg_advisory_unlock_shared(%s)', (CORPUS_LOCK_KEY,)); reader.commit()
        thread.join(timeout=10)
        assert not thread.is_alive()
        writer.rollback()
        assert waiting.observe(dsn) is None
        reader.close(); writer.close()
    assert 'error' not in result, result


def test_registration_xid_guard_has_executed_falsifier(queued_publication, monkeypatch):
    sql = waiting.PROOF_SQL
    guard = 'a.backend_xid::text=w.xmax::text'
    assert sql.count(guard) == 2
    monkeypatch.setattr(waiting, 'PROOF_SQL', sql.replace(guard, 'TRUE'))
    with pytest.raises(AssertionError, match='unowned queue earned publication proof'):
        test_queued_backend_requires_exact_current_registration(queued_publication, 'no_registration_lock')


def test_queued_clock_cannot_outlive_its_original_lease():
    value = record(); value[9] = True
    assert waiting.deadline_from_record(value, now=NOW) is None
    value[5] = NOW+timedelta(seconds=30)
    assert waiting.deadline_from_record(value, now=NOW) == value[5]-timedelta(microseconds=1)
    assert waiting.deadline_from_record(value, now=value[5]) is None


def test_queue_lease_guard_has_executed_falsifier(monkeypatch):
    code = inspect.getsource(waiting.deadline_from_record)
    guard = '                or queued and sampled >= lease_until\n'
    assert code.count(guard) == 1
    scope = dict(vars(waiting)); exec(code.replace(guard, ''), scope)
    monkeypatch.setattr(waiting, 'deadline_from_record', scope['deadline_from_record'])
    with pytest.raises(AssertionError):
        test_queued_clock_cannot_outlive_its_original_lease()
