"""A scheduled proof boundary is recollected, never renewed or auto-reviewed."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
import json
from pathlib import Path

import pytest

from sentinel.panel import composition, delivery, model, presentation, projection_service as producer, sources
from tests.sentinel.test_operational_projection_service import operational, conn, pg, state  # noqa: F401
from tests.sentinel.test_panel_historical_mirror_schedule import healthy_history_panel
from tests.support.panel_composition import compose_and_publish


def due_panel(*, now=None, age=1, alignment='SCHEDULED_WITH_HISTORY'):
    now = now or datetime.now(timezone.utc)
    execute = now - timedelta(seconds=age)
    original = execute - timedelta(seconds=2)
    page = healthy_history_panel(now=original, execute_at=execute)
    broker = replace(page.row('broker'), valid_until=execute)
    paper = replace(model.paper_reconciliation_row(state=alignment,cycle_state='WAITING_OPEN',
        scheduled_until=execute),as_of=original,freshness=timedelta(minutes=10))
    if alignment == 'CHECKING':
        deadline = now+timedelta(minutes=1)
        paper = model.Row('paper_reconciliation','Paper','CHECK IN PROGRESS',model.WARN,
            required_current=True,valid_until=deadline,
            recovery=model.RecoveryEvidence(phase='FINANCIAL_VERIFICATION',automatic=True,deadline=deadline),
            operational_fact=model.OperationalFact(kind='PAPER_VERIFICATION',state='CHECKING'))
    # Native liveness may be newer than execute_at; it must be checked now.
    leader = replace(page.row('automation_leader'), as_of=now,
                     valid_until=now+timedelta(seconds=12))
    return replace(page, now=now, rows=[{'broker':broker, 'automation_leader':leader,
                                       'paper_reconciliation':paper}.get(r.key,r)
                                       for r in page.rows])


@pytest.mark.parametrize('alignment', ['SCHEDULED','SCHEDULED_WITH_HISTORY','CHECKING'])
def test_signed_due_composition_never_records_a_false_expiry_incident(operational, monkeypatch, alignment):
    db, owner, _ = operational
    monkeypatch.setattr(sources, 'build_panel', lambda **_: due_panel(alignment=alignment))
    with pytest.raises(producer.CollectionSuperseded):
        compose_and_publish(db.info.dsn, owner, '/tmp', 'opening-due')
    assert state(db) is None
    assert db.execute('SELECT count(*) FROM sentinel_dashboard_review_events').fetchone()[0] == 0


@pytest.mark.parametrize('age,expected', [(-1,False),(0,True),(29.999,True),(30,False),(60,False)])
def test_due_recollection_uses_original_execution_bound(age, expected):
    assert delivery.opening_due_handoff(due_panel(age=age)) is expected


@pytest.mark.parametrize('alignment', ['SCHEDULED','SCHEDULED_WITH_HISTORY'])
def test_both_native_scheduled_classifications_have_the_same_due_handoff(alignment):
    page = due_panel()
    old = page.row('paper_reconciliation')
    row = replace(model.paper_reconciliation_row(state=alignment,cycle_state='WAITING_OPEN',
        scheduled_until=page.row('paper_plan').paper_plan.execute_at),
        as_of=old.as_of,freshness=old.freshness)
    page = replace(page, rows=[row if r.key == row.key else r for r in page.rows])
    assert delivery.opening_due_handoff(page)
    assert row.status == (model.OK if alignment == 'SCHEDULED' else model.WARN)
    malformed = replace(row,status=model.WARN if alignment == 'SCHEDULED' else model.OK)
    assert not delivery.opening_due_handoff(replace(page,
        rows=[malformed if r.key == row.key else r for r in page.rows]))


@pytest.mark.parametrize('fault',[None,'expired','manual','phase','failed','unknown','deadline','future','not_required'])
def test_current_owned_paper_check_does_not_turn_the_same_due_handoff_into_failure(fault):
    page = due_panel()
    deadline = page.now+timedelta(minutes=1)
    checking = model.Row('paper_reconciliation','Paper','CHECK IN PROGRESS',model.WARN,
        required_current=True,valid_until=deadline,
        recovery=model.RecoveryEvidence(phase='FINANCIAL_VERIFICATION',automatic=True,deadline=deadline),
        operational_fact=model.OperationalFact(kind='PAPER_VERIFICATION',state='CHECKING'))
    if fault == 'expired': checking = replace(checking,valid_until=page.now,
        recovery=replace(checking.recovery,deadline=page.now))
    elif fault == 'manual': checking = replace(checking,recovery=replace(checking.recovery,operator_required=True))
    elif fault == 'phase': checking = replace(checking,recovery=replace(checking.recovery,phase='SOURCE_FRONTIER'))
    elif fault in {'failed','unknown'}: checking = replace(checking,status=model.FAIL if fault=='failed' else model.UNKNOWN)
    elif fault == 'deadline': checking = replace(checking,valid_until=deadline+timedelta(seconds=1))
    elif fault == 'future': checking = replace(checking,as_of=page.now+timedelta(minutes=1))
    elif fault == 'not_required': checking = replace(checking,required_current=False)
    page = replace(page,rows=[checking if r.key==checking.key else r for r in page.rows])
    assert delivery.opening_due_handoff(page) is (fault is None)


def test_current_paper_check_admission_has_an_executed_falsifier(monkeypatch):
    source = inspect.getsource(delivery.opening_due_handoff)
    needle = 'scheduled or model.checking_paper_row(paper, now=panel.now)'
    assert source.count(needle) == 1
    scope = {}
    exec(source.replace(needle,'scheduled'),vars(delivery),scope)
    monkeypatch.setattr(delivery,'opening_due_handoff',scope['opening_due_handoff'])
    with pytest.raises(AssertionError):
        test_current_owned_paper_check_does_not_turn_the_same_due_handoff_into_failure(None)


@pytest.mark.parametrize('fault', ['negative','unknown','account','authority','leader','alerts',
    'source','disabled','broker_bound','history_bound','plan','schedule','step','other_warning'])
def test_due_recollection_never_defers_adverse_or_unproved_facts(fault):
    page = due_panel()
    rows = {r.key:r for r in page.rows}
    key = {'negative':'broker','unknown':'broker','account':'alpaca_account',
           'authority':'authority','leader':'automation_leader','alerts':'automation_alerts'}.get(fault)
    if key:
        rows[key] = replace(rows[key], status=model.UNKNOWN if fault == 'unknown' else model.FAIL)
    elif fault == 'source':
        page = replace(page, source_errors=['unavailable'])
    elif fault == 'disabled':
        rows['automation'] = replace(rows['automation'], status=model.WARN)
    elif fault in {'broker_bound','history_bound'}:
        key = 'broker' if fault == 'broker_bound' else 'paper_reconciliation'
        rows[key] = replace(rows[key], valid_until=rows[key].valid_until-timedelta(seconds=1))
    elif fault == 'plan':
        rows['paper_plan'] = replace(rows['paper_plan'], paper_plan=None)
    elif fault == 'schedule':
        rows['automation_cycle'] = replace(rows['automation_cycle'],
            operational_fact=rows['automation_cycle'].operational_fact.model_copy(update={'schedule':None}))
    elif fault == 'step':
        rows.pop('automation_step_open')
    else:
        rows['extra'] = model.Row('extra','Extra','WARNING',model.WARN,as_of=page.now)
    page = replace(page, rows=list(rows.values()))
    assert not delivery.opening_due_handoff(page)


@pytest.mark.parametrize('fault', ['stalled', 'negative'])
def test_stalled_or_negative_waiting_view_still_reaches_signed_review(operational, monkeypatch, fault):
    db, owner, _ = operational
    def build(**_):
        page = due_panel(age=31 if fault == 'stalled' else 1)
        return replace(page, rows=[replace(r,status=model.FAIL) if r.key == 'broker' else r
                                   for r in page.rows]) if fault == 'negative' else page
    monkeypatch.setattr(sources, 'build_panel', build)
    compose_and_publish(db.info.dsn, owner, '/tmp', 'stalled-opening')
    assert state(db)['active']


@pytest.mark.parametrize('alignment', ['SCHEDULED','SCHEDULED_WITH_HISTORY','CHECKING'])
def test_final_publication_rechecks_even_if_initial_composition_guard_is_omitted(operational, monkeypatch, alignment):
    db, owner, _ = operational
    original = delivery.opening_due_handoff
    monkeypatch.setattr(sources, 'build_panel', lambda **_: due_panel(alignment=alignment))
    with monkeypatch.context() as initial:
        initial.setattr(delivery, 'opening_due_handoff', lambda _: False)
        composition.collect(db.info.dsn, owner, '/tmp', 'late-due')
    assert delivery.opening_due_handoff is original
    with pytest.raises(producer.CollectionSuperseded):
        producer.publish_once(db.info.dsn, owner, '/tmp', 'late-due')
    assert state(db) is None


def test_original_due_bound_guard_has_executed_falsifier(monkeypatch):
    source = inspect.getsource(delivery.opening_due_handoff)
    needle = 'panel.now < plan.execute_at + timedelta(seconds=MAX_SECONDS)'
    assert source.count(needle) == 1
    namespace = dict(vars(delivery))
    exec(source.replace(needle, 'True'), namespace)
    monkeypatch.setattr(delivery, 'opening_due_handoff', namespace['opening_due_handoff'])
    with pytest.raises(AssertionError):
        test_due_recollection_uses_original_execution_bound(30, False)


def test_preopen_refresh_label_explains_only_original_bounded_check():
    execute = datetime(2026,12,2,14,31,tzinfo=timezone.utc)
    generated = execute-timedelta(minutes=2)
    page = healthy_history_panel(now=generated, execute_at=execute)
    page = replace(page, now=generated+timedelta(seconds=5), observation_current=False,
        observation_display_current=False, observation_changed_scopes=('PAPER',),
        observation_generated_at=generated, observation_valid_until=generated+timedelta(seconds=30))
    result = presentation.dashboard_health(page)
    assert result['color'] == 'amber' and result['opening_refresh'] is True
    assert result['label'].startswith('Checking account before market open')
    assert result['label'].endswith('last verified values dated')
    assert result['plan_readiness'] == 'unavailable'
    assert delivery.opening_refresh_deadline(page) == page.observation_valid_until
    for unproved in (replace(page,now=page.observation_valid_until),
                     replace(page,observation_changed_scopes=('SHADOW',))):
        assert delivery.opening_refresh_deadline(unproved) is None
        assert presentation.dashboard_health(unproved)['color'] == 'blue'


def test_captured_dec02_clock_boundaries_recollect_without_rewriting_history():
    witness = json.loads((Path(__file__).resolve().parents[1]/'fixtures/dec02-opening-boundary.json').read_bytes())
    at = lambda value: datetime.fromisoformat(value)
    sampled, execute = at(witness['sampled_at']), at(witness['execute_at'])
    page = healthy_history_panel(now=sampled, execute_at=execute)
    rows = []
    for row in page.rows:
        clock = witness['rows'].get(row.key)
        if clock is not None:
            row = replace(row, as_of=at(clock['as_of']),
                          valid_until=at(clock['valid_until']) if clock['valid_until'] else None)
        if row.key in {'automation_cycle','automation_step_open'}:
            row = replace(row, recovery=replace(row.recovery, deadline=at(witness['recovery_deadline'])),
                operational_fact=row.operational_fact.model_copy(update={'schedule':model.OpeningSchedule(
                    market_open=at(witness['market_open']), execution_start=execute,
                    recovery_deadline=at(witness['recovery_deadline']),
                    new_order_cutoff=at(witness['buy_cutoff']),buy_cutoff=at(witness['buy_cutoff']))}))
        rows.append(row)
    page = replace(page, rows=rows)
    assert delivery.opening_due_handoff(page)
    assert presentation.health_facts(page)['active'] == ['broker','paper_reconciliation']
    assert not delivery.opening_due_handoff(replace(page,now=execute+timedelta(seconds=30)))
