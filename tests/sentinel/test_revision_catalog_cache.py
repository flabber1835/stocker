"""A warm dashboard proof must observe commit-extension trigger removal."""
import inspect

import pytest

from sentinel import operational_catalog, operational_schema
from sentinel.panel import catalog_proof, read_projection, revision_commit
from tests.sentinel.test_dashboard_catalog_proof import begin, display_checks
from tests.sentinel.test_operational_catalog_integration import cluster, conn  # noqa: F401


@pytest.mark.parametrize('remove_guard', [False, True])
def test_warm_catalog_proof_observes_replacement_trigger_drop(conn, monkeypatch, remove_guard):
    operational_schema.install_quiescent(conn)
    conn.commit()
    if remove_guard:
        source = inspect.getsource(catalog_proof._identity)
        guard = ("    if module_name == 'sentinel.panel.operational_schema':\n"
                 "        from sentinel.panel import revision_commit\n"
                 "        pairs = sorted(set(pairs) | revision_commit.extension_triggers)\n"
                 "        functions.update(revision_commit.extension_functions)\n")
        assert source.count(guard) == 1
        namespace = {}
        exec(compile(source.replace(guard, ''), '<missing replacement cache surface>', 'exec'),
             vars(catalog_proof), namespace)
        monkeypatch.setattr(catalog_proof, '_identity', namespace['_identity'])
    begin(conn)
    _, _, epoch, _ = display_checks(conn)
    # A second observation exercises the actual reusable proof.
    assert display_checks(conn)[2] == epoch
    conn.rollback()
    conn.execute('DROP TRIGGER op_commit_processed_sessions ON sentinel_processed_sessions')
    conn.commit()
    begin(conn)
    assert conn.execute('SELECT incarnation::text,epoch FROM sentinel_operational_ddl_epoch').fetchone() == epoch
    def refuses():
        with pytest.raises((operational_catalog.OperationalCatalogRefused,
                            revision_commit.RevisionCommitRefused), match='CATALOG|REVISION_COMMIT'):
            read_projection._require_display_schema(conn)
    if remove_guard:
        with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
            refuses()
    else:
        refuses()
