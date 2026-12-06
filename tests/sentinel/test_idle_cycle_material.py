"""Native row, storage and ownership falsifiers for diagnostic material reuse."""
from contextlib import closing
from dataclasses import replace
import json
from types import SimpleNamespace

import psycopg
from psycopg.types.json import Jsonb, set_json_loads
import pytest

from sentinel.automation import cycle_material as material
from tests.sentinel.test_operational_catalog_integration import cluster  # noqa: F401

QUERY = ('SELECT cycle_id,state,diagnostic,updated_at FROM sentinel_automation_cycles '
         'ORDER BY cycle_id')


@pytest.fixture
def conn(cluster):
    material._entries.clear()
    with closing(psycopg.connect(cluster.sync_dsn)) as c:
        c.execute('CREATE TABLE sentinel_automation_cycles '
                  '(cycle_id text PRIMARY KEY,state text,diagnostic jsonb,updated_at integer)')
        c.execute('ALTER TABLE sentinel_automation_cycles ALTER diagnostic SET STORAGE EXTERNAL')
        c.execute("INSERT INTO sentinel_automation_cycles VALUES ('cycle','WAITING_OPEN',%s,1)",
                  (Jsonb({'cash_correction_classifications':[
                      {'id':str(i),'proof':'x'*400} for i in range(2800)],'retry_phase':'PREPARE'}),))
        c.commit()
        yield c
        c.rollback()
        c.execute('DROP TABLE sentinel_automation_cycles')
        c.commit()
    material._entries.clear()


def record_wire(monkeypatch, conn):
    calls=[]
    original=psycopg.Cursor.execute
    def execute(cursor, query, params=None, **kwargs):
        result=original(cursor,query,params,**kwargs)
        if cursor.connection is conn and '_cycle_candidates AS MATERIALIZED' in str(query):
            payload=cursor.pgresult.get_value(0,2) if cursor.pgresult.ntuples else None
            calls.append(dict(query=query,params=params,payload_bytes=len(payload) if payload is not None else 0))
        return result
    monkeypatch.setattr(psycopg.Cursor,'execute',execute)
    return calls


def test_real_sized_diagnostic_is_omitted_only_on_a_fresh_warm_witness(conn,monkeypatch):
    wire=record_wire(monkeypatch,conn)
    first=material.read(conn,QUERY)
    assert material._entries, 'the actual diagnostic scale must enter the bounded cache'
    retained=next(iter(material._entries.values()))
    first[0][2]['cash_correction_classifications'][0]['proof']='caller change'
    second=material.read(conn,QUERY)
    assert second[0][2]['cash_correction_classifications'][0]['proof']=='x'*400
    assert wire[0]['payload_bytes']>1_100_000 and wire[1]['payload_bytes']==0
    assert next(iter(material._entries.values())) is retained
    query,params=wire[-1]['query'],wire[-1]['params']
    cold_params=('{}',*params[1:])
    def buffers(arguments):
        result=conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '
            'SELECT sum(octet_length(row_to_json(v)::text)) FROM ('+query+') v',arguments).fetchone()[0]
        plan=result[0]['Plan']
        return plan.get('Shared Hit Blocks',0)+plan.get('Shared Read Blocks',0)
    cold,warm=buffers(cold_params),buffers(params)
    assert warm<cold, 'the warm serialized result must avoid TOAST payload work'
    print(f'cycle diagnostic: cold bytes={wire[0]["payload_bytes"]}, warm bytes=0; buffers={cold}/{warm}')


@pytest.mark.parametrize('change',['update','replace','delete','rewrite','recreate','ddl'])
def test_native_changes_with_same_cycle_id_cannot_reuse_old_diagnostic(conn,cluster,monkeypatch,change):
    wire=record_wire(monkeypatch,conn)
    material.read(conn,QUERY);conn.rollback()
    with closing(psycopg.connect(cluster.sync_dsn,autocommit=True)) as writer:
        if change=='update':
            writer.execute("UPDATE sentinel_automation_cycles SET diagnostic='{"+'"new":true'+"}'")
        elif change=='replace':
            writer.execute('DELETE FROM sentinel_automation_cycles')
            writer.execute("INSERT INTO sentinel_automation_cycles VALUES ('cycle','BLOCKED','{"+'"new":true'+"}',2)")
        elif change=='delete':
            writer.execute('DELETE FROM sentinel_automation_cycles')
        elif change=='rewrite':
            writer.execute('VACUUM FULL sentinel_automation_cycles')
        elif change=='recreate':
            writer.execute('DROP TABLE sentinel_automation_cycles')
            writer.execute('CREATE TABLE sentinel_automation_cycles '
                '(cycle_id text PRIMARY KEY,state text,diagnostic jsonb,updated_at integer)')
            writer.execute("INSERT INTO sentinel_automation_cycles VALUES ('cycle','BLOCKED','{"+'"new":true'+"}',2)")
        else:
            writer.execute('ALTER TABLE sentinel_automation_cycles ADD COLUMN independent_witness integer')
    actual=material.read(conn,QUERY)
    if change=='delete':
        assert actual==[]
    else:
        assert wire[-1]['payload_bytes']>0
        if change in ('update','replace','recreate'):
            assert actual[0][2]=={'new':True}


@pytest.mark.parametrize('locking',['FOR UPDATE','FOR NO KEY UPDATE','FOR SHARE','FOR KEY SHARE'])
def test_assigned_writer_and_locking_read_keep_the_complete_path(conn,monkeypatch,locking):
    wire=record_wire(monkeypatch,conn)
    material.read(conn,QUERY);conn.rollback()
    prior=next(iter(material._entries.values()))
    conn.execute("UPDATE sentinel_automation_cycles SET diagnostic='{"+'"own":true'+"}'")
    assert material.read(conn,QUERY)[0][2]=={'own':True}
    assert wire[-1]['payload_bytes']>0
    assert next(iter(material._entries.values())) is prior, 'assigned writers cannot seed reusable bytes'
    conn.rollback()
    before=len(wire)
    assert material.read(conn,QUERY+' '+locking)[0][2]['retry_phase']=='PREPARE'
    assert len(wire)==before


@pytest.mark.parametrize('damage',['bytes','size','shape'])
def test_damaged_optional_material_falls_back_to_full_query(conn,damage):
    material.read(conn,QUERY)
    slot,item=next(iter(material._entries.items()))
    if damage=='bytes':
        item=replace(item,data=b'broken')
    elif damage=='size':
        item=replace(item,raw_size=material.MAX_RAW_BYTES+1)
    else:
        import zlib
        item=replace(item,data=zlib.compress(b'[]'),raw_size=2)
    material._entries[slot]=item
    assert material.read(conn,QUERY)[0][2]['retry_phase']=='PREPARE'


def test_expiry_during_query_repeats_headers_and_payload_in_one_new_snapshot(conn,cluster,monkeypatch):
    material.read(conn,QUERY)
    retained=next(iter(material._entries.values()))
    original=material._complete
    changed=False
    def complete(c,query,params,**kwargs):
        nonlocal changed
        value=original(c,query,params,**kwargs)
        if '_cycle_candidates AS MATERIALIZED' in query and not changed:
            changed=True
            monkeypatch.setattr(material,'time',SimpleNamespace(
                monotonic=lambda:retained.start+material.SECONDS+1,
                time=lambda:retained.wall+material.SECONDS+1))
            with closing(psycopg.connect(cluster.sync_dsn)) as writer:
                writer.execute("UPDATE sentinel_automation_cycles SET state='BLOCKED',"
                               "diagnostic='{"+'"new":true'+"}',updated_at=2")
                writer.commit()
        return value
    monkeypatch.setattr(material,'_complete',complete)
    actual=material.read(conn,QUERY)
    assert actual==[('cycle','BLOCKED',{'new':True},2)]


def test_nonstandard_json_codec_keeps_its_original_driver_behavior(conn,monkeypatch):
    def custom(value):
        result=json.loads(value)
        result['private_codec']=True
        return result
    set_json_loads(custom,context=conn)
    wire=record_wire(monkeypatch,conn)
    assert material.read(conn,QUERY)[0][2]['private_codec'] is True
    assert wire==[] and not material._entries


@pytest.mark.parametrize('bound',['nodes','graph','depth','raw'])
def test_cache_admission_has_independent_work_and_encoding_bounds(monkeypatch,bound):
    value={'a':[{'b':'x'*128} for _ in range(10)]}
    setting={'nodes':'MAX_NODES','graph':'MAX_GRAPH_BYTES','depth':'MAX_DEPTH','raw':'MAX_RAW_BYTES'}[bound]
    monkeypatch.setattr(material,setting,1 if bound=='depth' else 16)
    assert material._pack(value) is None


def test_total_retention_and_entry_count_are_bounded(monkeypatch):
    material._entries.clear()
    monkeypatch.setattr(material,'MAX_BYTES',100)
    monkeypatch.setattr(material,'MAX_ENTRIES',2)
    now,wall=material.time.monotonic(),material.time.time()
    for i in range(6):
        material._retain((material.os.getpid(),str(i)),material.Entry('[]',b'x',1,now,wall,60))
        assert sum(v.size for v in material._entries.values())<=100
    monkeypatch.setattr(material,'MAX_BYTES',1000)
    for i in range(6,12):
        material._retain((material.os.getpid(),str(i)),material.Entry('[]',b'x',1,now,wall,60))
        assert len(material._entries)<=2


@pytest.mark.parametrize('clock',['monotonic','time'])
def test_clock_regression_and_absolute_expiry_never_renew_a_hit(conn,monkeypatch,clock):
    material.read(conn,QUERY)
    item=next(iter(material._entries.values()))
    now,wall=material.time.monotonic(),material.time.time()
    values={'monotonic':now,'time':wall}
    values[clock]=(item.start if clock=='monotonic' else item.wall)-1
    monkeypatch.setattr(material,'time',SimpleNamespace(**{name:lambda name=name:values[name] for name in values}))
    assert material.read(conn,QUERY)[0][2]['retry_phase']=='PREPARE'
    assert next(iter(material._entries.values())) is not item


def test_status_readers_do_not_transfer_the_retained_cash_proof(conn,monkeypatch):
    from sentinel.panel import cycle_status, sources
    conn.execute('ALTER TABLE sentinel_automation_cycles '
        'ALTER updated_at TYPE timestamptz USING to_timestamp(updated_at),'
        "ADD decision_session date DEFAULT '2031-04-21',"
        "ADD effective_session date DEFAULT '2031-04-22',"
        'ADD historical_state_only boolean DEFAULT false,ADD plan_id text,ADD plan_fingerprint text,'
        'ADD next_wake_at timestamptz,ADD last_clean_reconciliation_id bigint,'
        'ADD failure_code text,ADD failure_detail text,ADD attempt_count integer DEFAULT 0,'
        'ADD prepare_at timestamptz,ADD execution_open_at timestamptz,'
        'ADD execute_at timestamptz,ADD execution_close_at timestamptz DEFAULT clock_timestamp(),'
        'ADD created_at timestamptz DEFAULT clock_timestamp(),ADD completed_at timestamptz')
    conn.commit()
    wire=[]
    original=psycopg.Cursor.execute
    def execute(cursor,query,params=None,**kwargs):
        result=original(cursor,query,params,**kwargs)
        if str(query).startswith('SELECT cycle_id,state,decision_session') and cursor.pgresult.ntuples:
            wire.append(sum(len(cursor.pgresult.get_value(0,i) or b'') for i in range(cursor.pgresult.nfields)))
        return result
    monkeypatch.setattr(psycopg.Cursor,'execute',execute)
    status=cycle_status.latest(conn)
    assert status.cycle_id=='cycle' and status.state.value=='WAITING_OPEN'
    assert not hasattr(status,'diagnostic')
    displayed=sources._latest_automation_cycle(conn)
    assert displayed['diagnostic']=={'retry_phase':'PREPARE'}
    assert len(wire)==2 and max(wire)<4096
    durable=conn.execute('SELECT diagnostic FROM sentinel_automation_cycles').fetchone()[0]
    assert len(durable['cash_correction_classifications'])==2800


@pytest.mark.parametrize('scope',['search_path','replication_role','row_security'])
def test_unsupported_native_scope_returns_full_material_and_cannot_seed_reuse(conn,monkeypatch,scope):
    wire=record_wire(monkeypatch,conn)
    material.read(conn,QUERY)
    prior=next(iter(material._entries.values()))
    conn.rollback()
    if scope=='search_path':
        conn.execute('SET search_path=public,pg_catalog')
    elif scope=='replication_role':
        conn.execute("SET session_replication_role='replica'")
    else:
        conn.execute('ALTER TABLE sentinel_automation_cycles ENABLE ROW LEVEL SECURITY')
        conn.commit()
    assert material.read(conn,QUERY)[0][2]['retry_phase']=='PREPARE'
    assert wire[-1]['payload_bytes']>0
    assert next(iter(material._entries.values())) is prior


def test_role_without_native_witness_privilege_uses_the_original_complete_read(conn,monkeypatch):
    import uuid
    from psycopg import sql
    wire=record_wire(monkeypatch,conn)
    material.read(conn,QUERY);conn.rollback()
    role='private_cycle_'+uuid.uuid4().hex
    conn.execute(sql.SQL('CREATE ROLE {}').format(sql.Identifier(role)))
    conn.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(sql.Identifier(role)))
    conn.execute(sql.SQL('GRANT SELECT ON sentinel_automation_cycles TO {}').format(sql.Identifier(role)))
    conn.execute('REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM PUBLIC')
    conn.commit()
    try:
        conn.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
        assert conn.info.parameter_status('is_superuser')=='off'
        assert conn.execute("SELECT has_function_privilege('pg_catalog.pg_control_system()','EXECUTE')").fetchone()==(False,)
        assert material.read(conn,QUERY)[0][2]['retry_phase']=='PREPARE'
        assert len(wire)==1, 'restricted roles must not execute an optional native witness'
    finally:
        conn.rollback()
        conn.execute('RESET ROLE')
        conn.execute(sql.SQL('REVOKE SELECT ON sentinel_automation_cycles FROM {}').format(sql.Identifier(role)))
        conn.execute(sql.SQL('REVOKE USAGE ON SCHEMA public FROM {}').format(sql.Identifier(role)))
        conn.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))
        conn.commit()
