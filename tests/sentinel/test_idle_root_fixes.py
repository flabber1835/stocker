"""Private PostgreSQL regressions for observed idle work and transaction entry."""
from decimal import Decimal
from types import SimpleNamespace
import inspect
import textwrap

import psycopg
from psycopg.errors import ReadOnlySqlTransaction
import pytest

from sentinel import shadow_service
from sentinel.automation import store as automation_store
from tests.support.idle_cycle_witness_oracle import idle_cycle_witness as original_witness
from tests.sentinel.test_supervisor_dependency_bounds import pg  # noqa: F401


@pytest.mark.parametrize('autocommit', [False, True])
@pytest.mark.parametrize('entry', ['preflight', 'operational_advance'])
def test_shadow_read_entry_is_read_only_without_redundant_begin(pg, monkeypatch, autocommit, entry):
    connection = psycopg.connect(pg.sync_dsn, autocommit=autocommit)
    notices, observed = [], []
    connection.add_notice_handler(lambda notice: notices.append((notice.sqlstate, notice.message_primary)))
    config = SimpleNamespace(database_url=pg.sync_dsn, operational_source_only=entry != 'preflight',
                             observation_id='private-idle-root-test', starting_cash=Decimal('50000'))

    def read_guard(conn):
        observed.append(conn.execute('SHOW transaction_read_only').fetchone()[0])
        with pytest.raises(ReadOnlySqlTransaction):
            conn.execute('CREATE TABLE public.idle_read_only_tripwire(id integer)')

    monkeypatch.setattr(shadow_service.schema, 'require_runtime_schema', lambda _conn: None)
    try:
        if entry == 'preflight':
            def classify(conn, **_kwargs):
                read_guard(conn)
                return {'status': 'NOT_STARTED'}
            monkeypatch.setattr(shadow_service.shadow_runtime, 'classify_shadow_lineage', classify)
            result = shadow_service._preflight(connection, config)
            assert result['status'] == 'NOT_STARTED'
        else:
            from sentinel import rolling_runtime
            monkeypatch.setattr(shadow_service.feed_store, 'connect', lambda _url: connection)
            monkeypatch.setattr(shadow_service, '_require_operational_source', read_guard)
            monkeypatch.setattr(shadow_service, '_causal_target', lambda **_: '2026-12-03')
            monkeypatch.setattr(rolling_runtime, 'service_advance', lambda *_args, **_kwargs:
                                SimpleNamespace(to_dict=lambda: {'status': 'PRIVATE_ADVANCE_BOUNDARY'}))
            assert shadow_service._advance_rolling(config, target='2026-12-03',
                                                  acquisition_deadline=None) == {
                'status': 'PRIVATE_ADVANCE_BOUNDARY'}
        assert observed == ['on']
        assert notices == [], f'redundant transaction entry: {notices}'
    finally:
        if not connection.closed:
            connection.rollback()
            connection.close()


@pytest.fixture
def witness_db(pg, monkeypatch):
    from sentinel import operational_ddl_epoch
    connection = psycopg.connect(pg.sync_dsn)
    connection.execute('''CREATE TABLE sentinel_automation_cycles(
        cycle_id text PRIMARY KEY,deployment_id text,broker text,broker_account_id text,
        takeover_epoch bigint,decision_session date,control_generation bigint,state text,
        historical_state_only boolean,created_at timestamptz,execute_at timestamptz,
        execution_close_at timestamptz,failure_code text)''')
    connection.execute('''CREATE TABLE sentinel_automation_cycle_events(
        seq bigserial PRIMARY KEY,cycle_id text,from_state text,detail jsonb)''')
    connection.execute('CREATE INDEX witness_cycle_seq ON sentinel_automation_cycle_events(cycle_id,seq)')
    connection.execute('CREATE TABLE sentinel_operational_ddl_epoch(id integer)')
    connection.execute('''INSERT INTO sentinel_automation_cycles
        SELECT id,'private','alpaca','paper',1,current_date,generation,'WAITING_OPEN',false,
               clock_timestamp()-age*interval '1 hour',clock_timestamp()+interval '1 hour',
               clock_timestamp()+interval '7 hours',NULL
        FROM (VALUES('current',100,1),('prior',99,2)) AS cycles(id,generation,age)''')
    connection.execute("UPDATE sentinel_automation_cycles SET state='SUPERSEDED' WHERE cycle_id='prior'")
    connection.execute('''INSERT INTO sentinel_automation_cycle_events(cycle_id,from_state,detail)
        SELECT id,'WAITING_OPEN','{}'::jsonb FROM (VALUES('current'),('prior')) AS selected(id),
        generate_series(1,8)''')
    connection.commit()
    monkeypatch.setattr(operational_ddl_epoch, 'current', lambda _conn: 'private-unchanged-ddl-epoch')
    try:
        yield connection, SimpleNamespace(cycle_id='current', generation_cycle_id='current',
                                          control_generation=100)
    finally:
        connection.rollback()
        connection.execute('DROP TABLE IF EXISTS sentinel_automation_cycle_events, '
                           'sentinel_automation_cycles,sentinel_operational_ddl_epoch')
        connection.commit()
        connection.close()


class WitnessSQL:
    def __init__(self, connection):
        self.connection = connection
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return self.connection.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.connection, name)


def explain_witness(connection, function, spec):
    counted = WitnessSQL(connection)
    result = function(counted, spec)
    sql, params = next((sql, params) for sql, params in counted.calls if 'WITH waiting' in sql)
    plan = connection.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+sql, params).fetchone()[0][0]['Plan']
    connection.rollback()
    return result, plan


def event_scan_work(plan):
    own = 0
    if plan.get('Relation Name') == 'sentinel_automation_cycle_events':
        own = (plan.get('Actual Rows', 0)+plan.get('Rows Removed by Filter', 0))*plan.get('Actual Loops', 1)
    return own+sum(event_scan_work(child) for child in plan.get('Plans', []))


@pytest.mark.parametrize('unrelated_events', [2000, 20000])
def test_idle_witness_keeps_exact_bytes_with_bounded_indexed_event_work(witness_db, unrelated_events,
                                                                      record_property):
    connection, spec = witness_db
    connection.execute('''INSERT INTO sentinel_automation_cycle_events(cycle_id,from_state,detail)
        SELECT 'unrelated-'||mod(i,200)::text,'WAITING_OPEN','{}'::jsonb
        FROM generate_series(1,%s) i''', (unrelated_events,))
    connection.execute('ANALYZE sentinel_automation_cycle_events')
    connection.commit()
    old, old_plan = explain_witness(connection, original_witness, spec)
    new, new_plan = explain_witness(connection, automation_store.idle_cycle_witness, spec)
    assert old is not None and new == old
    old_work, new_work = event_scan_work(old_plan), event_scan_work(new_plan)
    assert new_work <= 16 and new_work < old_work, (old_work, new_work)
    record_property('event_row_work_before', old_work)
    record_property('event_row_work_after', new_work)


@pytest.mark.parametrize('fault', [None, 'event_overflow', 'lineage_overflow', 'special_genesis',
                                 'stale_recovery', 'other_active', 'expired', 'ddl_missing', 'assigned'])
def test_idle_witness_refusals_match_independent_previous_query(witness_db, fault):
    connection, spec = witness_db
    if fault == 'event_overflow':
        connection.execute("INSERT INTO sentinel_automation_cycle_events(cycle_id,from_state,detail) "
            "SELECT 'current','WAITING_OPEN','{}'::jsonb FROM generate_series(1,257)")
    elif fault == 'lineage_overflow':
        connection.execute('''INSERT INTO sentinel_automation_cycles
            SELECT 'prior-'||i,deployment_id,broker,broker_account_id,takeover_epoch,decision_session,
                   i,'SUPERSEDED',false,created_at-interval '1 hour',execute_at,execution_close_at,NULL
            FROM sentinel_automation_cycles,generate_series(1,33) i WHERE cycle_id='prior' ''')
    elif fault == 'special_genesis':
        connection.execute("UPDATE sentinel_automation_cycle_events SET from_state=NULL,"
                           "detail='{\"owner_paper_continuation\":false}' WHERE seq=1")
    elif fault == 'stale_recovery':
        connection.execute("UPDATE sentinel_automation_cycles SET failure_code='STALE_PREFLIGHT_RECOVERED' "
                           "WHERE cycle_id='prior'")
    elif fault == 'other_active':
        connection.execute("UPDATE sentinel_automation_cycles SET state='PREPARING' WHERE cycle_id='prior'")
    elif fault == 'expired':
        connection.execute("UPDATE sentinel_automation_cycles SET execute_at=clock_timestamp()-interval '1 second' "
                           "WHERE cycle_id='current'")
    elif fault == 'ddl_missing':
        connection.execute('DROP TABLE sentinel_operational_ddl_epoch')
    connection.commit()
    if fault == 'assigned':
        connection.execute('SELECT pg_current_xact_id()')
    old = original_witness(connection, spec)
    new = automation_store.idle_cycle_witness(connection, spec)
    assert new == old
    assert (new is None) is (fault is not None)


def test_idle_event_bound_has_executed_falsifier(witness_db, monkeypatch):
    code = textwrap.dedent(inspect.getsource(automation_store.idle_cycle_witness))
    guard = '0 < len(row[8]) <= 256'
    assert code.count(guard) == 1
    scope = dict(vars(automation_store))
    exec(code.replace(guard, '0 < len(row[8])'), scope)
    monkeypatch.setattr(automation_store, 'idle_cycle_witness', scope['idle_cycle_witness'])
    with pytest.raises(AssertionError):
        test_idle_witness_refusals_match_independent_previous_query(witness_db, 'event_overflow')


def test_shared_event_inventory_genesis_guard_has_executed_falsifier(witness_db, monkeypatch):
    code = textwrap.dedent(inspect.getsource(automation_store.idle_cycle_witness))
    guard = 'AND NOT EXISTS (SELECT FROM event_versions WHERE special_genesis)'
    assert code.count(guard) == 1
    scope = dict(vars(automation_store))
    exec(code.replace(guard, ''), scope)
    monkeypatch.setattr(automation_store, 'idle_cycle_witness', scope['idle_cycle_witness'])
    with pytest.raises(AssertionError):
        test_idle_witness_refusals_match_independent_previous_query(witness_db, 'special_genesis')
