"""Source clocks crossed during composition require a fresh coherent view."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect

import pytest

from sentinel.panel import composition, model, presentation, projection_service as producer, review_store, sources
from tests.sentinel.test_operational_projection_service import operational, conn, pg, state  # noqa: F401
from tests.sentinel.test_panel_completed_history_health import completed_panel
from tests.support.panel_composition import compose_and_publish


CLOSE = datetime(2026,11,2,21,tzinfo=timezone.utc)


def close_panel(*, now):
    page = completed_panel()
    rows = []
    for row in page.rows:
        if row.key in {'automation_cycle','automation_step_complete'}:
            rows.append(row)
            continue
        if row.key == 'trading_run':
            rows.append(replace(row,valid_until=CLOSE))
            continue
        changes = {}
        if row.as_of is not None:
            changes['as_of'] = CLOSE-timedelta(seconds=1)
        if row.valid_until is not None:
            changes['valid_until'] = CLOSE+timedelta(minutes=10)
        if row.paper_account is not None:
            changes['paper_account'] = row.paper_account.model_copy(update={'observed_at':CLOSE-timedelta(seconds=1)})
        if row.key in {'broker','paper_reconciliation'}:
            changes['valid_until'] = CLOSE
        rows.append(replace(row,**changes))
    return replace(page,now=now,rows=rows)


def clocks(monkeypatch, started, finished):
    clock = {'now':started}
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock['now']
    monkeypatch.setattr(composition,'datetime',Clock)
    monkeypatch.setattr(producer,'datetime',Clock)
    monkeypatch.setattr(review_store,'database_now',lambda _:clock['now'])
    return clock


def test_close_crossed_during_collection_never_becomes_signed_incident(operational,monkeypatch):
    db,owner,_ = operational
    started,finished = CLOSE-timedelta(seconds=1),CLOSE+timedelta(microseconds=181645)
    page = close_panel(now=finished)
    assert presentation.health_facts(replace(page,now=started)) == {'active':[],'warnings':[]}
    assert {'broker','paper_reconciliation'} <= set(presentation.health_facts(page)['active'])
    clock = clocks(monkeypatch,started,finished)
    def collect(**_):
        clock['now'] = finished
        return page
    monkeypatch.setattr(sources,'build_panel',collect)
    with pytest.raises(producer.CollectionSuperseded):
        compose_and_publish(db.info.dsn,owner,'/private','close-clock-crossed')
    assert state(db) is None


@pytest.mark.parametrize('case',['already_expired','explicit_negative'])
def test_real_close_failures_still_reach_signed_review(operational,monkeypatch,case):
    db,owner,_ = operational
    started = CLOSE+timedelta(seconds=1) if case == 'already_expired' else CLOSE-timedelta(seconds=1)
    finished = CLOSE+timedelta(seconds=2)
    page = close_panel(now=finished)
    if case == 'explicit_negative':
        page = replace(page,rows=[replace(r,status=model.FAIL) if r.key=='broker' else r for r in page.rows])
    clock = clocks(monkeypatch,started,finished)
    def collect(**_):
        clock['now'] = finished
        return page
    monkeypatch.setattr(sources,'build_panel',collect)
    compose_and_publish(db.info.dsn,owner,'/private','close-clock-negative')
    assert 'broker' in state(db)['active']


def ordinary_panel(*, now, key='alpaca_account'):
    keys = ('runtime_identity','automation','automation_leader','authority','feed',
            'broker','alpaca_account','backup_restore','automation_alerts','alert_dispatcher')
    rows = [model.Row(name,name,'CURRENT',model.OK,as_of=CLOSE-timedelta(seconds=1),
                     freshness=timedelta(minutes=10),required_current=True) for name in keys]
    if key == 'ingest':
        rows.append(model.Row(key,key,'IN PROGRESS',model.WARN,as_of=CLOSE-timedelta(seconds=1),
            required_current=True,valid_until=CLOSE,
            recovery=model.RecoveryEvidence(phase='FEED_INGEST',automatic=True,deadline=CLOSE)))
    else:
        rows = [replace(row,valid_until=CLOSE) if row.key==key else row for row in rows]
    return model.Panel(now=now,rows=rows,local_paper_mode=True)


@pytest.mark.parametrize('key',['alpaca_account','ingest'])
def test_other_source_clocks_crossed_during_collection_are_recollected(operational,monkeypatch,key):
    db,owner,_ = operational
    started,finished = CLOSE-timedelta(seconds=1),CLOSE+timedelta(seconds=1)
    page = ordinary_panel(now=finished,key=key)
    clock = clocks(monkeypatch,started,finished)
    def collect(**_):
        clock['now'] = finished
        return page
    monkeypatch.setattr(sources,'build_panel',collect)
    with pytest.raises(producer.CollectionSuperseded):
        compose_and_publish(db.info.dsn,owner,'/private','other-clock-crossed')
    assert state(db) is None


@pytest.mark.parametrize('negative',[model.FAIL,model.UNKNOWN,'future'])
def test_explicit_other_negative_keeps_precedence_over_crossed_positive(operational,monkeypatch,negative):
    db,owner,_ = operational
    started,finished = CLOSE-timedelta(seconds=1),CLOSE+timedelta(seconds=1)
    page = ordinary_panel(now=finished)
    changes = {'as_of':finished+timedelta(minutes=1)} if negative=='future' else {'status':negative}
    page = replace(page,rows=[replace(r,**changes) if r.key=='broker' else r for r in page.rows])
    clock = clocks(monkeypatch,started,finished)
    def collect(**_):
        clock['now'] = finished
        return page
    monkeypatch.setattr(sources,'build_panel',collect)
    compose_and_publish(db.info.dsn,owner,'/private','negative-clock-crossed')
    assert 'broker' in state(db)['active']


def test_slow_collection_does_not_restart_or_shorten_current_proof_clocks():
    now = CLOSE-timedelta(seconds=2)
    page = ordinary_panel(now=now)
    assert composition.stable_boundary(page,started_at=now-timedelta(minutes=2)) == CLOSE
    assert page.row('alpaca_account').valid_until == CLOSE


@pytest.mark.parametrize('key',['automation_leader','shadow_worker','alert_dispatcher','discovery'])
def test_existing_late_liveness_and_discovery_exclusions_are_preserved(key):
    started,finished = CLOSE-timedelta(seconds=1),CLOSE+timedelta(seconds=1)
    page = ordinary_panel(now=finished)
    page = replace(page,rows=[replace(r,valid_until=finished+timedelta(minutes=1))
        if r.key=='alpaca_account' else r for r in page.rows])
    if key == 'discovery':
        page = replace(page,rows=[*page.rows,model.Row('automation_cycle','Cycle','WAITING',model.WARN,
            as_of=started,required_current=True,
            recovery=model.RecoveryEvidence(phase='AUTOMATION_DISCOVERY',automatic=True,
                next_attempt_at=CLOSE,deadline=CLOSE),
            operational_fact=model.OperationalFact(kind='AUTOMATION_CYCLE',state='DISCOVERY_WAIT'))])
    elif page.row(key) is None:
        page = replace(page,rows=[*page.rows,model.Row(key,key,'RUNNING',model.OK,as_of=started,
            required_current=True,valid_until=CLOSE)])
    else:
        page = replace(page,rows=[replace(r,valid_until=CLOSE) if r.key==key else r for r in page.rows])
    assert composition.stable_boundary(page,started_at=started) == composition.stable_boundary(page)


def test_final_publication_still_refuses_an_original_clock_crossing(operational,monkeypatch):
    db,owner,_ = operational
    started,collected = CLOSE-timedelta(seconds=2),CLOSE-timedelta(seconds=1)
    page = close_panel(now=collected)
    clock = clocks(monkeypatch,started,collected)
    def collect(**_):
        clock['now'] = collected
        return page
    monkeypatch.setattr(sources,'build_panel',collect)
    result = composition.collect(db.info.dsn,owner,'/private','final-clock-crossed')
    assert datetime.fromisoformat(result['valid_until']) <= CLOSE
    clock['now'] = CLOSE+timedelta(seconds=1)
    with pytest.raises((producer.CollectionSuperseded,composition.Pending)):
        producer.publish_once(db.info.dsn,owner,'/private','final-clock-crossed')
    assert state(db) is None


def test_collection_start_omission_has_an_executed_falsifier(operational,monkeypatch):
    source = inspect.getsource(composition.collect)
    needle = 'stable_boundary(panel, started_at=started_at)'
    assert source.count(needle) == 1
    scope = {}
    exec(source.replace(needle,'stable_boundary(panel)'),vars(composition),scope)
    monkeypatch.setattr(composition,'collect',scope['collect'])
    with pytest.raises((AssertionError,pytest.fail.Exception)):
        test_close_crossed_during_collection_never_becomes_signed_incident(operational,monkeypatch)


def test_negative_precedence_omission_has_an_executed_falsifier(operational,monkeypatch):
    source = inspect.getsource(composition.stable_boundary)
    needle = "if not any(row.key in active and (row.status in {model.FAIL, model.UNKNOWN}\n                       or row.is_future(panel.now)) for row in panel.rows):"
    assert source.count(needle) == 1
    scope = {}
    exec(source.replace(needle,'if True:'),vars(composition),scope)
    monkeypatch.setattr(composition,'stable_boundary',scope['stable_boundary'])
    with pytest.raises(producer.CollectionSuperseded):
        test_explicit_other_negative_keeps_precedence_over_crossed_positive(operational,monkeypatch,model.FAIL)
