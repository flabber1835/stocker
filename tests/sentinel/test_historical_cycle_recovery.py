"""Historical command recovery after the rolling shadow has advanced.
Uses real issuer/source/runtime/certificate fixtures and SQL histories, with
simulated broker transport.
"""
from __future__ import annotations
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from decimal import Decimal
from pathlib import Path
from sentinel import backup_runtime_authority

import pytest
from sentinel import rolling_runtime, dual_reconciliation
from sentinel.execution import executor, journal
from sentinel.execution.commands import Command
from sentinel.execution.contract import BrokerInstrument, Side
from sentinel.execution.identity import CommandIdentity
from sentinel.execution.guarded import AutomationExecutionGrant
from sentinel.execution.states import CommandState
from sentinel.paper import recovery
from sentinel.config import DEFAULT_BASE_URL
from tests.sentinel.test_rolling_paper_inputs import gateway, prepare
from tests.sentinel.test_rolling_go_inputs import issuer_source, published, ready
from tests.sentinel.test_operational_snapshot import operational_source
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg, source
from tests.sentinel.test_rolling_initialization import OBS
from tests.sentinel.test_rolling_daily import refresh

@pytest.fixture(autouse=True)
def isolated_backup_policy(monkeypatch):
    monkeypatch.setattr(backup_runtime_authority,'POLICY_MARKER',Path('/audit/no-production-policy-for-isolated-economic-probe'))

@pytest.mark.parametrize('broker_fill', (False,True))
def test_new_shadow_close_preserves_old_order_reconciliation(
        conn,gateway,operational_source,monkeypatch,broker_fill):
    first_shadow,bound,broker=gateway
    plan=prepare(conn,broker).plan
    # A valid recorded economic intent under the original immutable plan.
    original=Command(identity=CommandIdentity(bound.identity,plan.plan_id,'1',0),
        instrument=BrokerInstrument('1','AAA'),side=Side.BUY,quantity=Decimal(10))
    sent=asyncio.run(executor._persist_and_send(conn,broker,original))
    assert sent.state is CommandState.ACKNOWLEDGED
    if broker_fill:broker.fill(sent.client_key)
    # The independent shadow worker can publish/attest the next close while
    # the execution worker has a pending recovery obligation.
    refresh(conn,operational_source,monkeypatch)
    later=rolling_runtime.advance(conn,through='2026-09-15',observation_id=OBS,starting_cash=100000)
    assert later.session>str(plan.decision_session)
    conn.rollback()
    assert journal.load_commands(conn,bound.identity)[0].state is CommandState.ACKNOWLEDGED
    conn.rollback()
    with pytest.raises(dual_reconciliation.DualReconciliationRefused,match='different decision closes'):
        dual_reconciliation.verified_shadow_intent(conn,decision_session=plan.decision_session,
            observation_id=OBS,starting_cash=100000)
    # Offline issuance/lease authorization are fixture boundaries. Keep actual
    # plan lookup, deterministic identity, shadow proof reader and recovery gate.
    cycle=SimpleNamespace(control_generation=1,plan_id=plan.plan_id,
        plan_fingerprint=plan.fingerprint(),decision_session=plan.decision_session,
        effective_session=plan.effective_session)
    grant=AutomationExecutionGrant('RECOVER','audit-historical-cycle',1,'test',1,
        'paper-fixture',bound.takeover_epoch,'CONTROLLER',2,'a'*64)
    monkeypatch.setattr(recovery,'_validate_automation_grant',lambda *_:(None,cycle))
    monkeypatch.setattr(recovery,'_guard_broker',lambda **kw:kw['broker'])
    before=len(broker.calls)
    class RecoveryClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026,9,16,14,tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr(recovery, 'datetime', RecoveryClock)
    recovered = asyncio.run(recovery.recover_automated_paper_cycle(conn=conn,broker=broker,
        base_url=DEFAULT_BASE_URL,grant=grant,automation_config_sha256='b'*64,
        dual_shadow_observation_id=OBS,dual_shadow_starting_cash=100000))
    assert recovered.observation is not None
    assert 'list_orders' in broker.calls[before:]
    retained = journal.load_commands(conn,bound.identity)[0]
    assert retained.state is (CommandState.FILLED if broker_fill else CommandState.ACKNOWLEDGED)
    assert retained.filled_quantity == Decimal(10 if broker_fill else 0)
    actual=broker._by_key(sent.client_key)
    assert actual.filled==Decimal(10 if broker_fill else 0)
    assert sum(call.startswith('submit:') for call in broker.calls)==1

    # Control: the same durable obligation under a genuinely new generation
    # skips old target interpretation and reaches actual order reconciliation.
    broker.now=RecoveryClock.now(timezone.utc)
    current_grant=replace(grant,control_generation=2)
    before=len(broker.calls)
    recovered=asyncio.run(recovery.recover_automated_paper_cycle(conn=conn,broker=broker,
        base_url=DEFAULT_BASE_URL,grant=current_grant,automation_config_sha256='b'*64,
        dual_shadow_observation_id=OBS,dual_shadow_starting_cash=100000))
    assert recovered.observation is not None
    assert 'list_orders' in broker.calls[before:]
    settled=journal.load_commands(conn,bound.identity)[0]
    assert settled.state is (CommandState.FILLED if broker_fill else CommandState.ACKNOWLEDGED)
    assert settled.filled_quantity==Decimal(10 if broker_fill else 0)
    assert sum(call.startswith('submit:') for call in broker.calls)==1

__all__ = ['conn', 'gateway', 'issuer_source', 'operational_source', 'pg', 'published', 'ready', 'source']


@pytest.mark.parametrize('fault', (None, 'INCOMPLETE', 'FOREIGN', 'OTHER_WAIT'))
def test_planless_cash_wait_keeps_real_broker_observation_and_faults(
        conn, gateway, operational_source, monkeypatch, fault):
    from sentinel.execution.contract import Completeness, BrokerPosition
    from sentinel.paper.model import NativeActivityPending, PaperActivationRefused
    _shadow, bound, broker = gateway
    class CashClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 15, 12, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setattr(recovery, 'datetime', CashClock)
    broker.now = CashClock.now(timezone.utc)
    cycle = SimpleNamespace(control_generation=1, plan_id=None)
    grant = AutomationExecutionGrant('RECOVER', 'cash-observation', 1, 'test', 1,
        'paper-fixture', bound.takeover_epoch, 'CONTROLLER', 2, 'a'*64)
    monkeypatch.setattr(recovery, '_validate_automation_grant', lambda *_: (None, cycle))
    monkeypatch.setattr(recovery, '_guard_broker', lambda **kw: kw['broker'])
    async def pending(*_a, **_kw):
        raise NativeActivityPending('ACTIVITY_STREAM_INTERRUPTED' if fault == 'OTHER_WAIT' else 'CASH_AMOUNT_PENDING')
    monkeypatch.setattr(recovery, '_broker_cash_state_or_refuse', pending)
    observe = broker.observe
    async def observed():
        value = await observe()
        if fault == 'INCOMPLETE':
            return replace(value, completeness=Completeness.PARTIAL)
        if fault == 'FOREIGN':
            return replace(value, positions=value.positions + (
                BrokerPosition(BrokerInstrument('foreign', 'ZZZ'), Decimal(1)),))
        return value
    monkeypatch.setattr(broker, 'observe', observed)
    before = len(broker.calls)
    count = conn.execute('SELECT count(*) FROM sentinel_observations').fetchone()[0]
    conn.rollback()
    with pytest.raises(NativeActivityPending if fault in (None, 'OTHER_WAIT') else PaperActivationRefused) as caught:
        asyncio.run(recovery.recover_automated_paper_cycle(conn=conn, broker=broker,
            base_url=DEFAULT_BASE_URL, grant=grant, automation_config_sha256='b'*64,
            dual_shadow_observation_id=OBS, dual_shadow_starting_cash=100000))
    if fault == 'OTHER_WAIT':
        conn.rollback()
        assert conn.execute('SELECT count(*) FROM sentinel_observations').fetchone()[0] == count
        assert 'list_orders' not in broker.calls[before:]
        return
    if fault:
        assert not isinstance(caught.value, NativeActivityPending)
    conn.rollback()
    assert conn.execute('SELECT count(*) FROM sentinel_observations').fetchone()[0] > count
    assert 'list_orders' in broker.calls[before:]
    assert not any(call.startswith('submit:') for call in broker.calls[before:])
    assert not journal.load_commands(conn, bound.identity)


def test_planless_cash_reason_guard_falsifier(conn, gateway, operational_source, monkeypatch):
    import inspect
    original = inspect.getsource(recovery.recover_automated_paper_cycle)
    mutant = original.replace("and exc.reason == 'CASH_AMOUNT_PENDING'", 'and True')
    assert mutant != original
    namespace = {}
    exec(compile(mutant, '<removed-cash-reason-guard>', 'exec'), recovery.__dict__, namespace)
    monkeypatch.setattr(recovery, 'recover_automated_paper_cycle', namespace['recover_automated_paper_cycle'])
    with pytest.raises(AssertionError):
        test_planless_cash_wait_keeps_real_broker_observation_and_faults(
            conn, gateway, operational_source, monkeypatch, 'OTHER_WAIT')
