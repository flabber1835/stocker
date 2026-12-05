"""Callback wiring retains one real-verifier scope through its postcondition."""
import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from sentinel import automation_runtime as module
from sentinel.automation.model import CycleState
from sentinel.execution.reconcile import ReconciliationResult
from sentinel.execution.states import RuntimeState


@pytest.mark.parametrize('operation',['prepare','recover'])
@pytest.mark.parametrize('fail',[False,True])
def test_operational_callback_pins_factory_gateway_and_postcondition(monkeypatch,operation,fail,*,cash_pending=False):
    active = []
    closed = []
    publication = object()
    conn = SimpleNamespace(close=lambda:closed.append(True))
    @contextmanager
    def pin(c, **kwargs):
        assert c is conn and not active
        active.append(True)
        try:
            yield publication
        finally:
            active.pop()
    cycle = SimpleNamespace(decision_session=date(2026,10,15),effective_session=date(2026,10,16),
        deployment_id='test',broker='alpaca',broker_account_id='paper',takeover_epoch=1,
        state=CycleState.DISCOVERED,plan_id=None,certificate_sha256='d'*64,
        execution_open_at=datetime(2026,10,16,13,30,tzinfo=timezone.utc))
    owner = object.__new__(module.ProductionAutomation)
    owner.connect = lambda:conn
    owner._operational_source_only = owner._dual_run_enabled = True
    owner._shadow_observation_id, owner._shadow_starting_cash = 'shadow', '50000'
    owner.sentinel_config = SimpleNamespace(base_url='https://paper-api.alpaca.markets')
    owner.automation_config = SimpleNamespace(fingerprint='f'*64)
    owner._assert_cycle_authority = lambda *a,**k:(cycle,SimpleNamespace(binding=SimpleNamespace(
        certificate_sha256='b'*64 if cash_pending else cycle.certificate_sha256)))
    def require_inputs(c, *, current):
        assert c is conn and current is publication and active

    owner._require_operational_inputs = require_inputs
    owner._recovery_identity_session = lambda c:('2026-10-16',True)
    def broker(c, session):
        assert active, 'production factory escaped callback publication pin'
        if fail:
            raise RuntimeError('fixture factory failure')
        return SimpleNamespace(capabilities=SimpleNamespace())
    owner._broker = broker
    def postcondition(*a,**k):
        assert active, 'prepared-plan postcondition escaped callback publication pin'
        return {}
    owner._require_dual_plan_shadow_match = postcondition
    for name in ('require_observation_integrity',):
        monkeypatch.setattr(module,name,lambda *a,**k:None)
    monkeypatch.setattr(module,'require_execution_schemas',lambda c:None)
    monkeypatch.setattr(module.schema,'require_runtime_schema',lambda c:None)
    monkeypatch.setattr(module.feed_inputs,'pinned',pin)
    monkeypatch.setattr(module,'_grant',lambda *a,**k:object())
    monkeypatch.setattr(module,'resolved_capability_graph',lambda broker:{})
    monkeypatch.setattr(module.journal,'in_flight_commands',lambda *a:[])
    from sentinel import activation_fee_wait
    cleared = []
    def clear_wait(c, *, decision_session, certificate_sha256):
        assert c is conn and active, 'cash-wait cleanup escaped callback publication pin'
        assert decision_session == cycle.decision_session
        assert certificate_sha256 == cycle.certificate_sha256
        cleared.append(True)
    monkeypatch.setattr(activation_fee_wait,'clear_owned',clear_wait)
    published = []
    def publish_wait(c, **kwargs):
        assert c is conn and active
        assert kwargs['certificate_sha256'] == 'b'*64, 'current authority must own adopted recovery evidence'
        assert kwargs['scheduler_owner'] == (8,'worker',9)
        assert cycle.certificate_sha256 == 'd'*64
        published.append(kwargs)
    monkeypatch.setattr(activation_fee_wait,'publish_owned',publish_wait)
    plan = SimpleNamespace(plan_id='plan',data_version=1,publication_fingerprint='a'*64,
        fingerprint=lambda:'b'*64)
    reconciliation = ReconciliationResult(runtime_state=RuntimeState.RUNNING)
    async def prepare(**kwargs):
        assert active, 'paper preparation escaped callback publication pin'
        return module.paper.PreparationResult(
            plan=plan,state_fingerprint='c'*64,sessions_replayed=0,
            warmup_sessions=0,publication_version=1,
            frontier=cycle.decision_session.isoformat(),
            reconciliation=reconciliation)
    async def recover(**kwargs):
        assert active, 'paper recovery escaped callback publication pin'
        if cash_pending:
            raise module.NativeActivityPending('CASH_AMOUNT_PENDING')
        return SimpleNamespace(runtime_state=RuntimeState.BROKER_DEGRADED,observation=None,to_dict=lambda:{})
    monkeypatch.setattr(module.paper,'prepare_paper_plan',prepare)
    monkeypatch.setattr(module.paper,'recover_automated_paper_cycle',recover)
    context = SimpleNamespace(cycle=cycle, require_active=lambda:None,
        permit=SimpleNamespace(control_generation=8,holder_id='worker',fence_token=9))
    call = getattr(owner,operation)(context)
    if cash_pending:
        with pytest.raises(module.NativeCashAmountWait, match='CASH_AMOUNT_PENDING'):
            asyncio.run(call)
    elif fail:
        with pytest.raises(RuntimeError,match='fixture factory failure'):
            asyncio.run(call)
    else:
        result = asyncio.run(call)
        if operation == 'prepare':
            assert result.diagnostic['preparation_reconciliation'] == reconciliation.to_dict()
            assert result.diagnostic['cash_correction_classifications'] == []
    assert not active and closed == [True]
    assert cleared == ([True] if operation == 'prepare' and not fail else [])
    assert len(published) == int(cash_pending)


def test_adopted_planless_recovery_observation_uses_current_authority(monkeypatch):
    test_operational_callback_pins_factory_gateway_and_postcondition(
        monkeypatch,'recover',False,cash_pending=True)


def test_adopted_recovery_observation_authority_falsifier(monkeypatch):
    import inspect, textwrap
    source=textwrap.dedent(inspect.getsource(module.ProductionAutomation.recover))
    needle='certificate_sha256=control.binding.certificate_sha256'
    assert source.count(needle) == 1
    broken=source.replace(needle,'certificate_sha256=cycle.certificate_sha256')
    namespace={}
    exec(compile(broken,'adopted-cash-observation-authority','exec'),vars(module),namespace)
    monkeypatch.setattr(module.ProductionAutomation,'recover',namespace['recover'])
    with pytest.raises(AssertionError,match='current authority'):
        test_adopted_planless_recovery_observation_uses_current_authority(monkeypatch)


@pytest.mark.parametrize('operation',['prepare','recover'])
def test_callback_scope_falsifier_detects_removed_pin(monkeypatch,operation):
    import inspect, textwrap
    source=textwrap.dedent(inspect.getsource(getattr(module.ProductionAutomation,operation)))
    broken=source.replace("if getattr(self, '_operational_source_only', False):",'if False:')
    assert broken!=source
    namespace={}
    exec(compile(broken,'callback-pin-falsifier','exec'),vars(module),namespace)
    monkeypatch.setattr(module.ProductionAutomation,operation,namespace[operation])
    with pytest.raises(AssertionError,match='production factory escaped'):
        test_operational_callback_pins_factory_gateway_and_postcondition(monkeypatch,operation,False)


@pytest.mark.parametrize('plan,generation,frontier,expected', [
    ('plan', 3, '2026-11-27', True),
    (None, 3, '2026-11-27', False),
    ('plan', 2, '2026-11-27', False),
    ('plan', 3, '2026-11-30', False),
])
def test_paper_recovery_reopens_material_only_for_the_current_cycle(
        monkeypatch, plan, generation, frontier, expected):
    from contextlib import nullcontext
    cycle = SimpleNamespace(plan_id=plan, state=CycleState.DISCOVERED, control_generation=generation,
                            decision_session=date(2026, 11, 27))
    owner = object.__new__(module.ProductionAutomation)
    owner._operational_source_only = owner._dual_run_enabled = True
    owner.connect = lambda: SimpleNamespace(close=lambda: None)
    owner._assert_cycle_authority = lambda *a, **kw: (cycle, SimpleNamespace(generation=3))
    monkeypatch.setattr(module, 'require_execution_schemas', lambda conn: None)
    monkeypatch.setattr(module, 'require_observation_integrity', lambda conn: None)
    monkeypatch.setattr(module.feed_inputs, 'pinned',
                        lambda *a, **kw: nullcontext(SimpleNamespace(window_end=frontier)))
    entries = []
    owner._prepared_opening_material = lambda stack, record: entries.append(record)
    def reached_broker_identity(record):
        assert record is cycle
        assert entries == ([cycle] if expected else [])
        raise RuntimeError('reached broker identity')
    owner._recovery_identity_session = reached_broker_identity
    with pytest.raises(RuntimeError, match='reached broker identity'):
        asyncio.run(owner.recover(SimpleNamespace(cycle=cycle)))
