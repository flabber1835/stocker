"""The common direct-owner read must not open the historical event journal."""
import psycopg
import pytest

from sentinel.automation import cycle_selection, health, store
from sentinel.panel import sources
from tests.sentinel.test_operational_catalog_integration import cluster, conn


def event_scans(node):
    if node.get('Relation Name') == 'sentinel_automation_cycle_events':
        yield node
    for child in node.get('Plans', ()):
        yield from event_scans(child)


@pytest.fixture
def history(conn):
    conn.execute("""
        INSERT INTO sentinel_automation_cycles (
            cycle_id,state,decision_session,effective_session,deployment_id,broker,
            broker_account_id,takeover_epoch,control_generation,certificate_sha256,
            rollout_mode,rollout_version,config_sha256,decision_close_at,prepare_at,
            execution_open_at,execute_at,execution_close_at)
        SELECT 'cycle-'||i,'WAITING_OPEN',current_date+i,current_date+i+1,'test','paper',
            'account',1,CASE WHEN i=101 THEN 1 ELSE 2 END,repeat('a',64),'TEST',
            1,repeat('b',64),now(),now(),now()+interval '1 hour',
            now()+interval '1 hour',now()+interval '2 hours'
        FROM generate_series(1,101) i;
        INSERT INTO sentinel_automation_cycle_events(cycle_id,to_state,control_generation,fence_token)
        SELECT 'cycle-'||i,'WAITING_OPEN',2,1 FROM generate_series(1,100) i,generate_series(1,25);
        ANALYZE sentinel_automation_cycles;
        ANALYZE sentinel_automation_cycle_events
    """)
    conn.commit()
    return conn


def test_current_and_adopted_cycles_share_a_fresh_bounded_projection(history, monkeypatch):
    conn = history
    reads = []
    execute = psycopg.Cursor.execute

    def trace(cur, query, params=None, **kwargs):
        if 'candidate.control_generation=' in str(query):
            reads.append((query, params))
        return execute(cur, query, params, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, 'execute', trace)
    assert sources._latest_automation_cycle(conn, generation=1)['cycle_id'] == 'cycle-101'
    assert health.read_health(conn).latest_cycle_id == 'cycle-101'
    assert len(reads) == 2
    presence = ('SELECT ' + cycle_selection.HAS_CYCLE_SQL +
                ' FROM (VALUES(%s::bigint)) AS c(generation)')
    assert conn.execute(presence, (1,)).fetchone() == (True,)

    def scans(statement, args):
        result = conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+statement, args).fetchone()
        return list(event_scans(result[0][0]['Plan']))

    for statement, args in [*reads, (presence, (1,))]:
        nodes = scans(statement, args)
        assert nodes and all(n['Actual Loops'] == n['Shared Hit Blocks'] == 0 for n in nodes)

    # Re-run the original latest-cycle shape on this same analyzed fixture to
    # verify that the zero-loop assertion detects the idle read amplification.
    original = """SELECT c.cycle_id FROM sentinel_automation_cycles c
        WHERE c.control_generation=%s OR EXISTS (SELECT FROM sentinel_automation_cycle_events e
        WHERE e.cycle_id=c.cycle_id AND e.control_generation=%s)
        ORDER BY decision_session DESC,created_at DESC LIMIT 1"""
    assert any(n['Actual Loops'] for n in scans(original, (1, 1)))

    assert conn.execute(presence, (3,)).fetchone() == (False,)
    assert sources._latest_automation_cycle(conn, generation=3) is None
    insert = """INSERT INTO sentinel_automation_cycle_events
        (cycle_id,to_state,control_generation,fence_token) VALUES(%s,'WAITING_OPEN',3,1)"""
    with psycopg.connect(conn.info.dsn) as writer:
        writer.execute(insert, ('cycle-99',))
        assert conn.execute(presence, (3,)).fetchone() == (False,)
    assert conn.execute(presence, (3,)).fetchone() == (True,)
    assert sources._latest_automation_cycle(conn, generation=3)['cycle_id'] == 'cycle-99'
    conn.execute("UPDATE sentinel_automation_cycles SET control_generation=3 WHERE cycle_id='cycle-98'")
    assert sources._latest_automation_cycle(conn, generation=3)['cycle_id'] == 'cycle-99'
    conn.execute(insert, ('cycle-100',))
    assert sources._latest_automation_cycle(conn, generation=3)['cycle_id'] == 'cycle-100'
    assert sources._latest_automation_cycle(conn)['cycle_id'] == 'cycle-101'


def test_block_checks_probe_only_blocked_parents_and_preserve_generation_rules(history):
    conn = history
    conn.execute("UPDATE sentinel_automation_cycles SET state='BLOCKED' WHERE cycle_id='cycle-99'")
    conn.execute("UPDATE sentinel_automation_cycle_events SET to_state='BLOCKED',control_generation=5 "
                 "WHERE seq=(SELECT min(seq) FROM sentinel_automation_cycle_events WHERE cycle_id='cycle-99')")
    conn.execute('ANALYZE sentinel_automation_cycles')
    conn.execute('ANALYZE sentinel_automation_cycle_events')
    for comparison, generation, expected in [('=', 4, False), ('=', 5, True),
                                             ('>=', 4, True), ('>=', 6, False)]:
        predicate = cycle_selection.BLOCKED_EVENT_SQL.format(
            cycle_id='blocked.cycle_id', generation_test=comparison+'%s')
        statement = ("SELECT EXISTS(SELECT FROM sentinel_automation_cycles blocked "
                     "WHERE blocked.state='BLOCKED' AND "+predicate+")")
        assert conn.execute(statement, (generation,)).fetchone() == (expected,)
        plan = conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+statement, (generation,)).fetchone()
        scans = list(event_scans(plan[0][0]['Plan']))
        assert scans and all(n['Actual Loops'] == 1 and n['Node Type'] != 'Seq Scan' for n in scans)
        assert sum(n['Actual Rows'] + n.get('Rows Removed by Filter', 0) for n in scans) <= 25

    assert store.blocked_cycle_for_generation(conn, control_generation=4) is None
    assert store.blocked_cycle_for_generation(conn, control_generation=5).cycle_id == 'cycle-99'
    conn.execute("UPDATE sentinel_automation_cycles SET historical_state_only=true WHERE cycle_id='cycle-99'")
    assert store.blocked_cycle_for_generation(conn, control_generation=5).cycle_id == 'cycle-99'
    conn.execute("UPDATE sentinel_automation_cycles SET state='SUPERSEDED' WHERE cycle_id='cycle-99'")
    assert store.blocked_cycle_for_generation(conn, control_generation=5) is None


def test_negative_generation_presence_uses_quiescent_generation_index(history):
    from sentinel import operational_schema
    from sentinel.automation import generation_index

    conn = history
    statement = ('SELECT ' + cycle_selection.HAS_CYCLE_SQL +
                 ' FROM (VALUES(%s::bigint)) AS c(generation)')

    def active_scans():
        raw = conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+statement, (362,)).fetchone()[0]
        return [scan for scan in event_scans(raw[0]['Plan']) if scan['Actual Loops']]

    assert conn.execute(statement, (362,)).fetchone() == (False,)
    assert any(scan['Node Type'] == 'Seq Scan' for scan in active_scans())
    conn.rollback()
    receipt = operational_schema.install_quiescent(conn)
    assert operational_schema.install_quiescent(conn) == receipt
    assert generation_index.require_schema(conn)
    scans = active_scans()
    assert scans and all(scan['Index Name'] == generation_index.INDEX and
                         scan.get('Rows Removed by Filter', 0) == 0 for scan in scans)
    assert conn.execute(statement, (362,)).fetchone() == (False,)
    conn.execute("""INSERT INTO sentinel_automation_cycle_events
        (cycle_id,to_state,control_generation,fence_token) VALUES('cycle-99','WAITING_OPEN',362,1)""")
    assert conn.execute(statement, (362,)).fetchone() == (True,)
