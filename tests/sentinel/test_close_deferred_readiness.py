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
