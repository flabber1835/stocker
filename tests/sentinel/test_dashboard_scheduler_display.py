"""Read-only dashboard scheduler handoff against native PostgreSQL proof."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import time

import pytest

from sentinel import alert_service, operational_schema
from sentinel.authority.verdict_timing import FRESHNESS, renewal_age
from sentinel.automation import parked_wait, store
from sentinel.execution import journal
from sentinel.panel import display_dependencies, model, scheduler_display, sources
from tests.sentinel.test_automation_store import identity
from tests.sentinel.test_operational_catalog_integration import cluster, conn


def _clock(conn):
    return conn.execute('SELECT clock_timestamp()').fetchone()[0]


def _panel(conn):
    with conn.transaction(force_rollback=True):
        basis = display_dependencies.capture(conn, conn.info.dsn)
        now = _clock(conn)
        rows = sources._late_automation_rows(conn, [model.Row(
            'automation_leader', 'Leader', 'Fixture prior', model.UNKNOWN)])
    unrelated = model.Row('book', 'Book', 'Fixture book', model.OK, as_of=now)
    return model.Panel(now=now, local_paper_mode=True, display_basis=basis, rows=[*rows, unrelated])


@pytest.fixture
def active_scheduler(conn):
    operational_schema.install_quiescent(conn)
    expected = identity().model_copy(update={'broker': 'alpaca'})
    digest = expected.certificate_sha256
    conn.execute('''INSERT INTO sentinel_signed_execution_certificates
        (certificate_sha256,certificate_id,key_id,envelope_bytes,envelope,claims,
         issuer_generation,not_before,expires_at)
        VALUES(%s,'private-observation','private-key','private','{}',
        '{"authorization_mode":"PAPER_OBSERVATION_ONLY"}',1,
        clock_timestamp()-interval '2 days',clock_timestamp()-interval '1 day')''', (digest,))
    conn.execute('''INSERT INTO sentinel_execution_certificate_lifecycle
        (certificate_sha256,status,activated_at) VALUES(%s,'ACTIVE',clock_timestamp())''', (digest,))
    recorded, = conn.execute('''INSERT INTO sentinel_execution_authority_state
        (id,generation,highest_issuer_generation,active_certificate_sha256) VALUES(1,1,1,%s)
        ON CONFLICT(id) DO UPDATE SET generation=EXCLUDED.generation,
            highest_issuer_generation=EXCLUDED.highest_issuer_generation,
            active_certificate_sha256=EXCLUDED.active_certificate_sha256
        RETURNING active_certificate_sha256''', (digest,)).fetchone()
    assert recorded == digest
    conn.commit()
    store.activate(conn, binding=expected, actor='operator', reason='private handoff test')
    store.release_kill(conn, expected_binding=expected, actor='operator', reason='private handoff test')
    permit = _acquire(conn)
    store.record_authority_verdict(conn, verdict='PASS', detail='private signed verdict',
        holder_id=permit.holder_id, fence_token=permit.fence_token,
        control_generation=permit.control_generation, instance_id=permit.holder_id)
    return conn, permit


@pytest.fixture
def verified_scheduler(active_scheduler):
    conn, _ = active_scheduler
    # Complete the two canonical bootstrap phases for this empty journal.
    for _ in range(2):
        coverage = journal.bootstrap_observation_integrity(conn)
        conn.commit()
    assert coverage['body']['stage'] == 'COMPLETE'
    journal.require_observation_integrity(conn)
    conn.rollback()
    return active_scheduler


def _acquire(conn):
    wake = _clock(conn) + timedelta(seconds=6)
    return store.acquire_lease(conn, holder_id='private-waiting-worker', lease_seconds=120,
        instance_state='WAITING', next_wake_at=wake)


def _park(conn, permit, *, seconds=20):
    checked_at = store.load_control(conn).authority_checked_at
    due = _clock(conn) + timedelta(seconds=seconds)
    conn.rollback()
    wait = store.park_lease(conn, permit=permit, due=due, authority_checked_at=checked_at,
                           authority_renewal_age=renewal_age(3))
    assert wait is not None
    return wait


def _refresh(conn, panel, after):
    with conn.transaction(force_rollback=True):
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return scheduler_display.refresh(conn, panel, after, now=_clock(conn))


def _pending(conn, panel, after):
    with conn.transaction(force_rollback=True):
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return scheduler_display.pending(conn, panel, after, now=_clock(conn))


def _park_cutoff(conn, basis):
    with conn.transaction(force_rollback=True):
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return scheduler_display.park_cutoff(conn, basis, now=_clock(conn))


def _wait_until_due(conn, wait):
    delay = (wait.due - _clock(conn)).total_seconds()
    if delay > 0:
        time.sleep(delay + .01)


def test_successor_park_refreshes_only_scheduler_rows(active_scheduler):
    conn, permit = active_scheduler
    before = _panel(conn)
    wait = _park(conn, permit)
    after = _panel(conn).display_basis
    assert scheduler_display.successor(before.display_basis, after)
    handoff = _refresh(conn, before, after)
    assert handoff is not None
    refreshed, deadline = handoff
    assert deadline == wait.due == scheduler_display.scheduler_deadline(after)
    assert refreshed.row('automation_leader').value == 'PARKED'
    assert refreshed.row('automation_leader').valid_until == deadline
    assert refreshed.row('book') is before.row('book')
    assert refreshed.display_basis == before.display_basis

    altered = deepcopy(after)
    altered['paper_revision'][1] += 1
    assert not scheduler_display.successor(before.display_basis, altered)
    altered = deepcopy(after)
    altered['observation_anchor'] = ['1', '1', '(0,1)', '1', '1']
    assert not scheduler_display.successor(before.display_basis, altered)
    altered = deepcopy(after)
    altered['automation_parked'][1] += 1
    assert not scheduler_display.successor(before.display_basis, altered)
    altered['automation_parked'][0] = 'foreign-worker'
    assert not scheduler_display.successor(before.display_basis, altered)


@pytest.mark.parametrize('fault', ['stale PASS', 'revocation', 'callback', 'error', 'unknown command'])
def test_native_proof_rejects_a_missing_safety_condition(active_scheduler, monkeypatch, fault):
    conn, permit = active_scheduler
    before = _panel(conn)
    _park(conn, permit)
    after = _panel(conn).display_basis
    assert _refresh(conn, before, after) is not None
    if fault == 'stale PASS':
        conn.execute('UPDATE sentinel_automation_control SET authority_checked_at=clock_timestamp()-%s',
                     (FRESHNESS,))
    elif fault == 'revocation':
        conn.execute('''INSERT INTO sentinel_execution_certificate_revocations (certificate_sha256,reason)
            SELECT certificate_sha256,'private test' FROM sentinel_automation_control WHERE id=1''')
    elif fault == 'callback':
        conn.execute('UPDATE sentinel_automation_service_instances SET callback_started_at=clock_timestamp()')
    elif fault == 'error':
        conn.execute("UPDATE sentinel_automation_service_instances SET last_error='private test'")
    else:
        conn.execute('''INSERT INTO sentinel_commands
            (client_key,plan_id,security_id,deployment_id,broker,broker_account_id,takeover_epoch,
             symbol,side,quantity,state)
            VALUES('private-command','private-plan','private-security','sentinel-a','alpaca',
                   'paper-account-1',1,'AAA','BUY',1,'UNKNOWN')''')
    conn.commit()
    assert _refresh(conn, before, after) is None
    if fault == 'callback':
        # Remove only the all-modes guard. The scheduled-wake mode has its own
        # shared check, which does not participate in this pre-due park test.
        guard = 'i.callback_started_at IS NULL AND i.callback_deadline_at IS NULL AND i.last_error IS NULL'
        remaining = 'i.callback_deadline_at IS NULL AND i.last_error IS NULL'
        original = scheduler_display._READ_PROGRESS
        assert original.count(guard) == 1
        monkeypatch.setattr(scheduler_display, '_READ_PROGRESS', original.replace(guard, remaining))
        assert _refresh(conn, before, after) is not None


@pytest.mark.parametrize('early', [False, True])
def test_successor_wake_requires_park_proof_through_its_due_instant(active_scheduler, early):
    conn, permit = active_scheduler
    wait = _park(conn, permit, seconds=20 if early else 2)
    before = _panel(conn)
    if not early:
        _wait_until_due(conn, wait)
    acquired = _acquire(conn)
    after = _panel(conn).display_basis
    assert scheduler_display.successor(before.display_basis, after)
    result = _refresh(conn, before, after)
    if early:
        assert acquired.acquired_at < wait.due and result is None
    else:
        assert acquired.acquired_at >= wait.due and result is not None
        refreshed, deadline = result
        assert refreshed.row('automation_leader').value == f'{acquired.holder_id} · fence {acquired.fence_token}'
        assert deadline <= scheduler_display.scheduler_deadline(after)
        stale = deepcopy(before.display_basis)
        stale['automation_parked'][4] = (wait.due - timedelta(milliseconds=1)).isoformat()
        assert _refresh(conn, replace(before, display_basis=stale), after) is None


@pytest.mark.parametrize('verified_after_wake', [False, True])
def test_repark_requires_pass_on_the_intermediate_live_fence(active_scheduler, verified_after_wake):
    conn, permit = active_scheduler
    first = _park(conn, permit, seconds=2)
    before = _panel(conn)
    _wait_until_due(conn, first)
    intermediate = _acquire(conn)
    if verified_after_wake:
        store.record_authority_verdict(conn, verdict='PASS', detail='private signed verdict',
            holder_id=intermediate.holder_id, fence_token=intermediate.fence_token,
            control_generation=intermediate.control_generation)
    second = _park(conn, intermediate)
    after = _panel(conn).display_basis
    assert second.fence_token == first.fence_token + 2
    assert scheduler_display.successor(before.display_basis, after)

    handoff = _refresh(conn, before, after)
    if verified_after_wake:
        assert handoff is not None
        refreshed, deadline = handoff
        assert refreshed.row('automation_leader').value == 'PARKED'
        assert deadline == second.due
    else:
        assert handoff is None


def test_due_wake_is_pending_without_renewing_the_released_lease(verified_scheduler):
    conn, permit = verified_scheduler
    wait = _park(conn, permit, seconds=4)
    before = _panel(conn)
    scheduled_cutoff = wait.due + timedelta(seconds=parked_wait.OBSERVATION_SECONDS)
    assert _pending(conn, before, before.display_basis) is None
    assert _park_cutoff(conn, before.display_basis) == scheduled_cutoff
    assert alert_service._read_dispatch_health(conn).policy_state == 'PARKED'
    _wait_until_due(conn, wait)
    conn.rollback()
    after = _panel(conn).display_basis
    assert after['automation_lease'] is None and 'automation_parked' not in after
    assert _park_cutoff(conn, before.display_basis) == scheduled_cutoff
    health = alert_service._read_dispatch_health(conn)
    assert (health.policy_state, health.wake_pending_until) == ('WAKING', scheduled_cutoff)
    assert not health.operational_ready and not health.leader_active and health.parked_until is None
    assert alert_service._observe_health(conn, health=health, max_attempts=8) is None
    assert conn.execute("SELECT count(*) FROM sentinel_alert_outbox "
                        "WHERE event_type='AUTOMATION_OPERATIONAL_RED'").fetchone() == (0,)
    conn.rollback()

    # Either timing of the ordinary basis capture must reach the same proof.
    for captured in (before.display_basis, after):
        assert scheduler_display.wake_candidate(before.display_basis, captured)
        handoff = _pending(conn, before, captured)
        assert handoff is not None
        refreshed, deadline = handoff
        leader = refreshed.row('automation_leader')
        assert deadline == wait.due + timedelta(seconds=parked_wait.OBSERVATION_SECONDS)
        assert (leader.value, leader.status, leader.recovery) == ('WAKING', model.PENDING, None)
        assert leader.effective_status(wait.due) == model.PENDING
        assert leader.valid_until == deadline
        assert not refreshed.observation_current
        assert refreshed.row('book') is before.row('book')
        assert refreshed.display_basis == before.display_basis

    changed = deepcopy(after)
    changed['paper_revision'][1] += 1
    assert not scheduler_display.wake_candidate(before.display_basis, changed)
    assert _pending(conn, before, changed) is None
    stale = deepcopy(before.display_basis)
    stale['automation_parked'][4] = (wait.due - timedelta(milliseconds=1)).isoformat()
    assert _pending(conn, replace(before, display_basis=stale), after) is None

    with conn.transaction(force_rollback=True):
        lease = conn.execute('SELECT fence_token,expires_at FROM sentinel_automation_lease').fetchone()
        assert lease == (wait.fence_token, parked_wait.RELEASED_AT)
    successor = _acquire(conn)
    assert successor.fence_token == wait.fence_token + 1
    assert _pending(conn, before, after) is None
    assert _park_cutoff(conn, before.display_basis) is None
    assert alert_service._read_dispatch_health(conn).policy_state == 'LEADER_ACTIVE'


@pytest.mark.parametrize('refusal', ['late', 'withdrawn'])
def test_pending_wake_requires_the_exact_recent_parked_marker(verified_scheduler, monkeypatch, refusal):
    conn, permit = verified_scheduler
    wait = _park(conn, permit, seconds=2)
    before = _panel(conn)
    if refusal == 'withdrawn':
        assert store.record_parked_progress(conn, wait=wait, stopping=True)
    else:
        # Shorten the test's window while retaining the real PostgreSQL clock.
        monkeypatch.setattr(parked_wait, 'OBSERVATION_SECONDS', .001)
    _wait_until_due(conn, wait)
    conn.rollback()
    after = _panel(conn).display_basis
    assert scheduler_display.wake_candidate(before.display_basis, after)
    assert _pending(conn, before, after) is None
    health = alert_service._read_dispatch_health(conn)
    assert health.policy_state == 'WAITING_FOR_LEADER'
    alert = alert_service._observe_health(conn, health=health, max_attempts=8)
    assert alert.payload['reason'] == 'WAITING_FOR_LEADER'
    conn.rollback()
    if refusal == 'late':
        guard = ' AND n.now<i.next_wake_at+%(pending_age)s'
        original = scheduler_display._READ_PROGRESS
        assert original.count(guard) == 1
        monkeypatch.setattr(scheduler_display, '_READ_PROGRESS', original.replace(guard, ''))
        assert _pending(conn, before, after) is not None


def test_park_cutoff_refuses_an_authority_deadline_tie(active_scheduler):
    conn, permit = active_scheduler
    wait = _park(conn, permit)
    basis = _panel(conn).display_basis
    assert _park_cutoff(conn, basis) is not None
    conn.execute('UPDATE sentinel_automation_control SET authority_checked_at=%s',
                 (wait.due - FRESHNESS,))
    conn.commit()
    assert _park_cutoff(conn, basis) is None
