"""Private PostgreSQL differential and lifecycle proofs for the consolidation."""
import asyncio
from datetime import datetime, timezone

import pytest

from sentinel.panel import display_dependencies as deps, read_projection
from sentinel.execution import fill_notifications
from tests.sentinel.test_dashboard_dependency_handoff import operational, conn, pg, account
from tests.sentinel.test_paper_fill_notification_recovery import (
    db, historical_db, issue369_pg, fixture, NOW,
)
from tests.support.account_edge_oracle import _account_edge as original_edge


class CountedConnection:
    def __init__(self, connection):
        self.connection, self.calls = connection, []

    def execute(self, sql, params=()):
        self.calls.append(sql)
        return self.connection.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.connection, name)


@pytest.mark.parametrize('fault', [None, 'cash', 'negative', 'nan', 'physical', 'missing'])
def test_batched_edges_match_retained_pg_oracle(operational, fault, record_property):
    c, _, _ = operational
    account(c)
    anchors = c.execute('SELECT a.seq::text,a.xmin::text,a.ctid::text FROM '
                        'sentinel_broker_account_evidence a ORDER BY a.seq DESC LIMIT 1').fetchall()
    for index in range(16):
        account(c, equity=str(101+index))
        anchors.extend(c.execute('SELECT a.seq::text,a.xmin::text,a.ctid::text FROM '
                       'sentinel_broker_account_evidence a ORDER BY a.seq DESC LIMIT 1').fetchall())
    if fault in {'cash', 'negative', 'nan', 'physical'}:
        assignment = {'cash': 'cash=49', 'negative': 'equity=-1',
                      'nan': "equity='NaN'", 'physical': 'equity=equity'}[fault]
        c.execute('UPDATE sentinel_broker_account_evidence SET '+assignment+' WHERE seq=%s',
                  (int(anchors[7][0]),))
    if fault == 'missing':
        c.execute('DELETE FROM sentinel_broker_account_evidence WHERE seq=%s', (int(anchors[7][0]),))
    now = datetime.now(timezone.utc)
    counted = CountedConnection(c)
    old = [original_edge(counted, a, b, completed_now=now, added_opening=False)
           for a, b in zip(anchors, anchors[1:])]
    old_count = len(counted.calls)
    counted.calls.clear()
    proofs = deps._account_edges(counted, anchors[:-1], anchors[1:], added_opening=False)
    indexed = {row[0]: row[1:] for row in proofs}
    new = [deps._valid_account_edge(indexed.get(i), a, b, completed_now=now)
           for i, (a, b) in enumerate(zip(anchors, anchors[1:]), 1)]
    assert new == old
    assert all(new) is (fault is None)
    assert (old_count, len(counted.calls)) == (16, 1)
    record_property('edge_sql_calls_before', old_count)
    record_property('edge_sql_calls_after', len(counted.calls))
    c.rollback()


@pytest.mark.parametrize('boundary', [
    'commit', 'rollback', 'closed', 'connection', 'isolation', 'role', 'search_path', 'read_only'])
def test_read_frame_cannot_escape_snapshot(operational, boundary):
    c, _, _ = operational
    c.rollback()
    c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
    facts = read_projection._subject_facts(c)
    basis = deps.capture(c, c.info.dsn, facts=facts)
    with read_projection.owned_frame(c, c.info.dsn, facts=facts, basis=basis) as frame:
        frame.require(c, c.info.dsn)
        if boundary in {'commit', 'rollback', 'isolation'}:
            getattr(c, 'commit' if boundary == 'commit' else 'rollback')()
            c.execute('SET TRANSACTION ISOLATION LEVEL '+(
                'READ COMMITTED' if boundary == 'isolation' else 'REPEATABLE READ'))
        elif boundary == 'closed':
            frame.active = False
        elif boundary == 'role':
            c.execute('SET LOCAL ROLE pg_read_all_data')
        elif boundary == 'search_path':
            c.execute('SET LOCAL search_path=pg_catalog,public')
        elif boundary == 'read_only':
            c.execute('SET LOCAL transaction_read_only=on')
        with pytest.raises(ValueError, match='read frame'):
            frame.require(object() if boundary == 'connection' else c, c.info.dsn)
    assert not frame.active
    c.rollback()


def test_read_frame_transaction_guard_has_executed_falsifier(operational, monkeypatch):
    monkeypatch.setattr(read_projection, '_transaction_marker', lambda _: ('unchanged',))
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_read_frame_cannot_escape_snapshot(operational, 'commit')


@pytest.mark.parametrize('boundary', ['role', 'search_path', 'read_only'])
def test_read_frame_context_guard_has_executed_falsifier(operational, monkeypatch, boundary):
    original = read_projection._transaction_marker
    monkeypatch.setattr(read_projection, '_transaction_marker', lambda c: original(c)[:3])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_read_frame_cannot_escape_snapshot(operational, boundary)


def test_paper_fill_observation_closes_one_shared_client(db, monkeypatch):
    f = fixture(db, monkeypatch)
    provider = f.broker._httpx
    factory = provider.AsyncClient
    clients = []
    def create(**kw):
        client = factory(**kw)
        clients.append(client)
        return client
    monkeypatch.setattr(provider, 'AsyncClient', create)
    assert asyncio.run(fill_notifications.collect(db, config=f.config, reader=f.broker, now=NOW)) == 2
    assert len(clients) == 1 and clients[0].is_closed
    assert len(f.account_calls) >= 2  # Reuse does not remove account brackets.
