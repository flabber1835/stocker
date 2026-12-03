"""Fenced upgrade preserves existing authenticated canonical evidence prefixes."""
import pytest

from sentinel import operational_schema, operational_ddl_epoch
from sentinel.execution import evidence_projection as coverage, journal
from sentinel.feed import store
from sentinel.panel import revision_commit, review_schema
from tests.sentinel.test_dashboard_ddl_coverage import pg, prefixes, unchanged_body  # noqa: F401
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
    review_schema.install_quiescent(conn)
    assert revision_commit.require_schema(conn)
    assert operational_schema.installation(conn) == original
    assert operational_ddl_epoch.current(conn) == (epoch[0],epoch[1]+1)
    for key in before:
        unchanged_body(before[key],coverage.require_current(conn,key))
        assert coverage.head(conn,key) == heads[key]
    after = prefixes(conn)
    review_schema.install_quiescent(conn)
    assert prefixes(conn) == after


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
