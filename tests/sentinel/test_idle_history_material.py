"""Real MVCC falsifiers for unchanged-event material reuse."""
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import time
from dataclasses import replace
from types import SimpleNamespace
import zlib

import psycopg
import pytest

from sentinel.automation import control_integrity, history_material as material, integrity
from sentinel.automation.model import AutomationControl, AutomationRefused
from tests.sentinel.test_operational_catalog_integration import cluster


@pytest.fixture
def conn(cluster):
    material._entries.clear()
    with closing(psycopg.connect(cluster.sync_dsn)) as connection:
        connection.execute('CREATE TABLE sentinel_automation_events '
            '(seq bigint PRIMARY KEY,generation bigint,action text,detail jsonb)')
        connection.execute('CREATE TABLE sentinel_automation_cycle_events '
            '(seq bigint PRIMARY KEY,cycle_id text,from_state text,to_state text,'
            'control_generation bigint,fence_token bigint,detail jsonb)')
        connection.execute("INSERT INTO sentinel_automation_cycle_events VALUES "
            "(1,'cycle',NULL,'DISCOVERED',1,1,'{}')")
        connection.commit()
        yield connection
        connection.rollback()
        connection.execute('DROP TABLE sentinel_automation_events,sentinel_automation_cycle_events')
        connection.commit()
    material._entries.clear()


def cycle(conn, **kwargs):
    return material.read(conn, 'cycle', cycle_id='cycle', **kwargs)[1]


def test_unchanged_rows_skip_payload_and_decode_without_sliding_expiry(conn):
    calls = []
    def project(rows):
        calls.append(True)
        return rows
    first = cycle(conn, project=project)
    proof = next(iter(material._entries.values()))
    for _ in range(20):
        assert cycle(conn, project=project) == first
    assert len(calls) == 1
    assert next(iter(material._entries.values())).start == proof.start
    # The warm branch must actually skip the payload scan at the server.
    explain = conn.execute
    queries = []
    original = psycopg.Connection.execute
    from unittest.mock import patch
    def record(c, query, params=None, **kw):
        if c is conn and 'WITH versions AS MATERIALIZED' in str(query):
            queries.append((query, params))
        return original(c, query, params, **kw)
    with patch.object(psycopg.Connection, 'execute', record):
        cycle(conn, project=project)
    query, params = queries[0]
    plan = explain('EXPLAIN (ANALYZE, FORMAT JSON) '+query, params).fetchone()[0]
    def nodes(value):
        if isinstance(value, dict):
            yield value
            for item in value.values():
                yield from nodes(item)
        elif isinstance(value, list):
            for item in value:
                yield from nodes(item)
    skipped = [node for node in nodes(plan) if node.get('Alias') == 'payload_events'
               and node.get('Actual Loops') == 0]
    assert skipped, 'warm history query must not execute its payload scan'
    print('history: 21 reads, 1 payload/decode; warm payload scan loops=0')


@pytest.mark.parametrize('change', ['update', 'replace', 'delete', 'rewrite', 'recreate'])
def test_same_count_damage_and_storage_changes_invalidate(conn, cluster, change):
    calls = []
    def project(rows):
        calls.append(True)
        return rows
    cycle(conn, project=project)
    with closing(psycopg.connect(cluster.sync_dsn)) as writer:
        if change == 'update':
            writer.execute("UPDATE sentinel_automation_cycle_events SET detail='{\"damage\":true}'")
        elif change == 'replace':
            writer.execute('DELETE FROM sentinel_automation_cycle_events')
            writer.execute("INSERT INTO sentinel_automation_cycle_events VALUES "
                "(1,'cycle',NULL,'DISCOVERED',1,1,'{}')")
        elif change == 'delete':
            writer.execute('DELETE FROM sentinel_automation_cycle_events')
        elif change == 'rewrite':
            conn.rollback()
            writer.execute('ALTER TABLE sentinel_automation_cycle_events '
                'ALTER COLUMN detail TYPE json USING detail::json')
        else:
            conn.rollback()
            writer.execute('CREATE TABLE replacement (LIKE sentinel_automation_cycle_events INCLUDING ALL)')
            writer.execute('INSERT INTO replacement SELECT * FROM sentinel_automation_cycle_events')
            writer.execute('DROP TABLE sentinel_automation_cycle_events')
            writer.execute('ALTER TABLE replacement RENAME TO sentinel_automation_cycle_events')
        writer.commit()
    cycle(conn, project=project)
    assert len(calls) == 2


def test_control_cache_still_compares_current_singleton_and_rejects_history_damage(conn):
    control = AutomationControl(enabled=False, generation=1, kill_switch_engaged=True,
                                updated_at=datetime.now(timezone.utc))
    assert control_integrity.validate_control_lineage(conn, control) == control
    with pytest.raises(AutomationRefused, match='generation disagrees'):
        control_integrity.validate_control_lineage(conn, control.model_copy(update={'generation': 2}))
    conn.execute("INSERT INTO sentinel_automation_events VALUES (1,2,'UNKNOWN','{}')")
    conn.commit()
    with pytest.raises(AutomationRefused, match='unknown action'):
        control_integrity.validate_control_lineage(conn, control)
    with pytest.raises(AutomationRefused, match='unknown action'):
        control_integrity.validate_control_lineage(conn, control)


@pytest.mark.parametrize('clock', ['monotonic', 'wall'])
def test_expiry_clock_reversal_and_large_material_force_full_reads(conn, monkeypatch, clock):
    # The rounded deadline minus this start is just under 60 seconds.
    start = 64.0 - 3 * math.ulp(32.0)
    clocks = {'monotonic': start, 'wall': start}
    monkeypatch.setattr(material, 'time', SimpleNamespace(
        monotonic=lambda: clocks['monotonic'], time=lambda: clocks['wall']))
    calls = []
    def project(rows):
        calls.append(True)
        return rows
    cycle(conn, project=project)
    deadline = start + material.SECONDS
    clocks[clock] = math.nextafter(deadline, -math.inf)
    cycle(conn, project=project)
    assert len(calls) == 1
    clocks[clock] = deadline
    cycle(conn, project=project)
    assert len(calls) == 2
    clocks[clock] = start - 1
    cycle(conn, project=project)
    assert len(calls) == 3
    monkeypatch.setattr(material, 'MAX_BYTES', 1)
    material._entries.clear()
    cycle(conn, project=project)
    cycle(conn, project=project)
    assert len(calls) == 5 and not material._entries
    monkeypatch.setattr(material, 'MAX_EVENTS', 0)
    cycle(conn, project=project)
    assert not material._entries


def test_assigned_writes_never_reuse_or_seed_and_callers_cannot_mutate_cache(conn):
    first = cycle(conn)
    first[0][-1]['caller'] = True
    assert cycle(conn)[0][-1] == {}
    before = next(iter(material._entries.values()))
    conn.execute("UPDATE sentinel_automation_cycle_events SET detail='{\"own\":true}'")
    assert cycle(conn)[0][-1] == {'own': True}
    assert next(iter(material._entries.values())) is before
    conn.rollback()
    assert cycle(conn)[0][-1] == {}


def test_cycle_material_reuse_keeps_callers_batch_and_fresh_lineage_checks(conn):
    first = integrity._cycle_events(conn, 'cycle', {})
    batch = {}
    assert integrity._cycle_events(conn, 'cycle', batch) == first
    assert batch == {'cycle': first}
    assert integrity._cycle_events(conn, 'other', {}) == []


def test_entry_count_and_total_retained_payload_are_bounded(conn, monkeypatch):
    monkeypatch.setattr(material, 'MAX_ENTRIES', 3)
    for number in range(8):
        material.read(conn, 'cycle', cycle_id=str(number))
    assert len(material._entries) == 3
    assert sum(entry.size for entry in material._entries.values()) <= material.MAX_BYTES


def test_large_detail_is_read_but_never_retained(conn):
    conn.execute("UPDATE sentinel_automation_cycle_events SET "
                 "detail=jsonb_build_object('large',repeat('x',2097153))")
    conn.commit()
    assert len(cycle(conn)[0][-1]['large']) == 2097153
    assert not material._entries


def large_history(conn):
    conn.execute("UPDATE sentinel_automation_cycle_events SET detail="
                 "jsonb_build_object('diagnostic',repeat('x',1170000))")
    conn.execute("INSERT INTO sentinel_automation_cycle_events VALUES "
                 "(2,'cycle','DISCOVERED','PREPARING',1,1,"
                 "jsonb_build_object('diagnostic',repeat('y',1170000)))")
    conn.commit()


def test_recorded_size_history_reuses_bounded_bytes_and_skips_server_payload(conn, monkeypatch):
    large_history(conn)
    first=cycle(conn)
    entry=next(iter(material._entries.values()))
    assert isinstance(entry.value,material.PackedRows)
    assert entry.value.raw_size>material.MAX_BYTES
    assert entry.size<material.MAX_BYTES
    statements=[]
    execute=psycopg.Connection.execute
    def record(c,query,params=None,**kwargs):
        if c is conn and 'WITH versions AS MATERIALIZED' in str(query):
            statements.append((query,params))
        return execute(c,query,params,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection,'execute',record)
        for _ in range(4):
            assert cycle(conn)==first
    assert next(iter(material._entries.values())) is entry
    query,params=statements[-1]
    plan=conn.execute('EXPLAIN (ANALYZE, FORMAT JSON) '+query,params).fetchone()[0]
    def nodes(value):
        if isinstance(value,dict):
            yield value
            for item in value.values():yield from nodes(item)
        elif isinstance(value,list):
            for item in value:yield from nodes(item)
    payload=[n for n in nodes(plan) if n.get('Alias')=='payload_events']
    assert payload and all(n['Actual Loops']==0 for n in payload)
    first[0][-1]['diagnostic']='caller mutation'
    assert len(cycle(conn)[0][-1]['diagnostic'])==1170000


@pytest.mark.parametrize('damage',['update','delete','replace'])
def test_packed_history_requires_current_native_versions(conn,cluster,damage):
    large_history(conn)
    cycle(conn)
    with closing(psycopg.connect(cluster.sync_dsn)) as writer:
        if damage=='update':writer.execute("UPDATE sentinel_automation_cycle_events SET detail='{}' WHERE seq=1")
        else:
            writer.execute('DELETE FROM sentinel_automation_cycle_events WHERE seq=1')
            if damage=='replace':writer.execute("INSERT INTO sentinel_automation_cycle_events VALUES (1,'cycle',NULL,'DISCOVERED',1,1,'{}')")
        writer.commit()
    rows=cycle(conn)
    assert len(rows)==(1 if damage=='delete' else 2)
    if damage!='delete':assert rows[0][-1]=={}


@pytest.mark.parametrize('damage',['truncated','trailing','shape','depth'])
def test_damaged_packed_material_falls_back_to_complete_read(conn,damage):
    large_history(conn)
    expected=cycle(conn)
    slot,entry=next(iter(material._entries.items()))
    packed=entry.value
    if damage=='truncated':packed=packed._replace(data=packed.data[:-2])
    elif damage=='trailing':packed=packed._replace(data=packed.data+b'trailing')
    else:
        raw=b'[[1]]' if damage=='shape' else b'['*1100+b'0'+b']'*1100
        packed=material.PackedRows(zlib.compress(raw),len(raw),1)
    material._entries[slot]=replace(entry,value=packed)
    assert cycle(conn)==expected
    assert slot not in material._entries


def test_packed_input_and_single_event_have_independent_bounds(monkeypatch):
    row=[1,None,'DISCOVERED',1,1,{'body':'x'*(material.MAX_BYTES+1)}]
    assert material._pack([row]) is None
    small=[1,None,'DISCOVERED',1,1,{'body':'x'*100}]
    monkeypatch.setattr(material,'MAX_DECODE_BYTES',200)
    assert material._pack([small,small]) is None


def test_small_indexed_warm_history_never_opens_payload_scan(conn,monkeypatch):
    conn.execute("INSERT INTO sentinel_automation_cycle_events SELECT n,"
                 "CASE WHEN n<=5 THEN 'cycle' ELSE 'other'||(n%98)::text END,"
                 "'DISCOVERED','PREPARING',1,1,'{}'::jsonb FROM generate_series(2,2462) n")
    conn.execute('CREATE INDEX private_cycle_events ON sentinel_automation_cycle_events(cycle_id,seq)')
    conn.execute('ANALYZE sentinel_automation_cycle_events')
    conn.commit()
    cycle(conn)
    statements=[]
    execute=psycopg.Connection.execute
    def record(c,query,params=None,**kw):
        if c is conn and 'WITH versions AS MATERIALIZED' in str(query):statements.append((query,params))
        return execute(c,query,params,**kw)
    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection,'execute',record)
        cycle(conn)
    query,params=statements[-1]
    plan=conn.execute('EXPLAIN (ANALYZE, FORMAT JSON) '+query,params).fetchone()[0]
    def payload_loops(v):
        if isinstance(v,dict):
            if v.get('Alias')=='payload_events':yield v['Actual Loops']
            for item in v.values():yield from payload_loops(item)
        elif isinstance(v,list):
            for item in v:yield from payload_loops(item)
    loops=list(payload_loops(plan))
    assert loops and not any(loops)


def test_removing_packed_decode_bound_has_a_falsifier(monkeypatch):
    raw=b'['+b' '*material.MAX_DECODE_BYTES+b']'
    packed=material.PackedRows(zlib.compress(raw),len(raw),0)
    def rejects():
        with pytest.raises(ValueError):material._unpack(packed)
    rejects()
    monkeypatch.setattr(material,'MAX_DECODE_BYTES',len(raw))
    with pytest.raises(pytest.fail.Exception,match='DID NOT RAISE'):rejects()


def test_recorded_size_control_history_has_one_replay_per_proof(conn, monkeypatch):
    binding = dict(deployment_id='private', broker='ALPACA_PAPER',
        broker_account_id='private', takeover_epoch=1, certificate_sha256='a'*64,
        rollout_mode='PAPER', rollout_version=1, config_sha256='b'*64)
    for generation in range(2, 351):
        action = ('ACTIVATED' if generation == 2 else
                  'KILL_RELEASED' if generation % 2 else 'KILL_ENGAGED')
        detail = binding if action in {'ACTIVATED', 'KILL_RELEASED'} else {}
        conn.execute('INSERT INTO sentinel_automation_events VALUES (%s,%s,%s,%s::jsonb)',
                     (generation-1, generation, action, json.dumps(detail)))
    conn.commit()
    started = time.perf_counter()
    for _ in range(30):
        original = control_integrity._derive(conn.execute('SELECT seq,generation,action,detail '
            'FROM sentinel_automation_events ORDER BY generation,seq').fetchall())
    baseline = time.perf_counter()-started
    replay = control_integrity._derive
    calls = []
    def counted(rows):
        calls.append(len(rows))
        return replay(rows)
    monkeypatch.setattr(control_integrity, '_derive', counted)
    started = time.perf_counter()
    for _ in range(30):
        assert control_integrity._replay(conn) == original
    elapsed = time.perf_counter()-started
    assert calls == [349]
    print(f'349-event control: 30 full reads/replays -> 1; baseline={baseline:.3f}s '
          f'warm-proof={elapsed:.3f}s (timings informational)')
