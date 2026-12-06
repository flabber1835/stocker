"""Real snapshot/shadow inputs at the simulated paper execution membrane."""

from sentinel import archive_identifiers as archive_ids
import asyncio
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import pytest

from sentinel import binding, dual_plan_authority, rolling_runtime, rolling_initialization, paper
from sentinel import automation_runtime
from sentinel.automation.model import NonRetryableCallbackRefused
from sentinel.execution import feed_inputs, feed_actions, journal, certification, target_reprojection
from sentinel.execution.feed_cash import SnapshotCashInputs
from sentinel.execution.contract import BrokerAccountIdentity
from sentinel.execution.simulator import SimulatedBroker
from sentinel.config import DEFAULT_BASE_URL
from sentinel.feed import calendar, publication, operational_snapshot as snapshots, rolling_store, universe
from sentinel.feed.rolling_contract import digest
from sentinel.paper import preparation, inspection, execution, recovery, validation
from sentinel.authority import load_rollout_state
from sentinel.strategy import owned_impairment_strategy as production_strategy
from tests.sentinel.test_rolling_go_inputs import issuer_source, published, ready  # noqa: F401
from tests.sentinel.test_operational_snapshot import operational_source  # noqa: F401
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg, source  # noqa: F401
from tests.sentinel.test_rolling_initialization import OBS, NOW

DAY = "2026-09-14"


def approve(conn):
    return rolling_runtime.advance(conn, through=DAY, observation_id=OBS, starting_cash=100000)


def test_readers_bind_snapshot_raw_marks_and_leave_legacy_readers_closed(conn, published):
    with pytest.raises(publication.CorpusIncoherent, match="VERSIONED_READER"):
        publication.require_current(conn)
    with feed_inputs.pinned(conn, commit=False) as pub:
        assert feed_inputs.frontier(conn, pub) == DAY
        assert feed_inputs.readiness(conn, today=NOW.isoformat()).ready
        marks, symbols = feed_inputs.marks(conn, pub, session=DAY, security_ids=["1"], tickers={})
        row = conn.execute("SELECT close_signal,close_unadjusted FROM sentinel_snapshot_bars "
                           "WHERE candidate_id=%s AND session=%s AND security_id='1'",
                           (published["candidate_id"], DAY)).fetchone()
        assert marks["1"] == Decimal(str(row[1])) and marks["1"] != Decimal(str(row[0]))
        assert symbols == {"1": "AAA", "SENTINEL:BIL": "BIL"}
        assert marks["SENTINEL:BIL"] == Decimal("51")
        with pytest.raises(feed_inputs.ExecutionInputsRefused, match="CURRENT_DECISION"):
            feed_inputs.marks(conn, pub, session="2026-09-11", security_ids=["1"], tickers={})
        with pytest.raises(feed_inputs.ExecutionInputsRefused, match="MARKS_MISSING"):
            feed_inputs.marks(conn, pub, session=DAY, security_ids=["missing"], tickers={})
    conn.rollback()


def test_nested_opening_pin_reuses_only_same_connection_published_evidence(conn, published, monkeypatch):
    import psycopg
    from sentinel.feed import readiness_scope

    original = publication._verify_receipt_chain
    calls = []

    def counted(connection, **kwargs):
        calls.append(connection.info.backend_pid)
        return original(connection, **kwargs)

    monkeypatch.setattr(publication, '_verify_receipt_chain', counted)
    with feed_inputs.pinned(conn, commit=False) as original_pin:
        with feed_inputs.pinned(conn, commit=False, reuse_owned=True) as borrowed:
            assert borrowed == original_pin
            borrowed.evidence['test-only'] = True
        assert 'test-only' not in readiness_scope.owned_publication(conn).evidence
        assert calls == [conn.info.backend_pid]
        with psycopg.connect(conn.info.dsn) as other:
            with feed_inputs.pinned(other, commit=False, reuse_owned=True) as foreign:
                assert foreign == original_pin
            assert calls == [conn.info.backend_pid, other.info.backend_pid]
    assert readiness_scope.owned_publication(conn) is None
    with feed_inputs.pinned(conn, commit=False, reuse_owned=True) as next_pin:
        assert next_pin == original_pin
    assert len(calls) == 3


def test_next_open_resolver_is_bounded_and_historical_dates_do_not_borrow_extension(conn, published, monkeypatch):
    pub = feed_inputs.require_current(conn)
    capture = rolling_store.manifest
    seen = []

    def counted(conn, candidate_id):
        seen.append(candidate_id)
        return capture(conn, candidate_id)

    monkeypatch.setattr(rolling_store, 'manifest', counted)
    resolve = feed_inputs.resolver(conn, pub, session="2026-09-15")
    assert seen == [published['candidate_id']]
    assert resolve("AAA") == "1" and resolve("BIL") == "SENTINEL:BIL"
    assert resolve("AAA", DAY) == "1"
    assert resolve("AAA", "2026-09-16") is None
    assert resolve("missing") is None
    conn.rollback()
    assert paper.build_security_resolver(conn, "2026-09-15")("AAA") == "1"
    assert seen == [published['candidate_id']] * 3
    conn.rollback()
    opening = feed_inputs.opening_resolver(conn, session="2026-09-15")
    assert seen == [published['candidate_id']] * 5
    assert opening.ticker_for_security("1", "2026-09-15") == "AAA"
    assert opening.resolve("AAA", "2026-09-15") == "1"
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="BEYOND_NEXT_SESSION"):
        feed_inputs.opening_resolver(conn, session="2026-09-16")
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="BEYOND_NEXT_SESSION"):
        feed_inputs.resolver(conn, pub, session="2026-09-16")


def test_action_reader_requires_retained_predecessor_and_never_reads_legacy_rows(conn, published):
    pub = feed_inputs.require_current(conn)
    refs = feed_inputs.references(conn, pub)
    lookup = feed_actions.action_lookup(conn, start=date(2026, 9, 11), end=date(2026, 9, 15))
    assert lookup("1") == Decimal(1) and lookup("SENTINEL:BIL") == Decimal(1)
    assert lookup.material_events_for(security_ids=["1"]) == ()
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="HISTORY_UNAVAILABLE"):
        feed_actions.action_lookup(conn, start=refs.manifest.window.start - timedelta(days=5), end=date.fromisoformat(DAY))
    # A no-change interval before the snapshot must still refuse. Otherwise an
    # empty query could be mistaken for evidence that no corporate action ran.
    earlier = refs.manifest.window.start - timedelta(days=5)
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="HISTORY_UNAVAILABLE"):
        feed_actions.snapshot_lookup(conn, refs=refs, pub=pub, start=earlier, end=earlier)


def test_corrupt_receipt_cannot_trigger_a_permissive_reader_fallback(monkeypatch):
    def refuse(*_a, **_kw):
        raise publication.CorpusIncoherent("receipt authentication failed")
    monkeypatch.setattr(publication._core, "current", lambda _: SimpleNamespace(
        version=1, evidence={"rolling_snapshot": {}}))
    monkeypatch.setattr(publication, "_verify_receipt_chain", refuse)
    monkeypatch.setattr(snapshots, "_bound", lambda *_: pytest.fail("integrity refusal bypassed"))
    with pytest.raises(publication.CorpusIncoherent, match="authentication"):
        feed_inputs.require_current(object())
    with pytest.raises(publication.CorpusIncoherent, match="authentication"):
        feed_inputs.opening_resolver(object(), session="2026-09-15")


def test_legacy_opening_identity_uses_the_publication_reader(monkeypatch):
    conn, published, expected = object(), object(), object()
    monkeypatch.setattr(feed_inputs, "current", lambda c: published)
    monkeypatch.setattr(feed_inputs, "is_rolling", lambda p: p is not published)
    seen = []

    def legacy(c, *, execution_session):
        seen.append((c, execution_session))
        return expected

    monkeypatch.setattr(universe, "load_resolver", legacy)
    assert feed_inputs.opening_resolver(conn, session="2026-09-15") is expected
    assert seen == [(conn, "2026-09-15")]


def test_broker_resolver_releases_full_reference_bundle(monkeypatch):
    import gc
    import weakref

    class Reference:
        def __init__(self):
            self.manifest = SimpleNamespace(provider=archive_ids.PROVIDER)
            self.resolver = SimpleNamespace(resolve=lambda symbol, day: ("past", symbol, day))
            self.actions = [object()]

    references = []
    future = SimpleNamespace(resolve=lambda symbol, day: ("next", symbol, day))
    def authorities(*a, **k):
        refs = Reference()
        references.append(weakref.ref(refs))
        return refs, "2026-09-15", DAY, future

    monkeypatch.setattr(feed_inputs, "_snapshot_identity_authorities", authorities)
    resolve = feed_inputs.resolver(None, None, session="2026-09-15")
    gc.collect()
    assert references[0]() is None, "broker retained the entire action bundle"
    assert resolve("AAA", DAY) == ("past", "AAA", DAY)
    assert resolve("AAA") == ("next", "AAA", "2026-09-15")
    assert resolve("AAA", "2026-09-16") is None
    assert resolve("BIL") == "SENTINEL:BIL"


def test_readiness_material_reused_only_during_held_pin(conn, published, monkeypatch):
    import psycopg
    from sentinel.feed import rolling_go_inputs as inputs
    calls = []
    original = inputs.readiness_inputs
    def counted(*a, **k):
        calls.append(1)
        return original(*a, **k)
    monkeypatch.setattr(inputs, "readiness_inputs", counted)
    with feed_inputs.pinned(conn, commit=False) as pub:
        assert inputs.validate_status(conn, pub, now=NOW)[1].ready
        with psycopg.connect(conn.info.dsn) as fresh:
            # The shadow-status reader nests a pin on a fresh guard connection.
            with inputs.pinned(fresh) as same:
                assert inputs.validate_status(fresh, same, now=NOW)[1].ready
        assert inputs.validate_status(conn, pub, now=NOW)[1].ready
        assert len(calls) == 1
    with feed_inputs.pinned(conn, commit=False) as pub:
        assert inputs.validate_status(conn, pub, now=NOW)[1].ready
    assert len(calls) == 2, "readiness material escaped its publication pin"


@pytest.mark.parametrize("defect", ["clock", "strategy", "receipt"])
def test_reused_material_never_caches_readiness_authority(conn, published, monkeypatch, defect):
    from sentinel.feed import rolling_go_inputs as inputs
    with feed_inputs.pinned(conn, commit=False) as pub:
        assert inputs.validate_status(conn, pub, now=NOW)[1].ready
        instant = NOW
        if defect == "clock":
            instant += timedelta(days=1)
            monkeypatch.setattr(calendar, "latest_closed_session", lambda now=None: "2026-09-15")
            error, message = inputs.RollingGoRefused, "source-final frontier"
        elif defect == "strategy":
            config, identity = inputs.production_strategy()
            monkeypatch.setattr(inputs, "production_strategy", lambda: (config, dict(identity, changed=True)))
            # The current publication's strategy admission is rechecked before
            # any cached readiness material can be reused.
            error, message = inputs.RollingGoRefused, "^ROLLING_DATA_GENERATION_STRATEGY_ADMISSION_REQUIRED$"
        else:
            conn.execute("SET LOCAL session_replication_role=replica")
            conn.execute("UPDATE sentinel_publication_validation_receipts SET receipt_hmac_sha256=%s", ("0"*64,))
            conn.commit()
            error, message = publication.CorpusIncoherent, "receipt"
        with pytest.raises(error, match=message):
            inputs.validate_status(conn, pub, now=instant)


def test_reused_material_strategy_admission_guard_has_a_falsifier(conn, published, monkeypatch):
    import inspect
    from sentinel.feed import rolling_go_inputs as inputs

    source = inspect.getsource(inputs._assess)
    needle = 'if request["strategy_sha256"] != digest(strategy):'
    assert source.count(needle) == 1
    namespace = {}
    exec(compile(source.replace(needle, 'if False:'), 'missing-fresh-strategy-admission', 'exec'),
         inputs.__dict__, namespace)
    monkeypatch.setattr(inputs, '_assess', namespace['_assess'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_reused_material_never_caches_readiness_authority(conn, published, monkeypatch, 'strategy')


def test_readiness_reuse_refuses_lost_pin(conn, published):
    import psycopg
    from sentinel.feed import rolling_go_inputs as inputs, readiness_scope
    with psycopg.connect(conn.info.dsn) as reader:
        with feed_inputs.pinned(reader, commit=False) as pub:
            assert readiness_scope._current.get().owner is reader
            assert inputs.validate_status(reader, pub, now=NOW)[1].ready
            reader.execute("SELECT pg_advisory_unlock_all()")
            # Snapshot readers also own transaction-level pins. End those,
            # then use a fresh guard connection so it cannot reacquire a pin
            # on behalf of the original backend.
            reader.commit()
            assert not reader.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid())").fetchone()[0]
            assert readiness_scope._current.get().owner is reader
            with psycopg.connect(conn.info.dsn) as guard:
                with pytest.raises(publication.CorpusIncoherent, match="PIN_LOST"):
                    inputs.validate_status(guard, pub, now=NOW)
            with pytest.raises(publication.CorpusIncoherent, match="PIN_LOST"):
                inputs.validate_status(reader, pub, now=NOW)
            with pytest.raises(publication.CorpusIncoherent, match="PIN_LOST"):
                feed_inputs.require_current(reader)


def test_readiness_reuse_refuses_expired_copied_context(conn, published):
    from contextvars import copy_context
    from sentinel.feed import rolling_go_inputs as inputs
    with feed_inputs.pinned(conn, commit=False) as pub:
        assert inputs.validate_status(conn, pub, now=NOW)[1].ready
        inherited = copy_context()
    # Even reacquiring the same SQL lock cannot revive an ended Python scope.
    with feed_inputs.pinned(conn, commit=False):
        with pytest.raises(publication.CorpusIncoherent, match="SCOPE_EXPIRED"):
            inherited.run(inputs.validate_status, conn, pub, now=NOW)


def test_readiness_scope_requires_real_pin_and_isolates_material(conn, published):
    import psycopg
    from sentinel.feed import readiness_scope
    pub = feed_inputs.require_current(conn)
    with psycopg.connect(conn.info.dsn) as reader:
        with pytest.raises(publication.CorpusIncoherent, match="PIN_LOST"):
            with readiness_scope.pinned(reader, pub):
                pytest.fail("unlocked readiness scope")
    calls = []
    def load():
        calls.append(1)
        return {"counts": [1, 2]}
    with feed_inputs.pinned(conn, commit=False) as pub:
        first = readiness_scope.material(conn, pub, load)
        first["counts"].clear()
        assert readiness_scope.material(conn, pub, load) == {"counts": [1, 2]}
        assert len(calls) == 1
        readiness_scope.material(conn, replace(pub, version=pub.version+1), load)
        assert len(calls) == 2


@pytest.mark.parametrize('change', ['update', 'insert', 'delete', 'rewrite', 'key'])
def test_structural_reuse_rechecks_row_versions_and_inputs(conn, published, change):
    import psycopg
    from sentinel import schema, structural_verification as verified
    schema.ensure_schema(conn)
    conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES ('probe','2026-09-14','{}')")
    conn.commit()
    calls = []
    def load():
        calls.append(1)
        return {'validated': [len(calls)]}
    conn.execute('SELECT pg_advisory_lock(%s)', (journal.WRITER_LOCK_KEY,))
    try:
        with feed_inputs.pinned(conn, commit=False) as pub:
            scope = verified.Scope(conn)
            def read(key='a'):
                with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
                    return verified.material(fresh, slot='probe', key=key, load=load)
            read()['validated'].clear()
            assert read() == {'validated': [1]}
            assert len(calls) == 1
            if change == 'update':
                conn.execute("UPDATE sentinel_processed_sessions SET state='{}' WHERE cursor_name='probe'")
            elif change == 'insert':
                conn.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES ('new-lineage','2026-09-14','{}')")
            elif change == 'delete':
                conn.execute("DELETE FROM sentinel_processed_sessions WHERE cursor_name='probe'")
            elif change == 'rewrite':
                conn.commit()
                with psycopg.connect(conn.info.dsn, autocommit=True) as maintenance:
                    maintenance.execute('VACUUM FULL sentinel_processed_sessions')
            conn.commit()
            assert read('b' if change == 'key' else 'a') == {'validated': [2]}
            assert len(calls) == 2
            from sentinel.feed import readiness_scope
            with readiness_scope.pinned(conn, replace(pub, version=pub.version + 1)):
                with pytest.raises(publication.CorpusIncoherent, match='SCOPE_CHANGED'):
                    read()
        with feed_inputs.pinned(conn, commit=False):
            with pytest.raises(publication.CorpusIncoherent, match='SCOPE_CHANGED|SCOPE_EXPIRED'):
                read()
    finally:
        conn.execute('SELECT pg_advisory_unlock(%s)', (journal.WRITER_LOCK_KEY,))
        conn.commit()


def test_structural_reuse_requires_live_writer_and_unchanged_verification(conn, published):
    import psycopg
    from sentinel import schema, structural_verification as verified
    schema.ensure_schema(conn)
    conn.commit()
    with feed_inputs.pinned(conn, commit=False):
        scope = verified.Scope(conn)
        with psycopg.connect(conn.info.dsn) as fresh:
            with pytest.raises(verified.VerificationScopeRefused, match='WRITER_LOCK_LOST'):
                with scope.guard(fresh):
                    pytest.fail('writer-free structural reuse')
        conn.execute('SELECT pg_advisory_lock(%s)', (journal.WRITER_LOCK_KEY,))
        try:
            with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
                def changed():
                    fresh.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES ('raced','2026-09-14','{}')")
                    return {'unchecked': True}
                with pytest.raises(verified.VerificationScopeRefused, match='INPUTS_CHANGED'):
                    verified.material(fresh, slot='probe', key='a', load=changed)
                fresh.rollback()
                assert not scope.values
        finally:
            conn.execute('SELECT pg_advisory_unlock(%s)', (journal.WRITER_LOCK_KEY,))


def test_structural_reuse_is_absent_outside_guard(conn, published):
    from sentinel import structural_verification as verified
    calls = []
    def load():
        calls.append(1)
        return len(calls)
    assert verified.material(conn, slot='probe', key='a', load=load) == 1
    assert verified.material(conn, slot='probe', key='a', load=load) == 2


@pytest.fixture
def gateway(conn, published, monkeypatch, request):
    result = approve(conn)
    selected = getattr(request, "param", "sim")
    broker_name, account = selected if isinstance(selected, tuple) else (selected, "paper-fixture")
    bound = binding.bind(conn, deployment_id="rolling-paper-test", broker=broker_name, broker_account_id=account)
    conn.execute("INSERT INTO sentinel_system_certificates "
                 "(certificate_sha256,manifest_bytes,manifest,allowed_rollout_modes) "
                 "VALUES (%s,'{}'::bytea,'{}'::jsonb,'[\"CONTROLLER\"]'::jsonb)", ("a" * 64,))
    conn.execute("UPDATE sentinel_rollout_state SET mode='CONTROLLER',version=2,certificate_sha256=%s WHERE id=1",
                 ("a" * 64,))
    conn.execute("INSERT INTO sentinel_rollout_events (version,from_mode,to_mode,certificate_sha256,reason) "
                 "VALUES (2,'PINNED_1_00','CONTROLLER',%s,'test certificate fixture')", ("a" * 64,))
    conn.commit()
    broker = SimulatedBroker(account=BrokerAccountIdentity(broker_name, account),
                             equity=Decimal("250000"), cash=Decimal("250000"))
    monkeypatch.setattr(inspection, "require_certified", certification.require_certified_adapter)
    # Offline signed certificate issuance is covered by the existing authority
    # suite. The gateway, reconciliation, sizing, persistence and restart are real.
    for owner in (preparation, execution, recovery, validation):
        monkeypatch.setattr(owner, "require_current_authority", lambda *_a, **_k: SimpleNamespace(
            certificate_sha256="a" * 64, authorization_mode="PAPER_OBSERVATION_ONLY"))
    monkeypatch.setattr(preparation.system_identity, "rehearsal_identity", lambda: {})
    monkeypatch.setattr(preparation, "_guard_broker", lambda **kwargs: kwargs["broker"])
    return result, bound, broker


def prepare(conn, broker, **overrides):
    values = dict(conn=conn, broker=broker, through=DAY, expected_account="paper-fixture",
        dual_shadow_observation_id=OBS, dual_shadow_starting_cash=100000, now_et=NOW, base_url=DEFAULT_BASE_URL)
    values.update(overrides)
    return asyncio.run(paper.prepare_paper_plan(**values))


@pytest.mark.parametrize('gateway', [('alpaca', 'PAEXIT')], indirect=True)
@pytest.mark.parametrize('starting_exposure', ['1.00', '0.55'])
def test_full_exit_recovers_the_eleventh_order_before_buy_cutoff(
        conn, gateway, operational_source, monkeypatch, tmp_path, starting_exposure):
    """Use the real strategy, scheduler and guarded PAPER gateway in private."""
    from datetime import datetime, timezone
    from decimal import ROUND_DOWN
    from fractions import Fraction
    from multiprocessing import get_context
    from multiprocessing.managers import BaseManager
    import os
    import signal
    from time import monotonic, sleep
    import httpx
    from sentinel import backup_runtime_authority
    from sentinel.automation import integrity, model, schedule, store as automation_store
    from sentinel.config import SentinelConfig, build_execution_broker
    from sentinel.execution import alpaca
    from sentinel.execution.commands import Command
    from sentinel.execution.contract import BrokerInstrument, Side
    from sentinel.execution.identity import CommandIdentity
    from sentinel.execution.market_buy_policy import FRACTIONAL_MODE
    from sentinel.execution.numeric import exact_decimal
    from sentinel.execution.states import CommandState
    from tests.sentinel.test_market_buy_policy import MARKET_ENV
    from tests.sentinel.test_rolling_daily import refresh
    from tests.support.alpaca_simulator import AlpacaSimulator

    starting, bound, _ = gateway
    held = {str(episode["security_id"]): episode["ticker"]
            for episode in starting.state.wealth_core["episodes"].values()}
    assert len(held) == 20
    through = refresh(conn, operational_source, monkeypatch, publish=False)
    for row in operational_source["SEP"]:
        if row["date"] == through:
            for field in ("open", "close"):
                row[field] = str((Decimal(row[field]) * Decimal("0.70")).quantize(Decimal("0.01")))
            row["closeunadj"] = str(Decimal(row["close"]) * 2)
            row["volume"] = "3000000"
    for row in operational_source["SFP"]:
        if row["date"] == through and row["ticker"] == "SPY":
            row["closeadj"] = str(Decimal(row["closeadj"]) * Decimal("0.70"))
    published = snapshots.enqueue(conn, strategy_sha256=digest(production_strategy()[1]),
                                  dependencies_sha256=digest("exit rehearsal"))
    conn.commit()
    snapshots.prepare(conn, published)
    shadow = rolling_runtime.advance(conn, through=through, observation_id=OBS, starting_cash=100000)
    assert Decimal(str(shadow.state.last_decision["target_core_exposure"])) == 0, shadow.state.last_decision
    with feed_inputs.pinned(conn, commit=False) as pinned:
        marks, _ = feed_inputs.marks(conn, pinned, session=through, security_ids=tuple(held), tickers=held)
    conn.rollback()

    for key, value in {**MARKET_ENV, "SENTINEL_PAPER_BUY_POLICY": FRACTIONAL_MODE,
            "SENTINEL_LOCAL_PAPER_ACCOUNT_ID": bound.broker_account_id,
            "SENTINEL_REVIEWED_DEPLOYMENT_MODE": "dual",
            "SENTINEL_SHADOW_OBSERVATION_ID": OBS,
            "SENTINEL_SHADOW_STARTING_CASH": "100000"}.items():
        monkeypatch.setenv(key, value)
    # Certificate and independent backup media are fixture inputs. The signed
    # operation checks still use the real build of the production guard.
    signed = validation.require_current_authority
    monkeypatch.setattr(automation_runtime, 'require_current_authority', signed)
    monkeypatch.setattr(backup_runtime_authority, 'require', lambda *args, **kwargs: {'fixture': True})
    monkeypatch.setattr(preparation, '_guard_broker', validation._guard_broker)
    cfg = automation_runtime.config_from_env()
    assert cfg.maximum_execution_lateness_seconds == 540
    timing = schedule.for_decision_session(through, cfg)
    sentinel_cfg = SentinelConfig(database_url=conn.info.dsn, base_url=DEFAULT_BASE_URL,
        alpaca_key='simulation-key', alpaca_secret='simulation-secret', state_dir=tmp_path,
        max_cycles=1, poll_seconds=0)

    class ExitBroker(AlpacaSimulator):
        def _submit(self, body):
            notional = body.get('notional')
            if notional is None:
                return super()._submit(body)
            assert body['side'] == 'buy'
            assert all(order['status'] == 'filled' for order in self.orders.values())
            assert Decimal(notional) < self.cash
            response = super()._submit({**body, 'qty': str(Decimal(notional) / self.prices['BIL'])})
            assert response.status_code == 200, response.text
            return response

        def exchange(self, method, url, headers, content, now):
            self.now = now
            request = httpx.Request(method, url, headers=headers, content=content)
            try:
                response = self.handle(request)
            except httpx.ReadTimeout:
                return None
            if response.status_code == 200 and request.url.path.startswith('/v2/orders'):
                def native(order):
                    return {**order, 'qty': None} if order.get('notional') is not None else order

                payload = response.json()
                response = httpx.Response(200, json=(
                    [native(order) for order in payload] if isinstance(payload, list) else native(payload)))
            return response.status_code, dict(response.headers), response.content

        def fill_working(self, now):
            self.now = now
            for order_id, order in self.orders.items():
                if order['status'] == 'new':
                    if (starting_exposure == '0.55' and order['side'] == 'sell'
                            and not getattr(self, 'split_sale', None)):
                        self.split_sale = order_id
                        self.fill(order_id, quantity='2', price=str(self.prices[order['symbol']] + Decimal('.01')))
                    self.fill(order_id)
                    if order_id == getattr(self, 'split_sale', None):
                        average = Decimal(order['filled_avg_price'])
                        order['filled_avg_price'] = str(average.quantize(Decimal('.000001'), rounding=ROUND_DOWN))

        def evidence(self):
            return self.requests, self.positions

    exposure = Decimal(starting_exposure)
    quantity = Decimal(125) * exposure
    equity_value = sum(Fraction(marks[sid]) * Fraction(quantity) for sid in held)
    bil_mark = marks['SENTINEL:BIL']
    starting_bil = (Decimal(equity_value.numerator) / Decimal(equity_value.denominator)
        * (1 - exposure) / exposure / bil_mark).quantize(Decimal('0.000000001'), rounding=ROUND_DOWN)
    initial_cash = exact_decimal(equity_value + Fraction(bil_mark) * Fraction(starting_bil))
    world = ExitBroker(cash=str(initial_cash))
    world.account_id = bound.broker_account_id
    world.account_overrides['created_at'] = '2026-02-12T00:00:00Z'
    opened, _ = calendar.session_window(through)
    world.now = opened + timedelta(minutes=2)
    conn.execute("UPDATE sentinel_account_binding SET established_at='2026-02-12T00:00:00Z' WHERE id=1")
    conn.commit()
    holdings = [(sid, ticker, quantity) for sid, ticker in held.items()]
    if starting_bil:
        holdings.append(('SENTINEL:BIL', 'BIL', starting_bil))
    for sid, ticker, quantity in holdings:
        if ticker not in world.assets:
            world.add_asset(ticker)
        world.prices[ticker] = marks[sid]
        instrument = BrokerInstrument(sid, ticker, world.assets[ticker]['id'])
        identity = CommandIdentity(bound.identity, 'prior-position-fixture', sid)
        order = world._submit(dict(symbol=ticker, side='buy', qty=str(quantity),
                                   client_order_id=identity.client_key, type='market', time_in_force='day')).json()
        world.fill(order['id'])
        journal.save_command(conn, Command(identity, instrument, Side.BUY, quantity,
            broker_order_id=order['id'], filled_quantity=quantity, filled_average_price=marks[sid],
            state=CommandState.FILLED))
    if 'BIL' not in world.assets:
        world.add_asset('BIL')
    for asset in world.assets.values():
        asset['fractionable'] = True
    assert world.cash == 0
    conn.commit()

    peer = None
    crash_pid = None

    def handle(request):
        if peer is None:
            return world.handle(request)
        result = peer.exchange(request.method, str(request.url), dict(request.headers),
                               request.content, clock())
        if result is None:
            assert crash_pid is not None and os.getppid() == crash_pid
            os.kill(crash_pid, signal.SIGKILL)
            os._exit(73)
        status, headers, content = result
        return httpx.Response(status, headers=headers, content=content)

    class Transport:
        @staticmethod
        def AsyncClient(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False, **kwargs)

    def adapter(connection, session):
        broker = build_execution_broker(sentinel_cfg,
            resolve_security_id=paper.build_security_resolver(connection, session))
        broker._http_provider = lambda: Transport
        broker._clock_provider = lambda: clock()
        return broker

    elapsed_origin = None
    resumed = timedelta(0)

    def clock():
        if elapsed_origin is None:
            return world.now
        at = timing.execute_at + resumed + timedelta(seconds=monotonic() - elapsed_origin)
        world.now = at
        return at

    class ClockType(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, datetime)

    class Clock(datetime, metaclass=ClockType):
        @classmethod
        def now(cls, tz=None):
            return clock().astimezone(tz)

    for owner in (alpaca, execution, recovery):
        monkeypatch.setattr(owner, 'datetime', Clock)
    monkeypatch.setattr(automation_runtime, '_now_utc', clock)
    monkeypatch.setattr(integrity, 'database_now', lambda _conn: clock())
    world.now = datetime.fromisoformat(through).replace(tzinfo=timezone.utc) + timedelta(days=1, hours=4)
    prepared = prepare(conn, adapter(conn, through), through=through, now_et=world.now,
                       expected_account=bound.broker_account_id)
    plan = prepared.plan
    assert plan.target_exposure == 0
    assert set(sid for sid, target in plan.target_basket.items() if target) == {'SENTINEL:BIL'}
    controls = model.ControlBinding(deployment_id=bound.deployment_id, broker=bound.broker,
        broker_account_id=bound.broker_account_id, takeover_epoch=bound.takeover_epoch,
        certificate_sha256='a' * 64, rollout_mode='CONTROLLER', rollout_version=2,
        config_sha256=cfg.fingerprint)
    automation_store.activate(conn, binding=controls, actor='exit-test', reason='private rehearsal')
    automation_store.release_kill(conn, expected_binding=controls, actor='exit-test', reason='private rehearsal')

    def worker(holder):
        runtime = automation_runtime.ProductionAutomation(
            sentinel_config=sentinel_cfg, automation_config=cfg, holder_id=holder)
        monkeypatch.setattr(runtime, '_broker', adapter)
        # Keep the independent authority check in-process with the signed
        # fixture so the spawned observer cannot read any host release state.
        def callback_authority(context, _stopped):
            with runtime.connect() as fresh:
                runtime._validate_control_authority(fresh, context.permit)
        runtime.service.callback_authority = callback_authority
        runtime.service.terminal = None
        return runtime

    before = worker('exit-before-restart')
    permit = automation_store.acquire_lease(conn, holder_id=before.holder_id, lease_seconds=cfg.lease_seconds)
    cycle = automation_store.create_cycle(conn, permit=permit,
        spec=before.service._spec(automation_store.load_control(conn), timing), now=world.now, config=cfg)
    for state in (model.CycleState.REFRESHING_DATA, model.CycleState.PREPARING):
        cycle = automation_store.transition_cycle(conn, permit=permit, cycle_id=cycle.cycle_id, to_state=state)
    cycle = automation_store.transition_cycle(conn, permit=permit, cycle_id=cycle.cycle_id,
        to_state=model.CycleState.PLAN_READY, plan_id=plan.plan_id, data_version=str(plan.data_version),
        publication_fingerprint=plan.publication_fingerprint, plan_fingerprint=plan.fingerprint(),
        state_fingerprint=plan.shadow_snapshot_hash)
    cycle = automation_store.transition_cycle(conn, permit=permit, cycle_id=cycle.cycle_id,
        to_state=model.CycleState.WAITING_OPEN,
        opening_cutoffs=before.service._opening_cutoffs(cycle), next_wake_at=timing.execute_at)

    # Lose the response after the 11th sale has been accepted. The first worker
    # has no chance to record that response or submit any of the remaining legs.
    def lost_response(sim, request, _response):
        assert len([o for o in sim.orders.values() if o['side'] == 'sell']) == 11
        raise httpx.ReadTimeout('accepted sale response lost', request=request)

    world.fault('POST', '/v2/orders', lost_response, occurrence=11, after_effect=True)
    world.prices['BIL'] = Decimal(50)

    async def tick(runtime):
        with runtime.connect() as connection:
            return await runtime.service.tick(connection, now=clock(),
                heartbeat_conn_factory=runtime.connect, clock=clock)

    def run_first_worker():
        nonlocal crash_pid
        crash_pid = os.getpid()
        raise AssertionError(f'opening did not reach the injected restart: {asyncio.run(tick(before))}')

    class ExitManager(BaseManager):
        pass

    ExitManager.register('broker', callable=lambda: world,
                         exposed=('exchange', 'fill_working', 'evidence'))
    processes = get_context('fork')
    with ExitManager(ctx=processes) as manager:
        peer = manager.broker()
        elapsed_origin = monotonic()
        first = processes.Process(target=run_first_worker)
        first.start()
        first.join(timeout=180)
        if first.is_alive():
            first.terminate()
            first.join(timeout=10)
        assert first.exitcode == -signal.SIGKILL
        exited_at = clock()
        commands = journal.load_commands(conn, bound.identity, plan_id=plan.plan_id)
        assert len(commands) == 11
        uncertain, = [command for command in commands if command.state is CommandState.SEND_PENDING]
        lease_remaining = conn.execute(
            'SELECT GREATEST(0,EXTRACT(EPOCH FROM expires_at-clock_timestamp())) '
            'FROM sentinel_automation_lease WHERE id=1').fetchone()[0]
        conn.rollback()
        sleep(float(lease_remaining) + .1)
        resumed += max(timedelta(0), timedelta(seconds=45) - (clock() - exited_at))
        peer.fill_working(clock())

        after = worker('exit-after-restart')
        for _ in range(12):
            result = asyncio.run(tick(after))
            peer.fill_working(clock())
            assert result.cycle is not None, result
            requests, _ = peer.evidence()
            sent = sum(request['method'] == 'POST' for request in requests)
            print(f'exit {starting_exposure} at {(clock() - timing.execute_at).total_seconds():.2f}s '
                  f'{result.cycle.state.value}, {sent} sends, {result.cycle.failure_code}, '
                  f'{result.cycle.failure_detail or result.reason}', flush=True)
            if result.cycle.state is model.CycleState.SUCCEEDED:
                break
            assert not result.cycle.state.terminal, result
            if result.cycle.next_wake_at is not None:
                resumed += max(timedelta(seconds=1), result.cycle.next_wake_at - clock())
        finished_at = clock()
        requests, positions = peer.evidence()

    assert result.cycle.state is model.CycleState.SUCCEEDED, result
    assert finished_at < timing.execution_open_at + timedelta(minutes=10)
    accepted = [request for request in requests if request['method'] == 'POST']
    assert len(accepted) == 21
    assert [request['body']['side'] for request in accepted] == ['sell'] * 20 + ['buy']
    assert len({request['body']['client_order_id'] for request in accepted}) == 21
    assert positions['BIL'] > starting_bil and all(not positions[ticker] for ticker in held.values())
    if starting_exposure == '0.55':
        split, = conn.execute(
            "SELECT c.filled_average_price, sum(f.quantity * f.price), sum(f.quantity) "
            "FROM sentinel_commands c JOIN sentinel_fills f ON f.client_key=c.client_key "
            "WHERE c.plan_id=%s AND c.side='SELL' GROUP BY c.client_key "
            "HAVING count(DISTINCT f.price)=2", (plan.plan_id,)).fetchall()
        reported, gross, quantity = map(Fraction, split)
        assert Fraction(5, 10_000_000) < gross/quantity - reported < Fraction(1, 1_000_000)
    assert any(request['path'].endswith(':by_client_order_id')
               and request['params'].get('client_order_id') == uncertain.client_key
               for request in requests)
    print(f'exit {starting_exposure} opening checks and first 11 sends '
          f'{(exited_at - timing.execute_at).total_seconds():.2f}s, '
          f'completed {(finished_at - timing.execute_at).total_seconds():.2f}s after 9:31')


def test_host_dual_plan_readback_joins_actual_cli_and_read_only_book(
        conn, gateway, monkeypatch, tmp_path):
    """Compose/authority are named fixtures; CLI, plan derivation and SQL are real."""
    import contextlib
    import io
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    from sentinel.cli import paper as cli
    from sentinel.feed import store, runtime_schema
    from sentinel.config import SentinelConfig
    from tests.sentinel.test_deploy_plan_reader import forwarded

    sys.path.insert(0, str(Path(os.environ.get("SENTINEL_REPO_ROOT")
        or Path(__file__).resolve().parents[2]) / "scripts"))
    import sentinel_autonomous_deploy_install_entry as install

    _shadow, bound, broker = gateway
    # The legacy manifest is a named signing fixture, but its retained bytes
    # and references must still pass the unmodified semantic restore reader.
    import hashlib
    certificate_sha = hashlib.sha256(b"{}").hexdigest()
    conn.execute("UPDATE sentinel_system_certificates SET certificate_sha256=%s", (certificate_sha,))
    conn.execute("UPDATE sentinel_rollout_state SET certificate_sha256=%s WHERE id=1", (certificate_sha,))
    conn.execute("UPDATE sentinel_rollout_events SET certificate_sha256=%s WHERE version=2", (certificate_sha,))
    conn.commit()
    monkeypatch.setattr(preparation, "require_current_authority", lambda *_a, **_k:
        SimpleNamespace(certificate_sha256=certificate_sha, authorization_mode="PAPER_OBSERVATION_ONLY"))
    first = prepare(conn, broker)
    before = first.plan.to_dict()
    conn.rollback()
    obj = install.InstallAnytimeDeploy(SimpleNamespace(), SimpleNamespace(env={
        "SENTINEL_SHADOW_OBSERVATION_ENABLED": "1",
        "SENTINEL_SHADOW_OBSERVATION_ID": OBS,
        "SENTINEL_SHADOW_STARTING_CASH": "100000",
    }), tmp_path, SimpleNamespace(mode="dual", source_identity_sha256="a" * 64,
        shadow_configuration_sha256="b" * 64, data_publication_sha256="c" * 64,
        bundle_sha256="d" * 64))
    obj.commit, obj.runtime_digest = "e" * 40, "sha256:" + "f" * 64
    obj.test_digest = "sha256:" + "9" * 64
    obj.base_compose = ["EXPLICIT-OFFLINE-COMPOSE-FIXTURE"]
    real_connect = store.connect
    def read_only_connect(url, **kwargs):
        reader = real_connect(url, **kwargs)
        reader.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        reader.commit()
        return reader
    monkeypatch.setattr(store, "connect", read_only_connect)
    monkeypatch.setattr(store, "require_feed_schema", runtime_schema.require_feed_schema)
    import sentinel.config as config_module
    monkeypatch.setattr(config_module, "build_execution_broker",
                        lambda *a, **k: pytest.fail("inspection constructed a broker"))

    from sentinel import dual_reconciliation
    verified = []
    canonical = dual_reconciliation.verified_plan_intent
    def counted(connection, **kwargs):
        assert connection.execute("SHOW transaction_read_only").fetchone()[0] == "on"
        verified.append(kwargs["plan"].plan_id)
        return canonical(connection, **kwargs)
    monkeypatch.setattr(dual_reconciliation, "verified_plan_intent", counted)
    def run(argv, **kwargs):
        assert argv[-3:] == ["sentinel", "current-paper-plan", "--for-dual-activation"]
        assert "--no-deps" in argv
        values = forwarded(argv)
        output, errors = io.StringIO(), io.StringIO()
        with monkeypatch.context() as patch:
            patch.delenv("SENTINEL_REVIEWED_DEPLOYMENT_MODE", raising=False)
            patch.delenv("SENTINEL_SHADOW_OBSERVATION_ENABLED", raising=False)
            for name, value in values.items():
                patch.setenv(name, value)
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = asyncio.run(cli._current_paper_plan(SentinelConfig(
                    database_url=conn.info.dsn, base_url=DEFAULT_BASE_URL,
                    alpaca_key="", alpaca_secret="", state_dir=tmp_path,
                    max_cycles=1, poll_seconds=0), SimpleNamespace(for_dual_activation=True)))
        assert code == 0, errors.getvalue()
        return subprocess.CompletedProcess(argv, code, output.getvalue(), errors.getvalue())
    obj.runner.run = run
    current = obj._check_prepared_activation_plan({"plan": before}, str(first.plan.decision_session))
    assert verified == [first.plan.plan_id]
    assert current["activation_restore_checked"] is True
    assert current["dual_reconciliation"]["plan_fingerprint"] == first.plan.fingerprint()
    assert current["database_authorities_match"] is True
    assert current["plan"]["plan_id"] == first.plan.plan_id
    assert journal.latest_plan(conn).to_dict() == before
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions WHERE cursor_name='catchup'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sentinel_commands").fetchone()[0] == 0
    conn.rollback()

    # Join the accepted rolling plan to the next durable control/restore
    # boundary. Signing is the same explicit authority fixture as gateway;
    # actual CLI mutation and physical PostgreSQL semantics remain exercised.
    from sentinel.cli import automation as control_cli
    from sentinel.automation import store as control_store
    from tests.sentinel.test_activation_completion_integration import checkpoint_restore
    monkeypatch.setattr(store, "connect", real_connect)
    monkeypatch.setattr(control_cli, "require_authorized_runtime", lambda *_: None)
    monkeypatch.setattr(control_cli, "_automation_authority", lambda c, cfg, ac:
        (binding.require(c), load_rollout_state(c), SimpleNamespace(certificate_sha256=certificate_sha)))
    args = SimpleNamespace(confirm_enable_unattended_alpaca_paper_automation=True,
        confirm_old_writer_fenced=True, confirm_paper_account=bound.broker_account_id,
        confirm_deployment_id=bound.deployment_id, confirm_certificate_sha256=certificate_sha,
        actor="isolated-rolling-completion", reason="explicit offline authority fixture")
    with contextlib.redirect_stdout(io.StringIO()):
        assert control_cli._activate_paper_automation.__wrapped__(SentinelConfig(
            database_url=conn.info.dsn, base_url=DEFAULT_BASE_URL,
            alpaca_key="", alpaca_secret="", state_dir=tmp_path,
            max_cycles=1, poll_seconds=0), args) == 0
    control = control_store.load_control(conn)
    assert control.enabled and control.kill_switch_engaged
    restored = checkpoint_restore(conn, tmp_path, physical=True)
    assert restored["rolling"]["state_present"] is True
    assert restored["rolling"]["attested"] is True
    assert restored["rolling"]["session"] == DAY
    assert journal.latest_plan(conn).to_dict() == before
    assert conn.execute("SELECT COUNT(*) FROM sentinel_commands").fetchone()[0] == 0


@pytest.mark.parametrize("gateway", ["alpaca"], indirect=True)
@pytest.mark.parametrize('initial_recovery', [False, True])
def test_production_alpaca_dual_preparation_uses_current_book_without_fill_history(
        conn, gateway, monkeypatch, initial_recovery):
    from pathlib import Path
    from sentinel.config import SentinelConfig, build_execution_broker
    from tests.sentinel.test_issue_183_alpaca_hardening import Httpx, Response

    _shadow, bound, _simulator = gateway
    cfg = SentinelConfig(
        alpaca_key="fixture", alpaca_secret="fixture", base_url=DEFAULT_BASE_URL,
        state_dir=Path("/fixture"), max_cycles=1, poll_seconds=0)
    broker = build_execution_broker(
        cfg, resolve_security_id=paper.build_security_resolver(conn, DAY))
    assets = {"/v2/assets/" + meta.ticker.replace('-', '.'): Response({
        "id": "native-" + sid, "symbol": meta.ticker.replace('-', '.'),
        "status": "active", "tradable": True,
    }) for sid, meta in feed_inputs.metadata(conn).items()}
    http = Httpx(routes={**assets, "/v2/account": Response({
        "id": "11111111-1111-4111-8111-111111111111", "account_number": "paper-fixture",
        "created_at": "2026-02-12T00:00:00Z",
        "equity": "250000", "cash": "250000", "buying_power": "250000",
        "multiplier": "1", "status": "ACTIVE", "trading_blocked": False,
        "account_blocked": False, "trade_suspended_by_user": False,
    }), "/v2beta1/events/activities": Response(text="")})
    broker._http_provider = lambda: http
    # The native cash reader now enforces the binding's lower time boundary.
    # This historical fixture's account and binding must both predate NOW.
    conn.execute("UPDATE sentinel_account_binding SET established_at='2026-02-12T00:00:00Z' WHERE id=1")
    conn.commit()
    # Restore the actual shared constructor: the general strategy fixture
    # substitutes it to keep unrelated economic tests independent of guards.
    monkeypatch.setattr(preparation, "_guard_broker", validation._guard_broker)
    for name in ("strict_checkpoint", "strict_floor", "strict_advance"):
        from sentinel.execution import alpaca
        monkeypatch.setattr(alpaca, name, lambda *_a, **_k:
                            pytest.fail("current book borrowed historical recovery authority"))
    options = {}
    original_binding = binding.require(conn)
    original_shadow = conn.execute("SELECT cursor_name,state FROM sentinel_processed_sessions WHERE cursor_name LIKE 'shadow-%%' OR cursor_name LIKE 'rolling-%%' ORDER BY cursor_name").fetchall()
    conn.rollback()
    if initial_recovery:
        conn.execute('CREATE TABLE IF NOT EXISTS sentinel_backup_recovery_markers(marker TEXT PRIMARY KEY,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        conn.execute("INSERT INTO sentinel_backup_recovery_markers(marker) VALUES('initial-paper-fixture')")
        conn.commit()
        sid = conn.execute('SELECT (pg_control_system()).system_identifier::text').fetchone()[0]
        conn.rollback()
        options['initial_paper_recovery'] = dict(system_identifier=sid, actor='owner', reason='explicit retained-key initial paper repair',
            same_host_confirmed=True, retain_current_paper_credentials=True)
    result = prepare(conn, broker, **options)
    assert result.plan == journal.latest_plan(conn)
    assert result.plan.broker == "alpaca"
    assert result.reconciliation.runtime_state.value == "RUNNING"
    assert result.reconciliation.observation.is_complete
    assert not result.reconciliation.observation.fill_history_complete
    assert result.reconciliation.observation.terminal_recovery_through is None
    assert not broker.capabilities.recent_fill_history
    assert http.calls and all(call[0] == "GET" for call in http.calls)
    assert any("activities" in call[1] for call in http.calls)
    from sentinel.execution import broker_cash
    baseline = broker_cash.load_plan_baseline(conn, plan_id=result.plan.plan_id)
    assert baseline.activity_identity_authoritative
    assert not baseline.close_cash_finality_authoritative
    assert not journal.load_commands(conn, bound.identity)
    assert binding.require(conn) == original_binding
    assert conn.execute("SELECT cursor_name,state FROM sentinel_processed_sessions WHERE cursor_name LIKE 'shadow-%%' OR cursor_name LIKE 'rolling-%%' ORDER BY cursor_name").fetchall() == original_shadow
    if initial_recovery:
        from sentinel.execution.initial_paper_recovery import CURSOR
        assert conn.execute('SELECT state FROM sentinel_processed_sessions WHERE cursor_name=%s', (CURSOR,)).fetchone()[0]['receipt']['credential_policy'] == 'RETAINED_CURRENT_PAPER'
    # Same-session restart keeps the exact durable plan and the same scope.
    assert prepare(conn, broker, **options).plan == result.plan


@pytest.mark.parametrize('restart', [False, True])
def test_preparation_cannot_report_ready_when_native_identity_is_malformed(
        conn, gateway, monkeypatch, restart):
    from sentinel.core.decision import DEFENSIVE_SECURITY_ID
    from sentinel.execution.alpaca import MalformedBrokerPayload
    from sentinel.execution.commands import Command
    from sentinel.execution.contract import BrokerInstrument, Side
    from sentinel.execution.identity import CommandIdentity
    from sentinel.execution.states import CommandState

    _shadow, bound, broker = gateway
    # Preparation must prove a potential reduction even though a new BUY's
    # tradeability is checked by the opening execution pass.
    holding = BrokerInstrument(DEFENSIVE_SECURITY_ID, inspection.DEFENSIVE_SYMBOL)
    shares = Decimal(100)
    identity = CommandIdentity(bound.identity, 'prior-defensive-holding', holding.security_id)
    journal.save_command(conn, Command(identity,
        holding, Side.BUY, shares, state=CommandState.FILLED,
        broker_order_id='prior-defensive-order', filled_quantity=shares,
        filled_average_price=Decimal(51)))
    broker.seed_position(holding, str(shares))
    first = prepare(conn, broker) if restart else None
    calls = []
    async def refuse(**values):
        calls.append(values)
        raise MalformedBrokerPayload('unmapped native share-class symbol')
    monkeypatch.setattr(broker, 'resolve_instrument', refuse)
    with pytest.raises(paper.PaperActivationRefused, match='invalid broker instrument identity'):
        prepare(conn, broker)
    assert calls == [{'security_id': holding.security_id, 'symbol': holding.symbol}]
    prior, = journal.load_commands(conn, bound.identity)
    assert prior.identity == identity and prior.state is CommandState.FILLED
    assert journal.latest_plan(conn) == (first.plan if first else None)


def test_preparation_gate_falsifier_detects_removed_preflight(conn, gateway, monkeypatch):
    async def absent(*a, **k):
        return {}
    monkeypatch.setattr(preparation, '_instrument_map', absent)
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'):
        test_preparation_cannot_report_ready_when_native_identity_is_malformed(
            conn, gateway, monkeypatch, False)


def test_fresh_dual_guard_reuses_only_its_verified_state_digest(conn, gateway, monkeypatch):
    import psycopg
    from sentinel.core.session import SessionState
    from sentinel.execution.guarded import AutomationExecutionGrant, BrokerOperation
    from sentinel.structural_verification import Scope

    _shadow, bound, broker = gateway
    plan = prepare(conn, broker).plan
    opened, _ = calendar.session_window(plan.effective_session)
    grant = AutomationExecutionGrant('EXECUTE', 'digest-fixture', 1, 'test', 1,
        'paper-fixture', bound.takeover_epoch, 'CONTROLLER', 2, 'a' * 64)
    monkeypatch.setattr(validation, '_validate_automation_grant', lambda *_: (
        None, SimpleNamespace(plan_id=plan.plan_id,
                              plan_fingerprint=plan.fingerprint(),
                              decision_session=plan.decision_session)))
    original = validation._assert_plan_authorities
    checked = []

    def one_digest(*args, **kwargs):
        assert kwargs['verified_state_sha256'] == plan.shadow_snapshot_hash
        checked.append(kwargs['verified_state_sha256'])
        # The sizing proof has already hashed this exact state. The rest of
        # the same guard must not traverse the large book again.
        with monkeypatch.context() as patch:
            patch.setattr(SessionState, 'state_hash', property(
                lambda self: pytest.fail('duplicate state hash in broker guard')))
            return original(*args, **kwargs)

    monkeypatch.setattr(validation, '_assert_plan_authorities', one_digest)
    with journal.writer_lock(conn), feed_inputs.pinned(conn, commit=False):
        scope = Scope(conn)
        with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
            validation._validate_broker_grant(
                fresh, grant, BrokerOperation.OBSERVE, None,
                now_provider=lambda: opened + timedelta(seconds=60),
                strategy_provider=lambda: production_strategy()[1],
                dual_shadow_observation_id=OBS,
                dual_shadow_starting_cash=100000)
        # A corrupt sizing digest cannot turn the optimization into an
        # authorization bypass, even when all other inputs remain unchanged.
        with monkeypatch.context() as patch:
            patch.setattr(validation, '_assert_plan_authorities', original)
            rederive = dual_plan_authority._rederive_guard_plan
            corrupted = []
            def corrupt(*args, **kwargs):
                intent, proof = rederive(*args, **kwargs)
                corrupted.append(proof['state_sha256'])
                return intent, {**proof, 'state_sha256': '0' * 64}
            patch.setattr(dual_plan_authority, '_rederive_guard_plan', corrupt)
            with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
                with pytest.raises(validation.PaperActivationRefused,
                                   match='state fingerprint is stale'):
                    validation._validate_broker_grant(
                        fresh, grant, BrokerOperation.OBSERVE, None,
                        now_provider=lambda: opened + timedelta(seconds=60),
                        strategy_provider=lambda: production_strategy()[1],
                        dual_shadow_observation_id=OBS,
                        dual_shadow_starting_cash=100000)
            assert corrupted == [plan.shadow_snapshot_hash]
    assert checked == [plan.shadow_snapshot_hash]


@pytest.mark.parametrize('changed', ['sizing', 'origin'])
def test_structural_reuse_preserves_real_shadow_and_sizing_refusals(conn, gateway, monkeypatch, changed):
    import psycopg
    from sentinel import structural_verification as verified
    _, bound, broker = gateway
    plan = prepare(conn, broker).plan
    rollout = load_rollout_state(conn)
    calls = dict(checkpoint=0, sizing=0, origin=0)
    closure = rolling_runtime._load_closure
    origin = rolling_runtime.origin.read
    sizing = dual_plan_authority._rederive_plan
    class HistoricalInput(dict):
        def __deepcopy__(self, memo):
            pytest.fail('read-only status copied unused historical input after verification')
    def load_closure(*a, **k):
        calls['checkpoint'] += 1
        values = closure(*a, **k)
        checkpoint = values[0].model_copy(update={
            'input_value': HistoricalInput(values[0].input_value)})
        return checkpoint, *values[1:]
    def rederive(*a, **k):
        calls['sizing'] += 1
        return sizing(*a, **k)
    def read_origin(*a, **k):
        calls['origin'] += 1
        return origin(*a, **k)
    monkeypatch.setattr(rolling_runtime, '_load_closure', load_closure)
    monkeypatch.setattr(rolling_runtime.origin, 'read', read_origin)
    monkeypatch.setattr(dual_plan_authority, '_rederive_plan', rederive)
    conn.execute('SELECT pg_advisory_lock(%s)', (journal.WRITER_LOCK_KEY,))
    try:
        with feed_inputs.pinned(conn, commit=False):
            scope = verified.Scope(conn)
            def proof():
                with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
                    shadow = rolling_runtime.status(fresh, observation_id=OBS, starting_cash=100000)
                    return dual_plan_authority.rederive_plan(fresh, plan=plan,
                        binding=bound, rollout_state=rollout, expected_shadow_result=shadow)
            assert proof() == proof()
            # The first closure includes both retained-admission binding hooks
            # plus its ordinary origin load. Repeated guards reuse all three.
            assert calls == dict(checkpoint=1, sizing=1, origin=3)
            with psycopg.connect(conn.info.dsn) as fresh, scope.guard(fresh):
                with pytest.raises(dual_plan_authority.DualPlanAuthorityRefused,
                                   match='current verified shadow'):
                    dual_plan_authority.rederive_plan(fresh, plan=plan, binding=bound,
                        rollout_state=rollout, expected_shadow_result=SimpleNamespace())
            assert calls == dict(checkpoint=1, sizing=2, origin=3)
            if changed == 'origin':
                conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{hmac_sha256}','\"tampered\"') WHERE cursor_name=%s",
                             (rolling_runtime.origin.CURSOR,))
                conn.commit()
                with pytest.raises(rolling_runtime.origin.RollingColdStartRefused,
                                   match='CHECKPOINT_AUTHENTICATION_FAILED'):
                    proof()
                assert calls == dict(checkpoint=2, sizing=2, origin=4)
                return
            conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{account_snapshot,cash}','\"0\"') WHERE cursor_name=%s",
                         (dual_plan_authority._cursor(plan.plan_id),))
            conn.commit()
            with pytest.raises(dual_plan_authority.DualPlanAuthorityRefused):
                proof()
            assert calls == dict(checkpoint=2, sizing=3, origin=6)
    finally:
        conn.execute('SELECT pg_advisory_unlock(%s)', (journal.WRITER_LOCK_KEY,))
        conn.commit()


@pytest.mark.parametrize("opening_capability", [False, True])
@pytest.mark.parametrize("gateway", ["alpaca"], indirect=True)
def test_real_paper_preparation_and_restart_reuse_only_verified_rolling_shadow(
        conn, gateway, operational_source, monkeypatch, opening_capability):
    shadow, bound, broker = gateway
    monkeypatch.setattr(preparation, "_fresh_warmed_state", lambda *_a, **_k: pytest.fail("second strategy book"))
    monkeypatch.setattr(preparation.catchup, "resume_state", lambda *_: pytest.fail("legacy strategy read"))
    first = prepare(conn, broker)
    assert first.sessions_replayed == first.warmup_sessions == 0
    assert first.state_fingerprint == shadow.state.state_hash
    assert first.plan.account_nav == Decimal("250000")
    # Formation has already opened the Core positions. The live cash account
    # acquires their scaled basket; it must not manufacture new Core entries.
    assert shadow.state.wealth_core['episodes'] and not shadow.state.pending
    assert not shadow.state.ledger['receivables']
    assert first.plan.opening_intents == ()
    shares = {e['security_id']: Fraction(str(e['current_shares']))
              for e in shadow.state.wealth_core['episodes'].values()}
    snapshot = snapshots._bound(conn, feed_inputs.require_current(conn))
    marks = {str(sid): Fraction(str(price)) for sid, price in conn.execute(
        'SELECT security_id,close_unadjusted FROM sentinel_snapshot_bars '
        'WHERE candidate_id=%s AND session=%s', (snapshot['candidate_id'], DAY))}
    core_nav = Fraction(str(shadow.state.wealth_core['cash'])) + sum(
        (quantity * marks[sid] for sid, quantity in shares.items()), Fraction(0))
    oracle = {sid: Decimal((quantity * Fraction(250000) * Fraction(first.plan.target_exposure) / core_nav) // 1)
              for sid, quantity in shares.items()}
    assert oracle and all(quantity > 0 for quantity in oracle.values())
    assert {sid: first.plan.target_basket[sid] for sid in shares} == oracle
    proof = dual_plan_authority.rederive_plan(conn, plan=first.plan, binding=bound,
        rollout_state=load_rollout_state(conn), expected_shadow_result=shadow)
    assert proof["verdict"] == "MATCH"
    conn.rollback()
    assert prepare(conn, broker).plan.to_dict() == first.plan.to_dict()
    assert paper.current_paper_plan(conn, dual_shadow_observation_id=OBS,
                                   dual_shadow_starting_cash=100000)["plan"]["plan_id"] == first.plan.plan_id
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions WHERE cursor_name='catchup'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sentinel_commands").fetchone()[0] == 0

    # Certificate-free simulation retains real mature-basket sizing and durable
    # retry identity. Dollar-entry opening-price guards are tested in tests/v5;
    # neither a held Core position nor a broker capability invents a new entry.
    from sentinel.execution.guarded import AutomationExecutionGrant
    monkeypatch.setattr(execution, "_guard_broker", lambda **kwargs: kwargs["broker"])
    grant = AutomationExecutionGrant("EXECUTE", "rolling-test-cycle", 1, "test", 1,
        "paper-fixture", bound.takeover_epoch, "CONTROLLER", 2, "a" * 64)
    monkeypatch.setattr(execution, "_validate_automation_grant", lambda *_: (None, SimpleNamespace(
        plan_id=first.plan.plan_id, plan_fingerprint=first.plan.fingerprint())))
    opened, _ = calendar.session_window(first.plan.effective_session)
    opening_reads = []

    async def opening_prices(*, session, instruments):
        opening_reads.append(dict(instruments))
        pytest.fail('mature held basket requested dollar-entry opening evidence')

    broker.capabilities = replace(broker.capabilities,
                                  regular_session_open_prices=opening_capability)
    monkeypatch.setattr(broker, "opening_prices", opening_prices)
    monkeypatch.setattr(universe, "load_resolver",
                        lambda *_a, **_k: pytest.fail("legacy opening identity read"))

    def execute(seconds):
        return asyncio.run(paper.execute_automated_paper_plan(
            conn=conn, broker=broker, base_url=DEFAULT_BASE_URL,
            grant=grant, automation_config_sha256="b" * 64,
            today=opened + timedelta(seconds=seconds),
            dual_shadow_observation_id=OBS, dual_shadow_starting_cash=100000))

    result = execute(60)
    assert result.session.submitted
    projection = target_reprojection.load_projection(conn, plan_id=first.plan.plan_id)
    assert projection.opening_sizing is None
    assert opening_reads == []
    assert {command.security_id: command.quantity for command in result.session.submitted} == {
        sid: quantity for sid, quantity in projection.target_basket.items() if quantity > 0}
    for command in result.session.submitted:
        broker.fill(command.client_key)
    from sentinel import dual_reconciliation, structural_verification
    # Match production's outer automation pin.  The gateway nests its own pin
    # and returns an in-process scope; completion reacquires the writer on the
    # same connection after the gateway has released its first writer scope.
    with feed_inputs.pinned(conn, commit=False):
        retry = execute(90)
        assert isinstance(retry.structural_scope, structural_verification.Scope)
        with journal.writer_lock(conn):
            with retry.structural_scope.resume(conn):
                _shadow_result, completion = dual_reconciliation.verified_plan_intent(
                    conn, plan=retry.plan, observation_id=OBS,
                    starting_cash=100000, binding=bound,
                    rollout_state=load_rollout_state(conn))
                assert completion['verdict'] == 'MATCH'
    assert retry.session.submitted == ()
    assert target_reprojection.load_projection(conn, plan_id=first.plan.plan_id) == projection
    assert opening_reads == []
    assert len(journal.load_commands(conn, bound.identity, plan_id=first.plan.plan_id)) == len(result.session.submitted)
    assert paper.current_paper_plan(conn, dual_shadow_observation_id=OBS,
        dual_shadow_starting_cash=100000)["plan"]["plan_id"] == first.plan.plan_id

    # Forward paper preparation does not need a certified historical close.
    # Continue through real publication, shadow transition and reconciliation.
    from tests.sentinel.test_rolling_daily import refresh
    # Durable succeeded-cycle evidence exercises the legacy finalization
    # branch too; merely preparing a second plan would not reach that gate.
    _, decision_close = calendar.session_window(DAY)
    _, execution_close = calendar.session_window(first.plan.effective_session)
    conn.execute("INSERT INTO sentinel_automation_cycles (cycle_id,state,decision_session,"
        "effective_session,deployment_id,broker,broker_account_id,takeover_epoch,"
        "control_generation,certificate_sha256,rollout_mode,rollout_version,config_sha256,"
        "decision_close_at,prepare_at,execution_open_at,execute_at,execution_close_at,plan_id) "
        "VALUES ('rolling-test-cycle','SUCCEEDED',%s,%s,'rolling-paper-test','alpaca',"
        "'paper-fixture',%s,1,%s,'CONTROLLER',2,%s,%s,%s,%s,%s,%s,%s)",
        (DAY, first.plan.effective_session, bound.takeover_epoch, "a" * 64, "b" * 64,
         decision_close, NOW, opened, opened + timedelta(seconds=60), execution_close, first.plan.plan_id))
    conn.commit()
    broker.capabilities = replace(broker.capabilities, account_close_valuation=False,
                                  recent_fill_history=False)
    monkeypatch.setattr(preparation, "_finalize_due_succeeded_cycle_or_refuse",
                        lambda *a, **k: pytest.fail("historical certification blocked forward paper"))
    refresh(conn, operational_source, monkeypatch)
    next_day = "2026-09-15"
    advanced = rolling_runtime.advance(conn, through=next_day, observation_id=OBS, starting_cash=100000)
    next_plan = prepare(conn, broker, through=next_day, now_et=NOW + timedelta(days=1))
    assert next_plan.plan.plan_id != first.plan.plan_id
    assert next_plan.state_fingerprint == advanced.state.state_hash
    assert prepare(conn, broker, through=next_day, now_et=NOW + timedelta(days=1)).plan == next_plan.plan
    assert len(journal.load_commands(conn, bound.identity, plan_id=first.plan.plan_id)) == len(result.session.submitted)
    assert conn.execute("SELECT COUNT(*) FROM sentinel_fills").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sentinel_processed_sessions "
                        "WHERE cursor_name LIKE 'paper-entitlement-gap:v1:%'").fetchone()[0] == 1
    broker.cash -= Decimal(10)
    with pytest.raises(paper.PaperActivationRefused, match="cash.*not explained"):
        prepare(conn, broker, through=next_day, now_et=NOW + timedelta(days=1))


def test_rolling_preparation_refuses_non_shadow_mode_before_broker_read(conn, gateway, monkeypatch):
    _, _, broker = gateway
    monkeypatch.setattr(broker, "observe", lambda: pytest.fail("unapproved broker read"))
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="REQUIRES_VERIFIED_SHADOW"):
        prepare(conn, broker, dual_shadow_observation_id=None, dual_shadow_starting_cash=None)


def test_candidate_only_shadow_cannot_become_a_paper_plan(conn, gateway, monkeypatch):
    _, _, broker = gateway
    conn.execute("DELETE FROM sentinel_processed_sessions WHERE cursor_name LIKE 'shadow-rolling-runtime:%'")
    conn.commit()
    monkeypatch.setattr(broker, "observe", lambda: pytest.fail("candidate reached broker"))
    with pytest.raises(paper.PaperActivationRefused, match="ATTESTATION_REQUIRED"):
        prepare(conn, broker)
    assert journal.latest_plan(conn) is None


def test_automation_refresh_consumes_current_shadow_without_acquisition(conn, published, monkeypatch):
    from sentinel.feed import store

    approve(conn)
    conn.rollback()
    dsn = conn.info.dsn
    runtime = object.__new__(automation_runtime.ProductionAutomation)
    runtime._dual_run_enabled = True
    # This shared fixture publishes retained historical market data.
    # Explicitly select its research mode instead of bypassing constructor state.
    runtime._operational_source_only = False
    runtime._shadow_observation_id, runtime._shadow_starting_cash = OBS, 100000
    runtime.connect = lambda: store.connect(dsn)
    runtime._assert_cycle_authority = lambda *_a, **_k: (SimpleNamespace(decision_session=date.fromisoformat(DAY)), None)
    monkeypatch.setattr(automation_runtime.ingest, "daily", lambda *_a, **_k: pytest.fail("paper acquisition"))
    monkeypatch.setattr(rolling_runtime, "advance", lambda *_a, **_k: pytest.fail("paper advanced shadow"))
    result = asyncio.run(runtime.refresh(SimpleNamespace()))
    assert result.already_published and result.diagnostic["scope"] == "ROLLING_VERIFIED_SHADOW"
    # Authenticate the real bound manifest at the deployed boundary, even
    # though this historical publication uses the same rolling schema.
    runtime._operational_source_only = True
    with pytest.raises(NonRetryableCallbackRefused,
                       match="OPERATIONAL_ALPACA_OPENFIGI_SOURCE_REQUIRED"):
        asyncio.run(runtime.refresh(SimpleNamespace()))
    runtime._operational_source_only = False
    runtime._fenced_data_next_wake = None
    runtime._fenced_data_poll_seconds = 300
    runtime.automation_config = SimpleNamespace(alert_max_attempts=3)
    monkeypatch.setattr(automation_runtime.schedule, "for_clock",
        lambda *_: SimpleNamespace(decision_session=date.fromisoformat(DAY)))
    assert asyncio.run(runtime._fenced_data_wake(conn)) is not None


def test_coherence_authenticates_current_snapshot_once_and_still_detects_gaps(monkeypatch):
    pub = SimpleNamespace(evidence={"rolling_snapshot": {}}, version=1)
    calls = []
    monkeypatch.setattr(snapshots, "_current", lambda conn: pub)
    monkeypatch.setattr(snapshots, "_bound", lambda conn, current: calls.append(current))
    monkeypatch.setattr(feed_inputs.publication, "chain_gaps", lambda conn: [])
    feed_inputs.coherent(object())
    assert calls == [pub]
    monkeypatch.setattr(feed_inputs.publication, "chain_gaps", lambda conn: [1])
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="CHAIN_GAP"):
        feed_inputs.coherent(object())
    assert calls == [pub, pub]


def test_fresh_broker_guard_rechecks_snapshot_receipt_after_read(conn, gateway):
    import psycopg
    from sentinel.execution.authority_gate import build_fresh_execution_guard
    from sentinel.execution.guarded import PaperPreparationGrant, BrokerOperation
    seen = []
    def certificate(conn, **kwargs):
        seen.append(kwargs["current_publication_version"])
        return SimpleNamespace(certificate_sha256="a" * 64)
    guard = build_fresh_execution_guard(connection_factory=lambda: psycopg.connect(conn.info.dsn),
        paper_base_url=DEFAULT_BASE_URL, runtime_identity=lambda: {},
        strategy_identity=lambda: production_strategy()[1], authority_check=certificate,
        validate_grant=lambda fresh, grant, operation, result: validation._validate_broker_grant(
            fresh, grant, operation, result, now_provider=lambda: NOW,
            strategy_provider=lambda: production_strategy()[1]))
    grant = PaperPreparationGrant("paper-fixture", date.fromisoformat(DAY))
    asyncio.run(guard.before_read(grant, BrokerOperation.OBSERVE))
    assert seen == [1]
    conn.execute("SET LOCAL session_replication_role=replica")
    conn.execute("UPDATE sentinel_publication_validation_receipts SET receipt_hmac_sha256=%s", ("0" * 64,))
    conn.commit()
    with pytest.raises(publication.CorpusIncoherent):
        asyncio.run(guard.after_read(grant, BrokerOperation.OBSERVE, None))


def test_snapshot_dividend_inputs_reuse_entitlement_domains(conn, operational_source, monkeypatch):
    from sentinel.trial import _expected_effective_equity_dividends, _expected_defensive_dividends
    data = operational_source
    data["ACTIONS"].extend([dict(ticker=ticker, date=DAY, action="dividend", name="fixture",
        value="1", contraticker=None, contraname=None) for ticker in ("AAA", "BIL")])
    _, strategy = production_strategy()
    job = snapshots.enqueue(conn, strategy_sha256=digest(strategy), dependencies_sha256=digest("cash fixture"))
    conn.commit()
    snapshots.prepare(conn, job)
    source = SnapshotCashInputs(conn, feed_inputs.require_current(conn))
    assert source.days(date.fromisoformat(DAY), date.fromisoformat(DAY)) == [DAY]
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match="DIVIDEND_HISTORY_UNAVAILABLE"):
        source.days(source.refs.manifest.window.start - timedelta(days=1), date.fromisoformat(DAY))
    expected = _expected_effective_equity_dividends(conn, date.fromisoformat(DAY), {"1": Decimal(10)}, [], source=source)
    assert expected[0]["per_share"] == "2.0" and Decimal(expected[0]["amount"]) == Decimal(20)
    bil = _expected_defensive_dividends(conn, date.fromisoformat(DAY), {"SENTINEL:BIL": Decimal(10)}, [], source=source)
    assert Decimal(bil[0]["amount"]) == Decimal(10)
    # Publications without retained action coverage use the bounded snapshot
    # fallback. The retained-history refusal above must not mask its own guard.
    from sentinel.feed import action_history
    with monkeypatch.context() as patch:
        patch.setattr(action_history, "coverage", lambda *args, **kwargs: None)
        assert source.days(date.fromisoformat(DAY), date.fromisoformat(DAY)) == [DAY]
        with pytest.raises(feed_inputs.ExecutionInputsRefused, match="DIVIDEND_HISTORY_UNAVAILABLE"):
            source.days(source.refs.manifest.window.start - timedelta(days=1), date.fromisoformat(DAY))
        with pytest.raises(feed_inputs.ExecutionInputsRefused, match="DIVIDEND_HISTORY_UNAVAILABLE"):
            source.days(date.fromisoformat(DAY), date.fromisoformat(DAY) + timedelta(days=1))


def test_snapshot_actions_preserve_scalar_and_material_reconciliation_policy(conn, operational_source):
    data = operational_source
    for row in data["SEP"]:
        if row["ticker"] == "AAA" and row["date"] == DAY:
            row["closeunadj"] = "50"
    for row in data["SFP"]:
        if row["ticker"] == "BIL" and row["date"] == DAY:
            row["closeunadj"] = "25.5"
    data["ACTIONS"].extend([dict(ticker=ticker, date=DAY, action=action, name="fixture",
        value=value, contraticker=None, contraname=None) for ticker, action, value in
        (("AAA", "split", "2"), ("BIL", "split", "2"), ("BBB", "reorganization", None))])
    _, strategy = production_strategy()
    job = snapshots.enqueue(conn, strategy_sha256=digest(strategy), dependencies_sha256=digest("action fixture"))
    conn.commit()
    snapshots.prepare(conn, job)
    lookup = feed_actions.action_lookup(conn, start=date(2026, 9, 11), end=date(2026, 9, 14))
    assert lookup("1") == Decimal(2)
    assert lookup("SENTINEL:BIL") == Decimal(2)
    assert len(lookup.scalar_evidence_for(["1", "SENTINEL:BIL"])) == 2
    assert len(lookup.material_events_for(security_ids=["2"], symbols=["BBB"])) == 1
    assert lookup("1", since=date(2026, 9, 14)) == Decimal(1)


@pytest.mark.parametrize("defect", ["delisted", "competing", "successor"])
def test_next_open_identity_never_extends_a_delisted_or_reused_symbol(conn, operational_source, defect):
    data = operational_source
    if defect == "delisted":
        data["TICKERS"][0]["isdelisted"] = "Y"
    else:
        data["TICKERS"].append({**data["TICKERS"][0],
            "permaticker": "999" if defect == "competing" else "1",
            "ticker": "AAA" if defect == "competing" else "NEW",
            "firstpricedate": "2026-09-15", "lastpricedate": "2026-09-15"})
    _, strategy = production_strategy()
    job = snapshots.enqueue(conn, strategy_sha256=digest(strategy), dependencies_sha256=digest("identity fixture"))
    conn.commit()
    snapshots.prepare(conn, job)
    resolve = paper.build_security_resolver(conn, "2026-09-15")
    assert resolve("AAA", DAY) == "1"
    assert resolve("AAA") is None
    opening = feed_inputs.opening_resolver(conn, session="2026-09-15")
    assert opening.ticker_for_security("1", "2026-09-15") == (
        "NEW" if defect == "successor" else None)
