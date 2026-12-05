"""Actual planless producer shapes retain exact cash and callback boundaries."""
from dataclasses import replace
from datetime import date, timedelta
import inspect
import json

import pytest

from sentinel import activation_fee_wait
from sentinel.panel import model, presentation, projection_service, retry_status, sources, cash_retry_callback
from tests.sentinel.test_cash_evidence_scheduler import cash_cycle, cash_panel, NOW, OPEN
from tests.sentinel.test_panel_closing_preparation_health import changed_history_panel
from tests.sentinel.test_activation_fee_wait import connection, postgres, scheduler_control, SESSION, CERTIFICATE
from tests.sentinel.test_activation_fee_wait import NOW as SQL_NOW


def producer_panel(*, callback=False):
    page=cash_panel()
    raw=cash_cycle(cycle_id='cash-cycle',retry_phase='PREFLIGHT_RECOVER')
    if callback:
        raw.update(failure_code=None,failure_detail=None,
            latest_failure_at=(NOW-timedelta(seconds=30)).isoformat(),
            updated_at=NOW-timedelta(seconds=9),next_wake_at=NOW-timedelta(seconds=10),
            observation_callback=dict(started_at=NOW-timedelta(seconds=8),deadline=NOW+timedelta(seconds=60)))
        raw['diagnostic']={'latest_failure_at':raw['latest_failure_at']}
    raw['schedule']=model.opening_schedule(raw)
    fields={key:value for key,value in raw.items() if key in sources._AUTOMATION_CYCLE_ROW_FIELDS}
    cycle=model.automation_cycle_row(installed=True,enabled=True,**fields)
    steps=model.automation_step_rows(installed=True,enabled=True,cycle=raw)
    broker=model.broker_row(available=True,positions=18,completeness='COMPLETE',runtime_state='RUNNING',
        working_orders=0,active_commands=1,uncertain_commands=0,command_counts={'PLANNED':1},
        as_of=NOW-timedelta(seconds=5),valid_until=NOW+timedelta(minutes=10),
        recovery=sources._observation_recovery(raw))
    exposure=replace(page.row('exposure'),as_of=NOW-timedelta(seconds=20),
        valid_until=NOW+timedelta(seconds=360),recovery=None)
    replacements={row.key:row for row in (cycle,broker,exposure,*steps)}
    page=replace(page,rows=[replacements.get(row.key,row) for row in page.rows],activation_fee_wait=None)
    wait=activation_fee_wait.ActivationFeeWait(date(2026,10,22),NOW,
        OPEN,NOW+timedelta(seconds=360),'c'*64,9,'CASH_AMOUNT_PENDING',True)
    return page,wait,raw


@pytest.mark.parametrize('callback',[False,True])
def test_full_native_producer_shape_is_healthy_only_after_owned_wait(monkeypatch,callback):
    page,wait,raw=producer_panel(callback=callback)
    monkeypatch.setattr(activation_fee_wait,'read_owned',lambda *_a,**_k:wait)
    assert presentation.health_facts(page)!={'active':[],'warnings':[]}
    current=projection_service._with_activation_fee_wait(None,page,now=NOW)
    assert presentation.health_facts(current)=={'active':[],'warnings':[]}
    assert current.row('exposure').status==page.row('exposure').status==model.WARN
    assert current.row('exposure').recovery is not None, 'cash proof was attached after pending adoption was derived'
    assert current.row('exposure').recovery.phase=='PLANLESS_EXPOSURE_ADOPTION'
    assert current.row('broker').recovery==current.row('automation_cycle').recovery
    assert current.row('broker').broker_active_commands==1
    assert current.row('paper_reconciliation')==page.row('paper_reconciliation')
    assert current.row('paper_plan').paper_plan is None
    label=presentation.preparation_stage(current).lower()
    assert 'cash amount' in label and 'trading blocked' in label


@pytest.mark.parametrize('callback',[False,True])
@pytest.mark.parametrize('fault',['missing','expired','working','uncertain','broker_retry','step','authority','source'])
def test_native_source_wait_does_not_hide_an_independent_fault(monkeypatch,callback,fault):
    page,wait,_=producer_panel(callback=callback)
    if fault=='missing': wait=None
    elif fault=='expired': wait=replace(wait,valid_until=NOW)
    elif fault=='working': page=changed_history_panel(page,'broker',broker_working_orders=1)
    elif fault=='uncertain': page=changed_history_panel(page,'broker',broker_uncertain_commands=1)
    elif fault=='broker_retry': page=changed_history_panel(page,'broker',recovery=replace(page.row('broker').recovery,attempt=99))
    elif fault=='step': page=changed_history_panel(page,'automation_step_data',status=model.FAIL)
    elif fault=='authority': page=changed_history_panel(page,'authority',status=model.FAIL)
    elif fault=='source': page=replace(page,source_errors=['private qualification fault'])
    monkeypatch.setattr(activation_fee_wait,'read_owned',lambda *_a,**_k:wait)
    current=projection_service._with_activation_fee_wait(None,page,now=NOW)
    assert presentation.health_facts(current)!={'active':[],'warnings':[]}


def test_unmatched_callback_cannot_replace_a_native_pending_result():
    _,_,raw=producer_panel(callback=True)
    assert retry_status.project_cycle_recovery(raw).availability is not None
    for changed in (dict(observation_callback=None),dict(failure_code='Other'),
            dict(failure_detail='guessed'),dict(latest_failure_at=NOW.isoformat(),diagnostic={}),
            dict(next_wake_at=NOW-timedelta(seconds=40)),
            dict(observation_callback={'started_at':NOW,'deadline':NOW}),
            dict(retry_phase='EXECUTE'),dict(plan_id='existing-plan')):
        assert retry_status.project_cycle_recovery(raw|changed).availability is None


def test_proof_attachment_order_has_an_executed_falsifier(monkeypatch):
    source=inspect.getsource(projection_service._with_activation_fee_wait)
    broken=source.replace('return project_planless_exposure(current)','return current')
    assert broken!=source
    namespace={}
    exec(compile(broken,'removed-cash-proof-projection-order','exec'),vars(projection_service),namespace)
    monkeypatch.setattr(projection_service,'_with_activation_fee_wait',namespace['_with_activation_fee_wait'])
    with pytest.raises(AssertionError,match='cash proof was attached'):
        test_full_native_producer_shape_is_healthy_only_after_owned_wait(monkeypatch,False)


def test_original_retry_failure_clock_has_an_executed_falsifier(monkeypatch):
    source=inspect.getsource(retry_status._native_cash_amount_retry)
    broken=source.replace('or not prepared <= failed < wake <= started < deadline',
        'or not prepared <= failed <= started < deadline')
    assert broken!=source
    namespace={}
    exec(compile(broken,'removed-native-callback-failure-before-wake','exec'),vars(retry_status),namespace)
    monkeypatch.setattr(retry_status,'_native_cash_amount_retry',namespace['_native_cash_amount_retry'])
    with pytest.raises(AssertionError):
        test_unmatched_callback_cannot_replace_a_native_pending_result()


def test_native_broker_guard_removal_is_detected(monkeypatch):
    source=inspect.getsource(presentation._native_cash_reconciliation_usable)
    broken=source.replace('and broker.broker_working_orders == 0','')
    assert broken!=source
    namespace={}
    exec(compile(broken,'removed-native-broker-working-guard','exec'),vars(presentation),namespace)
    monkeypatch.setattr(presentation,'_native_cash_reconciliation_usable',namespace['_native_cash_reconciliation_usable'])
    with pytest.raises(AssertionError):
        test_native_source_wait_does_not_hide_an_independent_fault(monkeypatch,False,'working')


class FixedClock:
    def __init__(self,connection): self.connection=connection
    def execute(self,query,params=None):
        if isinstance(query,str):
            query=query.replace('clock_timestamp()',"TIMESTAMPTZ '2026-11-17 04:03:14+00:00'")
        return self.connection.execute(query,params)
    def transaction(self): return self.connection.transaction()


@pytest.fixture
def callback_connection(connection,tmp_path,monkeypatch):
    scheduler_control(connection)
    connection.execute('ALTER TABLE sentinel_automation_control ADD COLUMN authority_verdict text, ADD COLUMN config_sha256 text')
    connection.execute("UPDATE sentinel_automation_control SET authority_verdict='PASS',config_sha256=repeat('f',64)")
    connection.execute('UPDATE sentinel_automation_lease SET expires_at=%s',(SQL_NOW+timedelta(hours=1),))
    connection.execute('CREATE TEMP TABLE sentinel_automation_cycles (cycle_id text,state text,plan_id text,decision_session date,'
        'control_generation bigint,certificate_sha256 text,deployment_id text,broker text,broker_account_id text,'
        'takeover_epoch bigint,config_sha256 text,last_fence_token bigint,updated_at timestamptz,'
        'next_wake_at timestamptz,execution_open_at timestamptz,failure_code text,failure_detail text,diagnostic jsonb)')
    connection.execute('CREATE TEMP TABLE sentinel_automation_cycle_events (cycle_id text,control_generation bigint)')
    connection.execute('CREATE TEMP TABLE sentinel_automation_service_instances (instance_id text,state text,'
        'heartbeat_at timestamptz,callback_started_at timestamptz,callback_deadline_at timestamptz)')
    cycle='a'*64
    diagnostic=dict(exception_type='sentinel.automation.model.NativeCashAmountWait',retry_phase='PREFLIGHT_RECOVER',
        availability_retry_unbounded=True,callback_failure='TRANSIENT_INFRASTRUCTURE',terminal_reason=None)
    connection.execute("INSERT INTO sentinel_automation_cycles VALUES (%s,'RETRY_WAIT',NULL,%s,8,repeat('b',64),"
        "'fixture','alpaca','PAFIXTURE',4,repeat('f',64),7,%s,%s,%s,NULL,NULL,%s::jsonb)",
        (cycle,SESSION,SQL_NOW-timedelta(seconds=2),SQL_NOW-timedelta(seconds=3),
         SQL_NOW+timedelta(hours=4),json.dumps(diagnostic)))
    connection.execute('INSERT INTO sentinel_automation_cycle_events VALUES (%s,9)',(cycle,))
    connection.execute("INSERT INTO sentinel_automation_service_instances VALUES ('fixture-worker','PREFLIGHT_RECOVER_CALLBACK',%s,%s,%s)",
        (SQL_NOW,SQL_NOW-timedelta(seconds=1),SQL_NOW+timedelta(seconds=60)))
    monkeypatch.setenv('SENTINEL_CASH_WAIT_STATE_DIR',str(tmp_path))
    clock=FixedClock(connection)
    wait=activation_fee_wait.publish_owned(clock,decision_session=SESSION,deadline=SQL_NOW+timedelta(hours=4),
        certificate_sha256=CERTIFICATE,now=SQL_NOW,reason='CASH_AMOUNT_PENDING',scheduler_owned=True,
        scheduler_owner=(9,'fixture-worker',7))
    assert wait is not None
    return clock,cycle


@pytest.mark.parametrize('change',[None,
    'DELETE FROM sentinel_automation_cycle_events',
    "UPDATE sentinel_automation_cycles SET broker_account_id='PAFOREIGN'",
    "UPDATE sentinel_automation_cycles SET config_sha256=repeat('e',64)",
    'UPDATE sentinel_automation_cycles SET last_fence_token=8',
    "UPDATE sentinel_automation_cycles SET failure_code='Other'",
    "UPDATE sentinel_automation_service_instances SET state='WAITING'",
    "UPDATE sentinel_automation_service_instances SET callback_deadline_at=TIMESTAMPTZ '2026-11-17 04:03:14+00:00'",
])
def test_real_sql_native_callback_requires_the_original_owner_and_adoption(callback_connection,change):
    clock,cycle=callback_connection
    assert cash_retry_callback.read_owned(clock,cycle) is not None
    if change is not None:
        clock.execute(change)
        assert cash_retry_callback.read_owned(clock,cycle) is None


def test_adoption_guard_has_a_real_sql_falsifier(callback_connection,monkeypatch):
    source=inspect.getsource(cash_retry_callback.read_owned)
    clause='''AND (c.control_generation=a.generation AND c.certificate_sha256=a.certificate_sha256
            OR EXISTS (SELECT 1 FROM sentinel_automation_cycle_events e
                WHERE e.cycle_id=c.cycle_id AND e.control_generation=a.generation))'''
    broken=source.replace(clause,'AND TRUE')
    assert broken!=source
    namespace={}
    exec(compile(broken,'removed-native-callback-adoption','exec'),vars(cash_retry_callback),namespace)
    monkeypatch.setattr(cash_retry_callback,'read_owned',namespace['read_owned'])
    with pytest.raises(AssertionError):
        test_real_sql_native_callback_requires_the_original_owner_and_adoption(
            callback_connection,'DELETE FROM sentinel_automation_cycle_events')
