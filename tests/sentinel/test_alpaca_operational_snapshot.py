"""Alpaca/Nasdaq GO source through the real snapshot tables and reader."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace
import json

import pytest

from sentinel.feed import operational_snapshot as op, publisher_pipeline, rolling_builder
from sentinel.feed import rolling_store
from sentinel.feed import store
from sentinel.feed.alpaca_source import AlpacaSource
from sentinel.feed.alpaca_transport import ACTION_URL, ASSETS, BAR_URL
from sentinel.feed import openfigi
from sentinel.feed.rolling_contract import PriceWindow, digest
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg  # noqa: F401


class FakeClient:
    def __init__(self, *, window=None, missing=None, action=False):
        self.window = window or PriceWindow.through("2026-09-14")
        self.missing = missing
        self.action = action
        self.observed_at = "2026-09-15T00:00:00+00:00"
        self.calls = []

    def get(self, endpoint, params=None, *, text=False):
        self.calls.append((endpoint, params))
        proof = {"endpoint": endpoint, "observed_at": self.observed_at,
                 "sha256": digest([endpoint, params])}
        if endpoint == ASSETS:
            return [{"id": "uuid-" + symbol, "symbol": symbol, "class": "us_equity",
                     "status": "active", "tradable": True, "exchange": "NASDAQ"}
                    for symbol in ("AAA", "BBB")], proof
        raise AssertionError(endpoint)

    def pages(self, endpoint, params, *, key):
        self.calls.append((endpoint, params))
        proof = {"endpoint": endpoint, "params": params,
                 "observed_at": self.observed_at,
                 "sha256": digest([endpoint, params])}
        if endpoint == ACTION_URL:
            records = ([{"id": "split", "process_date": "2026-09-01",
                         "ex_date": ("2026-09-16" if self.action == "future_split" else
                                     "2025-01-01" if self.action == "old_split"
                                     else "2026-05-01"), "symbol": "BBB"}]
                       if self.action in {"old_split", "mid_split", "future_split"} else
                       [{"id": "div", "process_date": "2026-09-01",
                         "ex_date": "2026-09-01", "symbol": "BBB",
                         "rate": 0.25, "foreign": False}]
                       if self.action == "valid" else
                       [{"id": "div", "process_date": "2026-09-01",
                         "symbol": "BBB"}] if self.action else [])
            yield {"forward_splits" if self.action in {"old_split", "mid_split", "future_split"}
                   else "cash_dividends": records}, proof
            return
        assert endpoint == BAR_URL and key == "bars"
        lo, hi = params["start"][:10], params["end"][:10]
        rows = {}
        for symbol in params["symbols"].split(","):
            values = []
            for day in self.window.sessions:
                stamp = str(day)
                if not lo <= stamp <= hi or (symbol, stamp) == self.missing:
                    continue
                moment = datetime.combine(day, datetime.min.time(),
                                          tzinfo=ZoneInfo("America/New_York"))
                values.append({"t": moment.astimezone(timezone.utc).isoformat(), "o": 50.0,
                               "c": 51.0, "v": 1000})
            rows[symbol] = values
        yield rows, proof


class FakeClassifier:
    batch_size = 100

    def __init__(self):
        self.calls = []
        self.observed_at = "2026-09-15T00:00:00+00:00"

    def mapping(self, assets):
        self.calls.append(assets)
        return [{'data':[{'ticker':openfigi.job(asset)['idValue'], 'exchCode':'US',
            'marketSector':'Equity', 'securityType':'Common Stock', 'securityType2':'Common Stock',
            'compositeFIGI':'FIGI-'+asset['asset_id'], 'shareClassFIGI':'SHARE-'+asset['asset_id']}]}
            for asset in assets], {'observed_at':self.observed_at}


def test_retained_price_pages_match_the_global_order_and_refuse_duplicates(conn):
    from sentinel.feed.acquisition_parts import PartCorrupt

    conn.execute('CREATE TEMP TABLE sentinel_acquisition_bindings (job_id text, component text, part_id text)')
    conn.execute('CREATE TEMP TABLE sentinel_acquisition_price_links (part_id text, payload_part_id text)')
    conn.execute('CREATE TEMP TABLE sentinel_acquisition_prices (part_id text, session date, '
        'ticker text, payload text, PRIMARY KEY(part_id,session,ticker))')
    conn.execute("INSERT INTO sentinel_acquisition_bindings VALUES "
        "('fixture','SEP.two','same-two'),('fixture','SEP.one','bound-one'),"
        "('fixture','TICKERS','ignore')")
    conn.execute("INSERT INTO sentinel_acquisition_price_links VALUES ('bound-one','payload-one')")
    for part, day, symbol in [('same-two','2026-09-14','BFAM'), ('payload-one','2026-09-14','BF.B'),
            ('same-two','2026-09-17','ZZ'),('payload-one','2026-09-15','BB'),('ignore','2026-09-01','AAA')]:
        conn.execute('INSERT INTO sentinel_acquisition_prices VALUES (%s,%s,%s,%s)',
            (part,day,symbol,json.dumps(dict(date=day,ticker=symbol))))
    original = ('SELECT b.part_id,p.session,p.ticker,p.payload FROM sentinel_acquisition_bindings b '
        'LEFT JOIN sentinel_acquisition_price_links l USING(part_id) '
        'JOIN sentinel_acquisition_prices p ON p.part_id=COALESCE(l.payload_part_id,b.part_id) '
        'WHERE b.job_id=%s AND b.component LIKE \'SEP.%%\' ORDER BY p.session,p.ticker COLLATE "C"')
    expected = conn.execute(original, ('fixture',)).fetchall()
    seen = []
    def add(part, raw, session, ticker):
        seen.append((part,session,ticker,raw))
        return json.loads(raw)
    lease = SimpleNamespace(job_id='fixture')
    verifier = SimpleNamespace(add=add, finish=lambda: seen.append('finished'))
    assert list(rolling_builder._alpaca_rows(conn, lease, verifier=verifier)) == [json.loads(row[3]) for row in expected]
    assert seen == [*expected, 'finished']
    assert [row[2] for row in expected] == ['BF.B','BFAM','BB','ZZ']

    conn.execute("INSERT INTO sentinel_acquisition_prices VALUES ('same-two','2026-09-14','BF.B',%s)",
        (json.dumps(dict(date='2026-09-14',ticker='BF.B')),))
    with pytest.raises(PartCorrupt, match='duplicate'):
        list(rolling_builder._alpaca_rows(conn, lease))


def test_current_universe_collapse_refuses_before_publication():
    with pytest.raises(ValueError, match="below 95%"):
        rolling_builder.require_alpaca_population(selected=1000, admitted=949)
    rolling_builder.require_alpaca_population(selected=1000, admitted=950)


def test_deliberate_quarantine_is_separate_from_missing_provider_coverage():
    rolling_builder.require_alpaca_population(selected=1000, admitted=850, deliberate_exclusions=150)
    with pytest.raises(ValueError, match='below 95%'):
        rolling_builder.require_alpaca_population(selected=1000, admitted=800, deliberate_exclusions=150)
    with pytest.raises(ValueError, match='below 500'):
        rolling_builder.require_alpaca_population(selected=1000, admitted=499, deliberate_exclusions=501)
    with pytest.raises(ValueError, match='accounting'):
        rolling_builder.require_alpaca_population(selected=1000, admitted=850, deliberate_exclusions=151)


@pytest.fixture
def alpaca_path(monkeypatch):
    fake = FakeClient()
    fake.classifier = FakeClassifier()
    from sentinel.feed import alpaca_source
    monkeypatch.setattr(alpaca_source, '_today', lambda: date(2026,9,15))
    monkeypatch.setattr(publisher_pipeline, "_operational_source",
        lambda window, conn, lease, *, corrections, verify_during_coverage:
            AlpacaSource(window, conn, lease, client=fake, classifier=fake.classifier,
                         verify_during_coverage=verify_during_coverage))
    monkeypatch.setattr(rolling_builder, "MIN_ADMITTED_COMMON_STOCKS", 2)
    monkeypatch.setattr(op, "_now", lambda: datetime(2026, 9, 15, 4, tzinfo=timezone.utc))
    monkeypatch.setattr(op.calendar, "latest_closed_session", lambda now=None: "2026-09-14")
    return fake


def test_complete_snapshot_matches_across_price_storage_formats(pg, alpaca_path, monkeypatch):
    from contextlib import contextmanager
    from sentinel.feed import alpaca_source, compact_prices
    from tests.support.legacy_alpaca_pairing import paired_month as previous_matcher

    snapshots = []
    current_matcher = alpaca_source.paired_month
    for threshold, matcher in ((4096, current_matcher), (1, current_matcher), (1, previous_matcher)):
        monkeypatch.setattr(compact_prices, 'MIN_ROWS', threshold)
        monkeypatch.setattr(alpaca_source, 'paired_month', matcher)
        with contextmanager(conn.__wrapped__)(pg) as db:
            job = op.enqueue(db, strategy_sha256=digest('test-strategy'),
                             dependencies_sha256=digest('test-deps'), budget_seconds=240)
            db.commit()
            result = op.prepare(db, job)
            manifest = rolling_store.manifest(db, result['candidate_id'])
            schemas = db.execute("SELECT DISTINCT manifest->>'schema' FROM sentinel_acquisition_parts "
                                 "WHERE manifest->>'component' LIKE 'SEP.%'").fetchall()
            expected = compact_prices.SCHEMA if threshold == 1 else 'sentinel.acquisition-part/2'
            assert schemas == [(expected,)]
            assert manifest.bar_count == 600
            snapshots.append(manifest)
    assert snapshots[0] == snapshots[1] == snapshots[2]
    assert snapshots[0].snapshot_id == snapshots[1].snapshot_id == snapshots[2].snapshot_id


def test_compact_publication_refuses_missing_expected_keys(conn, alpaca_path, monkeypatch):
    from sentinel.feed import compact_prices

    monkeypatch.setattr(compact_prices, 'MIN_ROWS', 1)
    monkeypatch.setattr(compact_prices, 'copy_expected_keys', lambda *args: None)
    job = op.enqueue(conn, strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('test-deps'), budget_seconds=240)
    conn.commit()
    with pytest.raises(rolling_store.SnapshotStorageRefused, match='independent expected key set'):
        op.prepare(conn, job)
    assert conn.execute("SELECT count(*) FROM sentinel_operational_snapshots").fetchone() == (0,)


def test_alpaca_snapshot_publishes_and_reads_only_native_endpoints(conn, alpaca_path, monkeypatch):
    from sentinel.core.rolling_inputs import readiness_inputs
    from sentinel.feed import progress, archive_tables, snapshot_export
    monkeypatch.setattr(archive_tables, "fetch_table", lambda *a, **k: pytest.fail("Historical table read"))
    monkeypatch.setattr(snapshot_export, "probe_snapshot", lambda *a, **k: pytest.fail("Historical export read"))
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    visible = []
    original_emit = progress.emit

    def emit(stage, status, **details):
        if stage == 'rolling_operational_visibility':
            assert status == 'completed' and details['job_id'] == job
            assert datetime.fromisoformat(details['commit_observed_at']).utcoffset() == timedelta(0)
            with store.connect(conn.info.dsn) as reader:
                visible.append(reader.execute('SELECT publication_version FROM sentinel_operational_snapshots '
                                              'WHERE job_id=%s', (job,)).fetchone())
        original_emit(stage, status, **details)

    monkeypatch.setattr(progress, 'emit', emit)
    result = op.prepare(conn, job)
    assert visible == [(result['data_version'],)]
    manifest = rolling_store.manifest(conn, result["candidate_id"])
    assert manifest.provider == "ALPACA_OPENFIGI"
    assert manifest.bar_count == 600
    assert readiness_inputs(conn, candidate_id=result["candidate_id"],
                            snapshot_id=result["snapshot_id"]).counts["2026-09-14"] == 2
    # Follow the real producer's retained parts through the shared authority
    # reader used by empty enrollment, paper issuance and daily renewal.
    from sentinel.observation_authority import current_metadata_snapshot_identity, metadata_material
    from sentinel.core.rolling_inputs import SnapshotReferences
    refs = SnapshotReferences(conn, candidate_id=result["candidate_id"],
                              snapshot_id=result["snapshot_id"])
    from sentinel.feed.rolling_contract import canonical_json
    expected = {
        "snapshot_date": "2026-09-15", "row_count": 2,
        "sha256": digest(sorted(refs.tickers, key=canonical_json))}
    assert current_metadata_snapshot_identity(conn) == expected
    original = SnapshotReferences._from_bound_manifest
    full = []
    def traced(*args, **kwargs):
        full.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(SnapshotReferences, '_from_bound_manifest', staticmethod(traced))
    with metadata_material():
        assert current_metadata_snapshot_identity(conn) == expected
        assert current_metadata_snapshot_identity(conn) == expected
    assert full == [True]
    assert {call[0] for call in alpaca_path.calls} == {ASSETS, ACTION_URL, BAR_URL}


def test_published_alpaca_metadata_supports_signed_daily_authority(conn, alpaca_path):
    from sentinel import binding, schema, authority
    from sentinel.standing_observation_authority import require_standing_observation_authority
    from tests.sentinel.test_paper_observation_authority import claims, activate
    from tests.sentinel.test_issue_209_standing_authority import _kwargs

    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    op.prepare(conn, job)
    schema.ensure_schema(conn)
    binding.bind(conn, deployment_id="nas-paper-observe", broker="alpaca",
                 broker_account_id="paper-123")
    document = claims(conn)
    activate(conn, document)  # Test-only enrolled root, no real key or broker.
    kwargs = _kwargs(document, now=datetime(2026, 10, 1, tzinfo=timezone.utc))
    kwargs["current_publication_version"] = document["bindings"]["current_corpus"]["data_version"]
    standing = require_standing_observation_authority(conn, **kwargs)
    assert standing.authorization_mode == authority.PAPER_OBSERVATION_ONLY
    assert document["bindings"]["current_metadata_snapshot"]["snapshot_date"] == "2026-09-15"


def test_alpaca_transport_exhaustion_keeps_daily_job_retryable(
        conn, alpaca_path, monkeypatch):
    from sentinel.feed.alpaca_transport import AlpacaTransportUnavailable
    from sentinel.feed import rolling_jobs

    def unavailable(*_a, **_k):
        raise AlpacaTransportUnavailable("provider request exhausted its retry budget")

    monkeypatch.setattr(alpaca_path, "get", unavailable)
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    with pytest.raises(AlpacaTransportUnavailable):
        op.prepare(conn, job)
    state = rolling_jobs.status(conn, job)
    assert state["state"] == "RETRY_WAIT"
    assert state["reason"] == "SOURCE_RETRY"


@pytest.mark.parametrize('exhausted', [False, True])
def test_real_figi_count_retry_keeps_one_job_and_never_commits_partial_classifications(
        conn, alpaca_path, monkeypatch, exhausted):
    import io
    from sentinel.feed import rolling_jobs as jobs
    from sentinel.feed.alpaca_transport import AlpacaTransportUnavailable

    monkeypatch.setenv('OPENFIGI_API_KEY', 'synthetic-test-key')
    monkeypatch.setattr(openfigi, 'datetime', SimpleNamespace(
        now=lambda tz: datetime(2026, 9, 15, 4, tzinfo=tz)))
    requests = []
    invalid_count = 4 if exhausted else 1

    class Reply(io.BytesIO):
        status = 200

    class Opener:
        def open(self, request, timeout):
            requests.append(request.data)
            values = []
            if len(requests) > invalid_count:
                for job in json.loads(request.data):
                    values.append({'data': [{'ticker': job['idValue'], 'exchCode': 'US',
                        'marketSector': 'Equity', 'securityType': 'Common Stock',
                        'securityType2': 'Common Stock', 'compositeFIGI': 'composite-'+job['idValue'],
                        'shareClassFIGI': 'share-'+job['idValue']}]})
            return Reply(json.dumps(values).encode())

    alpaca_path.classifier = openfigi.Client(opener=Opener(), sleeper=lambda _: None,
                                           monotonic=lambda: 0)
    job = op.enqueue(conn, strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('figi count qualification'), budget_seconds=240)
    conn.commit()
    deadline = jobs.status(conn, job)['deadline']
    if exhausted:
        with pytest.raises(AlpacaTransportUnavailable, match='count'):
            op.prepare(conn, job)
        state = jobs.status(conn, job)
        assert state['state'] == 'RETRY_WAIT' and state['owner'] is None
        assert state['reason'] == 'SOURCE_RETRY' and state['deadline'] == deadline
        assert not conn.execute('SELECT 1 FROM sentinel_corpus_publications').fetchall()
        assert not conn.execute("SELECT 1 FROM sentinel_acquisition_bindings WHERE job_id=%s "
                                "AND component LIKE 'TICKERS.FIGI.%%'", (job,)).fetchall()
        conn.execute('UPDATE sentinel_snapshot_jobs SET next_retry=clock_timestamp() WHERE job_id=%s', (job,))
        conn.commit()
    result = op.prepare(conn, job)
    assert jobs.status(conn, job)['deadline'] == deadline
    assert rolling_store.manifest(conn, result['candidate_id']).bar_count == 600
    assert len(requests) == invalid_count + 1 and len(set(requests)) == 1
    assert conn.execute('SELECT count(*) FROM sentinel_operational_snapshot_jobs').fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM sentinel_acquisition_bindings WHERE job_id=%s "
                        "AND component LIKE 'TICKERS.FIGI.%%'", (job,)).fetchone()[0] == 1


def test_publication_backup_horizon_precedes_provider_recheck(
        conn, alpaca_path, monkeypatch):
    from sentinel import backup_runtime_authority as backup
    from sentinel.core import rolling_inputs
    from sentinel.feed import rolling_jobs as jobs

    job = op.enqueue(conn, strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('test-deps'), budget_seconds=240)
    conn.commit()
    deadline = jobs.status(conn, job)['deadline']
    original_require = backup.require
    original_readiness = rolling_inputs.readiness_inputs
    original_build = rolling_builder.build
    renewed = [False]
    validation_reads, builds = [], []

    def guard(c, *, operation, **kwargs):
        if operation == 'operational publication preflight' and not renewed[0]:
            raise backup.BackupHorizonExceeded('fixture WAL horizon exhausted')
        return original_require(c, operation=operation, **kwargs)

    def readiness(*args, **kwargs):
        validation_reads.append(True)
        return original_readiness(*args, **kwargs)

    def build(*args, **kwargs):
        builds.append(True)
        return original_build(*args, **kwargs)

    monkeypatch.setattr(backup, 'require', guard)
    monkeypatch.setattr(rolling_inputs, 'readiness_inputs', readiness)
    monkeypatch.setattr(rolling_builder, 'build', build)
    with pytest.raises(backup.BackupHorizonExceeded) as caught:
        op.prepare(conn, job)
    paused = jobs.status(conn, job)
    assert caught.value.resume_job_id == job
    assert paused['state'] == 'RETRY_WAIT' and paused['resume_state'] == 'READY'
    assert paused['owner'] is None and paused['deadline'] == deadline
    assert validation_reads == [True]
    assert sum(endpoint == ASSETS for endpoint, _ in alpaca_path.calls) == 1
    assert sum(endpoint == ACTION_URL for endpoint, _ in alpaca_path.calls) == 1
    price_calls = sum(endpoint == BAR_URL for endpoint, _ in alpaca_path.calls)
    assert price_calls > 0 and builds == [True]
    assert conn.execute('SELECT count(*) FROM sentinel_corpus_publications').fetchone()[0] == 0

    renewed[0] = True
    conn.execute('UPDATE sentinel_snapshot_jobs SET next_retry=clock_timestamp() WHERE job_id=%s', (job,))
    conn.commit()
    result = op.prepare(conn, job)
    assert result['scope'] == 'DATA_ONLY'
    assert jobs.status(conn, job)['deadline'] == deadline
    assert validation_reads == [True, True] and builds == [True]
    assert sum(endpoint == BAR_URL for endpoint, _ in alpaca_path.calls) == price_calls
    assert sum(endpoint == ASSETS for endpoint, _ in alpaca_path.calls) == 2
    assert sum(endpoint == ACTION_URL for endpoint, _ in alpaca_path.calls) == 2


def test_post_validation_provider_change_still_prevents_publication(
        conn, alpaca_path, monkeypatch):
    from sentinel.feed.acquisition_parts import SourceRevision
    original = AlpacaSource.corroborate

    def changed(source):
        count = conn.execute('SELECT count(*) FROM sentinel_operational_snapshot_validations').fetchone()[0]
        assert count == 1, 'operational validation must precede final corroboration'
        alpaca_path.action = True
        return original(source)

    monkeypatch.setattr(AlpacaSource, 'corroborate', changed)
    with pytest.raises(SourceRevision, match='ACTIONS'):
        _publish(conn)
    assert conn.execute('SELECT count(*) FROM sentinel_corpus_publications').fetchone()[0] == 0


def test_alpaca_structural_action_and_missing_bar_preserve_population_floor(conn, alpaca_path):
    alpaca_path.action = "future_split"
    alpaca_path.missing = ("AAA", "2026-09-11")
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    with pytest.raises(ValueError, match="population is below"):
        op.prepare(conn, job)
    assert conn.execute("SELECT COUNT(*) FROM sentinel_corpus_publications").fetchone()[0] == 0


def test_pending_cash_terms_preserve_valid_prices_despite_another_security_gap(conn, alpaca_path):
    alpaca_path.action = True  # Native cash row lacks ex-date and rate.
    alpaca_path.missing = ("AAA", "2026-09-11")
    result = _publish(conn)
    manifest = rolling_store.manifest(conn, result['candidate_id'])
    bars = list(rolling_store.read_bars(conn, result['candidate_id']))
    bbb = [row for row in bars if row.ticker == 'BBB']
    assert len(bbb) == 300 and all(row.dividend_per_share == 0 for row in bbb)
    assert not any(row.ticker == 'AAA' and str(row.session) == '2026-09-11' for row in bars)
    reference = rolling_store.load_evidence(conn, manifest.reference_sha256)
    assert reference['cash_observations'] == [] and reference['actions'] == []
    pending, = reference['pending_cash']
    assert pending['id'] == 'div' and pending['tickers'] == ['BBB']
    assert pending['terms_sha256'] == digest({'id': 'div', 'process_date': '2026-09-01', 'symbol': 'BBB'})
    assert pending['reason']
    assert conn.execute('SELECT COUNT(*) FROM sentinel_corpus_publications').fetchone()[0] == 1


def test_valid_cash_dividend_preserves_stock_and_credits_formation_bar(conn, alpaca_path):
    alpaca_path.action = "valid"
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    result = op.prepare(conn, job)
    bars = [row for row in rolling_store.read_bars(conn, result["candidate_id"])
            if row.ticker == "BBB" and str(row.session) == "2026-09-01"]
    assert len(bars) == 1 and bars[0].dividend_per_share == 0.25
    reference = rolling_store.load_evidence(
        conn, rolling_store.manifest(conn, result["candidate_id"]).reference_sha256)
    assert reference["actions"] == [{"date": "2026-09-01", "action": "dividend",
                                     "ticker": "BBB", "name": None, "value": "0.25",
                                     "contraticker": None, "contraname": None}]


def test_pre_window_split_does_not_remove_current_stock(conn, alpaca_path):
    alpaca_path.action = "old_split"
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    result = op.prepare(conn, job)
    assert rolling_store.manifest(conn, result["candidate_id"]).bar_count == 600


def test_in_window_split_resets_candidate_history(conn, alpaca_path):
    alpaca_path.action = "mid_split"
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("test-deps"), budget_seconds=240)
    conn.commit()
    result = op.prepare(conn, job)
    bars = [row for row in rolling_store.read_bars(conn, result["candidate_id"])
            if row.ticker == "BBB"]
    assert bars and all(str(row.session) > "2026-05-01" for row in bars)
    assert len(bars) < 300


def _publish(conn):
    job = op.enqueue(conn, strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('test-deps'), budget_seconds=240)
    conn.commit()
    return op.prepare(conn, job)


def _next_day(fake, monkeypatch):
    fake.window = PriceWindow.through('2026-09-15')
    monkeypatch.setattr(op, '_now', lambda: datetime(2026,9,16,4,tzinfo=timezone.utc))
    monkeypatch.setattr(op.calendar, 'latest_closed_session', lambda now=None: '2026-09-15')


def test_daily_verified_classification_reuse_never_renews_age(conn, alpaca_path, monkeypatch):
    _publish(conn)
    assert len(alpaca_path.classifier.calls) == 1
    _next_day(alpaca_path, monkeypatch)
    _publish(conn)
    assert len(alpaca_path.classifier.calls) == 1
    from sentinel.feed import alpaca_source
    # At seven days the original observation expires, even after publication reuse.
    monkeypatch.setattr(alpaca_source, '_today', lambda: date(2026,9,22))
    alpaca_path.window = PriceWindow.through('2026-09-16')
    monkeypatch.setattr(op, '_now', lambda: datetime(2026,9,17,4,tzinfo=timezone.utc))
    monkeypatch.setattr(op.calendar, 'latest_closed_session', lambda now=None: '2026-09-16')
    _publish(conn)
    assert len(alpaca_path.classifier.calls) == 2


def test_restart_reuses_finished_figi_batches_without_network(conn, alpaca_path):
    from sentinel.feed import rolling_jobs as jobs
    from sentinel.feed.alpaca_transport import AlpacaTransportUnavailable
    job = op.enqueue(conn, strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('test-deps'), budget_seconds=240)
    lease = jobs.claim(conn, job, lease_seconds=60)
    conn.commit()
    classifier = alpaca_path.classifier
    classifier.batch_size = 1
    original = classifier.mapping
    attempts = []
    def interrupted(assets):
        attempts.append(assets[0]['ticker'])
        if len(attempts) == 2:
            raise AlpacaTransportUnavailable('interrupted batch')
        return original(assets)
    classifier.mapping = interrupted
    checkpoint = lambda component,generation,artifact,rows,bytes_: jobs.checkpoint(
        conn,lease,component=component,generation_sha256=digest(generation),
        artifact_sha256=artifact,rows=rows,bytes_=bytes_)
    def source():
        return AlpacaSource(alpaca_path.window,conn,lease,client=alpaca_path,classifier=classifier)
    with pytest.raises(AlpacaTransportUnavailable):
        source().references(checkpoint)
    source().references(checkpoint)
    assert attempts == ['AAA','BBB','BBB']
    assert conn.execute("SELECT COUNT(*) FROM sentinel_snapshot_job_components "
                        "WHERE job_id=%s AND component LIKE 'TICKERS.FIGI.%%'", (job,)).fetchone()[0] == 2


@pytest.mark.parametrize('name', ['TICKERS.FIGI.0','TICKERS.FIGI.100000',
    'TICKERS.FIGI.1/../2','TICKERS.ASSETS.injected'])
def test_checkpoint_name_bounds_are_preserved(name):
    from sentinel.feed import rolling_jobs
    assert not rolling_jobs._COMPONENT.fullmatch(name)


def test_resumed_job_keeps_initial_cache_plan_across_expiry(conn,alpaca_path,monkeypatch):
    from sentinel.feed import rolling_jobs as jobs, alpaca_source
    _publish(conn)
    _next_day(alpaca_path,monkeypatch)
    job = op.enqueue(conn,strategy_sha256=digest('test-strategy'),
                     dependencies_sha256=digest('test-deps'),budget_seconds=240)
    lease = jobs.claim(conn,job,lease_seconds=60)
    conn.commit()
    checkpoint = lambda component,generation,artifact,rows,bytes_: jobs.checkpoint(
        conn,lease,component=component,generation_sha256=digest(generation),
        artifact_sha256=artifact,rows=rows,bytes_=bytes_)
    def source():
        return AlpacaSource(alpaca_path.window,conn,lease,client=alpaca_path,
                            classifier=alpaca_path.classifier)
    source().references(checkpoint)
    assert len(alpaca_path.classifier.calls) == 1
    monkeypatch.setattr(alpaca_source,'_today',lambda:date(2026,9,22))
    source().references(checkpoint)
    assert len(alpaca_path.classifier.calls) == 1


@pytest.mark.parametrize("failure", ["job-error", "malformed-batch"])
def test_figi_classification_failure_never_publishes_partial_universe(
        conn, alpaca_path, monkeypatch, failure):
    from sentinel.feed import rolling_jobs as jobs
    from sentinel.feed.alpaca_transport import AlpacaTransportRefused, AlpacaTransportUnavailable

    original = alpaca_path.classifier.mapping
    def broken(assets):
        responses, proof = original(assets)
        responses[-1] = ({"error": "temporary mapping job failure"} if failure == "job-error"
                         else {"data": []})
        return responses, proof
    monkeypatch.setattr(alpaca_path.classifier, "mapping", broken)
    job = op.enqueue(conn, strategy_sha256=digest("test-strategy"),
                     dependencies_sha256=digest("figi failure qualification"), budget_seconds=240)
    conn.commit()
    expected = AlpacaTransportUnavailable if failure == "job-error" else AlpacaTransportRefused
    with pytest.raises(expected):
        op.prepare(conn, job)
    state = jobs.status(conn, job)
    assert state["state"] == ("RETRY_WAIT" if failure == "job-error" else "REFUSED")
    assert state["owner"] is None
    assert not conn.execute("SELECT 1 FROM sentinel_corpus_publications").fetchall()
    assert not conn.execute("SELECT 1 FROM sentinel_acquisition_bindings WHERE job_id=%s "
                            "AND component LIKE 'TICKERS.FIGI.%%'", (job,)).fetchall()
    conn.rollback()
    if failure == "job-error":
        monkeypatch.setattr(alpaca_path.classifier, "mapping", original)
        conn.execute("UPDATE sentinel_snapshot_jobs SET next_retry=clock_timestamp() WHERE job_id=%s", (job,))
        conn.commit()
        published = op.prepare(conn, job)
        assert jobs.status(conn, job)["deadline"] == state["deadline"]
        assert rolling_store.manifest(conn, published["candidate_id"]).bar_count == 600
        assert sum(url == ASSETS for url, _ in alpaca_path.calls) == 2  # initial capture + corroboration
