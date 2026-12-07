"""Fenced upgrade preserves existing authenticated canonical evidence prefixes."""
import pytest

from sentinel import operational_schema, operational_ddl_epoch
from sentinel.execution import evidence_projection as coverage, journal
from sentinel.feed import store
from sentinel.panel import operational_schema as panel_schema
from sentinel.panel import parked_valuation, revision_commit, review_schema
from tests.sentinel.test_dashboard_ddl_coverage import MARKER, pg, prefixes, unchanged_body  # noqa: F401
from tests.sentinel.test_dashboard_ddl_coverage import conn as original_conn


@pytest.fixture
def conn(pg, monkeypatch, request):
    fixture = original_conn.__wrapped__(pg, monkeypatch, request)
    with monkeypatch.context() as predecessor:
        predecessor.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS', ('sentinel.checkpoint_lineage_access',))
        current = next(fixture)
        review_schema.install_quiescent(current)
    try:
        yield current
    finally:
        fixture.close()


def test_existing_review_installer_performs_exact_owned_upgrade(conn):
    original = operational_schema.installation(conn)
    before = prefixes(conn)
    epoch = operational_ddl_epoch.current(conn)
    heads = {key:coverage.head(conn,key) for key in before}
    conn.rollback()
    with pytest.MonkeyPatch.context() as scope:
        scope.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS',
            ('sentinel.checkpoint_lineage_access', 'sentinel.panel.revision_commit'))
        review_schema.install_quiescent(conn)
    assert revision_commit.require_schema(conn)
    assert operational_schema.installation(conn) == original
    assert operational_ddl_epoch.current(conn) == (epoch[0],epoch[1]+1)
    for key in before:
        unchanged_body(before[key],coverage.require_current(conn,key))
        assert coverage.head(conn,key) == heads[key]
    after = prefixes(conn)
    with pytest.MonkeyPatch.context() as scope:
        scope.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS',
            ('sentinel.checkpoint_lineage_access', 'sentinel.panel.revision_commit'))
        review_schema.install_quiescent(conn)
    assert prefixes(conn) == after


@pytest.mark.parametrize('extra_ddl', [False, True], ids=['exact-upgrade', 'unrelated-ddl'])
def test_backed_valuation_upgrade_preserves_existing_coverage(conn, monkeypatch, extra_ddl):
    with monkeypatch.context() as predecessor:
        predecessor.setattr(operational_schema, 'ACCESS_PATH_COMPONENTS',
            ('sentinel.checkpoint_lineage_access', 'sentinel.panel.revision_commit'))
        operational_schema.install_quiescent(conn)

    def installation_rows():
        return conn.execute(
            'SELECT cursor_name,session,state FROM sentinel_processed_sessions '
            'WHERE cursor_name IN (%s,%s) ORDER BY cursor_name',
            (operational_schema.CURSOR, revision_commit.CURSOR)).fetchall()

    def recovery_marker():
        return conn.execute(
            'SELECT marker,created_at FROM sentinel_backup_recovery_markers WHERE marker=%s',
            (MARKER,)).fetchone()

    assert revision_commit.require_schema(conn)
    assert parked_valuation.require_schema(conn, allow_absent=True) is False
    before = prefixes(conn)
    original = operational_schema.installation(conn, required=True)
    installed_rows = installation_rows()
    marker = recovery_marker()
    epoch = operational_ddl_epoch.current(conn)
    heads = {domain: coverage.head(conn, domain) for domain in before}
    assert len(installed_rows) == 2 and marker is not None
    conn.rollback()

    if extra_ddl:
        monkeypatch.setattr(parked_valuation, 'DDL',
            (*parked_valuation.DDL, 'CREATE TABLE public.unexpected_valuation_ddl(value integer)'))
        with pytest.raises(panel_schema.OperationalReadSchemaRefused, match='DDL advance differs'):
            operational_schema.install_quiescent(conn)
        assert parked_valuation.require_schema(conn, allow_absent=True) is False
        assert conn.execute(
            "SELECT to_regclass('public.unexpected_valuation_ddl')").fetchone()[0] is None
        assert operational_ddl_epoch.current(conn) == epoch
        assert prefixes(conn) == before
    else:
        assert operational_schema.install_quiescent(conn) == original
        assert parked_valuation.require_schema(conn)
        assert parked_valuation.current(conn)[1] == 0
        assert operational_ddl_epoch.current(conn) == (epoch[0], epoch[1] + 3)
        for domain in before:
            unchanged_body(before[domain], coverage.require_current(conn, domain))

    assert installation_rows() == installed_rows
    assert recovery_marker() == marker
    assert operational_schema.installation(conn, required=True) == original
    assert revision_commit.require_schema(conn)
    assert operational_schema.require_schema(conn)
    assert panel_schema.require_schema(conn)
    for domain, head in heads.items():
        assert coverage.head(conn, domain) == head
    journal.require_observation_integrity(conn)


@pytest.mark.parametrize('fault', ['stale', 'signature', 'writer', 'extra_ddl'])
def test_no_repair_or_partial_upgrade_from_unknown_prefix(conn, monkeypatch, fault):
    other = None
    try:
        if fault == 'stale':
            conn.execute('CREATE TABLE unrelated_ddl(value integer)')
            conn.commit()
        elif fault == 'signature':
            conn.execute("UPDATE sentinel_execution_evidence_coverage SET hmac_sha256=repeat('0',64) WHERE domain='MIRROR'")
            conn.commit()
        elif fault == 'writer':
            other = store.connect(conn.info.dsn)
            other.execute('SELECT pg_advisory_xact_lock(%s)',(journal.WRITER_LOCK_KEY,))
        else:
            statements = revision_commit.DDL
            monkeypatch.setattr(revision_commit,'DDL',(*statements,'CREATE TABLE unrelated_ddl(value integer)'))
        with pytest.raises(Exception, match='BINDING_CHANGED|AUTHENTICATION|WRITER_BUSY|DDL advance differs'):
            review_schema.install_quiescent(conn)
        assert revision_commit.require_schema(conn,allow_absent=True) is False
        operational_schema.require_schema(conn)
    finally:
        if other:
            other.close()
