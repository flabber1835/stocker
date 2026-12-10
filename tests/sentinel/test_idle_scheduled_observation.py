"""Scheduled observations reuse valuation proofs without claiming reconciliation."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import inspect
from threading import Event
import textwrap
import time

import pytest

from sentinel.panel import authority_reader, model, read_projection, verification_service
from tests.sentinel.test_dashboard_dependency_handoff import operational, conn, pg, account  # noqa: F401


def scheduled_row(alignment='SCHEDULED_WITH_HISTORY', *, now=None):
    now = now or datetime.now(timezone.utc)
    return replace(model.paper_reconciliation_row(state=alignment,
        scheduled_until=now+timedelta(minutes=2), detail='Private immutable historical warning'), as_of=now)


def test_parked_owner_retains_exact_receipt_without_loading_account_basis(operational, monkeypatch):
    from sentinel.panel import display_dependencies

    connection, owner, _ = operational
    observed = datetime.now(timezone.utc)
    account(connection, observed_at=observed)
    row = scheduled_row(now=observed)
    reader = authority_reader.Reader(expected_keys=read_projection.PAPER_KEYS)
    reader.configuration = read_projection.subject_for(connection.info.dsn, True)
    reader.completed = ([row], [], observed)
    previous = {}
    verification_service._refresh_readers(connection, {'PAPER': reader}, connection.info.dsn,
        owner, previous, Event(), time.monotonic()+5)
    receipt = previous['PAPER']

    with monkeypatch.context() as guard:
        guard.setattr(display_dependencies, 'capture', lambda *a, **k: pytest.fail('loaded changed basis'))
        assert verification_service._renew_completed_paper_subject(
            connection, reader, connection.info.dsn, owner, previous, time.monotonic()+5)
    assert previous['PAPER'] is receipt

    account(connection, equity='103')
    assert verification_service._renew_completed_paper_subject(
        connection, reader, connection.info.dsn, owner, previous, time.monotonic()+5)
    rebound = previous['PAPER'][0]
    assert rebound['subject_sha256'] != receipt[0]['subject_sha256']
    assert (rebound['observed_at'], rebound['valid_until']) == (
        receipt[0]['observed_at'], receipt[0]['valid_until'])


@pytest.mark.parametrize('alignment', ['SCHEDULED', 'SCHEDULED_WITH_HISTORY'])
def test_scheduled_valuation_rebind_preserves_warning_and_original_clocks(operational, alignment):
    connection, owner, _ = operational
    observed = datetime.now(timezone.utc)
    account(connection, observed_at=observed)
    row = scheduled_row(alignment, now=observed)
    reader = authority_reader.Reader(expected_keys=read_projection.PAPER_KEYS)
    reader.configuration = read_projection.subject_for(connection.info.dsn, True)
    reader.completed = ([row], [], observed)
    completed = reader.completed
    previous = {}
    verification_service._refresh_readers(connection, {'PAPER':reader}, connection.info.dsn,
        owner, previous, Event(), time.monotonic()+5)
    old = previous['PAPER'][0]
    assert old['valuation_basis']
    account(connection, equity='103')
    verification_service._refresh_readers(connection, {'PAPER':reader}, connection.info.dsn,
        owner, previous, Event(), time.monotonic()+5)
    current = previous['PAPER'][0]
    assert current['subject_sha256'] != old['subject_sha256']
    assert (current['observed_at'], current['valid_until'], current['rows']) == (
        old['observed_at'], old['valid_until'], old['rows'])
    assert reader.completed is completed and reader.pending is None
    actual = read_projection.decode(current, previous['PAPER'][1],
        current_subject=current['subject_sha256'], scope='PAPER', now=datetime.now(timezone.utc))[0]
    assert actual == [row]
    assert actual[0].paper_alignment == alignment and 'NOT VERIFIED' in actual[0].value
    assert read_projection.rebase_completed_paper(connection, connection.info.dsn,
        previous['PAPER'], now=row.valid_until) is None, 'scheduled proof crossed the opening boundary'


@pytest.mark.parametrize('fault', ['wrong_key', 'wrong_status', 'no_required_clock', 'recovery',
                                 'expired', 'future', 'naive_expiry', 'naive_observation', 'naive_now',
                                 'pending', 'failed', 'multiple'])
def test_only_current_proved_scheduled_classifications_are_reusable(fault):
    now = datetime.now(timezone.utc)
    row = scheduled_row(now=now)
    changes = {
        'wrong_key': {'key':'other'}, 'wrong_status':{'status':model.OK},
        'no_required_clock':{'required_current':False}, 'recovery':{'recovery':object()},
        'expired':{'valid_until':now}, 'future':{'as_of':now+timedelta(microseconds=1)},
        'naive_expiry':{'valid_until':row.valid_until.replace(tzinfo=None)},
        'naive_observation':{'as_of':now.replace(tzinfo=None)},
        'pending':{'paper_alignment':'CHECKING'}, 'failed':{'paper_alignment':None,'status':model.FAIL},
    }
    row = replace(row, **changes.get(fault, {}))
    rows = [row, row] if fault == 'multiple' else [row]
    assert not read_projection.scheduled_paper_observation(rows,
        now=now.replace(tzinfo=None) if fault == 'naive_now' else now)


@pytest.mark.parametrize('change', ['cash-admission', 'flags', 'source', 'zero', 'future'])
def test_scheduled_reuse_refuses_every_nonvaluation_or_unproved_append(operational, change):
    connection, owner, _ = operational
    observed = datetime.now(timezone.utc)
    account(connection, observed_at=observed)
    row = scheduled_row(now=observed)
    reader = authority_reader.Reader(expected_keys=read_projection.PAPER_KEYS)
    reader.configuration = read_projection.subject_for(connection.info.dsn, True)
    reader.completed = ([row], [], observed)
    previous = {}
    verification_service._refresh_readers(connection, {'PAPER':reader}, connection.info.dsn,
        owner, previous, Event(), time.monotonic()+5)
    old = previous['PAPER']
    if change == 'source':
        connection.execute("INSERT INTO sentinel_processed_sessions(cursor_name,session,state) "
                           "VALUES('private-scheduled-invalidation',current_date,'{}')")
        connection.commit()
    account(connection, equity='0' if change == 'zero' else '103',
        buying_power='49' if change == 'cash-admission' else '50',
        flags={'account_blocked':True} if change == 'flags' else None,
        observed_at=observed+timedelta(seconds=30) if change == 'future' else None)
    assert read_projection.rebase_completed_paper(connection, connection.info.dsn, old,
                                                 now=datetime.now(timezone.utc)) is None
    connection.rollback()


@pytest.mark.parametrize(('guard', 'replacement', 'fault'), [
    ("row.key == 'paper_reconciliation'", 'True', 'wrong_key'),
    ('row.status == expected[row.paper_alignment]', 'True', 'wrong_status'),
    ('row.required_current is True', 'True', 'no_required_clock'),
    ('row.recovery is None', 'True', 'recovery'),
    ('and now < row.valid_until', '', 'expired'),
    ('and row.as_of <= now', '', 'future'),
    ('row.valid_until.utcoffset() == timedelta(0)', 'True', 'naive_expiry'),
    ('row.as_of.utcoffset() == timedelta(0)', 'True', 'naive_observation'),
    ('now.utcoffset() != timedelta(0)', 'False', 'naive_now'),
    ('len(rows) != 1', 'False', 'multiple'),
])
def test_scheduled_guard_has_executed_falsifier(monkeypatch, guard, replacement, fault):
    code = textwrap.dedent(inspect.getsource(read_projection.scheduled_paper_observation))
    assert code.count(guard) == 1
    scope = dict(vars(read_projection))
    exec(code.replace(guard, replacement), scope)
    monkeypatch.setattr(read_projection, 'scheduled_paper_observation', scope['scheduled_paper_observation'])
    # Clock guards also promise a clean refusal rather than an aware/naive crash.
    with pytest.raises((AssertionError, TypeError)):
        test_only_current_proved_scheduled_classifications_are_reusable(fault)
