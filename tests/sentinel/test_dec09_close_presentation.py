from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from sentinel.panel import delivery, model, observer_failure, presentation
from tests.sentinel.test_panel_closing_preparation_health import checking_close_panel, changed_history_panel
from tests.support.dashboard_review import reviewed_panel


CLOSE = datetime(2026, 12, 9, 21, tzinfo=timezone.utc)


@pytest.mark.parametrize('fault', [None, 'wrong_boundary', 'old_owner', 'shadow_changed', 'failed'])
def test_owned_close_tick_is_amber_and_never_grants_readiness(fault):
    before = CLOSE - timedelta(milliseconds=103)
    previous = reviewed_panel(now=before, local_paper_mode=True, rows=[
        model.Row('shadow_worker', 'Worker', 'Running', model.OK, as_of=before,
                  required_current=True, valid_until=CLOSE+timedelta(minutes=1))])
    now = CLOSE + timedelta(milliseconds=160)
    until = CLOSE + timedelta(seconds=12)
    pending = replace(previous, now=now, observation_current=False,
                      observation_retained=True, observation_generated_at=before,
                      observation_valid_until=until, observation_changed_scopes=('PAPER',))
    if fault == 'shadow_changed':
        pending = replace(pending, observation_changed_scopes=('SHADOW', 'PAPER'))
    if fault == 'failed':
        pending = replace(pending, source_errors=['current source failed'])
    deadline = delivery.close_tick_refresh_deadline(previous, pending,
        expired_at=CLOSE if fault != 'wrong_boundary' else before,
        owner_expiry=until if fault != 'old_owner' else now, now=now)
    if fault:
        assert deadline is None
        return
    health = presentation.dashboard_health(replace(pending, close_tick_refresh_until=deadline))
    assert health['closing_refresh'] and health['color'] == 'amber'
    assert health['trading_continuity']['reason_codes'] == ['STATUS_UNKNOWN']
    assert health['plan_readiness'] == 'unavailable'
    assert health['trading_continuity']['next_action'] is None


@pytest.mark.parametrize('paper_fault', [None, 'foreign', 'expired', 'negative'])
def test_overlapping_close_checks_under_history_only_review(monkeypatch, paper_fault):
    page = checking_close_panel(monkeypatch)
    review = page.operator_review.model_copy(update={'status':'REVIEW', 'head':2, 'reviewed_head':1})
    paper = 'f'*64
    diagnostic = page.trial_details['verification_attempts']['SHADOW']
    attempt = dict(diagnostic['latest'], subject_sha256=paper)
    until = page.now + timedelta(seconds=7)
    attempt['work_deadline'] = (until if paper_fault != 'expired' else page.now).isoformat()
    if paper_fault == 'foreign':
        attempt['subject_sha256'] = '0'*64
    page = replace(page, operator_review=review,
        display_basis={'native':{**page.display_basis['native'], 'PAPER':paper}},
        trial_details={'verification_attempts':{'SHADOW':diagnostic, 'PAPER':dict(diagnostic, latest=attempt)}})
    row_until = page.row('shadow_verification').valid_until
    row = model.Row('paper_reconciliation', 'Alignment', 'CHECK IN PROGRESS',
        model.FAIL if paper_fault == 'negative' else model.WARN, required_current=True,
        valid_until=row_until, operational_fact=model.OperationalFact(kind='PAPER_VERIFICATION', state='CHECKING'),
        recovery=model.RecoveryEvidence(phase='FINANCIAL_VERIFICATION', automatic=True, deadline=row_until))
    page = replace(page, rows=[row if prior.key=='paper_reconciliation' else prior for prior in page.rows])
    facts = presentation.health_facts(page)
    health = presentation.dashboard_health(page)
    if paper_fault:
        if paper_fault == 'negative':
            assert 'paper_reconciliation' in facts['active']
        else:
            assert health['valid_until'] != until.isoformat()
        return
    assert facts == {'active':[], 'warnings':[]}
    assert health['label'] == 'Checking strategy for the next open · last verified values dated'
    assert health['color'] == 'amber' and health['plan_readiness'] == 'pending'
    assert health['valid_until'] == until.isoformat()
    assert health['trading_continuity']['reason_codes'] == ['AUTOMATIC_RECOVERY']
    assert page.operator_review == review


@pytest.mark.parametrize('fault', [None, 'old_publication', 'latched', 'expired'])
def test_ready_feed_and_retired_shadow_attempt_keep_original_progress_clock(monkeypatch, fault):
    page = checking_close_panel(monkeypatch)
    now = page.now
    review = page.operator_review.model_copy(update={'status':'REVIEW', 'head':2, 'reviewed_head':1})
    page = replace(page, operator_review=review)
    started = now-timedelta(seconds=2)
    finished = now-timedelta(seconds=1)
    if fault == 'expired':
        started = now-timedelta(seconds=601)
        finished = now-timedelta(seconds=600)
    publication = now if fault == 'old_publication' else finished
    page = changed_history_panel(page, 'feed', as_of=publication)
    diagnostic = page.trial_details['verification_attempts']['SHADOW']
    latest = diagnostic['latest']
    latest.update(subject_sha256='c'*64, admitted_at=started.isoformat(),
        outcome='SUPERSEDED', completed_at=finished.isoformat(),
        supersession_started_at=started.isoformat(), supersession_deadline=(started+timedelta(minutes=10)).isoformat(),
        work_started_at=None, work_deadline=None, deadline=(started+timedelta(seconds=30)).isoformat(),
        diagnostic=observer_failure.failure('SUBJECT_CHANGED', 'AFTER_OBSERVATION').model_dump(mode='json', by_alias=True))
    if fault == 'latched':
        latest['latched_failure'] = observer_failure.failure('NEGATIVE_RESULT', 'VALIDATION').model_dump(mode='json', by_alias=True)
    facts = presentation.health_facts(page)
    if fault:
        assert 'shadow_verification' in facts['warnings']
    else:
        assert facts == {'active':[], 'warnings':[]}
        assert presentation.dashboard_health(page)['label'].startswith('Checking strategy')
