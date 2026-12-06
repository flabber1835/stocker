"""Real rolling GO data probes cannot grant legacy strategy authority."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import pytest

from sentinel import rolling_checkpoint
from sentinel.feed import rolling_go_inputs as inputs, rolling_go_health as health
from sentinel.feed import operational_snapshot as snapshots, rolling_jobs, publication
from tools import sentinel_operational_parity as parity
from tests.sentinel.test_rolling_initialization import ready, OBS  # noqa: F401
from tests.sentinel.test_operational_snapshot import operational_source  # noqa: F401
from tests.sentinel.test_alpaca_operational_snapshot import alpaca_path  # noqa: F401
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg, source  # noqa: F401
from tests.support.connection_routing import route_fixture_connection

TARGET = "2026-09-14"
ROOT = Path(os.environ.get("SENTINEL_REPO_ROOT") or Path(__file__).resolve().parents[2])


@pytest.fixture
def issuer_source(operational_source, monkeypatch):
    from sentinel.strategy import owned_impairment_strategy
    from sentinel import strategy
    monkeypatch.setattr(strategy, 'production_strategy', owned_impairment_strategy)
    monkeypatch.setattr(inputs, 'production_strategy', owned_impairment_strategy)
    monkeypatch.setattr(parity, 'production_strategy', owned_impairment_strategy)
    from sentinel.feed.rolling_contract import FormationWindow
    axis = [str(day) for day in FormationWindow.through(TARGET).sessions]
    for table in ('SEP', 'SFP'):
        first = min(r['date'] for r in operational_source[table])
        templates = [dict(r) for r in operational_source[table] if r['date'] == first]
        operational_source[table][:0] = [{**row, 'date': day} for day in axis if day < first for row in templates]
    for row in operational_source['TICKERS']:
        row['firstpricedate'] = axis[0]
    operational_source["TICKERS"][0]["relatedtickers"] = "AAA BBB"
    return operational_source


@pytest.fixture
def published(issuer_source, ready):
    return ready


def _read_only(conn):
    inputs.require_schemas(conn)
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


def test_first_prepare_is_idempotent_without_behavioral_state(conn, issuer_source):
    from sentinel import schema
    schema.ensure_schema(conn)
    first = inputs.prepare(conn, target_session=TARGET)
    calls = list(issuer_source["calls"])
    again = inputs.prepare(conn, target_session=TARGET)
    assert first["status"] == "PUBLISHED" and again["status"] == "ALREADY_CURRENT"
    assert first["snapshot_id"] == again["snapshot_id"]
    assert issuer_source["calls"] == calls
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sentinel_corpus_publications").fetchone()[0] == 1


def test_preparation_retry_reuses_job_and_original_deadline(conn, issuer_source, monkeypatch):
    from sentinel import schema
    schema.ensure_schema(conn)
    seen = []
    def interrupted(conn, job):
        seen.append(rolling_jobs.status(conn, job))
        raise ConnectionError("worker interrupted before claim")
    monkeypatch.setattr(snapshots, "prepare", interrupted)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            inputs.prepare(conn, target_session=TARGET)
    assert seen[0]["job_id"] == seen[1]["job_id"]
    assert seen[0]["deadline"] == seen[1]["deadline"]


def test_go_waits_for_all_exports_then_publishes_same_job(conn, issuer_source, monkeypatch):
    from types import SimpleNamespace
    from sentinel import schema
    from sentinel.feed import preparation_wait, snapshot_export
    from psycopg.pq import TransactionStatus
    schema.ensure_schema(conn)
    original = snapshot_export.probe_snapshot
    requested = set()
    ready = False
    def probe(table, *, params=None, **kwargs):
        requested.add((table, str(params)))
        if not ready:
            raise snapshot_export.ExportPending(table, "creating", params)
        return original(table, params=params, **kwargs)
    monkeypatch.setattr(snapshot_export, "probe_snapshot", probe)
    observed = []
    def pause(seconds):
        nonlocal ready
        assert 0 < seconds <= 10
        assert conn.info.transaction_status == TransactionStatus.IDLE
        assert len(requested) > 15  # First pending ACTIONS must not starve SEP.
        job = conn.execute("SELECT job_id FROM sentinel_snapshot_jobs").fetchone()[0]
        state = rolling_jobs.status(conn, str(job))
        assert state["state"] == "WAIT_SOURCE" and state["owner"] is None
        assert conn.execute("SELECT COUNT(*) FROM sentinel_corpus_publications").fetchone()[0] == 0
        observed.append(state)
        conn.execute("UPDATE sentinel_snapshot_jobs SET next_retry=clock_timestamp() WHERE job_id=%s", (job,))
        conn.commit()
        ready = True
    monkeypatch.setattr(preparation_wait, "time", SimpleNamespace(sleep=pause))
    result = inputs.prepare(conn, target_session=TARGET)
    assert result["status"] == "PUBLISHED" and len(observed) == 1
    final = rolling_jobs.status(conn, observed[0]["job_id"])
    assert final["deadline"] == observed[0]["deadline"]
    assert final["fence"] > observed[0]["fence"]
    assert conn.execute("SELECT COUNT(*) FROM sentinel_snapshot_jobs").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sentinel_corpus_publications").fetchone()[0] == 1


def test_source_final_target_cannot_be_selected_by_caller(conn, issuer_source):
    from sentinel import schema
    schema.ensure_schema(conn)
    with pytest.raises(inputs.RollingGoRefused, match="SOURCE_FINAL"):
        inputs.prepare(conn, target_session="2026-09-15")
    assert conn.execute("SELECT COUNT(*) FROM sentinel_snapshot_jobs").fetchone()[0] == 0


def test_failed_attempt_book_is_preserved_and_not_adopted(conn, published):
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES ('catchup',%s,'{}')", (TARGET,))
    conn.commit()
    with pytest.raises(rolling_checkpoint.RollingColdStartRefused, match="EXISTING_STRATEGY"):
        inputs.prepare(conn, target_session=TARGET)
    assert conn.execute("SELECT state FROM sentinel_processed_sessions WHERE cursor_name='catchup'").fetchone()[0] == {}


def test_readiness_reads_snapshot_without_legacy_tables(conn, published, monkeypatch):
    monkeypatch.setattr(publication, "current", lambda *_a, **_k: pytest.fail("legacy reader"))
    _read_only(conn)
    report = inputs.readiness(conn)
    assert report.ready and len(report.checks) >= 10
    assert conn.execute("SHOW transaction_read_only").fetchone()[0] == "on"
    assert all(check.status == "PASS" for check in report.checks)


def test_readiness_authenticates_one_binding_per_owned_readonly_snapshot(conn, published, monkeypatch):
    from collections import Counter
    from sentinel.feed import rolling_store, store

    calls = Counter()
    def counted(module, name):
        original = getattr(module, name)
        def read(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)
        monkeypatch.setattr(module, name, read)
    counted(snapshots, '_bound_and_manifest')
    counted(rolling_store, 'manifest')

    def measure():
        with inputs.pinned(conn) as pub:
            first = inputs.validate_status(conn, pub)
            calls.clear()  # The raw readiness counts are now warm under this pin.
            repeated = inputs.validate_status(conn, pub)
            assert first[0] == repeated[0] and first[1].checks == repeated[1].checks
            return repeated[1].checks, dict(calls)

    inputs.require_schemas(conn)
    mutable, repeated_reads = measure()
    assert repeated_reads == {'_bound_and_manifest': 2, 'manifest': 3}
    conn.rollback()
    _read_only(conn)
    readonly, single_proof = measure()
    assert readonly == mutable
    assert single_proof == {'_bound_and_manifest': 1, 'manifest': 1}

    with inputs.pinned(conn) as pub:
        inputs.validate_status(conn, pub)
        with store.connect(conn.info.dsn) as borrowed:
            borrowed.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            calls.clear()
            assert inputs.validate_status(borrowed, pub)[1].checks == readonly
            assert dict(calls) == repeated_reads
        foreign = replace(pub, window_start='2000-01-01')
        with pytest.raises(publication.CorpusIncoherent, match='OWNED_PUBLICATION_PIN_REQUIRED'):
            inputs.validate_status(conn, foreign)
        with monkeypatch.context() as interrupted:
            measure_report = inputs._material_report
            def end_transaction(*args, **kwargs):
                result = measure_report(*args, **kwargs)
                conn.rollback()  # The session-level advisory publication lock survives.
                return result
            interrupted.setattr(inputs, '_material_report', end_transaction)
            with pytest.raises(publication.CorpusIncoherent, match='ASSESSMENT_SNAPSHOT_CHANGED'):
                inputs.validate_status(conn, pub)
    conn.rollback()
    conn.execute('SET LOCAL session_replication_role=replica')
    conn.execute('UPDATE sentinel_operational_snapshots SET validation_sha256=%s '
                 'WHERE publication_version=%s', ('0'*64, pub.version))
    conn.commit()
    _read_only(conn)
    with pytest.raises(snapshots.OperationalSnapshotRefused, match='BINDING_MISMATCH'):
        inputs.readiness(conn)


def test_readiness_refuses_stale_frontier(conn, published, monkeypatch):
    monkeypatch.setattr(inputs.calendar, "latest_closed_session", lambda now=None: "2026-09-15")
    _read_only(conn)
    with pytest.raises(inputs.RollingSourceFrontierPending, match="source-final"):
        inputs.readiness(conn, now=datetime(2026, 9, 16, 4, tzinfo=timezone.utc))


@pytest.mark.parametrize('available,failures', [
    ('2026-09-16', ['rolling source-final frontier']),
    ('2026-09-14', ['rolling source-final frontier', 'rolling current BIL domains']),
    ('2026-09-14', ['rolling frontier population'])])
def test_frontier_wait_never_softens_future_or_integrity_failures(available, failures):
    report = inputs.Readiness()
    for name in failures: report.add(name, inputs.FAIL, 'refused')
    with pytest.raises(inputs.RollingGoRefused) as caught:
        inputs._require_ready(report, available_session=available, target='2026-09-15')
    assert not isinstance(caught.value, inputs.RollingSourceFrontierPending)


def test_removing_frontier_only_guard_is_detected(monkeypatch):
    import inspect
    import textwrap
    original = textwrap.dedent(inspect.getsource(inputs._require_ready))
    guarded = "([c.name for c in report.failures] == ['rolling source-final frontier']\n            and str(available_session) < str(target))"
    assert guarded in original
    namespace = {}
    exec(compile(original.replace(guarded, 'True'), 'frontier-wait-falsifier', 'exec'),
         inputs.__dict__, namespace)
    monkeypatch.setattr(inputs, '_require_ready', namespace['_require_ready'])
    with pytest.raises(AssertionError):
        test_frontier_wait_never_softens_future_or_integrity_failures(
            '2026-09-14', ['rolling source-final frontier', 'rolling current BIL domains'])


@pytest.mark.parametrize("defect", ["domain", "warmup", "population", "issuer", "bil"])
def test_readiness_checks_canonical_current_inputs(conn, published, monkeypatch, defect):
    original = inputs.cold_start_inputs
    def changed(*a, **k):
        material = original(*a, **k)
        if defect == "domain":
            return replace(material, bars=tuple(replace(bar, raw_open=None) for bar in material.bars))
        if defect == "warmup":
            warmup = replace(material.warmup, bars_by_session={
                day: [replace(bar, raw_open=None) for bar in bars]
                for day, bars in material.warmup.bars_by_session.items()})
            return replace(material, warmup=warmup)
        if defect == "population":
            return replace(material, bars=material.bars[:1])
        if defect == "bil":
            return replace(material, benchmarks=tuple(row.model_copy(update={"bil_open_signal": None}) for row in material.benchmarks))
        return replace(material, meta={sid: replace(meta, related_tickers=()) for sid, meta in material.meta.items()})
    monkeypatch.setattr(inputs, "cold_start_inputs", changed)
    _read_only(conn)
    # Exercise material-returning validation explicitly; report-only entrypoints
    # now use the compact reader and have their own real-publication acceptance.
    with inputs.pinned(conn) as pub:
        with pytest.raises(inputs.RollingGoRefused, match="NOT_READY"):
            inputs.validate(conn, pub)


def test_strategy_request_is_bound_to_current_source(conn, published, monkeypatch):
    controller, strategy = inputs.production_strategy()
    monkeypatch.setattr(inputs, "production_strategy", lambda: (controller, {**strategy, "strategy": "wrong"}))
    _read_only(conn)
    with pytest.raises(inputs.RollingGoRefused, match="STRATEGY_ADMISSION_REQUIRED"):
        inputs.readiness(conn)


def test_sealed_payload_tamper_refuses(conn, published):
    conn.execute("SET LOCAL session_replication_role=replica")
    conn.execute("UPDATE sentinel_snapshot_bars SET close_unadjusted=1 WHERE candidate_id=%s AND session=%s", (published["candidate_id"], TARGET))
    conn.commit()
    _read_only(conn)
    from sentinel.feed.rolling_store import SnapshotStorageRefused
    with pytest.raises(SnapshotStorageRefused, match="manifest"):
        inputs.readiness(conn)


def test_database_health_measures_actual_snapshot_queries_and_pin(conn, published):
    _read_only(conn)
    report = health.inspect(conn, database_url=conn.info.dsn)
    assert report["input_contract"] == inputs.SCHEMA
    assert all(report["checks"].values()), report
    assert report["transaction_db_writes"] == 0
    assert report["recent_xnys_sessions"] == 252


def test_database_health_bounds_the_legacy_branch_of_shared_snapshot_queries(conn):
    from sentinel.feed import normalized_layout, rolling_store
    from sentinel.feed.rolling_contract import digest
    from tests.sentinel.test_normalized_layout import candidate, rows

    shared, manifest, _ = candidate(conn)
    lookups = (
        ("SELECT close_signal FROM sentinel_snapshot_bars "
         "WHERE candidate_id=%s AND session=%s AND security_id=%s",
         (shared, manifest.window.sessions[-2], "asset-A")),
        ("SELECT security_id,close_unadjusted FROM sentinel_snapshot_bars "
         "WHERE candidate_id=%s AND session=%s", (shared, manifest.window.sessions[-1])),
    )

    def verify(*, legacy_heap_empty, legacy_rows):
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        assert conn.execute("SHOW enable_seqscan").fetchone() == ("on",)
        size, visible = conn.execute("SELECT pg_relation_size('sentinel_snapshot_bars'), "
            "EXISTS (SELECT 1 FROM sentinel_snapshot_bars)").fetchone()
        assert (size == 0) is legacy_heap_empty
        assert visible is legacy_rows
        assert rolling_store.manifest(conn, shared) == manifest
        for statement, params in lookups:
            query = normalized_layout.candidate_query(conn, statement)
            plan = conn.execute("EXPLAIN (FORMAT JSON) " + query, params).fetchone()[0][0]["Plan"]
            scans = {node["Relation Name"]: node for node in health._nodes(plan)
                     if "Relation Name" in node}
            assert scans["sentinel_snapshot_bars"]["Node Type"] == "Seq Scan", plan
            for relation in ("sentinel_candidate_blocks", "sentinel_normalized_blocks"):
                assert scans[relation]["Index Name"] == relation + "_pkey", plan
            assert health._indexed(conn, query, params) is legacy_heap_empty
        conn.rollback()

    conn.execute("ANALYZE sentinel_snapshot_bars, sentinel_candidate_blocks, sentinel_normalized_blocks")
    conn.commit()
    verify(legacy_heap_empty=True, legacy_rows=False)

    # One row from a separate, legitimate legacy candidate grows the heap
    # without making that row part of the verified shared candidate.
    legacy = rolling_store.begin(conn, window=manifest.window,
        reference_sha256=manifest.reference_sha256, source_evidence_sha256=manifest.source_evidence_sha256,
        expected_publication_version=None, dependencies_sha256=digest({}))
    bar = rows(manifest.window)[-1:]
    conn.commit()
    rolling_store.write_bars(conn, legacy, bar)
    conn.rollback()
    conn.execute("ANALYZE sentinel_snapshot_bars")
    conn.commit()
    verify(legacy_heap_empty=False, legacy_rows=False)

    rolling_store.write_bars(conn, legacy, bar)
    conn.execute("ANALYZE sentinel_snapshot_bars")
    conn.commit()
    verify(legacy_heap_empty=False, legacy_rows=True)


def _measure_index_plan(plan, measure=health._indexed):
    class Explained:
        def execute(self, query, params):
            assert query == "EXPLAIN (FORMAT JSON) SELECT reviewed_lookup"
            assert params == ("candidate", "session")
            return self

        def fetchone(self):
            return ([{"Plan": plan}],)

    return measure(Explained(), "SELECT reviewed_lookup", ("candidate", "session"))


@pytest.mark.parametrize("index", ["sentinel_snapshot_bars_pkey", "sentinel_snapshot_bars_c_order"])
@pytest.mark.parametrize("kind", ["Index Scan", "Index Only Scan", "Bitmap Heap Scan"])
def test_database_health_accepts_either_reviewed_snapshot_index(index, kind):
    plan = {"Node Type": kind, "Relation Name": "sentinel_snapshot_bars"}
    if kind == "Bitmap Heap Scan":
        plan["Plans"] = [{"Node Type": "Bitmap Index Scan", "Index Name": index}]
    else:
        plan["Index Name"] = index
    assert _measure_index_plan(plan)


_UNREVIEWED_PLANS = [
    {"Node Type": "Seq Scan", "Relation Name": "sentinel_snapshot_bars"},
    {"Node Type": "Custom Scan", "Relation Name": "sentinel_snapshot_bars", "Index Name": "sentinel_snapshot_bars_pkey"},
    {"Node Type": "Index Scan", "Relation Name": "sentinel_snapshot_bars", "Index Name": "other_index"},
    {"Node Type": "Index Only Scan", "Relation Name": "sentinel_snapshot_bars"},
    {"Node Type": "Bitmap Heap Scan", "Relation Name": "sentinel_snapshot_bars", "Plans": [
        {"Node Type": "BitmapOr", "Plans": [
            {"Node Type": "Bitmap Index Scan", "Index Name": "sentinel_snapshot_bars_c_order"},
            {"Node Type": "Bitmap Index Scan", "Index Name": "other_index"}]}]},
    {"Node Type": "Index Scan", "Relation Name": "other_table", "Index Name": "sentinel_snapshot_bars_pkey"},
    {"Node Type": "Append", "Plans": [
        {"Node Type": "Index Scan", "Relation Name": "sentinel_snapshot_bars",
         "Index Name": "sentinel_snapshot_bars_pkey"},
        {"Node Type": "Seq Scan", "Relation Name": "sentinel_snapshot_bars"}]},
    {"Node Type": "Nested Loop", "Plans": [
        {"Node Type": "Index Scan", "Relation Name": "sentinel_snapshot_bars", "Index Name": "other_index"},
        {"Node Type": "Index Scan", "Relation Name": "other_table", "Index Name": "sentinel_snapshot_bars_pkey"}]},
]


@pytest.mark.parametrize("plan", _UNREVIEWED_PLANS)
def test_database_health_refuses_unreviewed_scan_shapes(plan):
    assert not _measure_index_plan(plan)


@pytest.mark.parametrize("before,after", [
    ('"sentinel_snapshot_bars_c_order"', '"unreviewed_substitute"'),
    ('if not indexes or any(name not in allowed for name in indexes):', 'if False:'),
    ('if scan.get("Node Type") not in {"Index Scan", "Index Only Scan", "Bitmap Heap Scan"}:', 'if False:'),
])
def test_database_health_plan_guards_have_behavioral_falsifiers(before, after):
    import inspect
    source = inspect.getsource(health._indexed)
    assert source.count(before) == 1
    namespace = {"_nodes": health._nodes}
    exec(compile(source.replace(before, after), "<mutated-index-measurement>", "exec"), namespace)
    measure = namespace["_indexed"]
    with pytest.raises(AssertionError):
        assert _measure_index_plan({"Node Type": "Index Scan", "Relation Name": "sentinel_snapshot_bars",
                                    "Index Name": "sentinel_snapshot_bars_c_order"}, measure)
        for plan in _UNREVIEWED_PLANS:
            assert not _measure_index_plan(plan, measure)


def test_database_health_refuses_a_missing_publication_pin(conn, published, monkeypatch):
    from sentinel.feed import rolling_store
    @contextmanager
    def unpinned(conn):
        yield inputs.current(conn)
    monkeypatch.setattr(inputs, "pinned", unpinned)
    # Explicit generation readers now also hold a transaction pin. Remove both
    # ownership paths to actually falsify the measured writer exclusion.
    monkeypatch.setattr(rolling_store, "_pin_reader", lambda _conn: None)
    _read_only(conn)
    assert health.inspect(conn, database_url=conn.info.dsn)["checks"]["publication_pin_excludes_writers"] is False


def test_supported_go_preparation_and_readiness_payloads_use_rolling(conn, alpaca_path, monkeypatch, capsys):
    from sentinel import schema
    from sentinel.core import window_policy
    from sentinel.feed import store
    from sentinel.feed.rolling_contract import CurrentFormationWindow
    from sentinel.strategy import production_strategy
    schema.ensure_schema(conn)
    strategy = production_strategy()[1]
    assert window_policy.enabled(strategy)
    alpaca_path.window = CurrentFormationWindow.through(TARGET)

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import sentinel_go_24x7_entry as entry
    assert Path(entry.__file__).resolve() == (ROOT / "scripts/sentinel_go_24x7_entry.py").resolve()
    from sentinel import backup_guard
    backup_calls = []
    monkeypatch.setattr(backup_guard, "require_writes_permitted",
                        lambda conn, **kwargs: backup_calls.append(kwargs["operation"]))
    monkeypatch.setattr(store, 'migrate_schema', lambda *a, **k:
                        pytest.fail('GO must validate the installed feed, not migrate it'))
    class Borrowed:
        def __getattr__(self, name):
            return getattr(conn, name)
        def close(self):
            pass
    route_fixture_connection(monkeypatch, 'test-connection', lambda _, **kwargs: Borrowed())
    monkeypatch.setenv("SENTINEL_DATABASE_URL", "test-connection")
    from datetime import timedelta
    monkeypatch.setenv("SENTINEL_GO_PREPARATION_DEADLINE", (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
    exec(entry._PREPARATION_CODE, {})
    output = capsys.readouterr().out
    prepared = json.loads(next(line.split("=", 1)[1] for line in output.splitlines()
                               if line.startswith("SENTINEL_GO_PREPARATION=")))
    assert prepared["publication_current"] and prepared["bounded_market_data_daily"]
    assert backup_calls == ["NAS financial preparation"]
    assert prepared['schema_migrated'] is True
    exec(entry.go._READINESS_CODE, {})
    output = capsys.readouterr().out
    ready = json.loads(next(line.split("=", 1)[1] for line in output.splitlines()
                           if line.startswith("SENTINEL_GO_READINESS=")))
    assert ready["ready"] and ready["transaction_read_only"]
    assert ready["input_contract"] == inputs.SCHEMA
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions").fetchone()[0] == 0


def test_snapshot_parity_uses_canonical_warmup_without_creating_a_book(conn, published, monkeypatch):
    commit = "a" * 40
    monkeypatch.setenv("SENTINEL_IMAGE_SOURCE_REVISION", commit)
    monkeypatch.setattr(parity.identity, "rehearsal_identity", lambda: {
        "identity_hash": "b" * 64, "environment": {
            "compatible": True, "pins_match": True, "sources_known": True, "pin_drift": {}, "lock_present": True,
            "sentinel_source": {"hash": "c" * 64}, "wealth_core_source": {"hash": "d" * 64}}})
    monkeypatch.setattr(parity, "_fresh_seed", lambda *_a, **_k: pytest.fail("legacy warmup"))
    monkeypatch.setattr(inputs, 'validate', lambda *_a, **_k: pytest.fail('duplicate full feature corpus'))
    report = parity.run_proof(conn, starting_cash="100000", expected_commit=commit)
    assert report["verdict"] == "PASS"
    assert report["proof"]["scope"] == "ROLLING_FORMED_STARTUP_AND_RESTART"
    assert report['proof']['formation']['sessions'] == 126
    assert report['proof']['formation']['policy'] == 'CURRENT_INFORMATION_INITIALIZATION_V1'
    assert report['proof']['formation']['state_sha256'] == report['proof']['prior_state_sha256']
    assert all(report["proof"]["checks"].values())
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions").fetchone()[0] == 0
    conn.rollback()
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import sentinel_go_validate as host
    assert Path(host.__file__).resolve() == (ROOT / "scripts/sentinel_go_validate.py").resolve()
    assert host._operational_parity_report_valid(report, commit=commit, starting_cash="100000")
