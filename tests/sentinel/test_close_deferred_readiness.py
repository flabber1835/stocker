"""A signed foreground yield retains its original bounded readiness explanation."""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import inspect

import pytest

from sentinel.feed import calendar
from sentinel.panel import attempt_store,model,observer_failure,readiness_handoff as handoff
from tests.sentinel.test_close_signed_handoff import DECISION,_attempt,_new_publication
from tests.sentinel.test_operational_projection_service import operational,conn,pg  # noqa: F401


@pytest.fixture
def deferred(operational,monkeypatch):
    db,owner,_=operational
    monkeypatch.setenv('SENTINEL_GIT_COMMIT','1'*40)
    monkeypatch.setenv('SENTINEL_RUNTIME_IMAGE_DIGEST','sha256:'+'2'*64)
    monkeypatch.setattr(calendar,'latest_closed_session',lambda now=None:DECISION)
    _,subject,published=_new_publication(db,owner)
    real=calendar.session_window;effective=calendar.next_session(DECISION)
    bounds={DECISION:(published-timedelta(hours=7),published-timedelta(minutes=1)),
            effective:(published+timedelta(hours=8),published+timedelta(hours=14))}
    monkeypatch.setattr(calendar,'session_window',lambda s:bounds[str(s)] if str(s) in bounds else real(s))
    now=db.execute('SELECT clock_timestamp()').fetchone()[0].astimezone(timezone.utc)
    attempt=_attempt(subject,'DEFERRED',now)
    assert attempt_store.publish_owned(db,owner_id=owner,scope='SHADOW',attempt=attempt,now=now)
    db.commit()
    diagnostic=attempt_store.read_owned(db,scope='SHADOW',now=now)
    feed=model.feed_row(frontier=DECISION,sessions_behind=0,ready=None,checks_passed=0,
        checks_total=0,as_of=published,publication_version=2)
    shadow=model.Row('shadow_verification','Shadow','CHECK IN PROGRESS',model.WARN,
        required_current=True,valid_until=now+timedelta(minutes=2),
        recovery=model.RecoveryEvidence(phase='FINANCIAL_VERIFICATION',automatic=True,
            deadline=now+timedelta(minutes=2)))
    worker=model.Row('shadow_worker','Worker','RUNNING',model.OK,required_current=True,
        as_of=now,valid_until=now+timedelta(seconds=45),
        operational_fact=model.OperationalFact(kind='SHADOW_WORKER',state='ACTIVE_WORKER'))
    page=model.Panel(now=now,rows=[feed,shadow,worker],local_paper_mode=True,
        trial_details={'verification_attempts':{'SHADOW':diagnostic}})
    yield db,page,subject,attempt
    db.rollback()


def test_current_signed_deferred_attempt_bounds_capture_and_delivery(deferred):
    db,page,subject,attempt=deferred
    proof=handoff.capture(db,page,subject=subject,owner_expiry=page.now+timedelta(seconds=30),now=page.now)
    assert proof is not None, 'typed foreground yield lost its current readiness explanation'
    assert datetime.fromisoformat(proof['deadline'])==page.now+timedelta(seconds=30)
    assert datetime.fromisoformat(proof['deferred_attempt_at'])==datetime.fromisoformat(attempt['admitted_at'])
    explained=replace(page,trial_details={**page.trial_details,'readiness_handoff':proof})
    assert handoff.deadline(explained,subject=subject,now=page.now)==page.now+timedelta(seconds=30)
    assert handoff.deadline(explained,subject=subject,now=page.now+timedelta(seconds=30)) is None
    later=handoff.capture(db,page,subject=subject,owner_expiry=page.now+timedelta(seconds=30),
        now=page.now+timedelta(seconds=1))
    assert later['deadline']==proof['deadline']


@pytest.mark.parametrize('fault',['foreign_subject','latched_failure','other_diagnostic','no_worker',
    'failed_worker','future_worker','expired_worker','measured_negative','runtime','stale_diagnostic'])
def test_deferred_handoff_never_admits_foreign_negative_or_unproved_work(deferred,fault):
    db,page,subject,raw=deferred
    diagnostic=dict(page.trial_details['verification_attempts']['SHADOW'])
    attempt=dict(raw)
    failure=observer_failure.failure('OBSERVATION_TIMEOUT','OBSERVATION',error=TimeoutError())
    if fault=='foreign_subject':attempt['subject_sha256']='f'*64
    elif fault=='latched_failure':attempt['latched_failure']=failure.model_dump(mode='json',by_alias=True)
    elif fault=='other_diagnostic':attempt['diagnostic']=failure.model_dump(mode='json',by_alias=True)
    elif fault=='runtime':diagnostic['runtime']={'git_commit':'9'*40,'image_digest':'sha256:'+'2'*64}
    elif fault=='stale_diagnostic':diagnostic['observation_fresh']=False
    diagnostic['latest']=attempt
    rows=[]
    for row in page.rows:
        if row.key=='shadow_worker':
            if fault=='no_worker':row=replace(row,operational_fact=None)
            elif fault=='failed_worker':row=replace(row,status=model.FAIL)
            elif fault=='future_worker':row=replace(row,as_of=page.now+timedelta(minutes=1))
            elif fault=='expired_worker':row=replace(row,valid_until=page.now)
        elif row.key=='feed' and fault=='measured_negative':
            row=replace(row,status=model.FAIL,feed_readiness=None)
        rows.append(row)
    page=replace(page,rows=rows,trial_details={'verification_attempts':{'SHADOW':diagnostic}})
    assert handoff.capture(db,page,subject=subject,owner_expiry=page.now+timedelta(seconds=30),now=page.now) is None


def test_new_failed_attempt_withdraws_already_signed_deferred_explanation(deferred):
    db,page,subject,raw=deferred
    proof=handoff.capture(db,page,subject=subject,owner_expiry=page.now+timedelta(seconds=30),now=page.now)
    assert proof is not None
    failed={**raw,'outcome':'FAILED','diagnostic':observer_failure.failure(
        'OBSERVATION_TIMEOUT','OBSERVATION',error=TimeoutError()).model_dump(mode='json',by_alias=True)}
    diagnostic={**page.trial_details['verification_attempts']['SHADOW'],'latest':failed}
    page=replace(page,trial_details={'readiness_handoff':proof,'verification_attempts':{'SHADOW':diagnostic}})
    assert handoff.deadline(page,subject=subject,now=page.now) is None


def test_deferred_diagnostic_guard_has_an_executed_falsifier(deferred,monkeypatch):
    text=inspect.getsource(handoff._deferred_attempt)
    guard="and attempt.diagnostic.code == 'FOREGROUND_BUSY'"
    assert text.count(guard)==1
    scope={};exec(text.replace(guard,''),vars(handoff),scope)
    monkeypatch.setattr(handoff,'_deferred_attempt',scope['_deferred_attempt'])
    with pytest.raises(AssertionError):
        test_deferred_handoff_never_admits_foreign_negative_or_unproved_work(deferred,'other_diagnostic')

@pytest.mark.parametrize('outcome', ['RUNNING', 'DEFERRED'])
def test_signed_predecessor_rollover_retains_its_original_budget(deferred, outcome):
    db, page, subject, raw = deferred
    prior = dict(raw, subject_sha256='f'*64,
                 supersession_started_at=raw['admitted_at'],
                 supersession_deadline=raw['deadline'])
    if outcome == 'RUNNING':
        prior.update(outcome='RUNNING', diagnostic=None, work_started_at=raw['admitted_at'],
                     work_deadline=(datetime.fromisoformat(raw['admitted_at'])+
                                    timedelta(minutes=5)).isoformat())
    attempt_store.publish_owned(db, owner_id=db.execute(
        'SELECT owner_id::text FROM sentinel_operational_verification_owner WHERE id=1').fetchone()[0],
        scope='SHADOW', attempt=prior, now=page.now)
    db.commit()
    diagnostic = attempt_store.read_owned(db, scope='SHADOW', now=page.now)
    page = replace(page, trial_details={'verification_attempts': {'SHADOW': diagnostic}})
    proof = handoff.capture(db, page, subject=subject,
                           owner_expiry=page.now+timedelta(seconds=30), now=page.now)
    assert proof is not None, 'a typed deferred predecessor lost the signed subject rollover'
    assert proof['subject_sha256'] == subject
    assert proof['verification_publication_at'] is not None
    assert proof['deferred_attempt_at'] is None
    explained = replace(page, trial_details={**page.trial_details, 'readiness_handoff': proof})
    assert handoff.classify(explained, subject=subject, now=page.now) is not None
    assert handoff.deadline(explained, subject=subject, now=page.now+timedelta(seconds=30)) is None


@pytest.mark.parametrize('fault', ['no_episode', 'before_publication', 'episode_expired',
    'attempt_expired', 'latched_failure', 'wrong_diagnostic', 'runtime', 'future_worker',
    'expired_worker', 'no_worker', 'measured_negative'])
def test_deferred_rollover_requires_original_episode_and_current_positive_inputs(deferred, fault):
    db, page, subject, raw = deferred
    attempt = dict(raw, subject_sha256='f'*64,
                   supersession_started_at=raw['admitted_at'], supersession_deadline=raw['deadline'])
    if fault == 'no_episode':
        attempt.update(supersession_started_at=None, supersession_deadline=None)
    elif fault == 'before_publication':
        attempt.update(supersession_started_at=(page.now-timedelta(minutes=2)).isoformat(),
                       supersession_deadline=(page.now+timedelta(minutes=8)).isoformat())
    elif fault == 'episode_expired':
        attempt['supersession_deadline'] = page.now.isoformat()
    elif fault == 'attempt_expired':
        attempt['deadline'] = page.now.isoformat()
    elif fault in {'latched_failure', 'wrong_diagnostic'}:
        failure = observer_failure.failure('OBSERVATION_TIMEOUT', 'OBSERVATION', error=TimeoutError())
        attempt['latched_failure' if fault == 'latched_failure' else 'diagnostic'] = failure.model_dump(
            mode='json', by_alias=True)
    diagnostic = dict(page.trial_details['verification_attempts']['SHADOW'], latest=attempt)
    if fault == 'runtime':
        diagnostic['runtime'] = {'git_commit':'9'*40,'image_digest':'sha256:'+'2'*64}
    rows = list(page.rows)
    for i,row in enumerate(rows):
        if row.key == 'shadow_worker':
            if fault == 'future_worker': rows[i] = replace(row, as_of=page.now+timedelta(seconds=1))
            elif fault == 'expired_worker': rows[i] = replace(row, valid_until=page.now)
            elif fault == 'no_worker': rows[i] = replace(row, operational_fact=None)
        elif row.key == 'feed' and fault == 'measured_negative':
            rows[i] = replace(row, status=model.FAIL, feed_readiness=None)
    page = replace(page, rows=rows, trial_details={'verification_attempts':{'SHADOW':diagnostic}})
    assert handoff.capture(db, page, subject=subject,
        owner_expiry=page.now+timedelta(seconds=30), now=page.now) is None


def test_deferred_rollover_episode_guard_has_executed_falsifier(deferred, monkeypatch):
    text = inspect.getsource(handoff._superseded_attempt)
    guard = '        and attempt.supersession_started_at is not None\n        and published <= attempt.supersession_started_at\n'
    assert text.count(guard) == 1
    scope = dict(vars(handoff)); exec(text.replace(guard, ''), scope)
    monkeypatch.setattr(handoff, '_superseded_attempt', scope['_superseded_attempt'])
    with pytest.raises(AssertionError):
        test_deferred_rollover_requires_original_episode_and_current_positive_inputs(deferred, 'before_publication')


def test_actual_parent_yield_and_subject_change_keep_the_original_signed_explanation(deferred):
    from sentinel import snapshot_scan_admission as gate
    from sentinel.panel import authority_reader, verification_service
    from tests.sentinel.test_observer_failure_diagnostics import positive
    from tests.sentinel.test_verifier_foreground_yield import wait_until
    db, page, subject, _ = deferred
    tick, key, calls = [0], ['a'*64], []
    def run(_function, _database, _paper, observed_subject, **_kwargs):
        calls.append(observed_subject)
        if len(calls) == 1:
            return positive(page.now)
        return observer_failure.classify(gate.DiscretionaryScanDeferred('private foreground')).model_dump(
            mode='json', by_alias=True)
    reader = authority_reader.Reader(runner=run, clock=lambda:tick[0], wall_clock=lambda:page.now+timedelta(seconds=tick[0]),
        execution_slot=verification_service._ObserverSlot(), evidence_reader=lambda *_:key[0],
        retain_failed_attempt=True)
    try:
        reader.read('private', include_paper=False)
        wait_until(lambda:reader.pending is None)
        reader.read('private', include_paper=False, allow_start=False)
        assert reader.attempt_state()['outcome'] == 'VERIFIED'
        key[0] = 'b'*64
        reader.read('private', include_paper=False)
        wait_until(lambda:reader.attempt_state()['outcome'] == 'DEFERRED')
        original = reader.attempt_state()
        key[0] = subject
        reader.read('private', include_paper=False, allow_start=False)
        current = reader.attempt_state()
        assert current == original and current['subject_sha256'] != subject
        assert datetime.fromisoformat(current['supersession_started_at']) == page.now
        owner = db.execute('SELECT owner_id::text FROM sentinel_operational_verification_owner WHERE id=1').fetchone()[0]
        attempt_store.publish_owned(db, owner_id=owner, scope='SHADOW', attempt=current, now=page.now); db.commit()
        diagnostic = attempt_store.read_owned(db, scope='SHADOW', now=page.now)
        page = replace(page, trial_details={'verification_attempts':{'SHADOW':diagnostic}})
        proof = handoff.capture(db, page, subject=subject, owner_expiry=page.now+timedelta(seconds=30), now=page.now)
        assert proof is not None and proof['verification_publication_at'] is not None
        later = handoff.capture(db, page, subject=subject, owner_expiry=page.now+timedelta(seconds=30),
                                now=page.now+timedelta(seconds=1))
        assert later['deadline'] == proof['deadline']
        explained = replace(page, trial_details={**page.trial_details,'readiness_handoff':proof})
        assert handoff.deadline(explained, subject=subject, now=page.now) == page.now+timedelta(seconds=30)
        ready = replace(page.row('feed'), status=model.OK, feed_readiness='READY',
            operational_fact=model.OperationalFact(kind='MARKET_DATA',state='READY',session=DECISION,sessions_behind=0))
        ready_page = replace(page, rows=[ready if row.key == 'feed' else row for row in page.rows],
                             display_basis={'native':{'SHADOW':subject}})
        assert handoff.close_check_deadline(ready_page, now=page.now) is not None
    finally:
        tick[0] = 1000
        reader.scan_available.set()
        wait_until(lambda:reader.pending is None)
    assert calls == ['a'*64,'b'*64]


@pytest.mark.parametrize('measured_failure',[False,True])
def test_signed_dashboard_review_and_http_agree_during_deferred_rollover(operational, monkeypatch, measured_failure):
    from sentinel.panel import review_store
    from tests.sentinel import test_close_signed_handoff as integration
    original = integration._new_publication
    def deferred_predecessor(db, owner):
        _, subject, published = original(db, owner)
        now = review_store.database_now(db)
        prior = _attempt('f'*64, 'DEFERRED', now)
        prior.update(supersession_started_at=prior['admitted_at'],supersession_deadline=prior['deadline'])
        attempt_store.publish_owned(db, owner_id=owner, scope='SHADOW', attempt=prior, now=now); db.commit()
        return 'f'*64, subject, published
    monkeypatch.setattr(integration,'_new_publication',deferred_predecessor)
    integration.test_signed_panel_during_closing_publication_before_verifier_admission(
        operational, monkeypatch, measured_failure, 'DEFERRED')


@pytest.mark.parametrize('outcome',['RUNNING','DEFERRED','CURRENT_DEFERRED'])
@pytest.mark.parametrize('fault',['none','expired','failed','no_worker_fact','future'])
def test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry(deferred,outcome,fault):
    db,page,subject,raw=deferred
    prior=dict(raw,subject_sha256=subject if outcome=='CURRENT_DEFERRED' else 'f'*64,supersession_started_at=raw['admitted_at'],
               supersession_deadline=raw['deadline'])
    if outcome=='RUNNING':
        prior.update(outcome='RUNNING',diagnostic=None,work_started_at=raw['admitted_at'],
                     work_deadline=(page.now+timedelta(minutes=5)).isoformat())
    diagnostic={**page.trial_details['verification_attempts']['SHADOW'],'latest':prior}
    worker=page.row('shadow_worker')
    if fault=='expired':worker=replace(worker,valid_until=page.now)
    elif fault=='failed':worker=replace(worker,status=model.FAIL)
    elif fault=='future':worker=replace(worker,as_of=page.now+timedelta(seconds=1))
    elif fault=='no_worker_fact':worker=replace(worker,operational_fact=None)
    ready=replace(page.row('feed'),status=model.OK,feed_readiness='READY',
        operational_fact=model.OperationalFact(kind='MARKET_DATA',state='READY',session=DECISION,sessions_behind=0))
    page=replace(page,rows=[ready if r.key=='feed' else worker if r.key=='shadow_worker' else r for r in page.rows],
        display_basis={'native':{'SHADOW':subject}},trial_details={'verification_attempts':{'SHADOW':diagnostic}})
    until=handoff.close_check_deadline(page,now=page.now)
    if fault=='none':assert until==worker.valid_until, 'feed-ready rollover renewed its worker expiry'
    else:assert until is None, 'unproved worker earned feed-ready predecessor progress'


def test_feed_ready_worker_expiry_has_executed_falsifier(deferred,monkeypatch):
    text=inspect.getsource(handoff.close_check_deadline)
    guard="worker.valid_until if rollover or admission is not None\n                               or attempt.outcome == 'DEFERRED' else None"
    assert text.count(guard)==1
    scope=dict(vars(handoff));exec(text.replace(guard,'None'),scope)
    monkeypatch.setattr(handoff,'close_check_deadline',scope['close_check_deadline'])
    with pytest.raises(AssertionError,match='worker expiry'):
        test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry(deferred,'DEFERRED','none')


def test_feed_ready_worker_eligibility_has_executed_falsifier(deferred,monkeypatch):
    monkeypatch.setattr(handoff,'_active_worker',lambda *_args,**_kwargs:True)
    with pytest.raises(AssertionError,match='unproved worker'):
        test_feed_ready_predecessor_keeps_current_worker_and_its_original_expiry(deferred,'RUNNING','expired')
