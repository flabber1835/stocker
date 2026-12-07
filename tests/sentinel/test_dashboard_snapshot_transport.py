from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from sentinel.panel import app as panel_app, model
from sentinel.panel.pwa import LAUNCH_HTML, SERVICE_WORKER, SNAPSHOT_SCRIPT
from sentinel.panel.render import CONTROLLER_VERSION


def _panel():
    now = datetime(2026, 12, 7, 21, tzinfo=timezone.utc)
    return model.Panel(rows=[], now=now, observation_current=True,
                       observation_valid_until=now + timedelta(seconds=17))


def test_snapshot_and_document_share_projection_and_original_expiry(monkeypatch):
    panel = _panel()
    monkeypatch.setattr(panel_app, '_read_panel', lambda: panel)
    monkeypatch.setattr(panel_app.install_progress, 'current', lambda: None)
    monkeypatch.setattr(panel_app, 'time_ns', lambda: int(panel.now.timestamp()) * 10**9)
    client = TestClient(panel_app.app)
    response = client.get('/dashboard/snapshot')
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-sentinel-panel-status'] == 'CURRENT'
    value = response.json()
    assert value['schema'] == 'sentinel.dashboard-snapshot/1'
    assert value['metadata']['controller-version'] == CONTROLLER_VERSION
    assert value['metadata']['generated-at'] == panel.now.isoformat()
    assert int(value['metadata']['server-time']) <= int(response.headers['x-sentinel-server-time'])
    assert int(response.headers['x-sentinel-server-work-ms']) >= 0
    assert float(value['metadata']['max-age-seconds']) <= 17
    document = client.get('/?document=1').text
    assert 'var snapshotRefresh = true;' in document
    for key in ('heading', 'overview', 'details'):
        assert value[key] in document
    assert '<script' not in ''.join(value[key] for key in ('heading', 'overview', 'details'))


def test_browser_navigation_returns_the_dashboard_in_one_response(monkeypatch):
    panel = _panel()
    monkeypatch.setattr(panel_app, '_read_panel', lambda: panel)
    monkeypatch.setattr(panel_app.install_progress, 'current', lambda: None)
    response = TestClient(panel_app.app).get('/', headers={'Accept': 'text/html'})
    assert response.status_code == 200
    assert response.headers['x-sentinel-panel-status'] == 'CURRENT'
    assert 'id="portfolio-overview"' in response.text
    assert 'data-panel-launch="true"' not in response.text


def test_unavailable_browser_navigation_still_has_a_recovery_page(monkeypatch):
    def unavailable():
        raise panel_app.singleflight.BuildUnavailable('reported as unavailable')

    monkeypatch.setattr(panel_app, '_read_panel', unavailable)
    monkeypatch.setattr(panel_app.last_known, 'read', lambda _config: None)
    monkeypatch.setattr(panel_app.install_progress, 'current', lambda: None)
    response = TestClient(panel_app.app).get('/', headers={'Sec-Fetch-Mode': 'navigate'})
    assert response.status_code == 503
    assert response.headers['x-sentinel-panel-status'] == 'CONNECTING'
    assert 'id="launch-retry"' in response.text


def test_snapshot_with_an_expired_evidence_window_is_retryable(monkeypatch):
    panel = _panel()
    monkeypatch.setattr(panel_app, '_read_panel', lambda: panel)
    monkeypatch.setattr(panel_app.install_progress, 'current', lambda: None)
    monkeypatch.setattr(panel_app, 'time_ns', lambda: int(panel.observation_valid_until.timestamp()) * 10**9)
    response = TestClient(panel_app.app).get('/dashboard/snapshot')
    assert response.status_code == 503
    assert response.headers['x-sentinel-panel-status'] == 'RETRY_EVIDENCE'
    assert response.headers['retry-after'] == '1'
    assert response.json() == {'status': 'RETRY_EVIDENCE'}


def test_oversized_snapshot_uses_the_explicit_unavailable_response(monkeypatch):
    monkeypatch.setattr(panel_app, '_read_panel', _panel)
    monkeypatch.setattr(panel_app.install_progress, 'current', lambda: None)
    monkeypatch.setattr(panel_app, 'render', lambda *_a, **_kw: {'heading': 'x' * 2_097_152})
    response = TestClient(panel_app.app).get('/dashboard/snapshot')
    assert response.status_code == 503
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['retry-after'] == '5'


def test_loaded_snapshot_transport_stays_outside_service_worker():
    assert 'boundedDashboardBody' in SNAPSHOT_SCRIPT
    assert 'boundedDashboardBody' not in LAUNCH_HTML
    assert 'boundedDashboardBody' not in SERVICE_WORKER
