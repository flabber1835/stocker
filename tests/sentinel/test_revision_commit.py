"""Real cross-transaction contention, authenticated migration and invalidation."""
from contextlib import closing

import psycopg
import pytest

from sentinel import operational_schema, operational_ddl_epoch, schema
from sentinel.feed import store
from sentinel.panel import revision_commit as commit, operational_schema as base
from tests.sentinel.test_operational_catalog_integration import cluster, conn  # noqa: F401
from tests.sentinel.test_dashboard_dependency_handoff import account


@pytest.fixture
def predecessor(conn, monkeypatch):
    with monkeypatch.context() as prior:
        prior.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS', ('sentinel.checkpoint_lineage_access',))
        original = operational_schema.install_quiescent(conn)
    assert commit.require_schema(conn, allow_absent=True) is False
    conn.rollback()
    return original


def revisions(conn):
    return dict(conn.execute(f'SELECT scope,revision FROM {base.REVISION}').fetchall())


def mutate(conn, name='rolling-private:v1'):
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
        "VALUES (%s,'2026-12-02','{}') ON CONFLICT(cursor_name) DO UPDATE SET state=EXCLUDED.state", (name,))


@pytest.mark.parametrize('installed', [False, True])
@pytest.mark.parametrize('finish', ['commit', 'rollback'])
def test_account_append_during_long_source_transaction(conn, predecessor, installed, finish):
    if installed:
        operational_schema.install_quiescent(conn)
    before = revisions(conn)
    conn.rollback()
    with closing(store.connect(conn.info.dsn)) as writer, closing(store.connect(conn.info.dsn)) as collector:
        mutate(writer)
        collector.execute("SET LOCAL lock_timeout='100ms'")
        if installed:
            account(collector)
        else:
            # Exact predecessor reproduces the close's shared PAPER-row lock.
            with pytest.raises(psycopg.errors.LockNotAvailable):
                account(collector)
            collector.rollback()
        assert revisions(conn) == {**before, 'PAPER':before['PAPER'] + int(installed)}
        conn.rollback()
        getattr(writer, finish)()
        after = revisions(conn)
        delta = int(finish == 'commit')
        assert after == {'PAPER':before['PAPER'] + int(installed) + delta,
                         'SHADOW':before['SHADOW'] + delta}


def test_exact_extension_keeps_original_authority_and_epoch(conn, predecessor, monkeypatch):
    # Isolate the historical revision migration from later access-path upgrades.
    monkeypatch.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS',
                        ('sentinel.checkpoint_lineage_access', commit.__name__))
    before = operational_ddl_epoch.current(conn)
    original = conn.execute('SELECT session,state,updated_at FROM sentinel_processed_sessions '
        'WHERE cursor_name=%s', (operational_schema.CURSOR,)).fetchone()
    conn.rollback()
    assert operational_schema.install_quiescent(conn) == predecessor
    assert operational_ddl_epoch.current(conn) == (before[0], before[1]+1)
    assert conn.execute('SELECT session,state,updated_at FROM sentinel_processed_sessions '
        'WHERE cursor_name=%s', (operational_schema.CURSOR,)).fetchone() == original
    assert operational_schema.contracts() == predecessor['contracts']
    schema.require_runtime_schema(conn)
    conn.rollback()
    assert operational_schema.install_quiescent(conn) == predecessor
    assert operational_ddl_epoch.current(conn) == (before[0], before[1]+1)


@pytest.mark.parametrize('name,shadow', [('rolling-private:v1', True), ('unknown-private:v1', True),
    ('broker-recovery-db-incarnation:v1', False), ('informational-paper-mirror:v1:private', False)])
def test_rollback_and_multiple_cursor_rows_remain_atomic(conn, predecessor, name, shadow):
    operational_schema.install_quiescent(conn)
    before = revisions(conn)
    mutate(conn, name)
    mutate(conn, name)
    assert revisions(conn) == before
    conn.rollback()
    assert revisions(conn) == before
    mutate(conn, name)
    mutate(conn, name)
    conn.commit()
    assert revisions(conn) == {'PAPER':before['PAPER']+2, 'SHADOW':before['SHADOW']+2*int(shadow)}


def test_shared_rollout_and_truncate_keep_atomic_invalidation(conn, predecessor):
    operational_schema.install_quiescent(conn)
    conn.execute("INSERT INTO sentinel_rollout_state(id,mode,version) VALUES(1,'PINNED_1_00',1) ON CONFLICT DO NOTHING")
    conn.commit()
    before = revisions(conn)
    conn.rollback()
    with closing(store.connect(conn.info.dsn)) as writer, closing(store.connect(conn.info.dsn)) as collector:
        writer.execute('UPDATE sentinel_rollout_state SET mode=mode')
        collector.execute("SET LOCAL lock_timeout='100ms'")
        account(collector)
        writer.commit()
    assert revisions(conn) == {'PAPER':before['PAPER']+2,'SHADOW':before['SHADOW']+1}
    before = revisions(conn)
    conn.execute('TRUNCATE sentinel_rollout_state')
    assert revisions(conn) == {key:value+1 for key,value in before.items()}
    conn.rollback()
    assert revisions(conn) == before


@pytest.mark.parametrize('damage', ['missing', 'disabled', 'immediate', 'old_duplicate', 'marker', 'signature'])
def test_partial_or_changed_extension_never_projects_a_trusted_base(conn, predecessor, damage):
    operational_schema.install_quiescent(conn)
    name = 'op_commit_processed_sessions'
    if damage == 'missing':
        conn.execute(f'DROP TRIGGER {name} ON sentinel_processed_sessions')
    elif damage == 'disabled':
        conn.execute(f'ALTER TABLE sentinel_processed_sessions DISABLE TRIGGER {name}')
    elif damage == 'immediate':
        conn.execute(f'DROP TRIGGER {name} ON sentinel_processed_sessions')
        conn.execute(f'CREATE TRIGGER {name} AFTER INSERT OR UPDATE OR DELETE ON sentinel_processed_sessions '
            'FOR EACH ROW EXECUTE FUNCTION sentinel_operational_cursor_bump()')
    elif damage == 'old_duplicate':
        conn.execute('CREATE TRIGGER sentinel_operational_cursor_revision AFTER INSERT OR UPDATE OR DELETE '
            'ON sentinel_processed_sessions FOR EACH ROW EXECUTE FUNCTION sentinel_operational_cursor_bump()')
    else:
        conn.execute(f'ALTER TABLE sentinel_processed_sessions DISABLE TRIGGER {commit.ROW_GUARD}')
        if damage == 'marker':
            conn.execute('DELETE FROM sentinel_processed_sessions WHERE cursor_name=%s', (commit.CURSOR,))
        else:
            conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{hmac_sha256}',"
                "to_jsonb(%s::text)) WHERE cursor_name=%s", ('0'*64, commit.CURSOR))
        conn.execute('SET CONSTRAINTS ALL IMMEDIATE')
        conn.execute(f'ALTER TABLE sentinel_processed_sessions ENABLE TRIGGER {commit.ROW_GUARD}')
    for operation in (lambda:commit.require_schema(conn, allow_absent=True),
                      lambda:base.require_schema(conn), lambda:schema.require_runtime_schema(conn)):
        with pytest.raises(Exception, match='REVISION_COMMIT|CATALOG'):
            operation()


def test_commit_deferral_falsifier_recreates_the_original_block(conn, predecessor):
    operational_schema.install_quiescent(conn)
    conn.execute('DROP TRIGGER op_commit_processed_sessions ON sentinel_processed_sessions')
    conn.execute('CREATE TRIGGER op_commit_processed_sessions AFTER INSERT OR UPDATE OR DELETE '
        'ON sentinel_processed_sessions FOR EACH ROW EXECUTE FUNCTION sentinel_operational_cursor_bump()')
    conn.commit()
    with closing(store.connect(conn.info.dsn)) as writer, closing(store.connect(conn.info.dsn)) as collector:
        mutate(writer)
        collector.execute("SET LOCAL lock_timeout='100ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            account(collector)


def test_catalog_authentication_has_an_executed_falsifier(conn, predecessor, monkeypatch):
    operational_schema.install_quiescent(conn)
    conn.execute('ALTER TABLE sentinel_processed_sessions DISABLE TRIGGER op_commit_processed_sessions')
    def refuses():
        with pytest.raises(Exception, match='CATALOG'):
            base.require_schema(conn)
    refuses()
    monkeypatch.setattr(commit,'require_schema',lambda *_a,**_kw:True)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        refuses()


def test_failed_migration_rolls_back_every_replacement(conn, predecessor, monkeypatch):
    real = commit.install
    def fail(current):
        real(current)
        raise RuntimeError('private migration failure')
    monkeypatch.setattr(commit, 'install', fail)
    with pytest.raises(RuntimeError, match='private migration failure'):
        operational_schema.install_quiescent(conn)
    assert commit.require_schema(conn, allow_absent=True) is False
    base.require_schema(conn)
    assert operational_schema.installation(conn) == predecessor
