"""Large retained parents, exact byte revalidation and real PostgreSQL spills."""
from collections import OrderedDict
from datetime import date
import inspect
from types import SimpleNamespace

import psycopg
import pytest

from sentinel.feed import action_coverage_material as material, action_history
from sentinel.feed.rolling_contract import canonical_json, digest
from tests.support.postgres import _EphemeralPostgres


@pytest.fixture(scope='module')
def pg():
    server = _EphemeralPostgres()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def sample(pg, monkeypatch, request):
    monkeypatch.setattr(material, '_entries', OrderedDict())
    monkeypatch.setattr(material, '_bytes', 0)
    with psycopg.connect(pg.sync_dsn) as conn:
        conn.execute('CREATE TEMP TABLE sentinel_corpus_publications(version bigserial PRIMARY KEY,'
                     'previous_version bigint,run_id uuid,published_at timestamptz NOT NULL DEFAULT now(),'
                     'window_start date,window_end date,evidence jsonb NOT NULL)')
        conn.execute('CREATE TEMP TABLE sentinel_action_coverage(publication_version bigint PRIMARY KEY,'
                     'basis date,through date,payload_sha256 text,payload jsonb)')
        conn.execute('CREATE TEMP TABLE sentinel_action_history(session date PRIMARY KEY,publication_version bigint,'
                     'payload_sha256 text,payload jsonb)')
        records = {}
        for version in range(1, 9):
            day = f'2026-11-{version + 9:02}'
            record = {'session': day, 'publication_version': version,
                      'source': 'leaf' * getattr(request, 'param', 16384)}
            records[day] = record
            parent = dict(basis='2026-11-01', through='2026-11-30', added={day: digest(record)},
                          corrections=[], correction_evidence={'large_prior_event': 'evidence' * 32768})
            sha = digest(parent)
            conn.execute('INSERT INTO sentinel_corpus_publications(version,evidence) VALUES(%s,%s)',
                         (version, canonical_json({'action_history': sha})))
            conn.execute('INSERT INTO sentinel_action_coverage VALUES(%s,%s,%s,%s,%s)',
                         (version, parent['basis'], parent['through'], sha, canonical_json(parent)))
            conn.execute('INSERT INTO sentinel_action_history VALUES(%s,%s,%s,%s)',
                         (day, version, digest(record), canonical_json(record)))
        pub = SimpleNamespace(version=8, evidence={'action_history': sha})
        yield conn, pub, parent, records


class Measured:
    def __init__(self, conn):
        self.conn = conn
        self.query = None
        self.params = None
        self.payloads = []

    def cursor(self, *args, **kwargs):
        assert kwargs.get('name') and kwargs.get('withhold') is False
        return MeasuredCursor(self, self.conn.cursor(*args, **kwargs))


class MeasuredCursor:
    def __init__(self, owner, cursor):
        self.owner, self.cursor = owner, cursor

    @property
    def itersize(self):
        return self.cursor.itersize

    @itersize.setter
    def itersize(self, value):
        assert value == 1
        self.cursor.itersize = value

    def execute(self, query, params):
        self.owner.query, self.owner.params = query, params
        self.owner.payloads = []
        self.cursor.execute(query, params)

    def __iter__(self):
        for row in self.cursor:
            self.owner.payloads.append(row[3])
            yield row

    def close(self):
        self.cursor.close()


def read(connection, pub):
    return action_history.coverage_and_records(connection, pub,
        start=date(2026, 11, 1), end=date(2026, 11, 30))


def test_cold_and_warm_reads_preserve_full_current_parent_and_every_child(sample):
    conn, pub, parent, records = sample
    meter = Measured(conn)
    assert read(meter, pub) == (parent, records)
    cold_bytes = sum(len(canonical_json(p)) for p in meter.payloads)
    assert len(meter.payloads) == 8 and all(p is not None for p in meter.payloads)
    assert read(meter, pub) == (parent, records)
    warm = [p for p in meter.payloads if p is not None]
    assert warm == [parent]
    assert sum(len(canonical_json(p)) for p in warm) < cold_bytes / 7
    # A narrow requested interval still checks its complete predecessor prefix.
    assert action_history.records(conn, version=8, start=date(2026, 11, 14),
                                  end=date(2026, 11, 16)) == {
        day: records[day] for day in ('2026-11-15', '2026-11-16')}


@pytest.mark.parametrize('mutation', ['parent', 'parent_deleted', 'commitment', 'basis', 'leaf', 'leaf_deleted', 'current'])
def test_warm_proof_never_hides_changed_or_missing_evidence(sample, mutation):
    conn, pub, _, _ = sample
    read(conn, pub)
    statements = {
        'parent': "UPDATE sentinel_action_coverage SET payload=jsonb_set(payload,'{correction_evidence,large_prior_event}', '\"changed\"') WHERE publication_version=1",
        'parent_deleted': 'DELETE FROM sentinel_action_coverage WHERE publication_version=1',
        'commitment': "UPDATE sentinel_corpus_publications SET evidence='{\"action_history\":\"changed\"}' WHERE version=1",
        'basis': "UPDATE sentinel_action_coverage SET basis='2026-11-02' WHERE publication_version=1",
        'leaf': "UPDATE sentinel_action_history SET payload=payload || '{\"changed\":true}' WHERE publication_version=1",
        'leaf_deleted': 'DELETE FROM sentinel_action_history WHERE publication_version=1',
        'current': "UPDATE sentinel_action_coverage SET payload=payload || '{\"changed\":true}' WHERE publication_version=8",
    }
    conn.execute(statements[mutation])
    for _ in range(2):
        with pytest.raises(ValueError, match='RETAINED_ACTION_.*(CORRUPT|MISSING)'):
            read(conn, pub)


def test_evicted_or_disabled_proofs_fall_back_without_changing_results(sample, monkeypatch):
    conn, pub, parent, records = sample
    monkeypatch.setattr(material, 'MAX_ENTRIES', 1)
    assert read(conn, pub) == read(conn, pub) == (parent, records)
    assert len(material.snapshot()) == 1
    monkeypatch.setattr(material, 'MAX_BYTES', 1)
    material._entries.clear()
    material._bytes = 0
    assert read(conn, pub) == (parent, records)
    assert material.snapshot() == {}


def test_eviction_after_query_selection_keeps_the_read_owned_proofs(sample, monkeypatch):
    conn, pub, parent, records = sample
    assert read(conn, pub) == (parent, records)
    execute = MeasuredCursor.execute

    def evict(cursor, query, params):
        assert params[2], 'warm query must name its previously verified content'
        material._entries.clear()
        material._bytes = 0
        return execute(cursor, query, params)

    monkeypatch.setattr(MeasuredCursor, 'execute', evict)
    meter = Measured(conn)
    assert read(meter, pub) == (parent, records)
    assert sum(payload is None for payload in meter.payloads) == 7


def test_removing_live_content_hash_is_detected(sample, monkeypatch):
    source = inspect.getsource(action_history._read_window)
    expression = "encode(sha256(convert_to(c.payload::text,'UTF8')),'hex')"
    assert source.count(expression) == 1
    changed = {}
    exec(source.replace(expression, 'c.payload_sha256'), action_history.__dict__, changed)
    monkeypatch.setattr(action_history, '_read_window', changed['_read_window'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_warm_proof_never_hides_changed_or_missing_evidence(sample, 'parent')


@pytest.mark.parametrize('sample', [262144], indirect=True)
def test_wide_parent_sort_spills_but_equivalent_new_query_does_not(sample):
    conn, pub, parent, records = sample
    conn.execute("SET LOCAL work_mem='4MB'")
    # The exact predecessor query shape and production's ordinary memory bound.
    old = """SELECT p.version,p.evidence ? 'action_history',p.evidence->'action_history',
        c.payload,c.payload_sha256,c.basis,c.through,
        (SELECT jsonb_agg(jsonb_build_array(d.key,h.payload,h.payload_sha256,d.value))
         FROM jsonb_each_text(c.payload->'added') d LEFT JOIN sentinel_action_history h
         ON h.session=d.key::date AND h.publication_version=c.publication_version
         WHERE d.key::date>%s AND d.key::date<=%s)
        FROM sentinel_corpus_publications p LEFT JOIN sentinel_action_coverage c
        ON c.publication_version=p.version WHERE p.version<=%s
        AND (p.evidence ? 'action_history' OR c.publication_version IS NOT NULL) ORDER BY p.version"""
    args = (date(2026, 11, 1), date(2026, 11, 30), 8)
    old_plan = conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) ' + old, args).fetchone()[0][0]['Plan']
    assert old_plan['Temp Written Blocks'] > 0, (old_plan['Node Type'],
        [(p['Node Type'], p.get('Sort Method')) for p in old_plan.get('Plans', [])])
    meter = Measured(conn)
    assert read(meter, pub) == (parent, records)
    new_plan = conn.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) ' + meter.query,
                            meter.params).fetchone()[0][0]['Plan']
    assert new_plan['Temp Written Blocks'] == 0
    assert new_plan['Temp Read Blocks'] == 0


@pytest.mark.parametrize('sample', [262144], indirect=True)
def test_reintroducing_wide_sort_is_detected(sample, monkeypatch):
    source = inspect.getsource(action_history._read_window)
    expression = ',c.wire_sha FROM parents c'
    assert source.count(expression) == 1
    changed = {}
    exec(source.replace(expression, expression + ' ORDER BY c.version'), action_history.__dict__, changed)
    monkeypatch.setattr(action_history, '_read_window', changed['_read_window'])
    with pytest.raises(AssertionError):
        test_wide_parent_sort_spills_but_equivalent_new_query_does_not(sample)
