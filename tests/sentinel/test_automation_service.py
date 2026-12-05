from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import time
from types import SimpleNamespace

import pytest

from sentinel import opening_stage_log, schema
from sentinel.automation import outbox, schedule, store
from sentinel.automation import integrity as automation_integrity
from sentinel.automation import service as service_module
from sentinel.automation.model import (
    AutomationConfig,
    AutomationRefused,
    ControlBinding,
    CycleState,
    DataIntegrityFailure,
    MissingAutomationState,
    NativeFeePostingWait,
    NonRetryableCallbackRefused,
    StaleLeaderRefused,
    TickAction,
    TransientInfrastructureFailure,
)
from sentinel.automation.service import AutomationService
from sentinel.automation.health import read_health
from sentinel.feed import store as feed_store
from tests.support.postgres import _EphemeralPostgres


UTC = timezone.utc
# The historical publication boundary is fixed at 23:45 America/New_York, not the
# former close+delay schedule.  These service tests start just after that exact
# source-finality wake while still remaining before Thursday's open.
AFTER_WEDNESDAY_CLOSE = datetime(2026, 8, 13, 3, 46, tzinfo=UTC)
THURSDAY_BEFORE_OPEN = datetime(2026, 8, 13, 13, 29, tzinfo=UTC)
THURSDAY_AFTER_OPEN = datetime(2026, 8, 13, 13, 31, tzinfo=UTC)
THURSDAY_AFTER_CLOSE = datetime(2026, 8, 14, 3, 46, tzinfo=UTC)
FRIDAY_AFTER_OPEN = datetime(2026, 8, 14, 13, 31, tzinfo=UTC)


@pytest.fixture(scope="module")
def pg():
    try:
        server = _EphemeralPostgres()
        server.start()
    except Exception as exc:                                  # noqa: BLE001
        pytest.skip(f"ephemeral Postgres unavailable: {exc}")
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def conn(pg):
    connection = feed_store.connect(pg.sync_dsn)
    with connection.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
        for (table,) in cur.fetchall():
            cur.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
    connection.commit()
    schema.ensure_schema(connection)
    yield connection
    connection.close()


def config() -> AutomationConfig:
    # This module drives deterministic 2026 historical clocks through run().
    # Clock-skew enforcement itself is covered separately by the #201 tests.
    return AutomationConfig(
        # Retained identity field; fixed 23:45 ET policy is authoritative.
        publication_delay_seconds=0,
        execution_delay_seconds=60,
        maximum_clock_skew_seconds=1_000_000,
        lease_seconds=30,
        heartbeat_seconds=5,
        retry_base_seconds=5,
        retry_max_seconds=30,
    )


def binding(cfg: AutomationConfig) -> ControlBinding:
    return ControlBinding(
        deployment_id="sentinel-a",
        broker="alpaca-paper",
        broker_account_id="paper-account-1",
        takeover_epoch=1,
        certificate_sha256="d" * 64,
        rollout_mode="PINNED_1_00",
        rollout_version=1,
        config_sha256=cfg.fingerprint,
    )


def enable(conn, cfg: AutomationConfig) -> None:
    expected = binding(cfg)
    store.activate(
        conn, binding=expected, actor="operator", reason="test activation")
    store.release_kill(
        conn, expected_binding=expected, actor="operator",
        reason="test unattended authority")


def prepare_result(context):
    return {
        "plan_id": f"plan-{context.cycle.decision_session}",
        "data_version": f"publication-{context.cycle.decision_session}",
        "publication_fingerprint": "p" * 64,
        "state_fingerprint": "s" * 64,
        "plan_fingerprint": "f" * 64,
    }


def execution_success(context):
    return {
        "disposition": "SUCCEEDED",
        "last_clean_reconciliation_id":
            f"reconciliation-{context.cycle.effective_session}",
    }


def refresh_result(context):
    return {
        "already_published": False,
        "data_version": f"publication-{context.cycle.decision_session}",
        "publication_fingerprint": "p" * 64,
    }


def recovery_success(context):
    return execution_success(context)


def service_for(cfg, *, holder="worker-a", refresh=refresh_result,
                prepare=prepare_result, recover=recovery_success,
                execute=execution_success):
    return AutomationService(
        config=cfg, holder_id=holder, refresh=refresh, prepare=prepare,
        recover=recover, execute=execute)


@pytest.mark.asyncio
@pytest.mark.parametrize('broker', ['alpaca', 'alpaca-live'])
@pytest.mark.parametrize('replacement', [False, True])
async def test_idle_wait_reuses_only_unchanged_cycle_and_never_delays_execution(conn, monkeypatch, broker, replacement):
    from sentinel import operational_ddl_epoch

    cfg = config()
    tomorrow = datetime.now(UTC) + timedelta(days=7)
    obligation = schedule.for_clock(tomorrow, cfg)
    now = obligation.prepare_at + timedelta(seconds=1)
    expected = binding(cfg).model_copy(update={'broker': broker})
    store.activate(conn, binding=expected, actor='operator', reason='test activation')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='test authority')
    runtime = service_for(cfg)
    original = None
    if replacement:
        permit = store.acquire_lease(conn, holder_id=runtime.holder_id, lease_seconds=cfg.lease_seconds)
        original_spec = runtime._spec(store.load_control(conn), obligation)
        original = store.create_cycle(conn, permit=permit, spec=original_spec, now=now)
        store.engage_kill(conn, actor='operator', reason='cutover')
        store.deactivate(conn, actor='operator', reason='cutover')
        store.activate(conn, binding=expected, actor='operator', reason='new generation')
        store.release_kill(conn, expected_binding=expected, actor='operator', reason='release')
        permit = store.acquire_lease(conn, holder_id=runtime.holder_id, lease_seconds=cfg.lease_seconds)
        store.adopt_cycle(conn, permit=permit, cycle_id=original.cycle_id,
                         to_state=CycleState.SUPERSEDED, failure_code='CONTROL_GENERATION_SUPERSEDED')
    operational_ddl_epoch.install(conn)
    conn.commit()
    try:
        for _ in range(4):
            first = await runtime.tick(conn, now=now)
        assert first.cycle.state is CycleState.WAITING_OPEN
        calls = []
        validate = automation_integrity.validate_cycle_lineage

        def traced(conn, cycle, **kwargs):
            if not kwargs:
                calls.append(cycle.cycle_id)
            return validate(conn, cycle, **kwargs)

        monkeypatch.setattr(automation_integrity, 'validate_cycle_lineage', traced)

        async def poll(at=now):
            return await runtime.tick(conn, now=at, _idle_pulse=(
                first.permit, first.cycle.execute_at, time.monotonic()))

        assert (await poll()).cycle == first.cycle
        assert calls == [first.cycle.cycle_id]
        calls.clear()
        assert (await poll()).cycle == first.cycle
        assert calls == [], 'warm idle tick replayed the full event history'
        if original is not None:
            for table in ('sentinel_automation_cycles', 'sentinel_automation_cycle_events'):
                conn.execute(f'UPDATE {table} SET cycle_id=cycle_id WHERE cycle_id=%s', (original.cycle_id,))
                conn.commit()
                assert (await poll()).cycle == first.cycle
                assert calls == [first.cycle.cycle_id], f'ignored predecessor version change in {table}'
                calls.clear()
                assert (await poll()).cycle == first.cycle and not calls
        conn.execute('CREATE TABLE parked_witness_ddl (id integer)')
        conn.commit()
        assert (await poll()).cycle == first.cycle
        assert calls == [first.cycle.cycle_id], 'changed DDL reused a parked result'
        calls.clear()
        with monkeypatch.context() as missing:
            missing.setattr(store, 'idle_cycle_witness', lambda *_: None)
            for _ in range(2):
                assert (await poll()).cycle == first.cycle
        assert calls == [first.cycle.cycle_id] * 2, 'a missing witness reused a parked result'
        terminal = (await poll(first.cycle.execute_at)).cycle
        assert terminal.state is CycleState.SUCCEEDED
        calls.clear()
        async def poll_terminal():
            return await runtime.tick(conn, now=first.cycle.execute_at, _idle_pulse=(
                first.permit, first.cycle.execution_close_at, time.monotonic()))
        assert (await poll_terminal()).cycle == terminal and calls == [terminal.cycle_id]
        calls.clear()
        assert (await poll_terminal()).cycle == terminal and not calls
        if original is not None:
            conn.execute("DELETE FROM sentinel_automation_cycle_events WHERE cycle_id=%s AND to_state='SUPERSEDED'",
                         (original.cycle_id,))
            conn.commit()
            with pytest.raises(AutomationRefused, match="row state disagrees"):
                await poll_terminal()
    finally:
        conn.rollback()
        conn.execute('DROP EVENT TRIGGER IF EXISTS sentinel_operational_evidence_ddl_changed')
        conn.execute('DROP TABLE sentinel_operational_ddl_epoch')
        conn.execute('DROP FUNCTION sentinel_operational_evidence_ddl_changed()')
        conn.execute('DROP FUNCTION sentinel_operational_ddl_epoch_guard()')
        conn.commit()


@pytest.mark.asyncio
async def test_paper_debug_window_wait_does_not_use_idle_reuse(conn, monkeypatch):
    from sentinel.automation.model import PaperDebugWindow

    cfg = config()
    obligation = schedule.for_clock(datetime.now(UTC) + timedelta(days=7), cfg)
    start = obligation.execution_open_at + timedelta(minutes=5)
    window = PaperDebugWindow(effective_session=obligation.effective_session,
        not_before=start, not_after=start + timedelta(minutes=10))
    cfg = cfg.model_copy(update={'paper_debug_window': window})
    expected = binding(cfg).model_copy(update={'broker': 'alpaca'})
    store.activate(conn, binding=expected, actor='operator', reason='test activation')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='test authority')
    service = service_for(cfg)
    now = obligation.prepare_at + timedelta(seconds=1)
    for _ in range(4):
        waiting = await service.tick(conn, now=now)
    assert waiting.cycle.state is CycleState.WAITING_OPEN
    assert waiting.cycle.execute_at == start

    def unexpected_witness(*_):
        pytest.fail('an explicit PAPER debug window must use the ordinary tick')

    monkeypatch.setattr(store, 'idle_cycle_witness', unexpected_witness)
    result = await service.tick(conn, now=now, _idle_pulse=(waiting.permit, start, time.monotonic()))
    assert (result.action, result.cycle) == (TickAction.WAITING, waiting.cycle)


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining_work", ["sell", "buy", "closed"])
@pytest.mark.parametrize("broker", ["alpaca", "alpaca-live"])
@pytest.mark.parametrize("first_wake_late", [False, True])
async def test_late_transport_continues_only_with_same_session_sell_recovery(
        conn, remaining_work, broker, first_wake_late):
    from sentinel.automation_runtime import _grant

    cfg = config()
    expected = binding(cfg).model_copy(update={"broker": broker})
    store.activate(conn, binding=expected, actor="operator", reason="test activation")
    store.release_kill(conn, expected_binding=expected, actor="operator", reason="test authority")
    grants = []

    def execute(context):
        grants.append(_grant(context, "EXECUTE"))
        if not first_wake_late and len(grants) == 1:
            return {"disposition": "RECONCILE", "failure_code": "COMMANDS_IN_FLIGHT"}
        return execution_success(context)

    def recover(context):
        if context.cycle.plan_id is None:
            return recovery_success(context)
        return {
            "disposition": "READY_TO_EXECUTE",
            "last_clean_reconciliation_id": "fresh-book",
            "transport_reconciliation_id": "fresh-book",
            "reduction_only_continuation": remaining_work != "buy",
            "diagnostic": {"reduction_only_reconciliation_id": "untrusted-placeholder"},
        }

    svc = service_for(cfg, execute=execute, recover=recover)
    for _ in range(3):
        ready = await svc.tick(conn, now=THURSDAY_BEFORE_OPEN)
    if not first_wake_late:
        active = await svc.tick(conn, now=THURSDAY_AFTER_OPEN)
        assert active.cycle.state is CycleState.RECONCILING
        assert grants[0].reduction_only_reconciliation_id is None
    now = (ready.cycle.execution_close_at if remaining_work == "closed" else
           ready.cycle.execute_at + timedelta(seconds=cfg.maximum_execution_lateness_seconds + 1))
    recovered = await svc.tick(conn, now=now)
    if remaining_work == "sell":
        assert recovered.cycle.state is CycleState.RETRY_WAIT
        assert recovered.cycle.diagnostic["reduction_only_reconciliation_id"] == "fresh-book"
        done = await svc.tick(conn, now=now)
        assert done.cycle.state is CycleState.SUCCEEDED
        assert grants[-1].reduction_only_reconciliation_id == "fresh-book"
        assert recovered.cycle.plan_fingerprint == ready.cycle.plan_fingerprint
    else:
        assert recovered.cycle.state is CycleState.SUPERSEDED
        assert len(grants) == (0 if first_wake_late else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("convergence", ["before-cutoff", "after-cutoff", "absent"])
async def test_native_fee_at_execution_restarts_via_read_only_recovery(conn, convergence):
    cfg = config()
    enable(conn, cfg)
    calls = []
    sent = []

    def execute(_context):
        calls.append("execute")
        raise NativeFeePostingWait("provider still reports pre-fee cash")

    first = service_for(cfg, execute=execute)
    for _ in range(3):
        ready = await first.tick(conn, now=THURSDAY_BEFORE_OPEN)
    pending = await first.tick(conn, now=THURSDAY_AFTER_OPEN)
    cutoff = ready.cycle.execute_at + timedelta(seconds=cfg.maximum_execution_lateness_seconds)
    assert calls == ["execute"] and sent == []
    assert pending.cycle.state is CycleState.RETRY_WAIT
    assert pending.cycle.diagnostic["retry_phase"] == "RECOVER"
    assert pending.cycle.diagnostic["native_fee_posting_deadline_at"] == cutoff.isoformat()
    assert pending.cycle.next_wake_at < cutoff
    alert = outbox.enqueue_cycle_transition_alert(conn, cycle_id=pending.cycle.cycle_id,
                                                  state=CycleState.RETRY_WAIT.value)
    assert alert.severity == "WARN"

    with conn.cursor() as cur:
        cur.execute("UPDATE sentinel_automation_lease SET expires_at=clock_timestamp()-INTERVAL '1 second'")
    conn.commit()

    def recover(context):
        calls.append("recover")
        if convergence == "absent" or (convergence == "after-cutoff" and calls.count("recover") == 1):
            raise NativeFeePostingWait("provider still reports pre-fee cash")
        return {**recovery_success(context), "disposition": "READY_TO_EXECUTE"}

    def send(context):
        calls.append("execute")
        sent.append(context.cycle.plan_id)
        return execution_success(context)

    replacement = service_for(cfg, holder="worker-b", recover=recover, execute=send)
    resumed = await replacement.tick(conn, now=pending.cycle.next_wake_at)
    assert resumed.permit.fence_token > pending.permit.fence_token
    assert calls == ["execute", "recover"] and sent == []
    assert resumed.cycle.cycle_id == pending.cycle.cycle_id
    assert resumed.cycle.plan_id == pending.cycle.plan_id
    if convergence == "before-cutoff":
        assert resumed.cycle.diagnostic["retry_phase"] == "EXECUTE"
        done = await replacement.tick(conn, now=resumed.cycle.next_wake_at)
        assert done.cycle.state is CycleState.SUCCEEDED
        assert calls == ["execute", "recover", "execute"] and sent == [pending.cycle.plan_id]
    else:
        assert resumed.cycle.diagnostic["retry_phase"] == "RECOVER"
        assert resumed.cycle.diagnostic["phase_attempt_count"] == 2
        assert resumed.cycle.diagnostic["native_fee_posting_deadline_at"] == cutoff.isoformat()
        assert outbox.enqueue_cycle_transition_alert(conn, cycle_id=resumed.cycle.cycle_id,
            state=CycleState.RETRY_WAIT.value).idempotency_key == alert.idempotency_key
        missed = await replacement.tick(conn, now=cutoff + timedelta(seconds=1))
        if convergence == "absent":
            assert missed.cycle.state is CycleState.RETRY_WAIT
            assert missed.cycle.next_wake_at > cutoff + timedelta(seconds=1)
            assert missed.cycle.diagnostic["retry_phase"] == "RECOVER"
            assert missed.cycle.diagnostic["native_fee_posting_deadline_at"] == cutoff.isoformat()
            still_waiting = await replacement.tick(conn, now=cutoff + timedelta(seconds=1))
            assert still_waiting.action is TickAction.WAITING
        else:
            assert missed.cycle.state is CycleState.SUPERSEDED
            assert missed.cycle.next_wake_at is None
        assert sent == []
        assert calls == ["execute", "recover", "recover"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["PREFLIGHT_RECOVER", "PREPARE"])
async def test_native_fee_preparation_retries_its_original_phase_before_open(conn, phase):
    cfg = config()
    enable(conn, cfg)
    attempts = []

    def wait_once(context):
        attempts.append(context.cycle.state)
        if len(attempts) == 1:
            raise NativeFeePostingWait("provider still reports pre-fee cash")
        return recovery_success(context) if phase == "PREFLIGHT_RECOVER" else prepare_result(context)

    service = (service_for(cfg, recover=wait_once) if phase == "PREFLIGHT_RECOVER"
               else service_for(cfg, prepare=wait_once))
    if phase == "PREPARE":
        for _ in range(2):
            await service.tick(conn, now=THURSDAY_BEFORE_OPEN)
    pending = await service.tick(conn, now=THURSDAY_BEFORE_OPEN)
    assert pending.cycle.state is CycleState.RETRY_WAIT
    assert pending.cycle.diagnostic["retry_phase"] == phase
    assert pending.cycle.diagnostic["native_fee_posting_deadline_at"] == pending.cycle.execution_open_at.isoformat()
    resumed = await service.tick(conn, now=pending.cycle.next_wake_at)
    if phase == "PREFLIGHT_RECOVER":
        assert attempts == [CycleState.DISCOVERED, CycleState.RETRY_WAIT]
        assert resumed.cycle.state is CycleState.REFRESHING_DATA
    else:
        assert attempts == [CycleState.PREPARING, CycleState.PREPARING]
        assert resumed.cycle.state is CycleState.PLAN_READY


@pytest.mark.asyncio
@pytest.mark.parametrize("callback_crosses_open", [False, True])
async def test_native_fee_preparation_uses_read_only_recovery_at_open(conn, callback_crosses_open):
    cfg = config()
    enable(conn, cfg)
    calls = []
    clock_now = THURSDAY_BEFORE_OPEN

    def prepare(context):
        nonlocal clock_now
        calls.append("prepare")
        if callback_crosses_open:
            clock_now = context.cycle.execution_open_at
        raise NativeFeePostingWait("provider still reports pre-fee cash")

    service = service_for(cfg, prepare=prepare,
        recover=lambda context: calls.append("recover") or recovery_success(context))
    for _ in range(3):
        pending = await service.tick(conn, now=THURSDAY_BEFORE_OPEN, clock=lambda: clock_now)
    assert pending.cycle.state is CycleState.RETRY_WAIT
    opened = pending.cycle.execution_open_at
    if callback_crosses_open:
        assert pending.cycle.diagnostic["retry_phase"] == "PREFLIGHT_RECOVER"
        assert pending.cycle.next_wake_at > opened
        assert (await service.tick(conn, now=opened)).action is TickAction.WAITING
        assert calls == ["recover", "prepare"]
    else:
        assert pending.cycle.diagnostic["retry_phase"] == "PREPARE"
    resumed = await service.tick(conn, now=max(opened, pending.cycle.next_wake_at))
    assert resumed.cycle.state is CycleState.SUPERSEDED
    assert calls == ["recover", "prepare", "recover"]


@pytest.fixture
def frozen_clock_sample(monkeypatch):
    sample = AutomationService._assert_clock_skew
    real_time = service_module.time

    def read(self, *, now, conn_factory, clock=None):
        with monkeypatch.context() as sampling:
            sampling.setattr(service_module, 'time', SimpleNamespace(
                monotonic=lambda: 0.0, sleep=real_time.sleep))
            sampling.setattr(automation_integrity, 'database_now', lambda _conn: now)
            return sample(
                self, now=now, conn_factory=conn_factory,
                clock=(lambda: now) if clock is not None else None)

    monkeypatch.setattr(AutomationService, '_assert_clock_skew', read)


@pytest.mark.asyncio
async def test_early_recovery_persists_future_wake_and_executes_once_on_time(conn):
    cfg=config()
    enable(conn,cfg)
    executed=[]
    def recover(context):
        result=recovery_success(context)
        if context.cycle.plan_id:
            result={**result,'disposition':'READY_TO_EXECUTE'}
        return result
    def execute(context):
        executed.append(context.cycle.plan_id)
        return execution_success(context)
    service=service_for(cfg,recover=recover,execute=execute)
    for _ in range(3):
        prepared=await service.tick(conn,now=THURSDAY_BEFORE_OPEN)
    assert prepared.cycle.state is CycleState.PLAN_READY
    # Model an already-durable interrupted execution obligation. Recovery is
    # read-only and may complete before the immutable execution wake.
    for state in (CycleState.WAITING_OPEN,CycleState.EXECUTING,CycleState.RECONCILING):
        cycle=store.transition_cycle(conn,permit=prepared.permit,
            cycle_id=prepared.cycle.cycle_id,to_state=state)
    recovered=await service.tick(conn,now=THURSDAY_BEFORE_OPEN)
    assert recovered.cycle.state is CycleState.RETRY_WAIT
    assert recovered.cycle.next_wake_at==cycle.execute_at
    waiting=await service.tick(conn,now=THURSDAY_BEFORE_OPEN)
    assert waiting.action is TickAction.WAITING and not executed
    completed=await service.tick(conn,now=THURSDAY_AFTER_OPEN)
    assert completed.cycle.state is CycleState.SUCCEEDED
    await service.tick(conn,now=THURSDAY_AFTER_OPEN)
    assert executed==[prepared.cycle.plan_id]


@pytest.mark.asyncio
async def test_idle_ticks_keep_same_live_lease_during_financial_writer_wait(conn, pg):
    import asyncio
    from sentinel.execution.journal import WRITER_LOCK_KEY
    cfg = config().model_copy(update={'lease_seconds': 3, 'heartbeat_seconds': 1})
    enable(conn, cfg)
    calls = []
    service = service_for(cfg, refresh=lambda context: calls.append('refresh'),
                          prepare=lambda context: calls.append('prepare'),
                          execute=lambda context: calls.append('execute'))
    original = store.acquire_lease(conn, holder_id=service.holder_id, lease_seconds=3)
    writer = feed_store.connect(pg.sync_dsn)
    try:
        writer.execute('SELECT pg_advisory_lock(%s)', (WRITER_LOCK_KEY,))
        writer.commit()
        for _ in range(8):
            await asyncio.sleep(.5)
            result = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
            assert result.action is TickAction.WAITING
            assert result.permit.fence_token == original.fence_token
            assert 'writer' in result.reason
            assert store.require_leader(conn, original).expires_at > original.expires_at
        assert not calls
        assert conn.execute('SELECT count(*) FROM sentinel_automation_cycles').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM sentinel_commands').fetchone()[0] == 0
        conn.rollback()
    finally:
        writer.execute('SELECT pg_advisory_unlock(%s)', (WRITER_LOCK_KEY,))
        writer.commit()
        writer.close()


@pytest.mark.parametrize("loss", ["expired", "replaced", "killed"])
@pytest.mark.asyncio
async def test_real_idle_poll_fence_loss_never_crashes_or_uses_old_token(
        conn, pg, monkeypatch, loss):
    from sentinel.automation_runtime import ProductionAutomation
    cfg = config()
    enable(conn, cfg)
    old = store.acquire_lease(conn, holder_id="worker-a", lease_seconds=30)
    runtime = object.__new__(ProductionAutomation)
    runtime.holder_id = "worker-a"
    runtime.automation_config = cfg
    runtime._idle_attestation = None
    verified = []
    observers = []

    def authority_check(connection, permit):
        # Lose the token after control_wake reads it, using a separate actual
        # transaction. No certificate or broker is manufactured by this test.
        if not verified:
            other = feed_store.connect(pg.sync_dsn)
            try:
                if loss == "killed":
                    store.engage_kill(other, actor="test", reason="fence race")
                else:
                    other.execute("UPDATE sentinel_automation_lease SET expires_at=clock_timestamp()-INTERVAL '1 second' WHERE id=1")
                    other.commit()
                    if loss == "replaced":
                        store.acquire_lease(other, holder_id="worker-b", lease_seconds=30)
            finally:
                other.close()
        verified.append(permit)
        store.require_leader(connection, permit)
        return store.load_control(connection), None

    def start_observer(control, permit, observed_at):
        observers.append((control, permit, observed_at))
        return SimpleNamespace(finished=SimpleNamespace(is_set=lambda: False))

    monkeypatch.setattr(runtime, "_idle_current_facts", authority_check)
    monkeypatch.setattr(runtime, "_start_idle_authority_observer", start_observer)
    monkeypatch.setattr(runtime, "_assert_cycle_authority", lambda *_a, **_kw: pytest.fail("no cycle expected"))
    monkeypatch.setattr(runtime, "_broker", lambda *_a, **_kw: pytest.fail("idle broker reached"))
    monkeypatch.setattr(runtime, "notify", lambda *_a, **_kw: pytest.fail("stale poll must not notify"))
    assert await runtime.control_wake(conn) is None
    assert verified == [old]
    with pytest.raises(StaleLeaderRefused):
        store.require_leader(conn, old)
    assert conn.execute("SELECT COUNT(*) FROM sentinel_commands").fetchone()[0] == 0
    conn.rollback()
    if loss == "expired":
        fresh = store.acquire_lease(conn, holder_id="worker-a", lease_seconds=30)
        assert fresh.fence_token > old.fence_token
        assert await runtime.control_wake(conn) is not None
        assert verified == [old, fresh]
        assert len(observers) == 1
        assert observers[0][1] == fresh
    else:
        assert await runtime.control_wake(conn) is None
        assert verified == [old]
        assert observers == []


@pytest.mark.asyncio
async def test_disabled_and_killed_ticks_make_zero_callback_calls(conn) -> None:
    calls = []
    cfg = config()
    service = AutomationService(
        config=cfg, holder_id="worker-a", refresh=lambda context: calls.append("refresh"),
        prepare=lambda context: calls.append("prepare"),
        recover=lambda context: calls.append("recover"),
        execute=lambda context: calls.append("execute"))

    disabled = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert disabled.action is TickAction.INERT

    store.activate(
        conn, binding=binding(cfg), actor="operator", reason="remain killed")
    killed = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert killed.action is TickAction.INERT
    assert calls == []
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM sentinel_automation_cycles")
        assert cur.fetchone()[0] == 0


@pytest.mark.asyncio
async def test_changed_runtime_config_durably_kills_and_cannot_silently_resume(
        conn) -> None:
    activated = config()
    enable(conn, activated)
    first = store.acquire_lease(
        conn, holder_id="original-worker", lease_seconds=30)
    store.record_authority_verdict(
        conn, verdict="PASS", detail="current certificate verified",
        holder_id=first.holder_id, fence_token=first.fence_token,
        control_generation=first.control_generation)
    changed = activated.model_copy(update={"retry_base_seconds": 6})
    calls = []
    mismatched = AutomationService(
        config=changed, holder_id="replacement-worker",
        refresh=lambda context: calls.append("refresh"),
        prepare=lambda context: calls.append("prepare"),
        recover=lambda context: calls.append("recover"),
        execute=lambda context: calls.append("execute"))

    result = await mismatched.tick(conn, now=AFTER_WEDNESDAY_CLOSE)

    assert result.action is TickAction.BLOCKED
    control = store.load_control(conn)
    assert control.generation == first.control_generation + 1
    assert control.enabled and control.kill_switch_engaged
    assert control.authority_verdict is None
    assert calls == []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT holder_id,expires_at FROM sentinel_automation_lease"
            " WHERE id=1")
        assert cur.fetchone() == (None, None)

    restored = service_for(activated, holder="restored-worker")
    still_killed = await restored.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert still_killed.action is TickAction.INERT
    assert "kill" in still_killed.reason


def test_dashboard_history_reads_only_details_needed_by_the_steps(pg):
    from psycopg.types.json import Jsonb
    from sentinel.panel import sources

    schedule = {"opening_cutoffs": {"buys": "example"}, "next_wake_at": "example"}
    interruption = {"failure_code": "INTERRUPTED", "diagnostic": {"submitted": 1}}
    evidence = {"diagnostic": {"cash_correction_classifications": ["x" * 10000]}}
    edges = [("PLAN_READY", "WAITING_OPEN", schedule),
             ("EXECUTING", "RECONCILING", interruption),
             ("RECONCILING", "RETRY_WAIT", evidence)]
    with feed_store.connect(pg.sync_dsn) as reader:
        reader.execute("CREATE TEMP TABLE sentinel_automation_cycle_events "
                       "(seq serial, cycle_id text, from_state text, to_state text, detail jsonb, at timestamptz)")
        for source, target, detail in edges:
            reader.execute("INSERT INTO sentinel_automation_cycle_events "
                           "(cycle_id,from_state,to_state,detail,at) VALUES ('one',%s,%s,%s,now())",
                           (source, target, Jsonb(detail)))
        events = sources._automation_cycle_events(reader, "one")
        assert [(e["from_state"], e["to_state"]) for e in events] == [(s, t) for s, t, _ in edges]
        assert [e["detail"] for e in events] == [schedule, interruption, {}]


@pytest.mark.asyncio
@pytest.mark.parametrize("prepare_evidence", [{}, {"clean_observation_id": 587}])
async def test_prepare_restart_and_execution_use_durable_boundaries(conn, caplog, prepare_evidence) -> None:
    cfg = config()
    enable(conn, cfg)
    prepared_calls = []
    executed_calls = []

    def prepare(context):
        prepared_calls.append(context.cycle.cycle_id)
        return {**prepare_result(context), **prepare_evidence}

    def execute(context):
        executed_calls.append(context.cycle.plan_id)
        return execution_success(context)

    first_process = service_for(cfg, prepare=prepare, execute=execute)
    recovered = await first_process.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert recovered.action is TickAction.RECOVERED
    refreshed = await first_process.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert refreshed.action is TickAction.REFRESHED
    prepared = await first_process.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert prepared.action is TickAction.PREPARED
    assert prepared.cycle.state is CycleState.PLAN_READY

    restarted = service_for(cfg, prepare=prepare, execute=execute)
    waiting = await restarted.tick(conn, now=THURSDAY_BEFORE_OPEN)
    assert waiting.action is TickAction.WAITING
    assert waiting.cycle.state is CycleState.WAITING_OPEN
    expected_anchor = ("587" if prepare_evidence else recovered.cycle.last_clean_reconciliation_id)
    assert waiting.cycle.last_clean_reconciliation_id == expected_anchor
    assert prepared_calls == [prepared.cycle.cycle_id]
    assert executed_calls == []
    from sentinel.panel import model, sources
    cycle = sources._latest_automation_cycle(conn)
    events = sources._automation_cycle_events(conn, cycle["cycle_id"])
    schedule = model.opening_schedule(cycle, events)
    assert schedule.new_order_cutoff == cycle["execute_at"] + timedelta(
        seconds=cfg.maximum_execution_lateness_seconds)
    assert schedule.buy_cutoff == min(schedule.new_order_cutoff,
                                     cycle["execution_open_at"] + timedelta(minutes=10))
    assert schedule.recovery_deadline == cycle["execution_close_at"]

    with caplog.at_level(logging.INFO, logger=opening_stage_log.LOGGER_NAME):
        completed = await restarted.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert completed.action is TickAction.EXECUTED
    assert completed.cycle.state is CycleState.SUCCEEDED
    assert executed_calls == [prepared.cycle.plan_id]
    assert ('stage=terminal_transition_and_commit path=EXECUTE returned=True '
            'elapsed_ms=') in caplog.text

    second_restart = await restarted.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert second_restart.cycle.state is CycleState.SUCCEEDED
    assert executed_calls == [prepared.cycle.plan_id]


@pytest.mark.asyncio
async def test_crash_after_preparing_commit_replays_canonical_prepare(conn) -> None:
    cfg = config()
    enable(conn, cfg)

    def crash_after_entry(context):
        assert context.cycle.state is CycleState.PREPARING
        raise SystemExit("simulated process death")

    crashing = service_for(cfg, prepare=crash_after_entry)
    recovered = await crashing.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert recovered.action is TickAction.RECOVERED
    refreshed = await crashing.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert refreshed.action is TickAction.REFRESHED
    with pytest.raises(SystemExit, match="simulated process death"):
        await crashing.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    durable = store.latest_cycle(conn)
    assert durable is not None
    assert durable.state is CycleState.PREPARING

    calls = []

    def recover(context):
        calls.append(context.cycle.cycle_id)
        return prepare_result(context)

    restarted = service_for(cfg, prepare=recover)
    result = await restarted.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert result.cycle.state is CycleState.PLAN_READY
    assert calls == [durable.cycle_id]


@pytest.mark.asyncio
async def test_refresh_crash_restart_recognizes_existing_publication(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []

    def die_after_publication(context):
        calls.append("published")
        raise SystemExit("crash after atomic publication")

    crashing = service_for(cfg, refresh=die_after_publication)
    recovered = await crashing.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert recovered.action is TickAction.RECOVERED
    with pytest.raises(SystemExit):
        await crashing.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    durable = store.latest_cycle(conn)
    assert durable is not None
    assert durable.state is CycleState.REFRESHING_DATA

    def recognize(context):
        calls.append("recognized")
        return {
            "already_published": True,
            "data_version": "publication-2026-08-12",
            "publication_fingerprint": "p" * 64,
        }

    restarted = service_for(cfg, refresh=recognize)
    refreshed = await restarted.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert refreshed.action is TickAction.REFRESHED
    assert refreshed.cycle.state is CycleState.PREPARING
    assert refreshed.cycle.diagnostic["already_published"] is True
    assert calls == ["published", "recognized"]


@pytest.mark.asyncio
async def test_old_unresolved_execution_recovers_before_new_refresh(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    order = []

    base = service_for(
        cfg,
        refresh=lambda context: (
            order.append("old-refresh") or refresh_result(context)),
        prepare=lambda context: (
            order.append("old-prepare") or prepare_result(context)),
        execute=lambda context: {
            "disposition": "RECONCILE",
            "failure_code": "UNKNOWN_SUBMIT",
            "failure_detail": "submit outcome unknown",
        })
    await base.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await base.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await base.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await base.tick(conn, now=THURSDAY_BEFORE_OPEN)
    executing = await base.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert executing.cycle.state is CycleState.RECONCILING

    def recover(context):
        order.append("recover")
        return {
            "disposition": "SUCCEEDED",
            "last_clean_reconciliation_id": "clean-old-cycle",
        }

    def newest_refresh(context):
        order.append("new-refresh")
        return refresh_result(context)

    replacement = service_for(
        cfg, recover=recover, refresh=newest_refresh)
    recovered = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert recovered.cycle.state is CycleState.SUCCEEDED
    assert order[-1] == "recover"

    preflight = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert preflight.action is TickAction.RECOVERED
    refreshed = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert refreshed.action is TickAction.REFRESHED
    assert order[-1] == "new-refresh"


@pytest.mark.asyncio
async def test_unresolved_journal_preflight_blocks_publication(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []

    def incomplete(context):
        calls.append("recover")
        return {
            "disposition": "RECONCILE",
            "failure_code": "OPEN_COMMANDS",
            "failure_detail": "one command remains in flight",
        }

    service = service_for(
        cfg, recover=incomplete,
        refresh=lambda context: calls.append("refresh") or refresh_result(context))
    result = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)

    assert result.action is TickAction.RETRY_SCHEDULED
    assert result.cycle.state is CycleState.RETRY_WAIT
    assert result.cycle.diagnostic["retry_phase"] == "PREFLIGHT_RECOVER"
    assert calls == ["recover"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cooldown", [False, True])
async def test_stale_preflight_recovery_supersedes_planless_cycle(conn, cooldown) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []

    def incomplete(context):
        calls.append(("incomplete", context.cycle.decision_session.isoformat(),
                      context.cycle.plan_id))
        if cooldown:
            raise TransientInfrastructureFailure("provider cooldown", retry_after_seconds=86_460)
        return {
            "disposition": "RECONCILE",
            "failure_code": "OPEN_COMMANDS",
            "failure_detail": "one shared-journal command remains in flight",
        }

    pending_service = service_for(
        cfg, recover=incomplete,
        refresh=lambda context: pytest.fail(
            "publication cannot run before preflight recovery"))
    pending = await pending_service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert pending.cycle.state is CycleState.RETRY_WAIT
    assert pending.cycle.plan_id is None
    assert pending.cycle.diagnostic["retry_phase"] == "PREFLIGHT_RECOVER"
    assert store.cycle_preflight_recovery_pending(pending.cycle)
    assert not store.cycle_transport_capable(pending.cycle)
    assert store.cycle_recovery_capable(pending.cycle)

    def clean(context):
        calls.append(("clean", context.cycle.decision_session.isoformat(),
                      context.cycle.plan_id))
        return recovery_success(context)

    replacement = service_for(
        cfg, recover=clean,
        refresh=lambda context: pytest.fail(
            "a stale preflight cycle must terminalize before refresh"),
        execute=lambda context: pytest.fail(
            "a planless preflight cycle must never execute"))
    wake = THURSDAY_AFTER_CLOSE
    if cooldown:
        waiting = await replacement.tick(conn, now=wake)
        assert waiting.action is TickAction.WAITING
        assert waiting.cycle == pending.cycle
        assert waiting.cycle.next_wake_at == wake + timedelta(minutes=1)
        assert calls == [("incomplete", "2026-08-12", None)]
        wake = pending.cycle.next_wake_at
    stale = await replacement.tick(conn, now=wake)

    assert stale.action is TickAction.SUPERSEDED
    assert stale.cycle.cycle_id == pending.cycle.cycle_id
    assert stale.cycle.state is CycleState.SUPERSEDED
    assert stale.cycle.plan_id is None
    assert stale.cycle.failure_code == "STALE_PREFLIGHT_RECOVERED"
    assert stale.cycle.diagnostic["stale_preflight_superseded"] is True
    assert calls == [
        ("incomplete", "2026-08-12", None),
        ("clean", "2026-08-12", None),
    ]

    current = service_for(cfg, recover=clean)
    progressed = await current.tick(conn, now=wake)
    assert progressed.action is TickAction.RECOVERED
    assert progressed.cycle.state is CycleState.REFRESHING_DATA
    assert progressed.cycle.decision_session.isoformat() == "2026-08-13"


@pytest.mark.asyncio
async def test_generation_change_supersedes_clean_planless_preflight(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)

    def incomplete(context):
        return {
            "disposition": "RECONCILE",
            "failure_code": "OPEN_COMMANDS",
            "failure_detail": "one shared-journal command remains in flight",
        }

    pending = await service_for(cfg, recover=incomplete).tick(
        conn, now=AFTER_WEDNESDAY_CLOSE)
    assert pending.cycle.state is CycleState.RETRY_WAIT
    assert pending.cycle.plan_id is None
    origin_generation = pending.cycle.control_generation

    store.engage_kill(conn, actor="operator", reason="fence old preflight")
    current_binding = store.load_control(conn).binding
    assert current_binding is not None
    control = store.release_kill(
        conn, expected_binding=current_binding, actor="operator",
        reason="recover shared journal under current authority")
    assert control.generation > origin_generation
    calls = []

    def recover(context):
        calls.append((context.cycle.cycle_id,
                      context.cycle.control_generation,
                      context.permit.control_generation))
        if (context.cycle.control_generation
                != context.permit.control_generation):
            return {
                "disposition": "SUPERSEDED",
                "last_clean_reconciliation_id": "clean-old-generation",
                "failure_code": "OLD_GENERATION_RECOVERED",
                "failure_detail": "old generation journal is clean",
            }
        return recovery_success(context)

    replacement = service_for(
        cfg, holder="worker-b", recover=recover,
        refresh=lambda context: pytest.fail(
            "the old planless preflight must terminalize first"))
    stale = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)

    assert stale.action is TickAction.SUPERSEDED
    assert stale.cycle.cycle_id == pending.cycle.cycle_id
    assert stale.cycle.state is CycleState.SUPERSEDED
    assert stale.cycle.plan_id is None
    assert stale.cycle.control_generation == origin_generation
    assert stale.permit.control_generation == control.generation
    assert stale.cycle.failure_code == "STALE_PREFLIGHT_RECOVERED"
    assert (stale.cycle.last_clean_reconciliation_id
            == "clean-old-generation")
    assert calls == [
        (pending.cycle.cycle_id, origin_generation, control.generation),
    ]

    progressed = await service_for(
        cfg, holder="worker-b", recover=recover).tick(
            conn, now=THURSDAY_AFTER_CLOSE)
    assert progressed.action is TickAction.RECOVERED
    assert progressed.cycle.state is CycleState.REFRESHING_DATA
    assert progressed.cycle.decision_session.isoformat() == "2026-08-13"


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_phase", ["REFRESH", "PREPARE"])
async def test_stale_pretransport_retry_terminalizes_and_next_obligation_runs(
        conn, retry_phase) -> None:
    cfg = config()
    enable(conn, cfg)
    fail = {retry_phase: True}
    calls = []

    def refresh(context):
        calls.append(("refresh", context.cycle.decision_session.isoformat()))
        if retry_phase == "REFRESH" and fail[retry_phase]:
            raise TransientInfrastructureFailure(
                "close source is still publishing")
        return refresh_result(context)

    def prepare(context):
        calls.append(("prepare", context.cycle.decision_session.isoformat()))
        if retry_phase == "PREPARE" and fail[retry_phase]:
            raise TransientInfrastructureFailure(
                "prior close evidence is not final")
        return prepare_result(context)

    service = service_for(cfg, refresh=refresh, prepare=prepare)
    preflight = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert preflight.action is TickAction.RECOVERED
    if retry_phase == "PREPARE":
        refreshed = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
        assert refreshed.action is TickAction.REFRESHED
    retry = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert retry.action is TickAction.RETRY_SCHEDULED
    assert retry.cycle.state is CycleState.RETRY_WAIT
    assert retry.cycle.diagnostic["retry_phase"] == retry_phase
    calls_before_stale_tick = list(calls)

    fail[retry_phase] = False
    stale = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert stale.action is TickAction.SUPERSEDED
    assert stale.cycle.cycle_id == retry.cycle.cycle_id
    assert stale.cycle.state is CycleState.SUPERSEDED
    assert stale.cycle.failure_code == "MISSED_EXECUTION_WINDOW"
    assert calls == calls_before_stale_tick
    with conn.cursor() as cur:
        cur.execute(
            "SELECT to_state,detail FROM sentinel_automation_cycle_events"
            " WHERE cycle_id=%s ORDER BY seq DESC LIMIT 1",
            (stale.cycle.cycle_id,))
        to_state, detail = cur.fetchone()
    assert to_state == "SUPERSEDED"
    assert detail["failure_code"] == "MISSED_EXECUTION_WINDOW"

    current_preflight = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert current_preflight.action is TickAction.RECOVERED
    assert current_preflight.cycle.state is CycleState.REFRESHING_DATA
    assert current_preflight.cycle.decision_session.isoformat() == "2026-08-13"
    current_refresh = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert current_refresh.action is TickAction.REFRESHED
    current_prepare = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert current_prepare.action is TickAction.PREPARED
    assert current_prepare.cycle.state is CycleState.PLAN_READY


@pytest.mark.asyncio
async def test_blocked_cycle_latches_across_later_sessions(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []

    def blocked(context):
        calls.append("recover")
        return {
            "disposition": "BLOCKED",
            "failure_code": "FOREIGN_ACTIVITY",
            "failure_detail": "operator acknowledgement required",
        }

    service = service_for(
        cfg, recover=blocked,
        refresh=lambda context: calls.append("refresh") or refresh_result(context))
    first = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert first.cycle.state is CycleState.BLOCKED

    later = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert later.action is TickAction.BLOCKED
    assert later.cycle.cycle_id == first.cycle.cycle_id
    assert calls == ["recover"]


@pytest.mark.asyncio
async def test_newest_cycle_supersedes_an_unexecuted_older_plan(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    prepared = []
    executed = []

    def prepare(context):
        prepared.append(context.cycle.decision_session.isoformat())
        return prepare_result(context)

    def execute(context):
        executed.append(context.cycle.plan_id)
        return execution_success(context)

    service = service_for(cfg, prepare=prepare, execute=execute)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    old = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert old.cycle.state is CycleState.PLAN_READY

    superseded = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert superseded.action is TickAction.SUPERSEDED
    preflight = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert preflight.action is TickAction.RECOVERED
    refreshed = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert refreshed.action is TickAction.REFRESHED
    newest = await service.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert newest.action is TickAction.PREPARED
    old_reloaded = store.load_cycle(conn, old.cycle.cycle_id)
    assert old_reloaded.state is CycleState.SUPERSEDED
    assert prepared == ["2026-08-12", "2026-08-13"]
    assert executed == []

    completed = await service.tick(conn, now=FRIDAY_AFTER_OPEN)
    assert completed.cycle.state is CycleState.SUCCEEDED
    assert executed == ["plan-2026-08-13"]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM sentinel_automation_cycles"
            " WHERE state NOT IN ('SUPERSEDED','SUCCEEDED')")
        assert cur.fetchone()[0] == 0


@pytest.mark.asyncio
async def test_canonical_catchup_reports_historical_state_only_cycles(conn) -> None:
    cfg = config()
    enable(conn, cfg)

    def catchup(context):
        value = prepare_result(context)
        value["missed_sessions"] = ["2026-08-10", "2026-08-11"]
        return value

    service = service_for(cfg, prepare=catchup)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    current = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert current.cycle.state is CycleState.PLAN_READY
    with conn.cursor() as cur:
        cur.execute(
            "SELECT decision_session,state,historical_state_only,plan_id"
            " FROM sentinel_automation_cycles ORDER BY decision_session")
        rows = cur.fetchall()
    assert [(str(row[0]), row[1], row[2]) for row in rows] == [
        ("2026-08-10", "MISSED_STATE_ONLY", True),
        ("2026-08-11", "MISSED_STATE_ONLY", True),
        ("2026-08-12", "PLAN_READY", False),
    ]
    assert rows[0][3] is None and rows[1][3] is None


@pytest.mark.asyncio
async def test_authority_loss_inside_callback_rejects_stale_worker(
        conn, pg) -> None:
    cfg = config()
    enable(conn, cfg)
    operator = feed_store.connect(pg.sync_dsn)

    def revoke_during_prepare(context):
        store.engage_kill(
            operator, actor="operator", reason="certificate revoked")
        return prepare_result(context)

    service = service_for(cfg, prepare=revoke_during_prepare)
    try:
        await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
        await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
        with pytest.raises(StaleLeaderRefused):
            await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
        cycle = store.latest_cycle(conn)
        assert cycle is not None
        assert cycle.state is CycleState.PREPARING
    finally:
        operator.close()


@pytest.mark.asyncio
async def test_missing_control_singleton_refuses_instead_of_reseeding(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM sentinel_automation_control WHERE id=1")
    conn.commit()
    schema.ensure_schema(conn)
    service = service_for(config())

    with pytest.raises(MissingAutomationState):
        await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)


@pytest.mark.asyncio
async def test_persistent_run_recomputes_boundaries_across_connections(
        conn, pg, frozen_clock_sample) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []

    class NeverStop:
        def is_set(self):
            return False

    async def no_wait(seconds):
        assert seconds >= 0

    async def recover(context):
        return recovery_success(context)

    async def refresh(context):
        return refresh_result(context)

    async def prepare(context):
        return prepare_result(context)

    service = service_for(
        cfg, recover=recover, refresh=refresh, prepare=prepare)
    ticks = await service.run(
        lambda: feed_store.connect(pg.sync_dsn), stop=NeverStop(),
        clock=lambda: AFTER_WEDNESDAY_CLOSE, sleep=no_wait, max_ticks=3)

    assert ticks == 3
    durable = store.latest_cycle(conn)
    assert durable is not None
    assert durable.state is CycleState.PLAN_READY


@pytest.mark.asyncio
async def test_worker_handles_unchanged_terminal_revision_once(conn, pg, frozen_clock_sample):
    cfg = config()
    enable(conn, cfg)
    def refusal(_context):
        raise NonRetryableCallbackRefused("a genuine source integrity refusal")

    service = service_for(cfg, refresh=refusal)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    blocked = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert blocked.cycle.state is CycleState.BLOCKED
    seen = []
    service.terminal = lambda _conn, result: seen.append(result.cycle.cycle_id)

    async def no_wait(_seconds):
        pass

    async def run():
        return await service.run(lambda: feed_store.connect(pg.sync_dsn),
            stop=SimpleNamespace(is_set=lambda: False), clock=lambda: AFTER_WEDNESDAY_CLOSE,
            sleep=no_wait, max_ticks=3)

    assert await run() == 3
    assert seen == [blocked.cycle.cycle_id]
    assert await run() == 3
    assert seen == [blocked.cycle.cycle_id] * 2


@pytest.mark.asyncio
async def test_generation_change_supersedes_pretransport_cycle_without_execute(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    executed = []
    service = service_for(
        cfg, execute=lambda context: executed.append(context) or
        execution_success(context))
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert ready.cycle.state is CycleState.PLAN_READY
    origin_generation = ready.cycle.control_generation

    store.engage_kill(conn, actor="operator", reason="test generation fence")
    current_binding = store.load_control(conn).binding
    assert current_binding is not None
    control = store.release_kill(
        conn, expected_binding=current_binding, actor="operator",
        reason="test generation recovery")

    adopted = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert adopted.action is TickAction.SUPERSEDED
    assert adopted.cycle.state is CycleState.SUPERSEDED
    assert adopted.cycle.control_generation == origin_generation
    assert adopted.permit.control_generation == control.generation
    assert executed == []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT control_generation,fence_token,detail"
            " FROM sentinel_automation_cycle_events WHERE cycle_id=%s"
            " ORDER BY seq DESC LIMIT 1", (ready.cycle.cycle_id,))
        event_generation, event_fence, detail = cur.fetchone()
    assert event_generation == control.generation
    assert event_fence == adopted.permit.fence_token
    assert detail["adoption"] is True

    same_session = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert same_session.action is TickAction.WAITING
    assert same_session.cycle.cycle_id == ready.cycle.cycle_id
    assert executed == []


@pytest.mark.asyncio
async def test_generation_change_recovers_transport_read_only_under_current_fence(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    old_permit = ready.permit
    waiting = store.transition_cycle(
        conn, permit=old_permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    executing = store.transition_cycle(
        conn, permit=old_permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING, increment_attempt=True)

    store.engage_kill(conn, actor="operator", reason="fence old sender")
    current_binding = store.load_control(conn).binding
    assert current_binding is not None
    control = store.release_kill(
        conn, expected_binding=current_binding, actor="operator",
        reason="recover old sender")
    recovered_contexts = []
    executed_contexts = []

    def recover(context):
        recovered_contexts.append(context)
        return recovery_success(context)

    replacement = service_for(
        cfg, holder="worker-b", recover=recover,
        execute=lambda context: executed_contexts.append(context) or
        execution_success(context))
    result = await replacement.tick(conn, now=THURSDAY_AFTER_OPEN)

    assert result.action is TickAction.RECOVERED
    assert result.cycle.state is CycleState.SUCCEEDED
    assert result.cycle.control_generation == executing.control_generation
    assert result.permit.control_generation == control.generation
    assert len(recovered_contexts) == 1
    assert recovered_contexts[0].cycle.cycle_id == executing.cycle_id
    assert recovered_contexts[0].permit.control_generation == control.generation
    assert recovered_contexts[0].cycle.last_fence_token == result.permit.fence_token
    assert executed_contexts == []


@pytest.mark.asyncio
async def test_nonretryable_recovery_refusal_latches_adopted_cycle_blocked(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    waiting = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    store.transition_cycle(
        conn, permit=ready.permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING)
    store.engage_kill(conn, actor="operator", reason="test authority loss")
    expected = store.load_control(conn).binding
    assert expected is not None
    store.release_kill(
        conn, expected_binding=expected, actor="operator",
        reason="test recovery authority")

    def refuse(context):
        raise NonRetryableCallbackRefused("signed authority is invalid")

    replacement = service_for(
        cfg, holder="worker-b", recover=refuse,
        execute=lambda context: pytest.fail("old plan must not execute"))
    blocked = await replacement.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert blocked.action is TickAction.BLOCKED
    assert blocked.cycle.state is CycleState.BLOCKED
    assert blocked.cycle.failure_code == "NonRetryableCallbackRefused"
    assert blocked.cycle.diagnostic["callback_failure"] == (
        "PERMANENT_OPERATIONAL_REFUSAL")
    latched = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert latched.action is TickAction.BLOCKED
    assert latched.cycle.cycle_id == blocked.cycle.cycle_id


@pytest.mark.asyncio
async def test_postsubmit_integrity_marker_recovers_then_blocks_without_resend(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    calls = []
    acknowledged_key = "sntl-0123456789abcdef0123"

    def execute(_context):
        calls.append("execute")
        return {
            "disposition": "RECONCILE",
            "failure_code": "COMMANDS_IN_FLIGHT",
            "failure_detail": "unsupported native TRD execution_type",
            "diagnostic": {
                "execution": {"submitted": [acknowledged_key],
                              "reconciliation": {
                                  "native_fill_integrity_refused": True}}},
        }

    def recover(context):
        if context.cycle.state is not CycleState.RECONCILING:
            return recovery_success(context)
        calls.append("recover")
        raise DataIntegrityFailure("unsupported native TRD execution_type")

    service = service_for(cfg, execute=execute, recover=recover)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert ready.cycle.state is CycleState.PLAN_READY

    submitted = await service.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert submitted.cycle.state is CycleState.RECONCILING
    assert submitted.cycle.diagnostic["execution"]["submitted"] == [
        acknowledged_key]
    assert calls == ["execute"]

    blocked = await service.tick(
        conn, now=THURSDAY_AFTER_OPEN + timedelta(seconds=30))
    assert blocked.action is TickAction.BLOCKED
    assert blocked.cycle.state is CycleState.BLOCKED
    assert blocked.cycle.failure_code == "DataIntegrityFailure"
    assert blocked.cycle.diagnostic["callback_failure"] == "DATA_INTEGRITY"
    assert calls == ["execute", "recover"]


@pytest.mark.asyncio
async def test_malformed_callback_result_latches_integrity_block(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(
        cfg, refresh=lambda context: {"unknown_contract_field": True})
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    blocked = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert blocked.action is TickAction.BLOCKED
    assert blocked.cycle.state is CycleState.BLOCKED
    assert blocked.cycle.failure_code == "ValidationError"
    assert blocked.cycle.diagnostic["callback_failure"] == "DATA_INTEGRITY"


@pytest.mark.asyncio
async def test_unknown_programming_error_latches_as_software_defect(conn) -> None:
    cfg = config()
    enable(conn, cfg)

    def defective(_context):
        raise AttributeError("unexpected callback shape")

    service = service_for(cfg, refresh=defective)
    assert (await service.tick(
        conn, now=AFTER_WEDNESDAY_CLOSE)).action is TickAction.RECOVERED
    blocked = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)

    assert blocked.action is TickAction.BLOCKED
    assert blocked.cycle.state is CycleState.BLOCKED
    assert blocked.cycle.failure_code == "AttributeError"
    assert blocked.cycle.diagnostic["callback_failure"] == "SOFTWARE_DEFECT"
    assert len(blocked.cycle.diagnostic["exception_fingerprint"]) == 64
    assert blocked.cycle.diagnostic["next_retry_at"] is None
    health = read_health(conn)
    assert health.latest_phase_attempt_count == 1
    assert health.first_failure_at == AFTER_WEDNESDAY_CLOSE
    assert health.latest_failure_at == AFTER_WEDNESDAY_CLOSE
    assert health.exception_fingerprint == (
        blocked.cycle.diagnostic["exception_fingerprint"])
    assert health.terminal_reason == "SOFTWARE_DEFECT"


@pytest.mark.asyncio
async def test_explicit_transient_failure_exhausts_phase_budget(conn) -> None:
    cfg = config().model_copy(update={"refresh_max_attempts": 1})
    enable(conn, cfg)

    def unavailable(_context):
        raise TransientInfrastructureFailure("publication service unavailable")

    service = service_for(cfg, refresh=unavailable)
    assert (await service.tick(
        conn, now=AFTER_WEDNESDAY_CLOSE)).action is TickAction.RECOVERED
    blocked = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)

    assert blocked.action is TickAction.BLOCKED
    assert blocked.cycle.diagnostic["callback_failure"] == (
        "TRANSIENT_RETRY_EXHAUSTED")
    assert blocked.cycle.diagnostic["phase_attempt_count"] == 1
    assert blocked.cycle.diagnostic["phase_max_attempts"] == 1


@pytest.mark.asyncio
async def test_provider_retry_after_survives_durable_scheduling(conn):
    from datetime import timedelta
    cfg = config()
    enable(conn, cfg)
    def pending(_context):
        raise TransientInfrastructureFailure("provider cooldown", retry_after_seconds=3600)
    service = service_for(cfg, refresh=pending)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    retry = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert retry.action is TickAction.RETRY_SCHEDULED
    assert retry.cycle.next_wake_at == AFTER_WEDNESDAY_CLOSE + timedelta(hours=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("new_generation", [False, True])
async def test_old_recovery_respects_durable_provider_cooldown(conn, new_generation):
    cfg = config()
    enable(conn, cfg)
    calls = []
    service = service_for(cfg, execute=lambda _context: {
        "disposition": "RECONCILE", "failure_code": "UNKNOWN_SUBMIT"})
    for _ in range(3):
        await service.tick(conn, now=THURSDAY_BEFORE_OPEN)
    started = await service.tick(conn, now=THURSDAY_AFTER_OPEN)
    when = THURSDAY_AFTER_OPEN if new_generation else THURSDAY_AFTER_CLOSE

    def recover(context):
        calls.append(context.cycle.cycle_id)
        if len(calls) == 1:
            raise TransientInfrastructureFailure("broker cooldown", retry_after_seconds=60)
        return recovery_success(context)

    worker = service_for(cfg, recover=recover)
    retry = await worker.tick(conn, now=when)
    assert retry.cycle.state is CycleState.RETRY_WAIT
    assert retry.cycle.next_wake_at == when + timedelta(seconds=60)
    if new_generation:
        store.engage_kill(conn, actor="operator", reason="test restart")
        store.release_kill(conn, expected_binding=binding(cfg), actor="operator", reason="restart")
        worker = service_for(cfg, holder="worker-b", recover=recover)

    waiting = await worker.tick(conn, now=when + timedelta(seconds=1))
    assert waiting.action is TickAction.WAITING
    assert waiting.cycle.next_wake_at == retry.cycle.next_wake_at
    assert calls == [started.cycle.cycle_id]
    done = await worker.tick(conn, now=retry.cycle.next_wake_at)
    assert done.action is TickAction.RECOVERED
    assert calls == [started.cycle.cycle_id] * 2


@pytest.mark.asyncio
async def test_rebound_account_blocks_ambiguous_cycle_without_broker_callback(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    waiting = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    store.transition_cycle(
        conn, permit=ready.permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING)
    store.engage_kill(conn, actor="operator", reason="change paper binding")
    store.deactivate(conn, actor="operator", reason="rebind after takeover")
    changed = binding(cfg).model_copy(update={
        "broker_account_id": "paper-account-2",
        "takeover_epoch": 2,
    })
    store.activate(
        conn, binding=changed, actor="operator", reason="new paper binding")
    released = store.release_kill(
        conn, expected_binding=changed, actor="operator",
        reason="new paper authority")
    callbacks = []
    replacement = service_for(
        cfg, holder="worker-b",
        recover=lambda context: callbacks.append("recover") or
        recovery_success(context),
        execute=lambda context: callbacks.append("execute") or
        execution_success(context))

    result = await replacement.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert result.action is TickAction.BLOCKED
    assert result.cycle.failure_code == "ADOPTION_ACCOUNT_IDENTITY_MISMATCH"
    assert callbacks == []
    assert result.permit.control_generation == released.generation


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_wait", [False, True])
async def test_transport_state_after_close_enters_recovery_not_execution(
        conn, retry_wait) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    waiting = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    transport = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING)
    if retry_wait:
        transport = store.transition_cycle(
            conn, permit=ready.permit, cycle_id=transport.cycle_id,
            to_state=CycleState.RETRY_WAIT,
            diagnostic={"retry_phase": "EXECUTE"},
            next_wake_at=THURSDAY_AFTER_CLOSE)
    calls = []
    replacement = service_for(
        cfg,
        recover=lambda context: calls.append("recover") or
        recovery_success(context),
        execute=lambda context: calls.append("execute") or
        execution_success(context))
    result = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)
    assert result.action is TickAction.RECOVERED
    assert result.cycle.state is CycleState.SUCCEEDED
    assert calls == ["recover"]


@pytest.mark.asyncio
async def test_current_executing_recovery_can_terminalize_superseded(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    waiting = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    executing = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING)
    calls = []

    def stale(context):
        calls.append(context.cycle.state)
        return {
            "disposition": "SUPERSEDED",
            "last_clean_reconciliation_id": "clean-but-stale",
            "failure_code": "EXECUTION_WINDOW_CLOSED",
            "failure_detail": "remaining delta cannot be submitted after close",
        }

    replacement = service_for(
        cfg, recover=stale,
        execute=lambda context: pytest.fail(
            "stale execution must remain read-only"))
    result = await replacement.tick(conn, now=THURSDAY_AFTER_CLOSE)

    assert result.action is TickAction.SUPERSEDED
    assert result.cycle.cycle_id == executing.cycle_id
    assert result.cycle.state is CycleState.SUPERSEDED
    assert result.cycle.last_clean_reconciliation_id == "clean-but-stale"
    assert result.cycle.failure_code == "EXECUTION_WINDOW_CLOSED"
    assert calls == [CycleState.EXECUTING]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT from_state,to_state FROM sentinel_automation_cycle_events"
            " WHERE cycle_id=%s ORDER BY seq DESC LIMIT 2",
            (executing.cycle_id,))
        edges = cur.fetchall()
    assert edges == [
        ("RECONCILING", "SUPERSEDED"),
        ("EXECUTING", "RECONCILING"),
    ]


@pytest.mark.asyncio
async def test_lease_token_takeover_recovers_execution_retry_before_close(
        conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    waiting = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=ready.cycle.cycle_id,
        to_state=CycleState.WAITING_OPEN)
    executing = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=waiting.cycle_id,
        to_state=CycleState.EXECUTING)
    retry = store.transition_cycle(
        conn, permit=ready.permit, cycle_id=executing.cycle_id,
        to_state=CycleState.RETRY_WAIT,
        diagnostic={"retry_phase": "EXECUTE"},
        next_wake_at=THURSDAY_AFTER_OPEN)
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE sentinel_automation_lease"
            " SET expires_at=clock_timestamp()-INTERVAL '1 second' WHERE id=1")
    conn.commit()
    calls = []
    replacement = service_for(
        cfg, holder="worker-b",
        recover=lambda context: calls.append((
            "recover", context.cycle.last_fence_token,
            context.permit.fence_token)) or recovery_success(context),
        execute=lambda context: calls.append(("execute",)) or
        execution_success(context))

    result = await replacement.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert result.action is TickAction.RECOVERED
    assert result.cycle.state is CycleState.SUCCEEDED
    assert result.permit.fence_token > retry.last_fence_token
    assert calls == [(
        "recover", result.permit.fence_token, result.permit.fence_token)]


@pytest.mark.asyncio
async def test_precreated_historical_cycles_mark_after_successful_prepare(conn) -> None:
    cfg = config()
    enable(conn, cfg)
    service = service_for(cfg)
    await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    refreshed = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    control = store.load_control(conn)
    timing = schedule.for_decision_session("2026-08-11", cfg)
    current_spec = service._spec(control, timing)
    store.ensure_historical_cycles(
        conn, permit=refreshed.permit,
        specs=(current_spec.model_copy(
            update={"historical_state_only": True}),))

    prepared = await service.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    historical = store.load_cycle(conn, current_spec.cycle_id)
    assert historical.state is CycleState.MISSED_STATE_ONLY
    assert prepared.action is TickAction.PREPARED
    assert "1 MISSED_STATE_ONLY" in prepared.reason


@pytest.mark.asyncio
async def test_notify_distinguishes_explicit_kill_from_inert_schema(conn, pg) -> None:
    cfg = config()
    notifications = []

    class NeverStop:
        def is_set(self):
            return False

    async def notify(_conn, result):
        notifications.append(result)

    service = AutomationService(
        config=cfg, holder_id="worker-a", refresh=refresh_result,
        prepare=prepare_result, recover=recovery_success,
        execute=execution_success, notify=notify)
    await service.run(
        lambda: feed_store.connect(pg.sync_dsn), stop=NeverStop(),
        clock=lambda: AFTER_WEDNESDAY_CLOSE, max_ticks=1)
    assert notifications == []

    enable(conn, cfg)
    store.engage_kill(conn, actor="operator", reason="emergency test")
    await service.run(
        lambda: feed_store.connect(pg.sync_dsn), stop=NeverStop(),
        clock=lambda: AFTER_WEDNESDAY_CLOSE, max_ticks=1)
    assert len(notifications) == 1
    assert "explicitly engaged" in notifications[0].reason


@pytest.mark.asyncio
async def test_missed_window_supersession_is_notifier_eligible(
        conn, pg, frozen_clock_sample) -> None:
    cfg = config()
    enable(conn, cfg)
    setup = service_for(cfg)
    await setup.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    await setup.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    ready = await setup.tick(conn, now=AFTER_WEDNESDAY_CLOSE)
    assert ready.cycle.state is CycleState.PLAN_READY
    notifications = []
    terminalized = []

    class NeverStop:
        def is_set(self):
            return False

    async def notify(_conn, result):
        notifications.append(result)

    async def terminal(_conn, result):
        terminalized.append(result)

    runner = AutomationService(
        config=cfg, holder_id="worker-a", refresh=refresh_result,
        prepare=prepare_result, recover=recovery_success,
        execute=execution_success, notify=notify, terminal=terminal)
    await runner.run(
        lambda: feed_store.connect(pg.sync_dsn), stop=NeverStop(),
        clock=lambda: THURSDAY_AFTER_CLOSE, max_ticks=1)
    assert len(notifications) == 1
    assert notifications[0].action is TickAction.SUPERSEDED
    assert notifications[0].cycle.failure_code == "MISSED_EXECUTION_WINDOW"
    assert len(terminalized) == 1
    assert terminalized[0].cycle.state is CycleState.SUPERSEDED
    with conn.cursor() as cur:
        cur.execute(
            "SELECT state FROM sentinel_automation_service_instances"
            " WHERE instance_id='worker-a'")
        assert cur.fetchone()[0] == "SUPERSEDED"


@pytest.mark.asyncio
async def test_data_wait_survives_retry_count_and_restart_then_executes_once(conn):
    from datetime import timedelta
    from sentinel.automation.model import SourceDataPending
    cfg = config().model_copy(update={"refresh_max_attempts": 2})
    enable(conn, cfg)
    calls = []
    def pending(context):
        raise SourceDataPending("source not finalized")
    worker = service_for(cfg, refresh=pending)
    now = AFTER_WEDNESDAY_CLOSE
    assert (await worker.tick(conn, now=now)).action is TickAction.RECOVERED
    for attempt in range(5):
        worker = service_for(cfg, refresh=pending)  # Process restarts cannot reset attempts.
        result = await worker.tick(conn, now=now)
        assert result.action is TickAction.RETRY_SCHEDULED
        assert result.cycle.diagnostic["phase_attempt_count"] == attempt + 1
        assert result.cycle.diagnostic["callback_failure"] == "SOURCE_DATA_PENDING"
        now += timedelta(seconds=31)
    worker = service_for(cfg, execute=lambda context: calls.append(context.cycle.plan_id) or execution_success(context))
    assert (await worker.tick(conn, now=now)).action is TickAction.REFRESHED
    assert (await worker.tick(conn, now=now)).action is TickAction.PREPARED
    assert (await worker.tick(conn, now=THURSDAY_AFTER_OPEN)).action is TickAction.EXECUTED
    await worker.tick(conn, now=THURSDAY_AFTER_OPEN)
    assert len(calls) == 1
    assert worker._retry_at(now, 10**9) == now + timedelta(seconds=cfg.retry_max_seconds)


@pytest.mark.asyncio
async def test_native_cash_wait_caps_retry_without_changing_the_opening(conn):
    from sentinel.automation.model import NativeCashAmountWait
    cfg = config().model_copy(update={'retry_base_seconds': 300, 'retry_max_seconds': 900})
    enable(conn, cfg)
    def pending(context):
        raise NativeCashAmountWait('CASH_AMOUNT_PENDING')
    worker = service_for(cfg, prepare=pending)
    now = AFTER_WEDNESDAY_CLOSE
    await worker.tick(conn, now=now)
    refreshed = await worker.tick(conn, now=now)
    result = await worker.tick(conn, now=now)
    assert result.action is TickAction.RETRY_SCHEDULED
    assert result.cycle.failure_code == 'NativeCashAmountWait'
    assert result.cycle.next_wake_at == now + timedelta(seconds=120)
    assert result.cycle.execution_open_at == refreshed.cycle.execution_open_at
    assert result.cycle.plan_id is None
    control = store.load_control(conn)
    assert control.enabled and not control.kill_switch_engaged


@pytest.mark.asyncio
async def test_native_cash_retry_cap_has_an_executed_falsifier(conn, monkeypatch):
    import inspect
    import textwrap
    original = textwrap.dedent(inspect.getsource(AutomationService._record_retry))
    guard = 'retry_at = min(retry_at, now+timedelta(seconds=120))'
    assert original.count(guard) == 1
    namespace = {}
    exec(compile(original.replace(guard, 'retry_at = retry_at'),
        '<removed-native-cash-retry-cap>', 'exec'), service_module.__dict__, namespace)
    monkeypatch.setattr(AutomationService, '_record_retry', namespace['_record_retry'])
    with pytest.raises(AssertionError):
        await test_native_cash_wait_caps_retry_without_changing_the_opening(conn)
