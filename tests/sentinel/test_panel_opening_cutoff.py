"""The November 16 result stays visible while the next plan prepares."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from sentinel import local_paper, paper_plan_preview
from sentinel.execution import fractional_progress, journal
from sentinel.execution.contract import OrderTerms
from sentinel.panel import authority_reader, model, observer_codec, overview, presentation, sources
from sentinel.panel.verification_monitor import paper_unknown
from tests.sentinel.test_fractional_plan_preview import inputs
from tests.sentinel.test_panel_trading_run import historical_run_db, historical_run_dsn  # noqa: F401

OPENED = datetime(2026, 11, 16, 14, 30, tzinfo=timezone.utc)
ENDED = OPENED+timedelta(minutes=10)


@pytest.fixture
def terminal(monkeypatch):
    plan, sizing = inputs()
    plan.update(decision_session=date(2026, 11, 13), effective_session=date(2026, 11, 16),
        created_at=OPENED-timedelta(hours=48), execute_at=OPENED+timedelta(minutes=1),
        valid_until=ENDED+timedelta(hours=14))
    sizing.update(decision_session='2026-11-13')
    sizing['broker_observation']['observed_at'] = (OPENED-timedelta(hours=48)).isoformat()
    intent = paper_plan_preview.project_original_intent(plan, sizing)
    filled = model.RunOrder(security_id='mtd', ticker='MTD', client_key='mtd-command',
        broker_order_id='mtd-order', side='BUY', quantity=None, notional=Decimal('1340.19'),
        filled_quantity=Decimal('0.771706809'), state='FILLED', observed_at=ENDED-timedelta(minutes=2),
        filled_average_price=Decimal('1736.644'), order_terms=OrderTerms(order_type='market').to_dict())
    run = model.TradingRun(intent=intent, state='SUPERSEDED',
        updated_at=ENDED, completed_at=ENDED, orders=[filled])
    diagnostic = dict(clean=True, runtime_state='RUNNING', unresolved=[], foreign_orders=[],
        foreign_positions=[], restricted_securities={}, observation_id=528,
        expected={'mtd': '0.771706809'}, actionable_deltas=[dict(security_id='crl', remaining='0')])
    row = (ENDED-timedelta(seconds=1), 'RUNNING', 'COMPLETE')
    observation = dict(completeness='COMPLETE', broker=plan['broker'], account_id=plan['broker_account_id'],
        positions=[dict(security_id='mtd', quantity='0.771706809')], orders=[dict(state='FILLED')])
    conn = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: row))
    monkeypatch.setattr(local_paper, 'require_bound_account', lambda _: True)
    monkeypatch.setattr(journal, 'load_observation_payload', lambda *_: observation)
    return conn, plan, run, diagnostic, observation


def proof(terminal):
    conn, plan, run, diagnostic, _ = terminal
    return sources._opening_cutoff_progress(conn, plan, run, ('528', model.OPENING_CUTOFF, diagnostic),
        {'crl': fractional_progress.purchase_notional(Decimal('1338.66'))})


@pytest.fixture
def retired_buy(historical_run_db, monkeypatch):
    conn, _ = historical_run_db
    observed = datetime(2026, 11, 25, 21, 21, tzinfo=timezone.utc)
    market_open = datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc)
    cycle = dict(cycle_id='new-cycle', plan_id='new-plan', state='WAITING_OPEN',
                 next_wake_at=market_open+timedelta(minutes=1))
    observation = dict(sequence=644, observed_at=observed,
                       completeness='COMPLETE', runtime_state='RUNNING')
    conn.execute("ALTER TABLE sentinel_automation_control ADD COLUMN authority_verdict text DEFAULT 'PASS'")
    conn.execute('ALTER TABLE sentinel_automation_cycles ADD COLUMN next_wake_at timestamptz, '
                 'ADD COLUMN execution_open_at timestamptz')
    conn.execute("""CREATE TEMP TABLE sentinel_observations (
        seq bigint PRIMARY KEY,observed_at timestamptz,runtime_state text,completeness text);
        CREATE TEMP TABLE sentinel_commands (
        client_key text,plan_id text,state text,side text,filled_quantity numeric,broker_order_id text,
        deployment_id text,broker text,broker_account_id text,takeover_epoch bigint);
        CREATE TEMP TABLE sentinel_command_events (
        seq bigint,client_key text,from_state text,to_state text,filled_quantity numeric,
        detail text,at timestamptz)""")
    conn.execute("UPDATE sentinel_execution_plans SET decision_session='2026-11-24',effective_session='2026-11-25'")
    conn.execute("""UPDATE sentinel_automation_cycles SET state='SUPERSEDED',
        decision_session='2026-11-24',effective_session='2026-11-25',control_generation=86,
        execute_at='2026-11-25T14:31Z',completed_at='2026-11-25T14:43Z',
        failure_code=%s,last_clean_reconciliation_id='641',diagnostic=%s""",
        (model.OPENING_CUTOFF, Jsonb(dict(clean=True, unresolved=[], foreign_orders=[],
               foreign_positions=[], restricted_securities={}, expected={}, observed={}))))
    conn.execute("""INSERT INTO sentinel_execution_plans VALUES(
        'new-plan',%s,'2026-11-25','2026-11-27','{}','alpaca','paper','deployment',1,NULL)""",
        (observed,))
    conn.execute("""INSERT INTO sentinel_automation_cycles (
        cycle_id,state,execute_at,next_wake_at,execution_open_at,plan_id,
        decision_session,effective_session,control_generation,deployment_id,broker,broker_account_id,
        takeover_epoch,certificate_sha256,config_sha256,historical_state_only,last_clean_reconciliation_id)
        VALUES ('new-cycle','WAITING_OPEN',%s,%s,%s,'new-plan',
        '2026-11-25','2026-11-27',86,'deployment','alpaca','paper',1,'new-cert','new-config',false,'644')""",
        (cycle['next_wake_at'], cycle['next_wake_at'], market_open))
    conn.execute("""INSERT INTO sentinel_observations VALUES
        (641,'2026-11-25T14:42Z','RUNNING','COMPLETE'),(644,%s,'RUNNING','COMPLETE')""",
        (observed,))
    conn.execute("""INSERT INTO sentinel_commands VALUES
        ('buy','old-plan','PLANNED','BUY',0,NULL,'deployment','alpaca','paper',1);
        INSERT INTO sentinel_command_events VALUES
        (1,'buy',NULL,'PLANNED',0,NULL,'2026-11-25T14:31Z'),
        (2,'buy','PLANNED','SEND_PENDING',0,NULL,'2026-11-25T14:39Z'),
        (3,'buy','SEND_PENDING','PLANNED',0,'PRE_TRANSPORT_CHECKPOINT_RESTORED: cutoff','2026-11-25T14:40Z')""")
    accounts = {}
    for seq in (641, 644):
        accounts[seq] = dict(completeness='COMPLETE', broker='alpaca', account_id='paper',
                             orders=[], exact_evidence=[])
    monkeypatch.setattr(journal, 'load_observation_payload', lambda _conn, seq: accounts[seq])
    return conn, cycle, observation, accounts, market_open


@pytest.mark.parametrize('fault', [None, 'sent', 'fill', 'native', 'wrong-key', 'unknown'])
def test_retired_cutoff_requires_each_extra_key_and_original_observation(retired_buy, fault):
    from sentinel.execution import retired_unsent
    conn, cycle, _, accounts, _ = retired_buy
    conn.execute("CREATE TEMP TABLE sentinel_fills(client_key text)")
    conn.execute("UPDATE sentinel_automation_cycles SET state='RECONCILING' WHERE cycle_id='new-cycle'")
    conn.execute("INSERT INTO sentinel_commands(client_key,state,plan_id) VALUES ('current','PLANNED','new-plan')")
    if fault == 'sent':
        conn.execute("DELETE FROM sentinel_command_events WHERE seq=3")
    elif fault == 'fill':
        conn.execute("INSERT INTO sentinel_fills VALUES ('buy')")
    elif fault == 'native':
        accounts[641]['orders'] = [dict(client_key='buy', state='FILLED')]
    elif fault == 'unknown':
        conn.execute("INSERT INTO sentinel_commands(client_key,state) VALUES ('other','UNKNOWN')")
    assert retired_unsent.retired_at_cutoff(conn, SimpleNamespace(**cycle),
        current_keys={'current'}, retired_keys={'wrong' if fault == 'wrong-key' else 'buy'},
        deadline=None) == (fault is None)


def replace_waiting_plan_on_activation(conn):
    conn.execute("""
        INSERT INTO sentinel_execution_plans VALUES(
            'replaced-plan','2026-11-25T21:22Z','2026-11-25','2026-11-27',
            '{}','alpaca','paper','deployment',1,'new-plan');
        UPDATE sentinel_execution_plans SET superseded_by='replaced-plan' WHERE plan_id='old-plan';
        UPDATE sentinel_automation_cycles SET control_generation=82 WHERE cycle_id='old-cycle';
    """)


@pytest.fixture(params=[False, True], ids=['same-control', 'reactivated-successor'])
def completed_retired_buy(retired_buy, request):
    conn, cycle, observation, accounts, opened = retired_buy
    execute = opened+timedelta(minutes=1)
    observed = execute+timedelta(seconds=95)
    completed = execute+timedelta(seconds=104)
    conn.execute('CREATE TEMP TABLE sentinel_fills(client_key text)')
    conn.execute('ALTER TABLE sentinel_automation_cycles ADD COLUMN failure_detail text')
    conn.execute("UPDATE sentinel_automation_cycles SET state='SUCCEEDED',completed_at=%s,"
                 "last_clean_reconciliation_id='644' WHERE cycle_id='new-cycle'", (completed,))
    conn.execute('UPDATE sentinel_observations SET observed_at=%s WHERE seq=644',
                 (observed-timedelta(seconds=5),))
    conn.execute("INSERT INTO sentinel_observations VALUES (645,%s,'RUNNING','COMPLETE')", (observed,))
    accounts[645] = dict(accounts[644])
    for value in accounts.values():
        value['positions'] = [dict(broker_id='held', quantity='1')]
    cycle.update(state='SUCCEEDED', decision_session='2026-11-25', next_wake_at=None)
    observation.update(sequence=645, observed_at=observed)
    if request.param:
        conn.execute("""INSERT INTO sentinel_execution_plans VALUES (
            'activation-plan',%s,'2026-11-25','2026-11-27','{}','alpaca','paper','deployment',1,NULL)""", (observed,))
        conn.execute("""
            UPDATE sentinel_execution_plans SET superseded_by='activation-plan' WHERE plan_id='new-plan';
            UPDATE sentinel_automation_control SET generation=90,certificate_sha256='activation-cert',
                config_sha256='activation-config'""")
    return conn, cycle, observation, accounts, completed+timedelta(minutes=11)


def test_completed_cycle_retains_original_idle_deadline_with_retired_stub(completed_retired_buy):
    from sentinel.execution import retired_unsent
    conn, cycle, observation, _, now = completed_retired_buy
    assert sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)
    assert not retired_unsent.only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)
    boundary = sources._runtime_valid_until(cycle, observation['observed_at'], broker_fact=True)
    row = model.broker_row(available=True, positions=1, completeness='COMPLETE', runtime_state='RUNNING',
        working_orders=0, active_commands=0, uncertain_commands=0, command_counts={'PLANNED':1},
        as_of=observation['observed_at'], valid_until=boundary)
    assert boundary > now and row.effective_status(now) == model.OK
    assert row.as_of == observation['observed_at'] and row.is_stale(boundary+timedelta(microseconds=1))


@pytest.mark.parametrize('fault', ['failed','failure','future','clean-missing','clean-incomplete',
    'clean-before-open','clean-after-completion','latest-incomplete','newer','positions','native-clean',
    'native-latest','fill','unknown','current','transport','binding','lineage','control'])
def test_completed_retirement_keeps_each_native_and_lifecycle_guard(completed_retired_buy, fault):
    conn, cycle, observation, accounts, now = completed_retired_buy
    changes = {
        'failed': "UPDATE sentinel_automation_cycles SET state='FAILED' WHERE cycle_id='new-cycle'",
        'failure': "UPDATE sentinel_automation_cycles SET failure_code='FAILED' WHERE cycle_id='new-cycle'",
        'future': "UPDATE sentinel_automation_cycles SET completed_at=completed_at+interval '1 day' WHERE cycle_id='new-cycle'",
        'clean-missing': "UPDATE sentinel_automation_cycles SET last_clean_reconciliation_id=NULL WHERE cycle_id='new-cycle'",
        'clean-incomplete': "UPDATE sentinel_observations SET completeness='INCONSISTENT' WHERE seq=644",
        'clean-before-open': "UPDATE sentinel_observations SET observed_at='2026-11-27T14:30Z' WHERE seq=644",
        'clean-after-completion': "UPDATE sentinel_observations SET observed_at=observed_at+interval '1 day' WHERE seq=644",
        'latest-incomplete': "UPDATE sentinel_observations SET runtime_state='RECONCILING' WHERE seq=645",
        'newer': "INSERT INTO sentinel_observations VALUES (646,'2026-11-27T14:35Z','RUNNING','COMPLETE')",
        'fill': "INSERT INTO sentinel_fills VALUES ('buy')",
        'unknown': "INSERT INTO sentinel_commands(client_key,state) VALUES ('other','UNKNOWN')",
        'current': "UPDATE sentinel_commands SET plan_id='new-plan'",
        'transport': 'DELETE FROM sentinel_command_events WHERE seq=3',
        'binding': 'UPDATE sentinel_account_binding SET takeover_epoch=2',
        'lineage': "UPDATE sentinel_execution_plans SET superseded_by=NULL WHERE plan_id='old-plan'",
        'control': 'UPDATE sentinel_automation_control SET kill_switch_engaged=true',
    }
    if fault in changes:
        conn.execute(changes[fault])
    elif fault == 'positions':
        accounts[645]['positions'] = []
    else:
        accounts[644 if fault == 'native-clean' else 645]['orders'] = [dict(client_key='buy',state='FILLED')]
    assert not sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)


def test_completed_guard_omission_falsifier(completed_retired_buy, monkeypatch):
    import inspect
    from sentinel.execution import retired_unsent
    source = inspect.getsource(retired_unsent.only_retired_for_display)
    assert "AND c.failure_code IS NULL AND c.failure_detail IS NULL" in source
    scope = dict(retired_unsent.__dict__)
    exec(source.replace("AND c.failure_code IS NULL AND c.failure_detail IS NULL", ''), scope)
    monkeypatch.setattr(sources, '_only_retired_unsent_buys', scope['only_retired_for_display'])
    with pytest.raises(AssertionError):
        test_completed_retirement_keeps_each_native_and_lifecycle_guard(completed_retired_buy, 'failure')


@pytest.mark.parametrize('fault', [None, 'decision', 'effective', 'account', 'deployment',
    'broker', 'takeover', 'missing', 'loop', 'future-generation', 'disabled', 'authority'])
def test_activation_successor_chain_is_same_session_and_owner(completed_retired_buy, fault):
    conn, cycle, observation, _, now = completed_retired_buy
    final = conn.execute("SELECT plan_id FROM sentinel_execution_plans WHERE superseded_by IS NULL").fetchone()[0]
    conn.execute("UPDATE sentinel_execution_plans SET superseded_by='middle-plan' WHERE plan_id=%s", (final,))
    conn.execute("""INSERT INTO sentinel_execution_plans VALUES
        ('middle-plan','2026-11-27T15:00Z','2026-11-25','2026-11-27','{}','alpaca','paper','deployment',1,'final-plan'),
        ('final-plan','2026-11-27T15:00Z','2026-11-25','2026-11-27','{}','alpaca','paper','deployment',1,NULL)""")
    changes = {
        'decision': "UPDATE sentinel_execution_plans SET decision_session='2026-11-24' WHERE plan_id='middle-plan'",
        'effective': "UPDATE sentinel_execution_plans SET effective_session='2026-11-30' WHERE plan_id='middle-plan'",
        'account': "UPDATE sentinel_execution_plans SET broker_account_id='other' WHERE plan_id='middle-plan'",
        'deployment': "UPDATE sentinel_execution_plans SET deployment_id='other' WHERE plan_id='middle-plan'",
        'broker': "UPDATE sentinel_execution_plans SET broker='other' WHERE plan_id='middle-plan'",
        'takeover': "UPDATE sentinel_execution_plans SET takeover_epoch=2 WHERE plan_id='middle-plan'",
        'missing': "DELETE FROM sentinel_execution_plans WHERE plan_id='middle-plan'",
        'loop': "UPDATE sentinel_execution_plans SET superseded_by='middle-plan' WHERE plan_id='middle-plan'",
        'future-generation': """UPDATE sentinel_automation_cycles SET control_generation=91 WHERE cycle_id='new-cycle';
            UPDATE sentinel_automation_control SET certificate_sha256='new-cert',config_sha256='new-config'""",
        'disabled': "UPDATE sentinel_automation_control SET enabled=false",
        'authority': "UPDATE sentinel_automation_control SET authority_verdict='FAIL'",
    }
    if fault is not None:
        conn.execute(changes[fault])
    assert sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now) == (fault is None)


def test_activation_completed_generation_guard_omission_is_detected(completed_retired_buy, monkeypatch):
    import inspect
    from sentinel.execution import retired_unsent
    original = inspect.getsource(retired_unsent._retired_evidence)
    guard = 'waiting.control_generation BETWEEN 1 AND control.generation'
    assert original.count(guard) == 1
    scope = dict(retired_unsent.__dict__)
    exec(original.replace(guard, 'waiting.control_generation>=1'), scope)
    monkeypatch.setattr(retired_unsent, '_retired_evidence', scope['_retired_evidence'])
    with pytest.raises(AssertionError):
        test_activation_successor_chain_is_same_session_and_owner(completed_retired_buy, 'future-generation')


@pytest.mark.parametrize('field', ['certificate_sha256', 'config_sha256'])
def test_same_generation_completion_still_requires_exact_authority(completed_retired_buy, field):
    conn, cycle, observation, _, now = completed_retired_buy
    conn.execute("""UPDATE sentinel_automation_control SET generation=86,
        certificate_sha256='new-cert',config_sha256='new-config'""")
    assert sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)
    conn.execute(f"UPDATE sentinel_automation_control SET {field}='different'")
    assert not sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)


@pytest.fixture
def closing_retired_buy(completed_retired_buy):
    from copy import deepcopy
    from sentinel.feed import calendar
    conn, _, observation, accounts, _ = completed_retired_buy
    closed = calendar.session_window('2026-11-27')[1]
    opened = calendar.session_window('2026-11-30')[0]
    conn.execute('ALTER TABLE sentinel_automation_cycles ADD COLUMN prepare_at timestamptz')
    conn.execute("""INSERT INTO sentinel_automation_cycles (
        cycle_id,state,prepare_at,execution_open_at,plan_id,decision_session,effective_session,
        control_generation,deployment_id,broker,broker_account_id,takeover_epoch,
        certificate_sha256,config_sha256,historical_state_only,last_clean_reconciliation_id)
        VALUES ('closing','REFRESHING_DATA',%s,%s,NULL,'2026-11-27','2026-11-30',86,
        'deployment','alpaca','paper',1,'new-cert','new-config',false,'646')""", (closed, opened))
    conn.execute("""UPDATE sentinel_automation_cycles c SET control_generation=a.generation,
        certificate_sha256=a.certificate_sha256,config_sha256=a.config_sha256
        FROM sentinel_automation_control a WHERE c.cycle_id='closing' AND a.id=1""")
    fresh = closed+timedelta(seconds=2)
    conn.execute("INSERT INTO sentinel_observations VALUES (646,%s,'RUNNING','COMPLETE')", (fresh,))
    accounts[646] = deepcopy(accounts[645])
    observation.update(sequence=646, observed_at=fresh)
    cycle = dict(cycle_id='closing', state='REFRESHING_DATA', plan_id=None,
                 prepare_at=closed, execution_open_at=opened, decision_session='2026-11-27')
    return conn, cycle, observation, accounts, closed+timedelta(minutes=12)


@pytest.mark.parametrize('state', ['DISCOVERED','REFRESHING_DATA','PREPARING','PLAN_READY','RETRY_WAIT'])
def test_close_keeps_proved_retirement_and_original_observation_boundary(closing_retired_buy, state):
    conn, cycle, observation, _, now = closing_retired_buy
    cycle['state'] = state
    conn.execute("UPDATE sentinel_automation_cycles SET state=%s WHERE cycle_id='closing'", (state,))
    if state == 'RETRY_WAIT':
        cycle['retry_phase'] = 'REFRESH'
        conn.execute("UPDATE sentinel_automation_cycles SET failure_code='ClosingDataPending',"
                     "diagnostic=%s WHERE cycle_id='closing'", (Jsonb({'retry_phase':'REFRESH'}),))
    assert sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)
    boundary = sources._runtime_valid_until(cycle, observation['observed_at'], broker_fact=True)
    if state in {'REFRESHING_DATA','RETRY_WAIT'}:
        assert boundary == cycle['execution_open_at']
        assert boundary > observation['observed_at']+timedelta(minutes=10)
    old = cycle['prepare_at']-timedelta(hours=4)
    assert sources._runtime_valid_until(cycle, old, broker_fact=True) == cycle['prepare_at']
    recovery = model.RecoveryEvidence(phase='BROKER_PREFLIGHT_REFRESH', automatic=True,
                                     deadline=now+timedelta(seconds=20))
    row = model.broker_row(available=True, positions=1, completeness='COMPLETE', runtime_state='RUNNING',
        working_orders=0, active_commands=0, uncertain_commands=0, command_counts={'PLANNED':1},
        as_of=old, valid_until=cycle['prepare_at'], recovery=recovery)
    assert row.effective_status(now) == model.WARN
    assert replace(row, recovery=None).effective_status(now) == model.FAIL
    assert row.effective_status(recovery.deadline+timedelta(microseconds=1)) == model.FAIL


@pytest.mark.parametrize('fault', ['current-plan','killed','generation','binding','failure','historical',
    'before-close','following-open','wrong-session','wrong-effective','wrong-open','wrong-prior','ambiguous','unknown','current-command',
    'positions','transport','fill','retry-phase'])
def test_planless_close_retirement_refuses_changed_or_unproved_scope(closing_retired_buy, fault):
    conn, cycle, observation, accounts, now = closing_retired_buy
    changes = {
        'current-plan': "UPDATE sentinel_automation_cycles SET plan_id='new-plan' WHERE cycle_id='closing'",
        'killed': 'UPDATE sentinel_automation_control SET kill_switch_engaged=true',
        'generation': 'UPDATE sentinel_automation_control SET generation=87',
        'binding': "UPDATE sentinel_automation_cycles SET takeover_epoch=2 WHERE cycle_id='closing'",
        'failure': "UPDATE sentinel_automation_cycles SET failure_code='DATA_INTEGRITY' WHERE cycle_id='closing'",
        'historical': "UPDATE sentinel_automation_cycles SET historical_state_only=true WHERE cycle_id='closing'",
        'wrong-session': "UPDATE sentinel_automation_cycles SET decision_session='2026-11-30' WHERE cycle_id='closing'",
        'wrong-effective': "UPDATE sentinel_automation_cycles SET effective_session='2026-12-01' WHERE cycle_id='closing'",
        'wrong-open': "UPDATE sentinel_automation_cycles SET execution_open_at=execution_open_at+interval '1 day' WHERE cycle_id='closing'",
        'wrong-prior': "UPDATE sentinel_automation_cycles SET effective_session='2026-11-25' WHERE cycle_id='new-cycle'",
        'unknown': "INSERT INTO sentinel_commands(client_key,state) VALUES ('other','UNKNOWN')",
        'current-command': "INSERT INTO sentinel_commands(client_key,state) VALUES ('other','PLANNED')",
        'transport': 'DELETE FROM sentinel_command_events WHERE seq=3',
        'fill': "INSERT INTO sentinel_fills VALUES ('buy')",
        'retry-phase': """UPDATE sentinel_automation_cycles SET state='RETRY_WAIT',failure_code='ClosingDataPending',
                       diagnostic='{"retry_phase":"EXECUTE"}' WHERE cycle_id='closing'""",
    }
    if fault in changes:
        conn.execute(changes[fault])
    elif fault == 'positions':
        accounts[646]['positions'] = []
    elif fault == 'before-close':
        now = cycle['prepare_at']-timedelta(microseconds=1)
    elif fault == 'following-open':
        now = cycle['execution_open_at']
    else:
        conn.execute("CREATE TEMP TABLE duplicate AS SELECT * FROM sentinel_automation_cycles WHERE cycle_id='new-cycle'")
        conn.execute("UPDATE duplicate SET cycle_id='duplicate'; INSERT INTO sentinel_automation_cycles SELECT * FROM duplicate")
    assert not sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)


def test_close_clock_and_retirement_scope_omission_falsifiers(closing_retired_buy, monkeypatch):
    import inspect
    from sentinel.execution import retired_unsent
    source = inspect.getsource(retired_unsent._completed_close_anchor)
    scope = dict(retired_unsent.__dict__)
    guard = 'AND closing.prepare_at<=%s AND %s<closing.execution_open_at'
    assert guard in source
    exec(source.replace(guard, 'AND %s IS NOT NULL AND %s IS NOT NULL'), scope)
    monkeypatch.setattr(retired_unsent, '_completed_close_anchor', scope['_completed_close_anchor'])
    with pytest.raises(AssertionError):
        test_planless_close_retirement_refuses_changed_or_unproved_scope(closing_retired_buy, 'following-open')


def test_old_broker_observation_cannot_inherit_new_cycle_wake(monkeypatch):
    import inspect
    due = datetime(2026, 12, 1, 21, tzinfo=timezone.utc)
    cycle = dict(state='DISCOVERED', plan_id=None, prepare_at=due,
                 next_wake_at=due+timedelta(minutes=1), decision_session='2026-12-01')
    def oracle():
        assert sources._runtime_valid_until(cycle, due-timedelta(hours=4), broker_fact=True) == due
    oracle()
    source = inspect.getsource(sources._runtime_valid_until)
    scope = dict(sources.__dict__)
    exec(source.replace('and fact_at < due):', 'and False):'), scope)
    monkeypatch.setattr(sources, '_runtime_valid_until', scope['_runtime_valid_until'])
    with pytest.raises(AssertionError):
        oracle()


def advance_waiting_plan_across_sessions(retired_buy, revisions):
    conn, cycle, observation, accounts, _ = retired_buy
    observed = datetime(2026, 11, 28, 1, 35, tzinfo=timezone.utc)
    opened = datetime(2026, 11, 30, 14, 30, tzinfo=timezone.utc)
    cycle['next_wake_at'] = opened + timedelta(minutes=1)
    observation['observed_at'] = observed
    conn.execute("UPDATE sentinel_observations SET observed_at=%s WHERE seq=644", (observed,))
    conn.execute("UPDATE sentinel_execution_plans SET decision_session='2026-11-27',"
                 "effective_session='2026-11-30',created_at=%s WHERE plan_id='new-plan'", (observed,))
    conn.execute("UPDATE sentinel_automation_cycles SET decision_session='2026-11-27',"
                 "effective_session='2026-11-30',execute_at=%s,next_wake_at=%s,execution_open_at=%s "
                 "WHERE cycle_id='new-cycle'", (cycle['next_wake_at'], cycle['next_wake_at'], opened))
    for index in range(revisions):
        next_plan = 'new-plan' if index == revisions-1 else f'revision-{index+1}'
        decision, effective = ('2026-11-27','2026-11-30') if index == revisions-1 else (
            '2026-11-25','2026-11-27')
        conn.execute("INSERT INTO sentinel_execution_plans VALUES "
            "(%s,%s,%s,%s,'{}','alpaca','paper','deployment',1,%s)",
            (f'revision-{index}', observed-timedelta(minutes=revisions-index), decision, effective, next_plan))
    conn.execute("UPDATE sentinel_execution_plans SET superseded_by='revision-0' WHERE plan_id='old-plan'")
    return conn, cycle, observation, accounts, opened


@pytest.mark.parametrize('revisions', [1, 6, 40])
def test_retired_buy_survives_holiday_and_repeated_activations(retired_buy, revisions):
    conn, cycle, observation, _, _ = advance_waiting_plan_across_sessions(retired_buy, revisions)
    now = observation['observed_at'] + timedelta(hours=1)
    assert sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=now)
    boundary = sources._runtime_valid_until(cycle, observation['observed_at'], broker_fact=True)
    row = model.broker_row(available=True, positions=16, completeness='COMPLETE', runtime_state='RUNNING',
        working_orders=0, active_commands=0, uncertain_commands=0, command_counts={'PLANNED':1},
        as_of=observation['observed_at'], valid_until=boundary)
    assert boundary == cycle['next_wake_at']
    assert row.effective_status(now) == model.OK
    assert not row.is_stale(now) and row.is_stale(boundary+timedelta(microseconds=1))
    assert not sources._only_retired_unsent_buys(conn, cycle, observation, {'PLANNED':1}, now=boundary)


@pytest.mark.parametrize('fault', ['backward-decision','backward-execution','future-decision',
    'future-execution','foreign-account','broken-link','cycle','native-order','uncertain'])
def test_multisession_retirement_keeps_each_lineage_and_transport_guard(retired_buy, fault):
    conn, cycle, observation, accounts, _ = advance_waiting_plan_across_sessions(retired_buy, 6)
    changes = {
        'backward-decision': "UPDATE sentinel_execution_plans SET decision_session='2026-11-24' WHERE plan_id='revision-1'",
        'backward-execution': "UPDATE sentinel_execution_plans SET effective_session='2026-11-26' WHERE plan_id='revision-1'",
        'future-decision': "UPDATE sentinel_execution_plans SET decision_session='2026-11-28' WHERE plan_id='revision-1'",
        'future-execution': "UPDATE sentinel_execution_plans SET effective_session='2026-12-01' WHERE plan_id='revision-1'",
        'foreign-account': "UPDATE sentinel_execution_plans SET broker_account_id='foreign' WHERE plan_id='revision-1'",
        'broken-link': "DELETE FROM sentinel_execution_plans WHERE plan_id='revision-1'",
        'cycle': "UPDATE sentinel_execution_plans SET superseded_by='revision-0' WHERE plan_id='revision-1'",
        'uncertain': "INSERT INTO sentinel_commands(client_key,state) VALUES ('uncertain','UNKNOWN')",
    }
    if fault in changes:
        conn.execute(changes[fault])
    else:
        accounts[644]['exact_evidence'] = [dict(client_key='buy',order=dict(client_key='buy',state='FILLED'))]
    assert not sources._only_retired_unsent_buys(
        conn, cycle, observation, {'PLANNED':1}, now=observation['observed_at']+timedelta(hours=1))


@pytest.mark.parametrize('activated', [False, True], ids=['first-plan', 'after-activation'])
@pytest.mark.parametrize('fault', [None, 'current-plan', 'wrong-successor', 'killed', 'wrong-epoch',
    'no-restore', 'native-prior', 'native-newest', 'foreign-account', 'sell', 'unknown',
    'other-planned', 'new-observation', 'expired', 'future-generation'])
def test_only_proven_retired_buys_keep_broker_observation_valid(retired_buy, fault, activated):
    conn, cycle, observation, accounts, market_open = retired_buy
    if activated:
        replace_waiting_plan_on_activation(conn)
    sql = {
        'current-plan': "UPDATE sentinel_commands SET plan_id='new-plan'",
        'wrong-successor': "UPDATE sentinel_execution_plans SET superseded_by='different' WHERE plan_id='old-plan'",
        'killed': 'UPDATE sentinel_automation_control SET kill_switch_engaged=true',
        'wrong-epoch': 'UPDATE sentinel_commands SET takeover_epoch=2',
        'no-restore': 'DELETE FROM sentinel_command_events WHERE seq=3',
        'sell': "UPDATE sentinel_commands SET side='SELL'",
        'unknown': "INSERT INTO sentinel_commands(client_key,state) VALUES ('other','UNKNOWN')",
        'other-planned': "INSERT INTO sentinel_commands(client_key,state) VALUES ('other','PLANNED')",
        'new-observation': "INSERT INTO sentinel_observations VALUES (645,'2026-11-25T22:00Z','RUNNING','COMPLETE')",
        'future-generation': "UPDATE sentinel_automation_cycles SET control_generation=87 WHERE cycle_id='old-cycle'",
    }
    if fault in sql:
        conn.execute(sql[fault])
    if fault == 'native-prior':
        accounts[641]['orders'] = [dict(client_key='buy',state='FILLED')]
    elif fault == 'native-newest':
        accounts[644]['exact_evidence'] = [dict(client_key='buy',order={'state':'FILLED'})]
    elif fault == 'foreign-account':
        accounts[644]['account_id'] = 'different'
    now = cycle['next_wake_at'] if fault == 'expired' else market_open
    # The production reader has its own earlier count. A concurrent extra order
    # still has to fail the proof inside this database read.
    assert sources._only_retired_unsent_buys(
        conn, cycle, observation, {'PLANNED': 1}, now=now) is (fault is None)


@pytest.mark.parametrize('revision_fault', [
    "takeover_epoch=2", "effective_session='2026-11-30'", "superseded_by='replaced-plan'",
], ids=['wrong-epoch', 'wrong-session', 'cycle'])
def test_retired_buy_refuses_invalid_intermediate_revision(retired_buy, revision_fault):
    conn, cycle, observation, _, market_open = retired_buy
    replace_waiting_plan_on_activation(conn)
    conn.execute(f"UPDATE sentinel_execution_plans SET {revision_fault} WHERE plan_id='replaced-plan'")
    assert not sources._only_retired_unsent_buys(
        conn, cycle, observation, {'PLANNED': 1}, now=market_open-timedelta(days=1))


@pytest.mark.parametrize('typed', [False, True])
def test_legacy_and_current_proof_show_filled_and_unsent_notional(terminal, typed):
    conn, plan, recorded, diagnostic, _ = terminal
    if typed:
        diagnostic['actionable_deltas'][0].update(side='BUY', remaining_notional='1337.66')
    unsent, fact = proof(terminal)
    assert unsent['crl'].notional == Decimal('1337.66')
    assert fact.opening.observation_id == 528
    run = model.TradingRun.model_validate({**recorded.model_dump(), 'unsent_at_cutoff': unsent})
    for key in ('trading_run', 'completed_trading_run'):
        row = model.Row(key, 'History', 'OPENING WINDOW CLOSED', model.WARN,
            as_of=ENDED, trading_run=run, operational_fact=fact, valid_until=fact.opening.deadline)
        page = model.Panel(now=ENDED+timedelta(hours=7), rows=[row])
        html = overview._run_html(page)
        assert 'Today’s run · partially completed' in html
        assert '0.771706809 shares filled' in html and 'avg $1,736.64' in html
        assert 'Unsent · opening window closed' in html and '$1,337.66 unsent' in html
        assert 'Awaiting submission' not in html


@pytest.mark.parametrize('fault', ['wrong_positions', 'working_broker_order', 'foreign_account',
    'unresolved', 'wrong_security', 'wrong_notional', 'wrong_side'])
def test_unproved_unsent_outcome_cannot_be_rendered_as_a_clean_cutoff(terminal, fault):
    _conn, _plan, _run, diagnostic, observation = terminal
    if fault == 'wrong_positions':
        observation['positions'][0]['quantity'] = '0.7'
    elif fault == 'working_broker_order':
        observation['orders'][0]['state'] = 'ACKNOWLEDGED'
    elif fault == 'foreign_account':
        observation['account_id'] = 'foreign'
    elif fault == 'unresolved':
        diagnostic['unresolved'] = ['pending']
    elif fault == 'wrong_security':
        diagnostic['actionable_deltas'][0]['security_id'] = 'foreign'
    elif fault == 'wrong_notional':
        diagnostic['actionable_deltas'][0]['remaining_notional'] = '1338.66'
    else:
        diagnostic['actionable_deltas'][0]['side'] = 'SELL'
    assert proof(terminal) is None


@pytest.mark.parametrize('fault', [None, 'missing_restore', 'wrong_restore',
    'same_client_native_order', 'native_order_without_key', 'exact_get_native_order'])
def test_planned_buy_needs_exact_no_transport_chain_and_no_native_order(terminal, fault):
    conn, plan, recorded, diagnostic, observation = terminal
    planned = model.RunOrder(security_id='crl', ticker='CRL', client_key='crl-command',
        broker_order_id=None, side='BUY', quantity=None, notional=Decimal('1337.66'),
        filled_quantity=Decimal(0), state='PLANNED', observed_at=ENDED,
        order_terms=OrderTerms(order_type='market').to_dict())
    run = recorded.model_copy(update={'orders': [*recorded.orders, planned]})
    events = [(None, 'PLANNED', Decimal(0), None, plan['execute_at']),
              ('PLANNED', 'SEND_PENDING', Decimal(0), None, ENDED-timedelta(seconds=2)),
              ('SEND_PENDING', 'PLANNED', Decimal(0),
               'PRE_TRANSPORT_CHECKPOINT_RESTORED: cutoff', ENDED-timedelta(seconds=1))]
    observation['orders'][0]['client_key'] = 'mtd-command'
    observation['exact_evidence'] = []
    if fault == 'missing_restore':
        events.pop()
    elif fault == 'wrong_restore':
        events[-1] = (*events[-1][:3], 'unproved reset', events[-1][4])
    elif fault == 'same_client_native_order':
        observation['orders'].append({'state': 'FILLED', 'client_key': 'crl-command'})
    elif fault == 'native_order_without_key':
        observation['orders'].append({'state': 'FILLED'})
    elif fault == 'exact_get_native_order':
        observation['exact_evidence'].append({
            'client_key':'crl-command', 'order':{'client_key':'crl-command'}})
    saved = conn.execute
    conn.execute = lambda sql, *args: (SimpleNamespace(fetchall=lambda: events)
        if 'sentinel_command_events' in sql else saved(sql, *args))
    value = sources._opening_cutoff_progress(conn, plan, run,
        ('528', model.OPENING_CUTOFF, diagnostic),
        {'crl': Decimal('1337.66')})
    assert (value is not None) is (fault is None)


@pytest.mark.parametrize('verified', [False, True])
def test_dated_cutoff_is_a_negative_outcome_not_a_failed_observer(terminal, verified):
    _, fact = proof(terminal)
    row = model.paper_reconciliation_row(state='CYCLE_FAILED', cycle_state='SUPERSEDED')
    if verified:
        row = replace(row, as_of=fact.opening.started_at, valid_until=fact.opening.deadline,
            operational_fact=model.OperationalFact(
                kind='PAPER_VERIFICATION', state='SUPERSEDED', opening=fact.opening))
    now = ENDED+timedelta(seconds=1)
    reader = authority_reader.Reader(expected_keys=frozenset({'paper_reconciliation'}),
        unknown_factory=paper_unknown, key_factory=lambda *_: 'a'*64,
        evidence_reader=lambda *_: None, clock=lambda: 0., wall_clock=lambda: now)
    reader.answer = ('a'*64, observer_codec.pack([row], [], observed_at=now), None, now)
    rows, _, _, errors = reader.read('private', allow_start=False)
    assert not errors and rows[0].effective_status(now) == model.FAIL
    assert (reader.failure_diagnostic is None) is verified
    assert (reader.negative_result is None) is verified


def test_database_keeps_partial_history_after_its_plan_is_superseded(historical_run_db):
    conn, calls = historical_run_db
    conn.execute("""UPDATE sentinel_automation_cycles
        SET state='SUPERSEDED',failure_code=%s,diagnostic=%s""",
        (model.OPENING_CUTOFF, Jsonb({'actionable_deltas': [{'security_id':'crl','remaining':'0'}]})))
    assert sources._current_trading_run(conn) is None
    assert sources._completed_trading_run(conn)['completed_history'] is True
    conn.execute("""UPDATE sentinel_automation_cycles
        SET control_generation=86,certificate_sha256='new-cert',config_sha256='new-config'""")
    assert sources._current_trading_run(conn) == {'cycle_id':'old-cycle','completed_history':False}
    assert sources._completed_trading_run(conn) is None
    conn.execute("UPDATE sentinel_automation_cycles SET diagnostic='{}'::jsonb")
    assert sources._current_trading_run(conn) is None
    assert len(calls) == 2


def test_saved_replacement_cannot_retire_opening_failure_before_admission(terminal):
    _conn, _plan, recorded, _diagnostic, _observation = terminal
    unsent, fact = proof(terminal)
    run = model.TradingRun.model_validate({**recorded.model_dump(), 'unsent_at_cutoff': unsent})
    history = model.Row('trading_run', 'History', 'OPENING WINDOW CLOSED', model.WARN,
        as_of=ENDED, trading_run=run, operational_fact=fact, valid_until=fact.opening.deadline)
    now = datetime(2026, 11, 16, 21, 34, 55, tzinfo=timezone.utc)
    preview = run.intent.model_copy(update=dict(cycle_id='next-cycle', plan_id='next-plan',
        decision_session=date(2026, 11, 16), effective_session=date(2026, 11, 17),
        execute_at=OPENED+timedelta(days=1, minutes=1)))
    next_plan = model.Row('paper_plan', 'Next', 'READY', model.OK, paper_plan=preview)
    cycle = dict(cycle_id='next-cycle', plan_id='next-plan', state='PLAN_READY')
    assert sources._opening_cutoff_current_status(history, next_plan, cycle, now=now).status == model.FAIL
    cycle['state'] = 'WAITING_OPEN'
    wrong_plan = dict(cycle, plan_id='foreign')
    assert sources._opening_cutoff_current_status(history, next_plan, wrong_plan, now=now).status == model.FAIL
    retained = sources._opening_cutoff_current_status(history, next_plan, cycle, now=now)
    assert retained.status == model.WARN and retained.trading_run == history.trading_run
    page = model.Panel(now=now, rows=[next_plan, retained])
    assert not presentation.health_facts(page)['warnings']
    html = overview.overview_html(page)
    assert 'Next trading plan' in html and '$1,337.66 unsent' in html
