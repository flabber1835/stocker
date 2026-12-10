"""Health hints stay bounded, freshly bound, and outside financial admission."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from sentinel import schema, shadow_health_projection as health, shadow_service, shadow_runtime
from sentinel.feed import store, calendar
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg  # noqa: F401
from tests.sentinel.test_alpaca_daily_formation import provider, OBS


@pytest.fixture
def projection(conn, tmp_path, monkeypatch):
    schema.ensure_schema(conn)
    monkeypatch.setenv('SENTINEL_STATE_DIR', str(tmp_path))
    config = shadow_service.ShadowServiceConfig(conn.info.dsn, 'bounded-health', Decimal(50000),
        shadow_runtime.SHADOW_PUBLICATION_TIMING_POLICY, 300, True)
    # Explicit simulated verifier output. No financial verdict is obtained from
    # this fixture; the real worker test below creates the actual projection.
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
                 "VALUES ('rolling-cold-start:v1','2026-09-14',%s::jsonb)",
                 (json.dumps({'large_retained_origin':'x' * 2_000_000}),))
    conn.commit()
    inventory, present = health._inventory(conn)
    assert present
    conn.rollback()
    payload = health.Projection(schema_id=health.SCHEMA, config_sha256=health._config(config),
        inventory_sha256=inventory, session='2026-09-14', record_sha256='a'*64,
        runtime_authority_sha256='b'*64, **health._calendar_bounds('2026-09-14')).model_dump()
    health._write({'projection':payload, 'hmac_sha256':health._signature(payload)},health.path())
    monkeypatch.setattr(health,'_now',lambda:datetime(2026,9,14,21,tzinfo=timezone.utc))
    return config


def forbidden(_):
    pytest.fail('health reentered full retained-book verification')


def test_large_retained_origin_is_not_decoded_by_health(projection, monkeypatch):
    actual_connect = store.connect
    queries = []
    class Guard:
        def __init__(self, conn): self.conn = conn
        def execute(self, query, *args):
            queries.append(query)
            assert 'state' not in query.lower(), 'probe selected a financial payload'
            return self.conn.execute(query, *args)
        def rollback(self): self.conn.rollback()
        def close(self): self.conn.close()
    monkeypatch.setattr(store,'connect',lambda *a,**kw:Guard(actual_connect(*a,**kw)))
    started = time.monotonic()
    assert health.health(projection,fallback=forbidden)['service_health']=='HEALTHY_ATTESTED'
    assert time.monotonic()-started < 2
    assert len(queries)==4


@pytest.mark.parametrize('damage',['missing','truncated','oversize','hmac','field','config',
    'environment','row','foreign_row','publication','origin_deleted'])
def test_changed_health_binding_refuses(projection, conn, damage, monkeypatch, request):
    target = health.path()
    wrapped = json.loads(target.read_text())
    if damage=='missing': target.unlink()
    elif damage=='truncated': target.write_text('{')
    elif damage=='oversize': target.write_bytes(b'x'*(health.MAX_BYTES+1))
    elif damage=='hmac':
        wrapped['hmac_sha256']='0'*64; target.write_text(json.dumps(wrapped))
    elif damage=='field':
        wrapped['projection']['session']='2026-09-15'; target.write_text(json.dumps(wrapped))
    elif damage=='config': projection=replace(projection,starting_cash=Decimal(49000))
    elif damage=='environment': monkeypatch.setenv('SENTINEL_GIT_COMMIT','changed-runtime')
    elif damage=='row':
        conn.execute("UPDATE sentinel_processed_sessions SET state=state WHERE cursor_name='rolling-cold-start:v1'"); conn.commit()
    elif damage=='foreign_row':
        conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES ('shadow-foreign','2026-09-14','{}')"); conn.commit()
    elif damage=='publication':
        # Change publication through its real validated publisher. Never
        # disable the append-only or durable validation-receipt guards.
        _prices, publish = request.getfixturevalue('provider')
        publish()
    elif damage=='origin_deleted':
        conn.execute("DELETE FROM sentinel_processed_sessions"); conn.commit()
    with pytest.raises((ValueError,OSError)):
        health.health(projection,fallback=forbidden)


def test_causal_session_age_is_reobserved(projection, monkeypatch):
    assert health.health(projection,fallback=forbidden,
        now=datetime(2026,9,16,12,tzinfo=timezone.utc))['service_health']=='HEALTHY_WAITING'
    with pytest.raises(ValueError,match='causal'):
        health.health(projection,fallback=forbidden,now=datetime(2026,9,16,15,tzinfo=timezone.utc))
    with pytest.raises(ValueError,match='causal'):
        health.health(projection,fallback=forbidden,
            now=datetime(2026,9,17,21,tzinfo=timezone.utc))


def test_reader_never_constructs_calendar(projection, monkeypatch):
    def forbidden_calendar(*_a, **_kw):
        pytest.fail('a disposable health reader rebuilt the exchange calendar')
    for name in ('latest_closed_session','next_session','session_window','calendar_version','_calendar'):
        monkeypatch.setattr(calendar,name,forbidden_calendar)
    assert health.health(projection,fallback=forbidden)['service_health']=='HEALTHY_ATTESTED'
    assert health.health(projection,fallback=forbidden,
        now=datetime(2026,9,16,12,tzinfo=timezone.utc))['service_health']=='HEALTHY_WAITING'


@pytest.mark.parametrize('case', ['same', 'changed', 'failed', 'close', 'clock_reversal'])
def test_unchanged_poll_uses_original_proof_deadline(monkeypatch, case):
    from types import SimpleNamespace
    from sentinel import shadow_supervisor as supervisor

    started_at = datetime(2026, 9, 14, 21, tzinfo=timezone.utc)
    elapsed = 40.
    observed_at = lambda: started_at + timedelta(seconds=elapsed)
    monkeypatch.setattr(supervisor, 'time', SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(supervisor.shadow_budget, 'now', observed_at)
    healthy_until = started_at + timedelta(days=1)
    before = ('same source', (10, started_at-timedelta(seconds=10), True), healthy_until)
    measured = ('same source', (11, observed_at(), True), healthy_until)
    hint = supervisor._earned_schedule(before, measured, started=0., started_at=started_at)
    assert hint is not None
    assert supervisor._earned_schedule(before, before, started=0., started_at=started_at) is None
    assert supervisor._earned_schedule(before, ('changed', measured[1]),
                                      started=0., started_at=started_at) is None
    deadlines = []

    def wait(**poll):
        nonlocal elapsed
        deadline = (poll['close_at'] - started_at).total_seconds()
        elapsed = min(poll['deadline'], deadline)
        deadlines.append(elapsed)

    def observe(*_):
        if case == 'failed':
            return None
        if case == 'changed':
            return ('changed', measured[1])
        if case == 'clock_reversal':
            monkeypatch.setattr(supervisor.shadow_budget, 'now',
                                lambda: started_at + timedelta(seconds=200))
        return measured

    monkeypatch.setattr(supervisor, '_poll_after_worker', wait)
    monkeypatch.setattr(supervisor, '_observe_schedule', observe)
    close_at = started_at + timedelta(seconds=300 if case == 'close' else 86_400)
    supervisor._wait_for_next_attempt(dict(deadline=340., close_at=close_at,
        stopping=lambda: False), hint, SimpleNamespace(poll_seconds=300))
    expected = {'same': [340., 600.], 'close': [300.]}.get(case, [340.])
    assert deadlines == expected


@pytest.mark.parametrize(('case', 'expected_end'), [
    ('unchanged', 988), ('changed', 660), ('missing', 600), ('health_expiry', 675),
    ('acquisition_due', 680), ('restart', 340), ('holiday', 600), ('clock_reversal', 630),
])
def test_shadow_full_worker_at_november_open(monkeypatch, case, expected_end):
    from types import SimpleNamespace
    from sentinel import shadow_supervisor as supervisor

    # The observed worker began at 06:23:32 Pacific on the Friday half session.
    day = 26 if case == 'holiday' else 27
    started_at = datetime(2026, 11, day, 14, 23, 32, tzinfo=timezone.utc)
    elapsed = 40.
    wall_offset = 0.
    now = lambda: started_at + timedelta(seconds=elapsed + wall_offset)
    monkeypatch.setattr(supervisor, 'time', SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(supervisor.shadow_budget, 'now', now)
    healthy_until = started_at + timedelta(seconds=675 if case == 'health_expiry' else 12000)
    acquisition_at = started_at + timedelta(seconds=680 if case == 'acquisition_due' else 13000)
    before = ('source', (10, started_at, True), healthy_until)
    measured = ('source', (11, now(), True), healthy_until)
    hint = supervisor._earned_schedule(None if case == 'restart' else before, measured,
                                       started=0., started_at=started_at)
    observations = []

    def wait(**poll):
        nonlocal elapsed
        if elapsed >= 600:
            assert poll.get('idle_work') is None
        elapsed = min(poll['deadline'], (poll['close_at'] - started_at).total_seconds())

    def observe(*_):
        nonlocal wall_offset
        observations.append(elapsed)
        if case == 'changed' and elapsed == 660:
            return ('new publication', measured[1], healthy_until)
        if case == 'missing' and elapsed == 600:
            return None
        if case == 'clock_reversal' and elapsed == 630:
            wall_offset = -5
        return measured

    monkeypatch.setattr(supervisor, '_poll_after_worker', wait)
    monkeypatch.setattr(supervisor, '_observe_schedule', observe)
    supervisor._wait_for_next_attempt(dict(deadline=340., close_at=acquisition_at,
        stopping=lambda: False, idle_work=object()), hint, SimpleNamespace(poll_seconds=300))
    assert elapsed == expected_end
    if case == 'unchanged':
        assert observations == [340, *range(600, 988, 30)]
        assert not hint.current()


def test_unchanged_poll_subject_has_real_storage_binding(conn, provider, projection, monkeypatch):
    from sentinel import operational_ddl_epoch
    _prices, publish = provider
    publish()
    operational_ddl_epoch.install(conn)
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
                 "VALUES ('operational-schema:v1','2026-09-14','{}')")
    conn.execute("INSERT INTO sentinel_readiness_snapshots(ready,checks_passed,checks_total,checks) "
                 "VALUES (true,1,1,'[]')")
    conn.commit()
    inventory, present = health._inventory(conn)
    assert present
    conn.rollback()
    wrapped = json.loads(health.path().read_text())
    wrapped['projection']['inventory_sha256'] = inventory
    wrapped['hmac_sha256'] = health._signature(wrapped['projection'])
    health._write(wrapped, health.path())

    cold_path = health.path().with_name('cold-scheduling-projection.json')
    baseline = health.scheduling_subject(projection, cold_path, before_run=True)
    observed = health.scheduling_subject(projection, health.path())
    assert observed is not None and observed[1][2]
    assert baseline[:2] == observed[:2]
    assert baseline[2:] == (None, None)
    with pytest.raises(health.ProjectionRenewalRequired, match='missing'):
        health.scheduling_subject(projection, cold_path)
    assert observed[2] == datetime.fromisoformat(wrapped['projection']['current_until'])
    assert health.scheduling_subject(projection, health.path()) == observed

    conn.execute("CREATE TABLE public.shadow_unchanged_other_schema_subject(id int)")
    conn.commit()
    changed_ddl = health.scheduling_subject(projection, health.path())
    assert changed_ddl is not None and changed_ddl[0] != observed[0]

    instant = datetime.fromisoformat(wrapped['projection']['current_until'])
    monkeypatch.setattr(health, '_now', lambda: instant)
    assert health.scheduling_subject(projection, health.path()) is None


@pytest.mark.parametrize('cursor', [
    'broker-cash-activity:v1:alpaca:paper-account',
    'broker-cash-plan:v1:paper-plan',
    'broker-cash-plan:v1:retirement:paper-plan',
    'dual-plan-sizing-authority:v1:paper-plan',
    'dual-regenesis-broker-handover:v2:paper-observation:00000001',
    'paper-informational-mirror:v1:paper-plan',
])
def test_execution_receipts_do_not_invalidate_broker_free_shadow_health(projection, conn, cursor):
    before = health._inventory(conn)
    conn.rollback()
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
                 "VALUES (%s,'2026-09-14','{}')", (cursor,))
    conn.commit()
    assert health._inventory(conn) == before
    conn.rollback()
    assert health.health(projection, fallback=forbidden)['service_health'] == 'HEALTHY_ATTESTED'
    conn.execute("UPDATE sentinel_processed_sessions SET state=%s::jsonb WHERE cursor_name=%s",
                 (json.dumps({'changed': True}), cursor))
    conn.commit()
    assert health.health(projection, fallback=forbidden)['service_health'] == 'HEALTHY_ATTESTED'


def test_new_database_uses_existing_reconstruction_check(conn, tmp_path, monkeypatch):
    schema.ensure_schema(conn)
    monkeypatch.setenv('SENTINEL_STATE_DIR',str(tmp_path))
    config=shadow_service.ShadowServiceConfig(conn.info.dsn,'new',Decimal(50000),
        shadow_runtime.SHADOW_PUBLICATION_TIMING_POLICY,300,True)
    assert health.health(config,fallback=lambda _: {'service_health':'RECONSTRUCTION_PENDING'})=={
        'service_health':'RECONSTRUCTION_PENDING'}


def test_canonical_worker_publishes_projection_and_io_failure_does_not_change_book(
        conn, provider, tmp_path, monkeypatch, capsys):
    from sentinel import rolling_runtime, shadow_worker, rolling_initialization as init, shadow_recovery
    monkeypatch.setattr(health,'_now',lambda:init._now(conn))
    prices,publish=provider
    publish()
    config=shadow_service.ShadowServiceConfig(conn.info.dsn,OBS,Decimal(50000),
        shadow_runtime.SHADOW_PUBLICATION_TIMING_POLICY,5,True)
    monkeypatch.setenv('SENTINEL_STATE_DIR',str(tmp_path))
    monkeypatch.setenv('SENTINEL_FEED_SERVICE_MODE','SHADOW')
    monkeypatch.setattr(shadow_service.ShadowServiceConfig,'from_env',lambda:config)
    actual=shadow_recovery.advance_once
    monkeypatch.setattr(shadow_worker,'advance_once',lambda value:actual(value,now=init._now(conn)))
    from sentinel import shadow_health_renewal
    shadow_health_renewal._path(health.path()).write_text('{')
    assert shadow_worker.main()==0
    assert not shadow_health_renewal._path(health.path()).exists()
    assert health.health(config,fallback=forbidden)['service_health']=='HEALTHY_ATTESTED'
    before=rolling_runtime.status(conn,observation_id=OBS,starting_cash=50000).to_dict()
    conn.rollback()
    from sentinel.execution import journal
    peer=store.connect(conn.info.dsn)
    try:
        with journal.writer_lock(peer):
            assert rolling_runtime.service_advance(conn,through=before['session'],
                observation_id=OBS,starting_cash=50000).record_sha256==before['record_sha256']
            health.path().unlink()
            # Missing auxiliary evidence may wait for ownership, but must never
            # put the full unchanged-book scan under the trading writer again.
            assert rolling_runtime.service_advance(conn,through=before['session'],
                observation_id=OBS,starting_cash=50000).record_sha256==before['record_sha256']
            assert not health.path().exists()
    finally:
        peer.close()
    assert rolling_runtime.service_advance(conn,through=before['session'],
        observation_id=OBS,starting_cash=50000).record_sha256==before['record_sha256']
    assert health.health(config,fallback=forbidden)['service_health']=='HEALTHY_ATTESTED'
    # Simulate a correctly signed projection bound to the previous executable.
    wrapped=json.loads(health.path().read_text())
    wrapped['projection']['config_sha256']='0'*64
    wrapped['hmac_sha256']=health._signature(wrapped['projection'])
    health.path().write_text(json.dumps(wrapped))
    assert shadow_worker.main()==0
    assert health.health(config,fallback=forbidden)['service_health']=='HEALTHY_ATTESTED'
    health.path().unlink()
    def io_failure(*_): raise OSError('projection store unavailable')
    monkeypatch.setattr(health,'_write',io_failure)
    assert shadow_worker.main()==0
    assert 'shadow health projection unavailable' in capsys.readouterr().err
    after=rolling_runtime.status(conn,observation_id=OBS,starting_cash=50000).to_dict()
    assert before==after
    conn.rollback()


def test_changed_inventory_refuses_projection_and_removed_guard_is_detected(projection,conn,monkeypatch):
    import inspect
    from types import SimpleNamespace
    from sentinel import rolling_runtime,backup_runtime_authority
    monkeypatch.setenv('SENTINEL_FEED_SERVICE_MODE','SHADOW')
    monkeypatch.setattr(shadow_service.ShadowServiceConfig,'from_env',lambda:projection)
    def missing(*_a,**_k):raise FileNotFoundError('projection requires repair')
    monkeypatch.setattr(health,'health',missing)
    calls=[]
    monkeypatch.setattr(health,'publish',lambda *_:calls.append('published'))
    monkeypatch.setattr(backup_runtime_authority,'require',lambda *_a,**_k:
        pytest.fail('auxiliary projection requested another backup proof'))
    result=SimpleNamespace(to_dict=lambda:{})
    rolling_runtime._refresh_unchanged_health(conn,result,'0'*64)
    assert calls==[]
    source=inspect.getsource(rolling_runtime._refresh_unchanged_health)
    weakened=source.replace('if not present or current_inventory != verified_inventory:','if False:')
    assert weakened!=source
    namespace=dict(vars(rolling_runtime));exec(weakened,namespace)
    namespace['_refresh_unchanged_health'](conn,result,'0'*64)
    assert calls==['published']


def test_killed_probe_parent_cannot_leave_reader_running(tmp_path):
    script='''from pathlib import Path
import os,sys,time
from sentinel import supervisor_io
def reader():
 target = Path(sys.argv[1])
 temporary = target.with_suffix('.tmp')
 temporary.write_text(str(os.getpid()))
 temporary.replace(target)
 time.sleep(60)
supervisor_io.run(reader,timeout=60)
'''
    target=tmp_path/'reader.pid'
    parent=subprocess.Popen([sys.executable,'-c',script,str(target)])
    pid=None
    try:
        end=time.monotonic()+5
        while not target.exists():
            assert parent.poll() is None and time.monotonic()<end
            time.sleep(.02)
        pid=int(target.read_text())
        parent.kill(); parent.wait(timeout=3)
        end=time.monotonic()+2
        while True:
            proc=Path(f'/proc/{pid}/stat')
            if not proc.exists() or proc.read_text().split(')')[-1].strip().split()[0]=='Z': break
            assert time.monotonic()<end, 'dependency reader survived its probe parent'
            time.sleep(.02)
    finally:
        if parent.poll() is None: parent.kill();parent.wait(timeout=3)
        if pid is not None:
            try: os.kill(pid,signal.SIGKILL)
            except ProcessLookupError: pass


def test_parent_identity_fork_race_fails_before_dependency():
    result=subprocess.run([sys.executable,'-c',
        'from sentinel import supervisor_io; supervisor_io._parent_death(-1); raise SystemExit(99)'],timeout=3)
    assert result.returncode == -signal.SIGKILL


__all__=['conn','pg','provider']
