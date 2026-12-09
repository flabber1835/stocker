"""Cold navigation can paint independently dated records while health recovers."""
from datetime import timedelta
from dataclasses import replace
import importlib
import re
from threading import Event
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
import pytest

from sentinel.panel import last_known, model, operational_snapshot as snapshots, review_store, saved_plan
from tests.sentinel.test_saved_plan_read_model import conn, persist, pg, waiting


def test_normal_navigation_marks_only_verified_facts_and_dates_for_installed_readers(monkeypatch):
    from tests.sentinel.test_panel_plan_first_render import example_panel, _with_row
    app = importlib.import_module('sentinel.panel.app')
    panel = example_panel()
    client = TestClient(app.app)
    def navigation(observation):
        monkeypatch.setattr(app, '_read_panel', lambda: observation)
        response = client.get('/', headers={'Sec-Fetch-Mode':'navigate'})
        assert response.status_code == 200
        return response.text.split('<div id="portfolio-overview">')[1].split('<details id="system-details"')[0]
    full = navigation(panel)
    assert re.search(r'<section data-current="true"[^>]*data-reopen-kind="plan"', full)
    assert 'data-reopen-date>Trading session 2026-10-23 · Saved ' in full
    assert 'data-reopen-date>Recorded shares: ' in full and 'data-reopen-date>Account snapshot: ' in full
    partial = navigation(replace(panel, observation_current=False,
        observation_changed_scopes=('SHADOW','PAPER'), observation_display_keys=('alpaca_account',)))
    assert re.search(r'<section data-current="false"[^>]*data-reopen-kind="plan"', partial)
    assert re.search(r'<section data-current="true"[^>]*data-reopen-kind="account"', partial)
    assert 'data-reopen-plan-absent="false"' in partial
    failed = _with_row(panel, 'paper_plan', status=model.UNKNOWN, paper_plan=None)
    absent = _with_row(panel, 'paper_plan', status=model.PENDING, paper_plan=None)
    assert 'data-reopen-plan-absent="false"' in navigation(failed)
    assert 'data-reopen-plan-absent="true"' in navigation(absent)
    last_known.clear()


@pytest.mark.parametrize('cause', ['restarted-owner', 'expired', 'unreadable-plan', 'unreadable-account'])
def test_cold_http_recovers_only_dated_bound_sources(cause, waiting, monkeypatch):
    app = importlib.import_module('sentinel.panel.app')
    database = waiting
    dsn = database.info.dsn
    monkeypatch.setenv('SENTINEL_DATABASE_URL', dsn)
    monkeypatch.setenv('SENTINEL_REVIEWED_DEPLOYMENT_MODE', 'paper')
    last_known.clear()
    plan = persist(database)
    now = review_store.database_now(database)
    old = now - timedelta(minutes=2)
    owner = uuid4()
    database.execute(f"INSERT INTO {snapshots.schema.OWNER} VALUES(1,%s,%s)", (owner, now+timedelta(hours=1)))
    context = snapshots.context(database, dsn)
    subjects = dict(PAPER='a'*64, SHADOW='b'*64)
    value, signature = snapshots.encode(model.Panel(rows=[],now=old),
        context_sha256=context, subjects=subjects)
    snapshots.publish_owned(database, owner_id=owner, value=value, signature=signature,
        context_sha256=context, subjects=subjects, now=old)
    if cause == 'restarted-owner':
        database.execute(f"UPDATE {snapshots.schema.OWNER} SET owner_id=%s", (uuid4(),))
    if cause == 'unreadable-plan':
        database.execute(f"UPDATE {snapshots.schema.RECEIPTS} SET signature=%s WHERE scope=%s",
                         ('0'*64, saved_plan.SCOPE))
    database.execute("""INSERT INTO sentinel_broker_account_evidence
        (broker,broker_account_id,status,flags,equity,cash,buying_power,multiplier,observed_at)
        VALUES ('alpaca','PAPER','ACTIVE','{}',50200,2910,2910,1,%s)""", (old,))
    if cause == 'unreadable-account':
        # A statement-level failure must roll back its savepoint and keep the plan.
        monkeypatch.setattr('sentinel.panel.sources._latest_account_evidence',
                            lambda conn: conn.execute('SELECT 1/0'))
    database.commit()
    client = TestClient(app.app)
    response = client.get('/', headers={'Sec-Fetch-Mode':'navigate'})
    assert response.status_code == 503 and response.headers['X-Sentinel-Panel-Status'] == 'LAST_KNOWN'
    body = response.text.split('<script>', 1)[0]
    assert 'Last known records' in body and 'id="operational-state"' not in body
    assert 'id="review-acknowledge"' not in body and 'data-health=' not in body
    assert ('Saved paper plan for '+str(plan.effective_session) in body) == (cause != 'unreadable-plan')
    assert ('Account value $50,200.00' in body) == (cause != 'unreadable-account')
    assert ('Account snapshot:' in body) == (cause != 'unreadable-account')
    assert client.get('/',headers={'X-Sentinel-Refresh':'1'}).content == b''


def test_lost_database_connection_serves_recovery_without_a_second_database_read(monkeypatch):
    app = importlib.import_module('sentinel.panel.app')
    last_known.clear()
    monkeypatch.setenv('SENTINEL_DATABASE_URL','lost-connection-fixture')
    def disconnected(*_, **__):
        raise psycopg.OperationalError('disconnected')
    monkeypatch.setattr(app.projection_service, 'read', disconnected)
    monkeypatch.setattr(last_known, 'cold_navigation', lambda *_: pytest.fail('second database read'))
    result = TestClient(app.app).get('/', headers={'Sec-Fetch-Mode':'navigate'})
    assert result.status_code == 503 and result.headers['X-Sentinel-Panel-Status'] == 'CONNECTING'
    assert 'Waiting for the first verified update' in result.text


def test_stalled_cold_reads_share_one_slot_and_do_not_delay_the_launch(monkeypatch):
    started, release = Event(), Event()
    calls = []
    def slow(dsn):
        calls.append(dsn)
        started.set()
        assert release.wait(2)
        return []
    monkeypatch.setattr(last_known, 'cold_cards', slow)
    try:
        assert last_known.cold_navigation(('site','db'), timeout=.02) == []
        assert started.wait(1)
        assert last_known.cold_navigation(('site','db'), timeout=.02) == []
        assert last_known.cold_navigation(('elsewhere','different'), timeout=.02) == []
        assert calls == ['db'] and not release.is_set()
    finally:
        release.set()
        last_known._cold_request[1].result(timeout=1)
