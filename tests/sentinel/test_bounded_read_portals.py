"""Real server-side streaming remains bounded and names stop accumulating."""
from contextlib import closing, ExitStack
import uuid

import psycopg
import pytest

from sentinel.feed import store
from tests.sentinel.test_operational_catalog_integration import cluster


@pytest.fixture
def conn(cluster):
    with closing(store.connect(cluster.sync_dsn)) as connection:
        yield connection


@pytest.mark.parametrize('prefix', ['snapshot_', 'shadow_status_', 'sentinel_stream_'])
def test_automatic_sites_reuse_closed_names_without_buffering(conn, prefix):
    names = set()
    for _ in range(50):
        with conn.cursor(name=prefix+uuid.uuid4().hex) as cursor:
            assert isinstance(cursor, psycopg.ServerCursor)
            cursor.itersize = 7
            cursor.execute('SELECT generate_series(1,100)')
            assert cursor.fetchone() == (1,)
            names.add(cursor.name)
    assert names == {'sentinel_read_0'}
    assert conn.execute('SELECT count(*) FROM pg_cursors').fetchone() == (0,)


def test_nested_streams_do_not_collide_and_hold_survives_commit(conn):
    with store.streaming_cursor(conn, 'SELECT generate_series(1,20)', batch=3,
                                withhold=True) as outer:
        with store.streaming_cursor(conn, 'SELECT 99') as inner:
            assert inner.name != outer.name
            assert inner.fetchone() == (99,)
            assert outer.fetchone() == (1,)
        conn.commit()
        assert outer.fetchone() == (2,)
    with store.streaming_cursor(conn, 'SELECT 7') as reused:
        assert reused.name == 'sentinel_read_0'


def test_explicit_generated_namespace_name_is_reserved_until_close(conn):
    with conn.cursor(name='sentinel_read_0') as explicit:
        explicit.execute('SELECT 3')
        with store.streaming_cursor(conn, 'SELECT 7') as automatic:
            assert automatic.name == 'sentinel_read_1'
            assert automatic.fetchone() == (7,)
        assert explicit.fetchone() == (3,)
    with store.streaming_cursor(conn, 'SELECT 9') as automatic:
        assert automatic.name == 'sentinel_read_0'
        with pytest.raises(store.PortalCapacityExceeded):
            conn.cursor(name='sentinel_read_0')
        assert automatic.fetchone() == (9,)


def test_exhaustion_refuses_without_client_side_fallback(conn):
    with ExitStack() as stack:
        for _ in range(32):
            stack.enter_context(store.streaming_cursor(conn, 'SELECT 1'))
        with pytest.raises(store.PortalCapacityExceeded):
            stack.enter_context(store.streaming_cursor(conn, 'SELECT 1'))
    with store.streaming_cursor(conn, 'SELECT 2') as cursor:
        assert cursor.name == 'sentinel_read_0'


def test_repeated_close_cannot_release_a_new_owners_slot(conn):
    prior = conn.cursor(name='snapshot_'+uuid.uuid4().hex)
    prior.execute('SELECT 1')
    prior.close()
    with conn.cursor(name='snapshot_'+uuid.uuid4().hex) as current:
        current.execute('SELECT 2')
        assert current.name == prior.name
        prior.close()
        with conn.cursor(name='shadow_status_'+uuid.uuid4().hex) as nested:
            nested.execute('SELECT 3')
            assert nested.name != current.name
            assert current.fetchone() == (2,)


def test_failed_hold_close_never_recycles_a_surviving_server_portal(conn):
    held = conn.cursor(name='sentinel_stream_'+uuid.uuid4().hex, withhold=True)
    held.execute('SELECT generate_series(1,20)')
    assert held.fetchone() == (1,)
    conn.commit()
    with pytest.raises(psycopg.errors.DivisionByZero):
        conn.execute('SELECT 1/0')
    held.close()
    conn.rollback()
    assert conn.execute('SELECT count(*) FROM pg_cursors WHERE name=%s', (held.name,)).fetchone() == (1,)
    held.close()
    with conn.cursor(name='snapshot_'+uuid.uuid4().hex) as current:
        current.execute('SELECT 2')
        assert current.name != held.name
        assert current.fetchone() == (2,)


def test_explicit_names_and_other_connections_keep_their_own_namespace(conn, cluster):
    with conn.cursor(name='caller_owned') as explicit:
        explicit.execute('SELECT 1')
        assert explicit.name == 'caller_owned'
        with closing(store.connect(cluster.sync_dsn)) as other:
            with other.cursor(name='snapshot_'+uuid.uuid4().hex) as second:
                second.execute('SELECT 2')
                assert second.name == 'sentinel_read_0'


def test_rollback_error_and_generator_close_release_slots(conn):
    with pytest.raises(psycopg.errors.DivisionByZero):
        with store.streaming_cursor(conn, 'SELECT 1/0'):
            pass
    conn.rollback()
    with store.streaming_cursor(conn, 'SELECT 8') as cursor:
        assert cursor.name == 'sentinel_read_0'
    def rows():
        with store.streaming_cursor(conn, 'SELECT generate_series(1,50)') as cursor:
            yield from cursor
    stream = rows()
    assert next(stream) == (1,)
    stream.close()
    with store.streaming_cursor(conn, 'SELECT 9') as cursor:
        assert cursor.name == 'sentinel_read_0'


def test_independent_committed_proof_connection_keeps_the_same_bounded_portals(conn):
    from sentinel import committed_read
    conn.execute('SELECT 1')
    with committed_read.proof_connection(conn) as proof:
        assert proof is not conn
        assert proof.info.dbname==conn.info.dbname
        names=set()
        for _ in range(10):
            with proof.cursor(name='snapshot_'+uuid.uuid4().hex) as cursor:
                cursor.execute('SELECT generate_series(1,5)')
                assert cursor.fetchone()==(1,)
                names.add(cursor.name)
        assert names=={'sentinel_read_0'}
        assert proof.execute('SHOW transaction_read_only').fetchone()==('on',)
    assert proof.closed
    assert conn.execute('SELECT 2').fetchone()==(2,)


def test_real_query_statistics_have_bounded_utility_cardinality(cluster):
    # This is this test module's private cluster, never the installed PAPER DB.
    from tests.support.postgres import _run, _as_pg_user, _find_pg_bin
    with closing(store.connect(cluster.sync_dsn)) as owner:
        owner.autocommit = True
        owner.execute("ALTER SYSTEM SET shared_preload_libraries='pg_stat_statements'")
    result = _run(_as_pg_user([_find_pg_bin('pg_ctl'), '-D', cluster.datadir,
                              '-l', cluster.datadir+'/server.log',
                              '-m', 'fast', '-w', 'restart']))
    assert result.returncode == 0, result.stderr
    with closing(store.connect(cluster.sync_dsn)) as current:
        current.execute('CREATE EXTENSION pg_stat_statements')
        current.execute('SET pg_stat_statements.track_utility=on')
        current.commit()
        for _ in range(40):
            with store.streaming_cursor(current, 'SELECT generate_series(1,20)') as cursor:
                assert cursor.fetchone() == (1,)
        entries = current.execute("SELECT query,calls FROM pg_stat_statements WHERE "
            "query ~ '^(DECLARE|FETCH|CLOSE).*sentinel_read_' ORDER BY query").fetchall()
        assert len(entries) == 3, entries
        assert all(calls == 40 for _, calls in entries), entries
        print('pg_stat_statements: 40 streams / 120 utility calls / 3 entries')
