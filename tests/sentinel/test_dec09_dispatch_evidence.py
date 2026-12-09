"""Opening receipt ownership, the callback registration gap and signed review."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from sentinel.automation import store
from sentinel.automation.model import ControlBinding
from sentinel.execution import journal, opening_display, retired_unsent
from sentinel.panel import composition, dispatch_start, model, projection_service, sources
from tests.sentinel.test_opening_display_observation import BOUND, CYCLE, PLAN, waiting_cycle
from tests.sentinel.test_opening_health_continuity import executing_panel
from tests.sentinel.test_operational_projection_service import conn, operational, pg, state  # noqa: F401
from tests.sentinel.test_operator_monitoring import db, issue369_pg  # noqa: F401
from tests.sentinel.test_panel_opening_cutoff import retired_buy, historical_run_db, historical_run_dsn  # noqa: F401
from tests.sentinel.test_paper_account_status import collect, fixture
from tests.support.panel_composition import compose_and_publish


def add_transition(db, before, after, fence):
    db.execute("""INSERT INTO sentinel_automation_cycle_events
        (cycle_id,from_state,to_state,control_generation,fence_token,detail)
        SELECT cycle_id,%s,%s,control_generation,%s,'{}' FROM sentinel_automation_cycles
        WHERE cycle_id=%s""", (before, after, fence, CYCLE))
    db.commit()


def reacquire(db):
    previous = store.acquire_lease(db, holder_id='fixture', lease_seconds=30, instance_state='WAITING')
    def attest(permit):
        store.record_authority_verdict(db, verdict='PASS', detail='private authority check',
            holder_id=permit.holder_id, fence_token=permit.fence_token, control_generation=permit.control_generation)
    attest(previous)
    checked = db.execute('SELECT authority_checked_at FROM sentinel_automation_control WHERE id=1').fetchone()[0]
    parked = store.park_lease(db, permit=previous, due=checked+timedelta(seconds=15),
        authority_checked_at=checked, authority_renewal_age=timedelta(minutes=4))
    assert parked is not None
    assert opening_display._scope(db, BOUND, collecting=True) is None
    permit = store.acquire_lease(db, holder_id='fixture', lease_seconds=30,
        instance_state='WAITING', respect_parked_owner=True)
    assert permit.fence_token > parked.fence_token > previous.fence_token
    assert opening_display._scope(db, BOUND, collecting=True) is None
    attest(permit)
    return permit


def test_new_holder_rechecks_native_positions_and_reuses_only_its_own_receipt(db, monkeypatch):
    provider = fixture(db, monkeypatch)
    bound = ControlBinding(deployment_id=BOUND[0], broker=BOUND[1], broker_account_id=BOUND[2],
        takeover_epoch=BOUND[3], certificate_sha256='a'*64, config_sha256='b'*64,
        rollout_mode='CONTROLLER', rollout_version=1)
    store.activate(db, binding=bound, actor='operator', reason='private opening test')
    control = store.release_kill(db, expected_binding=bound, actor='operator', reason='private opening test')
    seq = waiting_cycle(db)
    db.execute('UPDATE sentinel_automation_cycles SET control_generation=%s,next_wake_at=execute_at',
        (control.generation,))
    db.execute('UPDATE sentinel_automation_lease SET control_generation=%s', (control.generation,))
    add_transition(db, 'PLAN_READY', 'WAITING_OPEN', 2)
    monkeypatch.setattr(journal, 'load_observation_payload', lambda *_:
        dict(broker='alpaca', account_id='PAfixture', completeness='COMPLETE', positions=[]))
    assert collect(db, provider)
    original = opening_display.observed_at(db, cycle_id=CYCLE, plan_id=PLAN)
    assert original is not None
    permit = reacquire(db)
    assert opening_display.observed_at(db, cycle_id=CYCLE, plan_id=PLAN) is None
    provider.calls.clear()
    assert collect(db, provider)
    assert ('GET', '/v2/positions') in provider.calls
    renewed = opening_display.observed_at(db, cycle_id=CYCLE, plan_id=PLAN, reconciliation=seq)
    assert renewed is not None and renewed > original
    for mutation in (
            "UPDATE sentinel_automation_service_instances SET state='STANDBY'",
            "UPDATE sentinel_automation_service_instances SET last_error='failure'",
            "UPDATE sentinel_automation_service_instances SET heartbeat_at=clock_timestamp()+interval '3 seconds'",
            "UPDATE sentinel_automation_lease SET expires_at=clock_timestamp()",
            "UPDATE sentinel_automation_cycles SET next_wake_at=execute_at+interval '1 second'",
            "UPDATE sentinel_automation_cycles SET last_fence_token=last_fence_token+5",
            "UPDATE sentinel_automation_cycle_events SET fence_token=fence_token+1",
            "UPDATE sentinel_automation_control SET generation=generation+1"):
        with db.transaction(force_rollback=True):
            db.execute(mutation)
            assert opening_display.observed_at(db, cycle_id=CYCLE, plan_id=PLAN) is None
    db.execute("UPDATE sentinel_automation_cycles SET state='EXECUTING',last_fence_token=%s",
               (permit.fence_token,))
    assert opening_display.observed_at(db, cycle_id=CYCLE, plan_id=PLAN) == renewed


def test_old_authority_cannot_qualify_a_reacquired_fence(db, monkeypatch):
    original = inspect.getsource(opening_display._scope)
    guard = 'c.authority_checked_at BETWEEN l.acquired_at AND clock_timestamp()'
    assert original.count(guard) == 1
    scope = dict(vars(opening_display))
    exec(original.replace(guard, 'c.authority_checked_at<=clock_timestamp()'), scope)
    monkeypatch.setattr(opening_display, '_scope', scope['_scope'])
    with pytest.raises(AssertionError):
        test_new_holder_rechecks_native_positions_and_reuses_only_its_own_receipt(db, monkeypatch)


def test_active_opening_retires_only_the_exact_unsent_display_stub(retired_buy):
    db, cycle, observed, _, opened = retired_buy
    now = opened + timedelta(minutes=1, milliseconds=350)
    db.execute('CREATE TEMP TABLE sentinel_fills(client_key text)')
    db.execute('ALTER TABLE sentinel_automation_cycles ADD COLUMN failure_detail text, '
        'ADD COLUMN last_fence_token bigint DEFAULT 7, ADD COLUMN execution_close_at timestamptz')
    db.execute("UPDATE sentinel_automation_cycles SET state='EXECUTING',updated_at=execute_at,"
        "execution_close_at=execute_at+interval '6 hours' WHERE cycle_id=%s", (cycle['cycle_id'],))
    db.execute("""CREATE TEMP TABLE sentinel_automation_lease AS SELECT 1 id,86 control_generation,
        7 fence_token,'owner' holder_id,%s::timestamptz acquired_at,%s::timestamptz expires_at""",
        (opened, now+timedelta(hours=1)))
    cycle['state'] = 'EXECUTING'
    check = lambda: retired_unsent.only_retired_opening_display(db, cycle, observed, {'PLANNED':1}, now=now)
    assert check()
    assert not retired_unsent.only_retired_unsent_buys(db, cycle, observed, {'PLANNED':1}, now=now)
    for sql in ("UPDATE sentinel_automation_lease SET fence_token=8",
                "INSERT INTO sentinel_fills VALUES ('buy')",
                "UPDATE sentinel_commands SET state='UNKNOWN'",
                "INSERT INTO sentinel_commands(client_key,plan_id,state) VALUES ('new','new-plan','FILLED')",
                "UPDATE sentinel_automation_cycles SET last_clean_reconciliation_id=NULL",
                "UPDATE sentinel_command_events SET to_state='ACKNOWLEDGED' WHERE seq=2"):
        with db.transaction(force_rollback=True):
            db.execute(sql)
            assert not check()
    now = opened+timedelta(minutes=11)
    assert not check()


def test_native_registration_handoff_requires_the_exact_running_owner_and_event(db, monkeypatch):
    fixture(db, monkeypatch)
    waiting_cycle(db, until=timedelta(seconds=-2))
    now = db.execute('SELECT clock_timestamp()').fetchone()[0]
    timing = db.execute("UPDATE sentinel_automation_cycles SET state='EXECUTING',updated_at=%s "
        "RETURNING execute_at", (now,)).fetchone()[0]
    db.execute("UPDATE sentinel_automation_lease SET expires_at=%s", (now+timedelta(minutes=1),))
    store.register_instance(db, instance_id='fixture', state='WAITING', next_wake_at=now+timedelta(seconds=1))
    store.record_authority_verdict(db, verdict='PASS', detail='private opening fixture', holder_id='fixture',
        control_generation=1, fence_token=2)
    add_transition(db, 'WAITING_OPEN', 'EXECUTING', 2)
    run = SimpleNamespace(intent=SimpleNamespace(execute_at=timing, cycle_id=CYCLE, plan_id=PLAN), updated_at=now)
    assert dispatch_start._current(db, run)
    for sql in ("UPDATE sentinel_automation_service_instances SET state='FAILED'",
                "UPDATE sentinel_automation_cycle_events SET from_state='RETRY_WAIT'",
                "UPDATE sentinel_automation_lease SET fence_token=fence_token+1",
                "UPDATE sentinel_automation_control SET kill_switch_engaged=true",
                "UPDATE sentinel_automation_cycles SET failure_code='BROKER_REFUSED'",
                "UPDATE sentinel_observations SET runtime_state='BLOCKED'"):
        with db.transaction(force_rollback=True):
            db.execute(sql)
            assert not dispatch_start._current(db, run)
    store.register_instance(db, instance_id='fixture', state='EXECUTE_CALLBACK',
        next_wake_at=None, callback_deadline_seconds=30)
    assert dispatch_start._current(db, run)


def dispatch_panel(*, now, execute):
    from unittest.mock import patch
    from tests.sentinel import test_opening_health_continuity as opening

    with patch.object(opening, 'NOW', now), patch.object(opening, 'OPEN', execute):
        page = executing_panel(stale_broker=True)
    trading = page.row('trading_run')
    intent = trading.trading_run.intent.model_copy(update={'execute_at': execute,
        'effective_session':now.astimezone(ZoneInfo('America/New_York')).date()})
    started = execute + timedelta(milliseconds=120)
    run = trading.trading_run.model_copy(update={'intent':intent, 'updated_at':started})
    broker = page.row('broker')
    changes = {'trading_run':replace(trading, trading_run=run, as_of=started),
        'broker':replace(broker, operational_fact=None, recovery=None,
                         valid_until=broker.as_of+timedelta(minutes=10))}
    for key in ('automation_cycle','automation_step_transport','automation_step_open'):
        row = page.row(key)
        changes[key] = replace(row, as_of=started, recovery=replace(row.recovery,
            deadline=now+timedelta(hours=1)) if row.recovery else None)
    return replace(page, rows=[changes.get(row.key,row) for row in page.rows])


@pytest.mark.parametrize('late', [False, True])
def test_registration_race_cannot_sign_a_broker_failure(operational, monkeypatch, late):
    db, owner, _ = operational
    execute = datetime.now(timezone.utc) - timedelta(seconds=1)
    monkeypatch.setattr(sources,'build_panel',lambda **_: dispatch_panel(now=datetime.now(timezone.utc),execute=execute))
    # The separate PostgreSQL ownership oracle above exercises the exact SQL.
    monkeypatch.setattr(dispatch_start, '_current', lambda *_: True)
    name = 'dec09-opening'
    if late:
        with monkeypatch.context() as initial:
            initial.setattr(dispatch_start, 'recollect', lambda *_, **__: False)
            composition.collect(db.info.dsn, owner, '/tmp', name)
    with pytest.raises(projection_service.CollectionSuperseded, match='opening handoff'):
        if late:
            projection_service.publish_once(db.info.dsn, owner, '/tmp', name)
        else:
            compose_and_publish(db.info.dsn, owner, '/tmp', name)
    assert state(db) is None
    assert db.execute('SELECT count(*) FROM sentinel_dashboard_review_events').fetchone()[0] == 0


def test_exhausted_handoff_keeps_its_original_incident_and_detects_omission(operational, monkeypatch):
    db, owner, _ = operational
    execute = datetime.now(timezone.utc) - timedelta(seconds=31)
    def build(**_):
        return dispatch_panel(now=datetime.now(timezone.utc), execute=execute)
    monkeypatch.setattr(sources, 'build_panel', build)
    monkeypatch.setattr(dispatch_start, '_current', lambda *_: True)
    compose_and_publish(db.info.dsn, owner, '/tmp', 'stalled-opening')
    assert 'broker' in state(db)['active']
    source = inspect.getsource(dispatch_start.recollect)
    bound = ' < run.intent.execute_at + timedelta(seconds=MAX_SECONDS)'
    assert source.count(bound) == 1
    scope = dict(vars(dispatch_start))
    exec(source.replace(bound,''), scope)
    assert scope['recollect'](build(), conn=db)
    assert not dispatch_start.recollect(build(), conn=db)


@pytest.mark.parametrize('fault', ['fresh','nonlocal','negative','unknown','working','authority','paper','order'])
def test_dispatch_recollection_refuses_independent_or_explicit_evidence(monkeypatch, fault):
    from tests.sentinel.test_opening_progress_source import dispatch_order
    now = datetime.now(timezone.utc)
    page = dispatch_panel(now=now, execute=now-timedelta(seconds=1))
    rows = {row.key: row for row in page.rows}
    if fault == 'nonlocal':
        page = replace(page, local_paper_mode=False)
    elif fault == 'fresh':
        stamp = now-timedelta(minutes=1)
        rows['broker'] = replace(rows['broker'], as_of=stamp, valid_until=stamp+timedelta(minutes=10))
    elif fault in {'negative', 'unknown'}:
        rows['broker'] = replace(rows['broker'], status=model.FAIL if fault=='negative' else model.UNKNOWN)
    elif fault == 'working':
        rows['broker'] = replace(rows['broker'], broker_working_orders=1)
    elif fault == 'authority':
        rows['authority'] = replace(rows['authority'], status=model.UNKNOWN)
    elif fault == 'paper':
        rows['paper_reconciliation'] = replace(rows['paper_reconciliation'], status=model.FAIL)
    else:
        run = rows['trading_run'].trading_run
        rows['trading_run'] = replace(rows['trading_run'],
            trading_run=run.model_copy(update={'orders':[dispatch_order('UNKNOWN')]}))
    monkeypatch.setattr(dispatch_start, '_current', lambda *_: pytest.fail('unexpected native handoff read'))
    assert not dispatch_start.recollect(replace(page, rows=list(rows.values())), conn=object())
