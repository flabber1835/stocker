"""Private PostgreSQL qualification for the dashboard's bounded structural comparisons."""
import time

import psycopg
import pytest

from sentinel import operational_catalog, operational_schema
from sentinel.panel import catalog_proof, operational_schema as panel_schema, read_projection, sources
from tests.sentinel.test_operational_catalog_integration import cluster, conn  # noqa: F401


def begin(conn):
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')


def test_optional_present_component_reuses_only_positive_native_proof(conn,monkeypatch):
    component='sentinel.execution.evidence_schema'
    operational_schema.install_quiescent(conn)
    conn.commit()
    calls=[]
    original=operational_catalog._require_extension
    def counted(c,name,**kwargs):
        calls.append((name,kwargs.get('allow_absent')))
        return original(c,name,**kwargs)
    monkeypatch.setattr(operational_catalog,'_require_extension',counted)
    begin(conn)
    assert operational_catalog.require_extension(conn,component,allow_absent=True)
    proof=catalog_proof._verified[component]
    conn.rollback();begin(conn)
    assert operational_catalog.require_extension(conn,component,allow_absent=True)
    assert calls==[(component,True)]
    assert catalog_proof._verified[component] is proof
    conn.rollback()
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed DISABLE')
    from sentinel.execution import evidence_schema
    table,trigger=sorted(operational_catalog._pairs(evidence_schema))[0]
    conn.execute(psycopg.sql.SQL('DROP TRIGGER {} ON {}').format(
        psycopg.sql.Identifier(trigger),psycopg.sql.Identifier(table)))
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed ENABLE')
    conn.commit();begin(conn)
    with pytest.raises(operational_catalog.OperationalCatalogRefused):
        operational_catalog.require_extension(conn,component,allow_absent=True)


def test_optional_absence_is_never_cached_and_installation_is_seen(conn,monkeypatch):
    from sentinel import operational_ddl_epoch
    component='sentinel.execution.evidence_schema'
    operational_ddl_epoch.install(conn)
    conn.commit()
    monkeypatch.setattr(catalog_proof,'_verified',{})
    calls=[]
    original=operational_catalog._require_extension
    def counted(c,name,**kwargs):
        calls.append(name)
        return original(c,name,**kwargs)
    monkeypatch.setattr(operational_catalog,'_require_extension',counted)
    for _ in range(2):
        conn.rollback();begin(conn)
        assert operational_catalog.require_extension(conn,component,allow_absent=True) is False
    assert calls==[component,component]
    assert component not in catalog_proof._verified
    conn.rollback()
    # This intentionally isolated native witness is not a complete operational
    # installation. Exercise the component's explicit caller-owned migration.
    from sentinel.execution import evidence_schema
    evidence_schema.install(conn)
    conn.commit();begin(conn)
    assert operational_catalog.require_extension(conn,component,allow_absent=True)


def display_checks(conn):
    read_projection._require_display_schema(conn)
    return read_projection._subject_facts(conn)


def test_composition_read_frame_shares_catalog_work_only_until_close(conn, monkeypatch):
    from sentinel.panel import display_read_frame
    operational_schema.install_quiescent(conn)
    conn.commit()
    original = catalog_proof._identity
    components = []
    def record(connection, name, **kwargs):
        components.append(name)
        return original(connection, name, **kwargs)
    monkeypatch.setattr(catalog_proof, '_identity', record)
    component = panel_schema.__name__
    for expected in (1, 2):
        with display_read_frame.own(psycopg.connect(conn.info.dsn), timeout_ms=3000, error_text=str) as frame:
            assert catalog_proof.require(frame.connection, component)
            assert catalog_proof.require(frame.connection, component)
            assert components.count(component) == expected
        assert catalog_proof._frame.get() is None


def test_distinct_components_share_only_the_current_read_transaction_guard(conn, monkeypatch):
    operational_schema.install_quiescent(conn)
    conn.commit()
    reads = []
    original = catalog_proof._database_guard
    def count(connection):
        reads.append(connection)
        return original(connection)
    monkeypatch.setattr(catalog_proof, '_database_guard', count)
    begin(conn)
    with catalog_proof.read_frame(conn):
        display_checks(conn)
        assert len(reads) == 1
        conn.rollback()
        begin(conn)
        display_checks(conn)
        assert len(reads) == 2


def test_read_frame_reuses_native_catalog_proof_only_in_the_same_snapshot(conn, monkeypatch):
    operational_schema.install_quiescent(conn)
    conn.commit()
    original = catalog_proof._identity
    calls = []
    def observed(connection, name, **kwargs):
        calls.append(name)
        return original(connection, name, **kwargs)
    monkeypatch.setattr(catalog_proof, '_identity', observed)
    component = panel_schema.__name__
    begin(conn)
    with catalog_proof.read_frame(conn):
        assert catalog_proof.require(conn, component)
        assert catalog_proof.require(conn, component)
        assert calls.count(component) == 1
        conn.rollback()
        conn.execute('DROP TRIGGER op_read_commands ON sentinel_commands')
        conn.commit()
        begin(conn)
        with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
            catalog_proof.require(conn, component)
        assert calls.count(component) == 2


def test_warm_projection_reduces_native_catalog_work_across_writes(conn, monkeypatch):
    operational_schema.install_quiescent(conn)
    conn.execute('CREATE TABLE private_unrelated_progress(id int)')
    conn.commit()
    queries = []
    execute = psycopg.Connection.execute

    def record(connection, query, params=None, **kwargs):
        if connection is conn and isinstance(query, str) and query.lstrip().startswith('SELECT'):
            queries.append((query, params))
        return execute(connection, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Connection, 'execute', record)
    begin(conn)
    with monkeypatch.context() as m:
        m.setattr(catalog_proof, 'require', operational_catalog._require_extension)
        cold = display_checks(conn)
    baseline = queries.copy()
    conn.rollback()
    begin(conn)
    assert display_checks(conn) == cold
    conn.rollback()
    conn.execute('INSERT INTO private_unrelated_progress VALUES (1)')
    conn.commit()
    begin(conn)
    queries.clear()
    assert display_checks(conn) == cold
    warm = queries.copy()
    assert any('pg_get_indexdef' in q for q, _ in baseline)
    assert not any('pg_get_indexdef' in q for q, _ in warm)
    assert len(warm) < len(baseline)

    def buffers(statements):
        count = 0
        for query, params in statements:
            plan = execute(conn, 'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) '+query, params).fetchone()[0][0]['Plan']
            count += plan['Shared Hit Blocks'] + plan['Shared Read Blocks']
        return count

    previous, current = buffers(baseline), buffers(warm)
    print(f'catalog baseline={len(baseline)} statements/{previous} buffers '
          f'warm={len(warm)} statements/{current} buffers')
    assert current < previous


@pytest.mark.parametrize('component', [
    'sentinel.mirror_schema', 'sentinel.execution.evidence_schema',
    'sentinel.feed.generation_admission', 'sentinel.panel.review_schema',
    'sentinel.automation.notification_completion', 'sentinel.checkpoint_lineage_access',
    'sentinel.panel.revision_commit',
])
def test_other_pinned_readers_reuse_only_complete_native_witnesses(conn, monkeypatch, component):
    operational_schema.install_quiescent(conn)
    if component == 'sentinel.panel.review_schema':
        from sentinel.panel import review_schema
        review_schema.install_quiescent(conn)
    conn.commit()
    full = operational_catalog._require_extension
    calls = []
    def counted(*args, **kwargs):
        calls.append(args[1])
        return full(*args, **kwargs)
    monkeypatch.setattr(operational_catalog, '_require_extension', counted)
    for _ in range(3):
        begin(conn)
        assert operational_catalog.require_extension(conn, component)
        conn.rollback()
    assert calls == [component]
    # A changed native trigger must force full comparison, even with no epoch
    # bump from DROP. Index-only components are covered by their index witness.
    import importlib
    module = importlib.import_module(component)
    table, trigger = sorted(operational_catalog._pairs(module))[0]
    conn.execute(psycopg.sql.SQL('DROP TRIGGER {} ON {}').format(
        psycopg.sql.Identifier(trigger), psycopg.sql.Identifier(table)))
    conn.commit()
    begin(conn)
    with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
        operational_catalog.require_extension(conn, component)
    assert calls == [component, component]


def test_checkpoint_index_change_without_audit_epoch_invalidates_proof(conn):
    from sentinel import checkpoint_lineage_access as access
    operational_schema.install_quiescent(conn)
    conn.commit()
    begin(conn)
    operational_catalog.require_extension(conn, access.__name__)
    conn.rollback()
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed DISABLE')
    conn.execute(psycopg.sql.SQL('DROP INDEX {}').format(psycopg.sql.Identifier(access.INDEX)))
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed ENABLE')
    conn.commit()
    begin(conn)
    with pytest.raises(operational_catalog.OperationalCatalogRefused):
        operational_catalog.require_extension(conn, access.__name__)


def test_display_reads_end_snapshots_and_remain_read_only(conn, monkeypatch):
    from sentinel.feed import store
    conn.commit()
    with monkeypatch.context() as patch:
        patch.setattr(store, 'connect', lambda *_: conn)
        display = sources._display_connect(conn.info.dsn)
    def observe(current):
        return current.execute("SELECT current_setting('transaction_isolation'),"
            "current_setting('transaction_read_only')").fetchone()
    assert sources._read(display, observe, 2000) == (('repeatable read', 'on'), None)
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    def write(current):
        current.execute('CREATE TABLE display_must_not_write(id int)')
    value, error = sources._read(display, write, 2000)
    assert value is None and 'ReadOnlySqlTransaction' in error
    assert sources._read(display, lambda c: c.execute('SELECT 1').fetchone(), 2000) == ((1,), None)


def test_disabled_audit_and_dropped_source_guard_never_reuse_proof(conn):
    operational_schema.install_quiescent(conn)
    conn.commit()
    begin(conn)
    _, _, original_epoch, _ = display_checks(conn)
    conn.rollback()
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed DISABLE')
    conn.commit()
    begin(conn)
    with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
        read_projection._subject_facts(conn)
    conn.rollback()
    conn.execute('DROP TRIGGER op_read_commands ON sentinel_commands')
    conn.execute('ALTER EVENT TRIGGER sentinel_operational_evidence_ddl_changed ENABLE')
    conn.commit()
    begin(conn)
    assert conn.execute('SELECT incarnation::text,epoch FROM sentinel_operational_ddl_epoch').fetchone() == original_epoch
    with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
        read_projection._require_display_schema(conn)


def test_untracked_drop_forces_full_comparison_without_auditor_change(conn):
    operational_schema.install_quiescent(conn)
    conn.commit()
    begin(conn)
    _, _, original_epoch, _ = display_checks(conn)
    conn.rollback()
    conn.execute('DROP TRIGGER op_read_commands ON sentinel_commands')
    conn.commit()
    begin(conn)
    assert conn.execute('SELECT incarnation::text,epoch FROM sentinel_operational_ddl_epoch').fetchone() == original_epoch
    with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
        read_projection._require_display_schema(conn)


def test_absolute_lifetime_and_mutable_priority_remain_independent(conn, monkeypatch):
    operational_schema.install_quiescent(conn)
    conn.commit()
    now = time.monotonic()
    wall = time.time()
    monkeypatch.setattr(catalog_proof.time, 'monotonic', lambda: now)
    monkeypatch.setattr(catalog_proof.time, 'time', lambda: wall)
    full = operational_catalog._require_extension
    calls = []

    def count(*args, **kwargs):
        if args[1] == panel_schema.__name__:
            calls.append(1)
        return full(*args, **kwargs)

    monkeypatch.setattr(operational_catalog, '_require_extension', count)
    begin(conn)
    read_projection._require_display_schema(conn)
    now += catalog_proof._SECONDS - 1
    read_projection._require_display_schema(conn)
    assert len(calls) == 1
    now += 1
    read_projection._require_display_schema(conn)
    assert len(calls) == 2
    wall += catalog_proof._SECONDS
    read_projection._require_display_schema(conn)
    assert len(calls) == 3
    conn.rollback()
    conn.execute('DELETE FROM sentinel_alert_delivery_priority')
    conn.commit()
    begin(conn)
    with pytest.raises(panel_schema.OperationalReadSchemaRefused, match='priority'):
        read_projection._require_display_schema(conn)
    assert len(calls) == 3


def test_language_rename_changes_definitions_without_public_ddl(conn):
    operational_schema.install_quiescent(conn)
    conn.commit()
    begin(conn)
    _, _, original_epoch, _ = display_checks(conn)
    conn.rollback()
    conn.execute('ALTER LANGUAGE plpgsql RENAME TO private_altered_language')
    conn.commit()
    begin(conn)
    assert conn.execute('SELECT incarnation::text,epoch FROM sentinel_operational_ddl_epoch').fetchone() == original_epoch
    with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
        read_projection._require_display_schema(conn)


@pytest.mark.parametrize('damage', [None, 'disabled', 'missing'])
def test_structural_comparison_remains_available_to_restricted_reader(conn, monkeypatch, damage):
    operational_schema.install_quiescent(conn)
    if damage == 'disabled':
        conn.execute('ALTER TABLE sentinel_processed_sessions DISABLE TRIGGER op_commit_processed_sessions')
    elif damage == 'missing':
        conn.execute('DROP TRIGGER op_commit_processed_sessions ON sentinel_processed_sessions')
    role = psycopg.sql.Identifier('private_structural_reader_' + (damage or 'valid'))
    conn.execute(psycopg.sql.SQL('CREATE ROLE {}').format(role))
    conn.execute('REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM PUBLIC')
    conn.execute(psycopg.sql.SQL('GRANT SELECT ON sentinel_operational_read_revisions,'
                 'sentinel_alert_delivery_priority TO {}').format(role))
    conn.commit()
    begin(conn)
    conn.execute(psycopg.sql.SQL('SET LOCAL ROLE {}').format(role))
    assert conn.execute("SELECT has_function_privilege('pg_control_system()','EXECUTE')").fetchone() == (False,)
    if damage is None:
        assert read_projection._require_display_schema(conn)
        from sentinel.panel import revision_commit
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            revision_commit.require_schema(conn)
    else:
        def refuses():
            with pytest.raises(operational_catalog.OperationalCatalogRefused, match='CATALOG_CHANGED'):
                read_projection._require_display_schema(conn)
        refuses()
        full = operational_catalog._require_extension
        def omitted(current, name, **kwargs):
            if name == 'sentinel.panel.revision_commit':
                return True
            return full(current, name, **kwargs)
        monkeypatch.setattr(operational_catalog, '_require_extension', omitted)
        with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
            refuses()


def test_source_column_visibility_matches_information_schema(conn):
    conn.execute('CREATE SCHEMA private_dashboard')
    conn.execute('CREATE TABLE private_dashboard.sentinel_commands(selected bigint,hidden text)')
    conn.execute('CREATE VIEW private_dashboard.private_view AS SELECT 1 AS visible')
    conn.execute('CREATE MATERIALIZED VIEW private_dashboard.private_mat AS SELECT 1 AS concealed')
    conn.execute('CREATE ROLE private_dashboard_reader')
    conn.execute('GRANT USAGE ON SCHEMA private_dashboard TO private_dashboard_reader')
    conn.execute('GRANT SELECT(selected) ON private_dashboard.sentinel_commands TO private_dashboard_reader')
    conn.execute('GRANT SELECT ON private_dashboard.private_mat,private_dashboard.private_view TO private_dashboard_reader')
    conn.execute('SET LOCAL ROLE private_dashboard_reader')
    conn.execute('SET LOCAL search_path=private_dashboard,public')
    expected = ['sentinel_commands','private_mat','private_view','absent']
    prior = {name:set() for name in expected}
    for table, column in conn.execute('SELECT table_name,column_name FROM information_schema.columns '
            'WHERE table_schema=ANY(current_schemas(false)) AND table_name=ANY(%s)', (expected,)):
        prior[table].add(column)
    assert prior == {'sentinel_commands': {'selected'}, 'private_mat':set(), 'private_view':{'visible'}, 'absent':set()}
    assert sources._visible_source_columns(conn, expected) == prior


def test_source_discovery_costs_less_than_full_information_schema_view(conn, monkeypatch):
    statements = []
    execute = psycopg.Cursor.execute
    def record(cursor, query, params=None, **kwargs):
        statements.append((query, params))
        return execute(cursor, query, params, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(psycopg.Cursor, 'execute', record)
        sources._automation_schema(conn)
    current, params = statements[-1]
    original = ('SELECT table_name,column_name FROM information_schema.columns '
                'WHERE table_schema=ANY(current_schemas(false)) AND table_name=ANY(%s)')
    measures = []
    for query in (original,current):
        plan = conn.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) '+query, params).fetchone()[0][0]['Plan']
        measures.append(plan['Shared Hit Blocks'] + plan['Shared Read Blocks'])
    old, new = measures
    print(f'column discovery baseline={old} buffers focused={new} buffers')
    assert new < old
