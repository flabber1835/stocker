"""The live composition uses one bounded snapshot, even after a failed fact."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest

from sentinel.panel import composition, display_read_frame, model, projection_service, sources
from tests.sentinel.test_panel_historical_mirror_schedule import (
    LIVE_NOW, changed_history_panel, healthy_history_panel,
)
from tests.sentinel.test_supervisor_dependency_bounds import conn, pg  # noqa: F401


def test_frame_survives_timeout_and_keeps_snapshot(conn):
    conn.execute('CREATE TABLE panel_frame_test (value integer NOT NULL)')
    conn.execute('INSERT INTO panel_frame_test VALUES (1)')
    conn.commit()
    reader = psycopg.connect(conn.info.dsn)

    def fact(c):
        return c.execute('SELECT value FROM panel_frame_test').fetchone()[0]

    with display_read_frame.own(reader, timeout_ms=100, error_text=sources._short) as frame:
        assert reader.execute("SHOW transaction_read_only").fetchone() == ('on',)
        assert frame.read(reader, fact, 100) == (1, None)
        conn.execute('UPDATE panel_frame_test SET value=2')
        conn.commit()
        failed = frame.read(reader, lambda c: c.execute('SELECT pg_sleep(1)'), 100)
        assert failed == (None, 'timed out')
        assert frame.read(reader, fact, 100) == (1, None)
    assert reader.closed

    reader = psycopg.connect(conn.info.dsn)
    with display_read_frame.own(reader, timeout_ms=100, error_text=sources._short) as frame:
        assert frame.read(reader, fact, 100) == (2, None)


def test_frame_rejects_replacement_read_transaction(conn):
    reader = psycopg.connect(conn.info.dsn)
    with pytest.raises(display_read_frame.FrameLost, match='transaction or context changed'):
        with display_read_frame.own(reader, timeout_ms=100, error_text=str) as frame:
            def invalid(c):
                c.rollback()
                return c.execute('SELECT 1').fetchone()
            frame.read(reader, invalid, 100)
    assert reader.closed


def test_production_composition_database_readers_use_one_connection(conn, monkeypatch):
    connections = []
    native_connect = sources._display_connect

    def connect(dsn):
        c = native_connect(dsn)
        connections.append(c)
        return c

    sampled = []

    def facts(*keys):
        def read(database_url, *, frame, **_):
            assert database_url == conn.info.dsn
            c = frame.connection
            sampled.append(frame.read(c, lambda c: c.execute('SELECT transaction_timestamp()').fetchone(),
                                      sources.STATEMENT_TIMEOUT_MS))
            return [model.Row(key, 'Fixture', 'READ', model.OK) for key in keys], []
        return read

    monkeypatch.delenv('SENTINEL_REVIEWED_DEPLOYMENT_MODE', raising=False)
    monkeypatch.setattr(sources, '_display_connect', connect)
    monkeypatch.setattr(sources, '_trial_rows', lambda *_, **__: ([], {}, [], []))
    monkeypatch.setattr(sources, '_ownership', lambda *_: model.ownership_row(state='OWNED', at=None))
    monkeypatch.setattr(sources, '_feed_rows', lambda *_: ([], []))
    monkeypatch.setattr(sources, '_runtime_rows', facts('broker'))
    monkeypatch.setattr(sources, '_operator_evidence_rows', facts('alpaca_account'))
    monkeypatch.setattr(sources, '_automation_rows', facts('authority', 'automation'))
    display = sources.build_panel(state_dir=Path('/private'), database_url=conn.info.dsn, coherent_display=True)
    assert len(connections) == 1 and connections[0].closed
    assert len(sampled) == 3 and len(set(sampled)) == 1
    assert {row.key for row in display.rows} == {
        'trading_environment', 'ownership', 'authority', 'alpaca_account', 'automation', 'broker'}


@pytest.mark.parametrize('change', ['cycle', 'near_open', 'uncertain', 'active_shadow', 'error'])
def test_only_proved_scheduled_wait_can_renew_close_to_original_expiry(change):
    page = healthy_history_panel()
    assert composition.scheduled_wait(page)
    assert composition.stable_boundary(page) == page.now + timedelta(seconds=30)
    if change == 'cycle':
        page = changed_history_panel(page, 'automation_cycle', operational_fact=model.OperationalFact(
            kind='AUTOMATION_CYCLE', state='EXECUTING'))
    elif change == 'near_open':
        page = healthy_history_panel(execute_at=LIVE_NOW + timedelta(minutes=2, seconds=5))
    elif change == 'uncertain':
        page = changed_history_panel(page, 'broker', broker_uncertain_commands=1)
    elif change == 'active_shadow':
        page = changed_history_panel(page, 'shadow_worker', operational_fact=model.OperationalFact(
            kind='SHADOW_WORKER', state='ACTIVE_WORKER'))
    elif change == 'error':
        page = replace(page, source_errors=['collection error'])
    assert not composition.scheduled_wait(page)


def test_early_wake_reserve_stays_for_a_slow_call_or_short_original_boundary():
    delay = projection_service.composition_delay
    expiry = LIVE_NOW + timedelta(seconds=30)
    assert delay(expiry, now=LIVE_NOW, elapsed=2, scheduled_wait=True) == 21
    assert delay(expiry, now=LIVE_NOW, elapsed=4.1, scheduled_wait=True) == 8
    assert delay(expiry, now=LIVE_NOW, elapsed=2) == 8
    assert delay(LIVE_NOW + timedelta(seconds=3), now=LIVE_NOW, elapsed=2, scheduled_wait=True) == 1
