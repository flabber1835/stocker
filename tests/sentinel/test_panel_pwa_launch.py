"""First paint is independent of current evidence; authority still fails closed."""
import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from sentinel.panel import model, pwa


def execute(target, kind, *, broken=False, mutation=None):
    source = (pwa.SERVICE_WORKER if target == 'worker' else
              re.search(r'<script>([\s\S]+)</script>', pwa.LAUNCH_HTML)[1])
    if broken:
        assert 'url.pathname === "/"' in source
        source = source.replace('url.pathname === "/"', 'url.pathname === "/wrong"')
    if mutation:
        guard, replacement = {
            'expiry': ('nextAge >= nextBudget', 'false'),
            'origin': ('new URL(response.url || location.href, location.href).origin === location.origin', 'true'),
            'received-as-disconnected': ('if (!response || receivingBody)', 'if (true)'),
            'late': ('!requests.owns(active) || !visible()', '!visible()'),
            'deadline': ('Promise.race([timeout, read])', '(timeout.catch(() => {}), read)'),
            'device-clock': ('serverTime + roundTrip - generation', 'Date.now() - generation'),
            'single': ('if (pending()) { return null; }', 'if (false) { return null; }'),
            'currentness': ('next.body.dataset.observationCurrent !== (status === "CURRENT" ? "true" : "false")', 'false'),
            'cancel': ('var request = active;\n      active = null;\n      if (request)',
                       'var request = active;\n      if (request)'),
            'retired-owner': ('owns(request) { return active === request; }',
                              'owns(request) { return true; }'),
            'retired-finish': ('if (active !== request) { return false; }',
                               'if (false) { return false; }'),
            'retry-cancel': ('cancel() {\n      clearRetry();', 'cancel() {'),
        }[mutation]
        assert source.count(guard)==1
        source=source.replace(guard,replacement)
    node = shutil.which('node')
    assert node, 'Node is required to qualify launch behavior'
    return subprocess.run([node, str(Path(__file__).with_name('panel_pwa_launch_harness.cjs'))],
                          input=json.dumps(dict(target=target, kind=kind, source=source)),
                          text=True, capture_output=True, timeout=10)


@pytest.mark.parametrize('kind', ['root', 'document', 'json'])
def test_worker_launch_never_waits_for_or_caches_operational_html(kind):
    result=execute('worker',kind)
    assert result.returncode==0, result.stderr


def test_removed_worker_launch_guard_reproduces_network_gated_first_paint():
    result=execute('worker','root',broken=True)
    assert result.returncode!=0 and 'first document must not wait' in result.stderr


@pytest.mark.parametrize('kind', ['fresh', 'partial', 'wrong-current-marker',
                                 'wrong-partial-marker', 'missing-marker', 'busy', 'busy-progress', 'cached', 'incomplete', 'pending',
                                 'stale', 'exact-expiry', 'future', 'invalid-date', 'budget', 'foreign',
                                 'hidden', 'deadline', 'offline', 'reset-recovery', 'timeout-recovery',
                                 'unsettled-fetch', 'unsettled-body', 'device-skew',
                                 'backoff', 'pause-offline', 'pause-hidden', 'foreign-progress',
                                 'malformed-progress', 'suspend-read-visibility',
                                 'suspend-read-pagehide', 'suspend-read-offline',
                                 'suspend-body-visibility', 'suspend-retry-visibility',
                                 'suspend-retry-offline', 'retry-online'])
def test_launch_installs_only_complete_fresh_same_origin_visible_responses(kind):
    result=execute('launch',kind)
    assert result.returncode==0, result.stderr


@pytest.mark.parametrize('mutation,kind', [('expiry','stale'), ('origin','foreign'),
                                        ('deadline','unsettled-fetch'), ('deadline','unsettled-body'),
                                        ('device-clock','device-skew'),
                                        ('single','fresh'), ('currentness','wrong-current-marker'),
                                        ('received-as-disconnected','busy')])
def test_broken_launch_guards_are_detected(mutation,kind):
    result=execute('launch',kind,mutation=mutation)
    assert result.returncode!=0


@pytest.mark.parametrize('mutation,kind,expected', [
    ('cancel','suspend-read-visibility','immediately own one fresh request'),
    ('retired-owner','suspend-read-pagehide','retired completion cannot schedule a retry'),
    ('retired-finish','suspend-read-visibility','retired finally cannot release'),
    ('retry-cancel','suspend-retry-visibility','synchronously cancel the old retry'),
])
def test_suspended_launch_retired_request_and_retry_falsifiers(mutation,kind,expected):
    result=execute('launch',kind,mutation=mutation)
    assert result.returncode!=0
    assert expected in result.stderr


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Mode':'navigate'},
    {'Sec-Fetch-Mode':'same-origin','Sec-Fetch-Dest':'document'},
    {'Accept':'text/html,application/xhtml+xml,*/*;q=0.8'},
])
def test_normal_browser_navigation_paints_the_current_document_directly(monkeypatch, headers):
    from fastapi.testclient import TestClient
    app=importlib.import_module('sentinel.panel.app')
    def current():
        return model.Panel(rows=[],now=datetime.now(timezone.utc))
    monkeypatch.setattr(app,'_read_panel',current)
    with TestClient(app.app) as client:
        response=client.get('/',headers=headers)
    assert response.status_code==200
    assert response.headers['X-Sentinel-Panel-Status']=='CURRENT'
    assert response.headers['Cache-Control']=='no-store'
    assert 'data-panel-launch="true"' not in response.text
    assert 'id="operational-state"' in response.text
    assert 'data-panel-launch="true"' in pwa.LAUNCH_HTML
    assert 'sentinel.paper.overview.v1' in pwa.LAUNCH_HTML
    assert 'caches.put' not in pwa.SERVICE_WORKER


@pytest.mark.parametrize('path,headers', [
    ('/?document=1', {'Sec-Fetch-Mode':'navigate','Accept':'text/html'}),
    ('/', {'Sec-Fetch-Mode':'cors','Sec-Fetch-Dest':'empty','Accept':'*/*'}),
])
def test_full_document_paths_retain_normal_server_read(monkeypatch, path, headers):
    from fastapi.testclient import TestClient
    app=importlib.import_module('sentinel.panel.app')
    calls=[]
    def current():
        calls.append(1)
        return model.Panel(rows=[],now=datetime.now(timezone.utc))
    monkeypatch.setattr(app,'_read_panel',current)
    with TestClient(app.app) as client:
        response=client.get(path,headers=headers)
    assert response.status_code==200 and calls==[1]
    assert response.headers['X-Sentinel-Panel-Status']=='CURRENT'
    assert 'data-panel-launch="true"' not in response.text


def test_matching_refresh_uses_the_same_projection_without_repeating_the_document_shell(monkeypatch):
    from fastapi.testclient import TestClient
    app = importlib.import_module('sentinel.panel.app')
    at = datetime.now(timezone.utc)
    panel = model.Panel(rows=[], now=at)
    calls = []

    def fresh_projection():
        calls.append(panel)
        return panel

    monkeypatch.setattr(app, '_read_panel', fresh_projection)
    with TestClient(app.app) as client:
        initial = client.get('/?document=1')
        compact = client.get('/', headers={'X-Sentinel-Refresh': '1',
            'X-Sentinel-Panel-Fragment': app.CONTROLLER_VERSION, 'Accept': 'text/html'})
        previous = client.get('/', headers={'X-Sentinel-Refresh': '1',
            'X-Sentinel-Panel-Fragment': '0'*64})

    assert calls == [panel, panel, panel]
    for response in (initial, compact, previous):
        assert response.headers['X-Sentinel-Panel-Status'] == 'CURRENT'
        assert response.headers['Cache-Control'] == 'no-store'
        assert int(response.headers['X-Sentinel-Server-Time']) >= int(at.timestamp()*1000)
        assert f'data-generated-at="{at.isoformat()}"' in response.text
    assert all('window.sentinelDashboardControllerVersion' in r.text for r in (initial, previous))
    assert '<script' not in compact.text and '<style' not in compact.text
    wrap = initial.text.split('<div class="wrap">', 1)[1].split('<script>', 1)[0].strip()
    assert wrap == compact.text.split('<div class="wrap">', 1)[1].split('</body>', 1)[0].strip()
    assert len(compact.content) < len(initial.content)
