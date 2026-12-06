"""Disposable ingress is cheap; fresh shadow financial checks still fail closed."""
from datetime import datetime, timedelta, timezone
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from sentinel import collector_health, execution_collector, shadow_supervisor as shadow
from sentinel.supervisor_health import WarmHealthReader, probe
from tests.sentinel.test_shadow_health_entrypoint import signed_health, pg  # noqa: F401


@pytest.mark.parametrize('kind', ['missing', 'fresh', 'stale', 'future', 'malformed', 'naive'])
def test_collector_keeps_the_exact_heartbeat_predicate(tmp_path, monkeypatch, kind):
    target = tmp_path/'collector'
    if kind != 'missing':
        value = {'fresh': datetime.now(timezone.utc),
                 'stale': datetime.now(timezone.utc)-timedelta(seconds=76),
                 'future': datetime.now(timezone.utc)+timedelta(seconds=10),
                 'naive': datetime.now()} .get(kind)
        target.write_text(value.isoformat() if value is not None else 'malformed')
    monkeypatch.setattr(execution_collector, 'HEARTBEAT', target)
    if kind == 'naive':
        # Preserve the original public predicate's typed error too; Docker's
        # nonzero outcome remains a refusal.
        with pytest.raises(TypeError):
            collector_health.health(target=target)
        with pytest.raises(TypeError):
            execution_collector.health()
    else:
        expected = 0 if kind == 'fresh' else 1
        assert collector_health.health(target=target) == execution_collector.health() == expected


@pytest.mark.parametrize('module', ['sentinel.execution_collector', 'sentinel.shadow_supervisor'])
def test_disposable_cli_does_not_load_financial_or_supervisor_modules(tmp_path, module):
    hook = tmp_path/'hook'
    hook.mkdir()
    (hook/'sitecustomize.py').write_text('''import importlib.abc,sys
class Guard(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if any(name==p or name.startswith(p+'.') for p in
   ('sentinel.supervisor_io','sentinel.feed','sentinel.execution','pydantic','psycopg','asyncio')):
   raise RuntimeError('EAGER_HEALTH_IMPORT:'+name)
sys.meta_path.insert(0,Guard())
''')
    env = dict(os.environ, PYTHONPATH=str(hook)+os.pathsep+os.environ.get('PYTHONPATH', ''))
    result = subprocess.run([sys.executable, '-B', '-m', module, '--health'], env=env,
                            text=True, capture_output=True, timeout=10)
    assert 'EAGER_HEALTH_IMPORT' not in result.stderr, result.stderr
    assert result.returncode == 1  # isolated test namespace: no heartbeat/socket


def wait_socket(reader):
    deadline = time.monotonic()+5
    while not reader.path.exists() and time.monotonic() < deadline:
        time.sleep(.01)
    assert reader.path.exists()


@pytest.mark.parametrize('damage', ['inventory', 'hmac', 'critical', 'heartbeat', 'expiry', 'pulse'])
def test_warm_shadow_transport_rechecks_original_financial_predicate(signed_health, damage, monkeypatch):
    monkeypatch.setattr(shadow, 'LATCH_FILE', signed_health['state']/'shadow-supervisor-critical.json')
    reader = WarmHealthReader(partial(shadow._observe_health, 30),
        path=signed_health['state']/'health.sock', max_pulse_age=30, read_seconds=3)
    try:
        reader.tick()
        wait_socket(reader)
        assert probe(reader.path) == 0
        pid = reader.process.pid
        if damage == 'inventory':
            import psycopg
            with psycopg.connect(signed_health['config'].database_url) as conn:
                conn.execute("UPDATE sentinel_processed_sessions SET state='{}' WHERE cursor_name='rolling-cold-start:v1'")
        elif damage == 'hmac':
            value = json.loads(signed_health['target'].read_text())
            value['hmac_sha256'] = '0'*64
            signed_health['target'].write_text(json.dumps(value))
        elif damage == 'critical':
            (signed_health['state']/'shadow-supervisor-critical.json').write_text('{}')
        elif damage == 'heartbeat':
            old = time.time()-60
            os.utime(shadow.HEARTBEAT_FILE, (old, old))
        elif damage == 'expiry':
            from sentinel import shadow_health_projection as projection
            value = json.loads(signed_health['target'].read_text())
            now = datetime.now(timezone.utc)
            for field, days in [('valid_from', 3), ('current_until', 2), ('valid_until', 1)]:
                value['projection'][field] = (now-timedelta(days=days)).isoformat()
            value['projection']['session'] = (now-timedelta(days=3)).date().isoformat()
            value['projection']['waiting_session'] = (now-timedelta(days=2)).date().isoformat()
            value['hmac_sha256'] = projection._signature(value['projection'])
            signed_health['target'].write_text(json.dumps(value))
        else:
            reader.pulse.value = time.monotonic()-31
        assert probe(reader.path) == 1, 'warm reader reused a positive health verdict'
        assert reader.process.pid == pid
    finally:
        reader.close()
    assert not reader.path.exists()


def test_failed_parent_heartbeat_cannot_pulse_health_reader(monkeypatch):
    ticks = []
    reader = type('Reader', (), {'tick': lambda self: ticks.append(1)})()
    def failed():
        raise TimeoutError('private heartbeat refusal')
    monkeypatch.setattr(shadow, '_touch', failed)
    heartbeat = shadow._Heartbeat(reader)
    heartbeat()
    assert ticks == [] and heartbeat.unavailable


def test_fill_job_does_not_bootstrap_account_or_paper_modules_in_a_cold_process():
    code = '''import importlib.abc,sys
from types import SimpleNamespace
class Guard(importlib.abc.MetaPathFinder):
 def find_spec(self,name,path=None,target=None):
  if any(name==p or name.startswith(p+'.') for p in
   ('sentinel.execution.account_status','sentinel.paper')):
   raise RuntimeError('UNRELATED_COLLECTOR_IMPORT:'+name)
sys.meta_path.insert(0,Guard())
from sentinel import execution_collector as c
from sentinel.execution import fill_notifications as fills
async def collected(*args,**kwargs):
 assert kwargs['rotation']==7
 return None
fills.collect=collected
closed=[]
connection=SimpleNamespace(rollback=lambda:closed.append('rollback'),close=lambda:closed.append('close'))
config=SimpleNamespace(trading_endpoint=object(),database_url='private-no-connection')
assert c.collect_once('FILL',7,config=config,connection_factory=lambda *a,**k:connection)=='COLLECTED'
assert closed==['rollback','close']
'''
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
