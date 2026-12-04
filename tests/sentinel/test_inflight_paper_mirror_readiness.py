"""The actual opening diagnostic must not confuse history with current transport."""
from copy import deepcopy
from dataclasses import replace
from datetime import date,datetime,timedelta
from decimal import Decimal
import inspect,textwrap
from types import SimpleNamespace
import pytest
from sentinel.panel import sources,model,observer_codec,observer_failure,intent_memo
from sentinel import local_paper
from sentinel import informational_paper_mirror as mirror
from sentinel.paper_plan_preview import PlannedLeg
from sentinel.execution import account_status
from sentinel.execution.contract import OrderTerms
from sentinel.execution.market_buy_policy import MARKET_MODE, MarketBuyPolicy
from tests.sentinel.test_postopen_paper_mirror_readiness import completed,NOW
from tests.sentinel.test_panel_command_progress import cycle,NOW as PROGRESS_NOW


_ALPACA_ACCOUNT_ROW = model.alpaca_account_row


@pytest.fixture
def ongoing(completed):
    v=completed;c=cycle()
    for k,value in c.items():
        if isinstance(value,datetime):c[k]=value+(NOW-PROGRESS_NOW)
    c.update(cycle_id='current-cycle',plan_id='current-plan',plan_fingerprint='a'*64)
    c['diagnostic']['plan']['plan_id']='current-plan'
    v['cycle']=c;v['health'].latest_cycle_state='RECONCILING';v['health'].broker_outcome_unresolved=1
    old=v['row'].trading_run
    intent=old.intent.model_copy(update={'execute_at':c['execute_at'],'legs':[PlannedLeg(security_id='PBR.A',ticker='PBR.A',
        current_quantity=Decimal(71),target_quantity=Decimal(0),change_quantity=Decimal(-71),action='SELL')]})
    order=model.RunOrder(security_id='PBR.A',ticker='PBR.A',client_key='synthetic-key',
        broker_order_id='native-id',side='SELL',quantity=Decimal(71),filled_quantity=Decimal(0),
        state='ACKNOWLEDGED',observed_at=NOW-timedelta(seconds=5),order_terms=OrderTerms().to_dict())
    run=model.TradingRun(intent=intent,state='RECONCILING',updated_at=c['updated_at'],orders=[order])
    v['row']=replace(v['row'],status=model.WARN,trading_run=run,as_of=order.observed_at)
    return v


def observe(v):
    return sources._in_progress_paper_mirror(object(),v['cycle'],v['publication'],'2026-10-30',now=NOW)


def test_known_submitted_transport_is_pending_with_original_wake(ongoing):
    row=observe(ongoing)
    assert row.status==model.WARN and 'PENDING' in row.value and 'NOT VERIFIED' in row.value
    assert row.recovery.phase=='PAPER_TRANSPORT' and row.valid_until==ongoing['cycle']['next_wake_at']
    assert row.effective_status(row.valid_until+timedelta(microseconds=1))==model.FAIL
    assert observer_codec.row_from_observation(observer_codec.pack([row],[],observed_at=NOW)['rows'][0])==row


def test_executing_before_submission_is_not_a_mirror_mismatch(ongoing):
    v=ongoing;v['cycle'].update(state='EXECUTING',failure_code=None,failure_detail=None)
    v['health'].latest_cycle_state='EXECUTING';v['health'].broker_outcome_unresolved=0
    v['cycle']['observation_callback']={'started_at':v['cycle']['updated_at'],'deadline':NOW+timedelta(minutes=2)}
    v['row']=replace(v['row'],trading_run=v['row'].trading_run.model_copy(update={'state':'EXECUTING','orders':[]}))
    assert observe(v).status==model.WARN


@pytest.mark.parametrize('stamp,history', [('unstamped', 0), ('unstamped', 2), ('pending', 0), ('pending', 2)])
@pytest.mark.parametrize('state', ['EXECUTING', 'RECONCILING'])
def test_current_plan_projection_uses_exact_pending_transport(ongoing, monkeypatch, stamp, history, state):
    v = ongoing
    cycle = v['cycle']
    callback = {'started_at': cycle['updated_at'], 'deadline': NOW + timedelta(seconds=45)}
    cycle['observation_callback'] = callback
    if state == 'EXECUTING':
        cycle.update(state=state, failure_code=None, failure_detail=None)
        v['health'].latest_cycle_state = state
        v['health'].broker_outcome_unresolved = 0
        v['row'] = replace(v['row'], trading_run=v['row'].trading_run.model_copy(
            update={'state': state, 'orders': []}))
    read = sources._in_progress_paper_mirror
    monkeypatch.setattr(sources, '_in_progress_paper_mirror',
        lambda conn, cycle, publication, frontier: read(conn, cycle, publication, frontier, now=NOW))
    monkeypatch.setattr(sources, '_latest_automation_cycle', lambda _: cycle)
    monkeypatch.setattr(sources, '_informational_mirror_count', lambda _: 2 if history else int(stamp == 'pending'))
    publication = SimpleNamespace(current=lambda _: v['publication'], frontier=lambda *_: '2026-10-30')
    gate_reads = []

    def transport_gate(conn, *, current_frontier, current_publication_version):
        gate_reads.append((current_frontier, current_publication_version))
        return {'status': mirror.MISMATCH if history else mirror.NO_UNIT_CHANGE,
                'historical_mismatch_count': history}

    def current_stamp(conn, *, plan_id, plan_fingerprint, **kwargs):
        assert plan_id == cycle['plan_id'] and plan_fingerprint == cycle['plan_fingerprint']
        if stamp == 'unstamped':
            raise mirror.InformationalPaperMirrorUnstamped('no indexed mirror stamp')
        return {'status': mirror.PENDING}

    monkeypatch.setattr(mirror, 'require_transport_permitted', transport_gate)
    monkeypatch.setattr(mirror, 'require_current_plan_status', current_stamp)
    row = sources._dual_paper_row(object(), informational_paper_mirror=mirror,
                                  publication=publication, feed_store=None)
    assert gate_reads == [('2026-10-30', v['publication'].version)]
    assert row.status == model.WARN and row.operational_fact.state == 'PENDING'
    assert row.recovery.phase == 'PAPER_TRANSPORT' and row.valid_until == callback['deadline']
    assert ('2 historical' in row.detail) is bool(history)

    callback['deadline'] = NOW
    row = sources._dual_paper_row(object(), informational_paper_mirror=mirror,
                                  publication=publication, feed_store=None)
    assert row.recovery is None

    def current_mismatch(*args, **kwargs):
        raise mirror.InformationalPaperMirrorMismatch('current plan share-unit mismatch')

    callback['deadline'] = NOW + timedelta(seconds=45)
    monkeypatch.setattr(mirror, 'require_current_plan_status', current_mismatch)
    row = sources._dual_paper_row(object(), informational_paper_mirror=mirror,
                                  publication=publication, feed_store=None)
    assert row.status == model.FAIL and row.recovery is None
    assert 'current plan share-unit mismatch' in row.detail


def test_due_recovery_wake_uses_actual_fenced_callback_deadline(ongoing):
    c=ongoing['cycle'];c['next_wake_at']=NOW-timedelta(seconds=20)
    c['observation_callback']={'started_at':NOW-timedelta(seconds=15),'deadline':NOW+timedelta(minutes=2)}
    assert observe(ongoing).valid_until==c['observation_callback']['deadline']
    for callback in ({'started_at':NOW-timedelta(minutes=5),'deadline':NOW+timedelta(minutes=2)},
                     {'started_at':NOW-timedelta(seconds=15),'deadline':NOW},
                     {'started_at':NOW+timedelta(seconds=1),'deadline':NOW+timedelta(minutes=2)}):
        c['observation_callback']=callback
        assert observe(ongoing) is None


def test_working_recovery_rows_follow_the_same_fenced_callback_and_withdraw_on_contradiction():
    observed = NOW - timedelta(seconds=4)
    wake = NOW - timedelta(seconds=1)
    cycle = dict(cycle_id="today", state="RETRY_WAIT", retry_phase="RECOVER",
        plan_id="funded", execute_at=NOW-timedelta(minutes=4),
        execution_close_at=NOW+timedelta(hours=4), updated_at=observed, next_wake_at=wake,
        clean_reconciliation_id="693", diagnostic=dict(plan_id="funded", retry_phase="RECOVER",
        clean=True, runtime_state="RUNNING", observed_at=observed.isoformat(), observation_id=693,
        working_order_keys=["sntl-via"], unresolved=[], foreign_positions=[], foreign_orders=[]))

    def statuses(at):
        row = model.automation_cycle_row(installed=True, enabled=True, **cycle)
        steps = model.automation_step_rows(installed=True, enabled=True, cycle=cycle)
        step = next(r for r in steps if r.key == "automation_step_reconcile")
        return (row.effective_status(at), step.effective_status(at))

    assert statuses(NOW) == (model.WARN, model.WARN)
    assert statuses(observed+timedelta(seconds=61)) == (model.FAIL, model.FAIL)
    cycle["observation_callback"] = dict(started_at=wake, deadline=NOW+timedelta(minutes=2))
    assert statuses(NOW) == (model.WARN, model.WARN)
    assert statuses(observed+timedelta(seconds=61)) == (model.FAIL, model.FAIL)
    cycle["failure_detail"] = "native fill gross notional contradicts cumulative order"
    assert statuses(NOW) == (model.FAIL, model.FAIL)


def test_working_receipt_expiry_falsifier(monkeypatch):
    from sentinel.panel import retry_status
    from tests.sentinel.test_order_terms_schema import _compiled

    mutant = _compiled(retry_status._working_order_recovery,
        'min(end, closed, observed + timedelta(seconds=60))', 'min(end, closed)')
    monkeypatch.setattr(retry_status, '_working_order_recovery', mutant)
    with pytest.raises(AssertionError):
        test_working_recovery_rows_follow_the_same_fenced_callback_and_withdraw_on_contradiction()


def test_working_receipt_poll_deadline_regression_has_an_executed_falsifier(monkeypatch):
    from sentinel.panel import retry_status
    from tests.sentinel.test_order_terms_schema import _compiled

    mutant = _compiled(retry_status._working_order_recovery, 'end = closed', 'end = wake')
    monkeypatch.setattr(retry_status, '_working_order_recovery', mutant)
    with pytest.raises(AssertionError):
        test_working_recovery_rows_follow_the_same_fenced_callback_and_withdraw_on_contradiction()


@pytest.mark.parametrize('fault',['unknown','rejected','missing_order','foreign_order','uncovered',
 'no_local','disabled','authority','unhealthy','foreign_cycle','failed_cycle','different_run',
 'different_plan','publication','frontier','no_plan','stale_run','expired_wake','naive_clock',
 'missing_clean','adverse_preflight','missing_asof'])
def test_uncertain_or_unproved_transport_keeps_refusal(ongoing,fault):
    v=ongoing;c=v['cycle'];run=v['row'].trading_run
    if fault in {'unknown','rejected'}:
        order=run.orders[0].model_copy(update={'state':'UNKNOWN' if fault=='unknown' else 'REJECTED'})
        v['row']=replace(v['row'],trading_run=run.model_copy(update={'orders':[order]}))
    elif fault=='missing_order':v['row']=replace(v['row'],trading_run=run.model_copy(update={'orders':[]}))
    elif fault=='foreign_order':v['row']=replace(v['row'],trading_run=run.model_copy(update={'orders':[run.orders[0].model_copy(update={'client_key':'foreign'})]}))
    elif fault=='uncovered':v['health'].broker_outcome_unresolved=2
    elif fault=='no_local':v['local']=False
    elif fault=='disabled':v['health'].enabled=False
    elif fault=='authority':v['health'].authority_lifecycle_current=False
    elif fault=='unhealthy':v['health'].operational_ready=False
    elif fault=='foreign_cycle':v['health'].latest_cycle_id='foreign'
    elif fault=='failed_cycle':c['state']='BLOCKED'
    elif fault=='different_run':v['row']=replace(v['row'],trading_run=run.model_copy(update={'state':'EXECUTING'}))
    elif fault=='different_plan':v['plan'].fingerprint=lambda:'b'*64
    elif fault=='publication':v['publication'].version=9
    elif fault=='frontier':v['row']=replace(v['row'],trading_run=run.model_copy(update={'intent':run.intent.model_copy(update={'decision_session':run.intent.decision_session-timedelta(days=1)})}))
    elif fault=='no_plan':v['plan']=None
    elif fault=='stale_run':v['row']=replace(v['row'],valid_until=NOW-timedelta(seconds=1))
    elif fault=='expired_wake':c['next_wake_at']=NOW
    elif fault=='naive_clock':c['execute_at']=c['execute_at'].replace(tzinfo=None)
    elif fault=='missing_clean':c['clean_reconciliation_id']=None
    elif fault=='adverse_preflight':c['diagnostic']['preflight']['unresolved']=['unknown']
    elif fault=='missing_asof':v['row']=replace(v['row'],as_of=None)
    assert observe(v) is None


def test_opening_negative_fingerprint_reconstructs_exact_history_dispatch_bug():
    material=dict(errors=[],rows=[dict(key='paper_reconciliation',status='fail',
      value='PAPER NOT VERIFIED · MISMATCH · BLOCKED',
      detail='historical mirror warning remains recorded; current scheduled readiness is unproved · cycle RECONCILING')])
    import json
    failure=observer_failure.failure('NEGATIVE_RESULT','VALIDATION',
        material=json.dumps(material,sort_keys=True,separators=(',',':')).encode())
    assert failure.fingerprint=='f9cc1c37a8a1519c90f31454a0f35562867375e397131e5567b19313e324b656'


def test_history_count_and_warning_remain_during_proven_progress(ongoing,monkeypatch):
    monkeypatch.setattr(sources,'_scheduled_preopen_mirror',lambda *_:None)
    actual=observe(ongoing)
    monkeypatch.setattr(sources,'_in_progress_paper_mirror',lambda *_:actual)
    row=sources._scheduled_paper_mirror(object(),ongoing['cycle'],ongoing['publication'],
      '2026-10-30',{'status':mirror.MISMATCH,'historical_mismatch_count':3})
    assert row.status==model.WARN and '3 historical' in row.detail and 'earlier plans' in row.detail
    assert row.valid_until==actual.valid_until and row.recovery==actual.recovery


@pytest.mark.parametrize('count', [2, 0])
def test_historical_mismatch_without_current_proof_names_unproved_readiness(monkeypatch,count):
    for name in ('_scheduled_preopen_mirror','_in_progress_paper_mirror','_completed_postopen_mirror'):
        monkeypatch.setattr(sources,name,lambda *_:None)
    row=sources._scheduled_paper_mirror(object(),dict(state='RETRY_WAIT'),None,
        '2026-11-16',dict(status=mirror.MISMATCH,historical_mismatch_count=count))
    assert row.status==model.FAIL and row.value=='PAPER NOT VERIFIED · CURRENT READINESS UNPROVED'
    assert 'MISMATCH · BLOCKED' not in row.value
    assert 'historical' in row.detail and 'cycle RETRY_WAIT' in row.detail
    if count:
        assert f'{count} historical informational mirror mismatch(es)' in row.detail
    else:
        assert 'no valid authenticated count' in row.detail
    current=model.paper_reconciliation_row(state='MISMATCH',cycle_state='BLOCKED',
        detail='current plan share-unit mismatch')
    assert current.status==model.FAIL and current.value=='PAPER NOT VERIFIED · MISMATCH · BLOCKED'


@pytest.mark.parametrize('state,session,count,wait_session,expected', [
    ('WAITING_OPEN', '2026-10-30', 2, '2026-10-30', True),
    ('WAITING_OPEN', '2026-10-30', 2, None, False),
    ('WAITING_OPEN', '2026-10-30', 2, '2026-10-29', False),
    ('WAITING_OPEN', '2026-10-29', 2, '2026-10-30', False),
    ('WAITING_OPEN', '2026-10-30', 0, '2026-10-30', False),
    ('RECONCILING', '2026-10-30', 2, '2026-10-30', False),
])
def test_only_current_preopen_historical_warning_can_be_attributed_to_fence(
        monkeypatch, state, session, count, wait_session, expected):
    from sentinel import activation_fee_wait

    for name in ('_scheduled_preopen_mirror', '_in_progress_paper_mirror', '_completed_postopen_mirror'):
        monkeypatch.setattr(sources, name, lambda *_: None)

    def wait(_, *, now):
        if wait_session is not None:
            return activation_fee_wait.ActivationFeeWait(date.fromisoformat(wait_session), now,
                now+timedelta(seconds=60), now+timedelta(seconds=60), 'b'*64, 1)

    monkeypatch.setattr(activation_fee_wait, 'read_owned', wait)
    row = sources._scheduled_paper_mirror(object(), dict(state=state,decision_session=session),
        None, '2026-10-30', dict(status=mirror.MISMATCH,historical_mismatch_count=count))
    assert row.status == (model.PENDING if expected else model.FAIL)
    assert (row.operational_fact is not None) is expected
    if expected:
        assert model.activation_fee_paper_pending(row)
        assert row.effective_status(row.as_of) == model.FAIL
        assert row.operational_fact.state == 'HISTORICAL_READINESS_WITHDRAWN'


def test_removed_order_state_guard_fails_oracle(ongoing,monkeypatch):
    code=textwrap.dedent(inspect.getsource(sources._in_progress_paper_mirror))
    guard="any(order.state not in allowed for order in run.orders)"
    assert guard in code;scope=dict(vars(sources));exec(code.replace(guard,'False'),scope)
    monkeypatch.setattr(sources,'_in_progress_paper_mirror',scope['_in_progress_paper_mirror'])
    ongoing['health'].broker_outcome_unresolved = 0
    with pytest.raises(AssertionError):
        test_uncertain_or_unproved_transport_keeps_refusal(ongoing, 'rejected')


def test_first_send_keeps_historical_warning_pending_until_original_callback(ongoing):
    v = ongoing
    c = v['cycle']
    c.update(state='EXECUTING', failure_code=None, failure_detail=None,
             observation_callback={'started_at': c['updated_at'], 'deadline': NOW + timedelta(seconds=30)})
    v['health'].latest_cycle_state = 'EXECUTING'
    run = v['row'].trading_run
    pending = run.orders[0].model_copy(update={'state': 'SEND_PENDING', 'broker_order_id': None})
    v['row'] = replace(v['row'], trading_run=run.model_copy(update={'state': 'EXECUTING', 'orders': [pending]}))
    row = observe(v)
    assert row.status == model.WARN and row.valid_until == c['observation_callback']['deadline']
    assert row.operational_fact.state == 'PENDING'
    c['observation_callback']['deadline'] = NOW
    assert observe(v) is None


@pytest.mark.parametrize('fault', [None, 'expired', 'unresolved', 'no_match'])
def test_protected_day_recovery_uses_exact_original_proof(ongoing, monkeypatch, fault):
    from sentinel.feed import calendar
    from tests.sentinel.test_operator_monitoring import day_wait_wait_payload

    v = ongoing
    c = v['cycle']
    c['effective_session'] = str(v['row'].trading_run.intent.effective_session)
    held_at = NOW - timedelta(seconds=5) if fault != 'expired' else NOW - timedelta(minutes=11)
    _, close = calendar.session_window(c['effective_session'])
    wait = day_wait_wait_payload(held_at, plan_id=c['plan_id'])
    wait.update(effective_session=c['effective_session'], deadline=(close + timedelta(minutes=10)).isoformat())
    c.update(state='RETRY_WAIT', retry_phase='RECOVER', failure_code=None, failure_detail=None,
             protected_day_wait=wait,
             diagnostic={'clean': True, 'runtime_state': 'RUNNING',
                         'unresolved': ['UNKNOWN'] if fault == 'unresolved' else [],
                         'foreign_orders': [], 'foreign_positions': []})
    v['health'].latest_cycle_state = 'RETRY_WAIT'
    run = v['row'].trading_run
    v['row'] = replace(v['row'], trading_run=run.model_copy(update={'state': 'RETRY_WAIT'}))
    monkeypatch.setattr(sources, '_latest_account_evidence', lambda *_: {})
    monkeypatch.setattr(sources, '_bound_account_id', lambda *_: 'synthetic-account')
    monkeypatch.setattr(sources, '_matched_resting_reservation',
        lambda *_args, **_kwargs: None if fault == 'no_match' else wait)
    monkeypatch.setattr(model, 'alpaca_account_row',
        lambda **_: model.Row('alpaca_account', 'Account', 'ACTIVE', model.OK))
    row = observe(v)
    if fault is None:
        assert row.status == model.WARN and row.valid_until == held_at + timedelta(minutes=10)
    else:
        assert row is None


def test_missing_protected_proof_guard_falsifier(ongoing, monkeypatch):
    code = textwrap.dedent(inspect.getsource(sources._in_progress_paper_mirror))
    assert 'if match is None:' in code
    scope = dict(vars(sources))
    exec(code.replace('if match is None:', 'if False:'), scope)
    monkeypatch.setattr(sources, '_in_progress_paper_mirror', scope['_in_progress_paper_mirror'])
    with pytest.raises(AssertionError):
        test_protected_day_recovery_uses_exact_original_proof(ongoing, monkeypatch, 'no_match')


@pytest.mark.parametrize("fault", [None, "reserved_group", "stale_reserved_group", "expired_wake",
                                    "sale_group", "sale_cash_gap", "sale_identity", "sale_stale", "sale_unknown",
                                    "funded", "funded_wrong_account", "funded_foreign_plan", "funded_changed_fill",
                                    "funded_unverified", "missing_proof", "different_key", "different_fill",
                                    "unknown_outcome", "negative_cash", "old_policy"])
def test_market_buy_retry_stays_pending_only_with_exact_current_native_evidence(ongoing, monkeypatch, fault):
    v = ongoing
    c = v["cycle"]
    c.update(state="RETRY_WAIT", retry_phase="RECOVER", failure_code="COMMANDS_IN_FLIGHT",
             failure_detail="positively observed orders can still fill",
             next_wake_at=NOW + timedelta(seconds=25),
             diagnostic=dict(clean=True, runtime_state="RUNNING", unresolved=[],
                             foreign_orders=[], foreign_positions=[],
                             in_flight_commands=["synthetic-key"]))
    v["health"].latest_cycle_state = "RETRY_WAIT"
    run = v["row"].trading_run
    order = run.orders[0].model_copy(update={"side": "BUY", "state": "PARTIALLY_FILLED",
        "filled_quantity": Decimal(1), "filled_average_price": Decimal("55.21")})
    leg = PlannedLeg(security_id=order.security_id, ticker=order.ticker, current_quantity=Decimal(0),
        target_quantity=order.quantity, change_quantity=order.quantity, action="BUY")
    v["row"] = replace(v["row"], trading_run=run.model_copy(update={"state": "RETRY_WAIT",
        "orders": [order], "intent": run.intent.model_copy(update={"legs": [leg]})}))
    account = dict(broker="alpaca", account_id="paper-account", status="ACTIVE",
        equity=Decimal("10000"), cash=Decimal("2000"), buying_power=Decimal("1850"),
        multiplier=Decimal(1), flags={}, observed_at=NOW-timedelta(seconds=5))
    proof = dict(orders=[dict(client_key="synthetic-key", broker_order_id="native-id",
        state=order.state, terms=order.order_terms, side="BUY", quantity="71",
        filled_quantity="1", filled_average_price="55.21")], valid_until=c["execution_close_at"])
    sales = bool(fault and fault.startswith("sale_"))
    if fault in {"reserved_group", "stale_reserved_group"} or sales:
        keys = ["sntl-first", "sntl-second"]
        if sales:
            leg = run.intent.legs[0]
            order = order.model_copy(update={"side": "SELL"})
            account["buying_power"] = Decimal(1850) if fault == "sale_cash_gap" else account["cash"]
        v["health"].broker_outcome_unresolved = len(keys)
        observed = NOW - timedelta(seconds=61 if fault in {"stale_reserved_group", "sale_stale"} else 3)
        c.update(failure_code=None, failure_detail=None, clean_reconciliation_id="42")
        c["diagnostic"].update(plan_id=c["plan_id"], observation_id=42, observed_at=observed.isoformat(),
                               working_order_keys=keys[::-1])
        c["diagnostic"].pop("in_flight_commands")
        orders = [order.model_copy(update={"client_key": key, "broker_order_id": key + "-native",
                  "security_id": leg.security_id + str(i)}) for i, key in enumerate(keys)]
        intent = run.intent.model_copy(update={"legs": [
            leg.model_copy(update={"security_id": item.security_id}) for item in orders]})
        v["row"] = replace(v["row"], trading_run=v["row"].trading_run.model_copy(update={
            "orders": orders, "intent": intent}))
        proof["orders"] = [dict(proof["orders"][0], client_key=item.client_key,
                                broker_order_id=item.broker_order_id) for item in orders]
        if sales:
            for fact, item in zip(proof["orders"], orders):
                fact.update(side="SELL", security_id=item.security_id, symbol=item.ticker)
            if fault == "sale_identity":
                proof["orders"][0]["security_id"] = "wrong"
            if fault == "sale_unknown":
                c["diagnostic"]["unresolved"] = ["unknown"]
    if fault == "expired_wake":
        c["next_wake_at"] = NOW
    elif fault == "missing_proof":
        proof = None
    elif fault == "different_key":
        proof["orders"][0]["client_key"] = "another"
    elif fault == "different_fill":
        proof["orders"][0]["filled_average_price"] = "55.20"
    elif fault == "unknown_outcome":
        c["diagnostic"]["unresolved"] = ["UNKNOWN"]
    elif fault == "negative_cash":
        account["cash"] = Decimal(-1)
    monkeypatch.setenv(local_paper.MODE_ENV, local_paper.MODE)
    monkeypatch.setenv(local_paper.ACCOUNT_ENV, "PAfixture")
    monkeypatch.setenv(local_paper.BACKUP_POLICY_ENV, local_paper.BACKUP_POLICY)
    monkeypatch.setenv("SENTINEL_PAPER_BUY_POLICY", MARKET_MODE)
    monkeypatch.delenv("SENTINEL_PAPER_BUY_CAP_BPS", raising=False)
    monkeypatch.delenv("SENTINEL_PAPER_DEBUG_WINDOW", raising=False)
    monkeypatch.setenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
    v["plan"].plan_id = c["plan_id"]
    authority = {"plan_fingerprint": v["plan"].fingerprint(), "opening_retry": False,
        "market_buy_policy_sha256": None if fault == "old_policy" else MarketBuyPolicy().fingerprint()}
    monkeypatch.setattr(intent_memo, "read", lambda *args, **kw: authority)
    funded = fault and fault.startswith("funded")
    if funded:
        from sentinel.execution import observed_dollar_hold
        receipt = dict(schema=observed_dollar_hold.SCHEMA, plan_id=c["plan_id"], working=proof["orders"])
        account["flags"][account_status.RESERVATION_FLAG] = receipt
        if fault == "funded_foreign_plan":
            receipt["plan_id"] = "other"
        if fault == "funded_changed_fill":
            receipt["working"][0]["filled_quantity"] = "2"
        owner = "other" if fault == "funded_wrong_account" else account["account_id"]
        monkeypatch.setattr(account_status, "_bound", lambda _: ("d", "alpaca", owner, 1))
        monkeypatch.setattr(observed_dollar_hold, "verify", lambda *_:
            None if fault == "funded_unverified" else {"valid_until": c["execution_close_at"].isoformat()})
    monkeypatch.setattr(account_status, "recorded_market_working", lambda *args, **kw: None if funded else proof)
    monkeypatch.setattr(sources, "_latest_account_evidence", lambda _: account)
    monkeypatch.setattr(model, "alpaca_account_row", _ALPACA_ACCOUNT_ROW)

    row = observe(v)
    if fault in {None, "reserved_group", "sale_group", "funded"}:
        assert row.status == model.WARN
        assert row.value == "PAPER NOT VERIFIED · PENDING"
        assert row.valid_until == c["next_wake_at"]
        assert row.effective_status(row.valid_until + timedelta(microseconds=1)) == model.FAIL
        if sales:
            monkeypatch.setattr(sources, "_scheduled_preopen_mirror", lambda *_: None)
            in_progress = sources._in_progress_paper_mirror
            monkeypatch.setattr(sources, "_in_progress_paper_mirror", lambda *args: in_progress(*args, now=NOW))
            display = sources._scheduled_paper_mirror(object(), c, v["publication"], "2026-10-30",
                {"status": mirror.MISMATCH, "historical_mismatch_count": 1})
            assert display.status == model.WARN and display.valid_until == c["next_wake_at"]
    else:
        assert row is None


def test_market_buy_pending_policy_guard_falsifier(ongoing, monkeypatch):
    code = textwrap.dedent(inspect.getsource(sources._matched_market_order_wait))
    guard = "require_current_display_policy(conn, plan=plan)"
    assert code.count(guard) == 1
    scope = dict(vars(sources))
    exec(code.replace(guard, "pass"), scope)
    monkeypatch.setattr(sources, "_matched_market_order_wait", scope["_matched_market_order_wait"])
    with pytest.raises(AssertionError):
        test_market_buy_retry_stays_pending_only_with_exact_current_native_evidence(
            ongoing, monkeypatch, "old_policy")


def test_sale_readiness_must_match_strategy_identifier_falsifier(ongoing, monkeypatch):
    source = textwrap.dedent(inspect.getsource(sources._matched_market_order_wait))
    guard = 'recorded.security_id != order.get("security_id")'
    assert source.count(guard) == 1
    scope = dict(vars(sources))
    exec(source.replace(guard, "False"), scope)
    monkeypatch.setattr(sources, "_matched_market_order_wait", scope["_matched_market_order_wait"])
    with pytest.raises(AssertionError):
        test_market_buy_retry_stays_pending_only_with_exact_current_native_evidence(
            ongoing, monkeypatch, "sale_identity")
