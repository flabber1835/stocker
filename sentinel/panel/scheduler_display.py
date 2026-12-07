"""Read-only display proof for a PAPER scheduler handoff."""
from dataclasses import replace
from datetime import datetime, timedelta

from sentinel.authority.verdict_timing import FRESHNESS
from sentinel.automation import parked_wait
from sentinel.execution.states import IN_FLIGHT
from sentinel.panel import display_dependencies, model


_SCHEDULER_FIELDS = frozenset({'schema', 'automation_lease', 'automation_parked'})
_ACTIVE_PROGRESS_AGE = timedelta(seconds=30)
_UNRESOLVED = ','.join(f"'{state.value}'" for state in sorted(IN_FLIGHT, key=lambda state: state.value))
_WAKE_PENDING_SQL = parked_wait.scheduled_wake_sql(
    pending_age='%(pending_age)s', parked_age='%(parked_age)s', authority_age='%(authority_age)s')


def scheduler_deadline(basis: dict) -> datetime | None:
    """Return the original deadline of an already validated scheduler term."""
    parked = basis.get('automation_parked')
    lease = basis.get('automation_lease')
    return datetime.fromisoformat(parked[4] if parked else lease[3]) if parked or lease else None


def _same_stable_inputs(before: dict, after: dict) -> bool:
    try:
        display_dependencies.validate_basis(before)
        display_dependencies.validate_basis(after)
    except (ValueError, TypeError, OverflowError):
        return False
    return ({key: value for key, value in before.items() if key not in _SCHEDULER_FIELDS}
            == {key: value for key, value in after.items() if key not in _SCHEDULER_FIELDS})


def successor(before: dict, after: dict) -> bool:
    """Compare captured stable inputs before considering native liveness."""
    if not _same_stable_inputs(before, after):
        return False
    previous_parked = before.get('automation_parked')
    current_parked = after.get('automation_parked')
    previous = previous_parked or before.get('automation_lease')
    current = current_parked or after.get('automation_lease')
    fence_advance = 2 if previous_parked and current_parked else 1
    return bool(previous and current and (previous_parked or current_parked)
        and (current[0], current[1], current[2]) == (previous[0], previous[1] + fence_advance, previous[2]))


def wake_candidate(before: dict, after: dict) -> bool:
    """The prior park reached its due time and there is no observed successor."""
    if not _same_stable_inputs(before, after):
        return False
    previous = before.get('automation_parked')
    current = after.get('automation_parked')
    return bool(previous and previous[3] == previous[4] and not after.get('automation_lease')
                and (current is None or current == previous))


_READ_PROGRESS = f"""
    WITH n AS MATERIALIZED (SELECT clock_timestamp() AS now)
    SELECT n.now,l.acquired_at,l.heartbeat_at,l.updated_at,l.expires_at,
           i.heartbeat_at,i.next_wake_at,c.authority_checked_at,
           CASE WHEN cert.claims->>'authorization_mode'='PAPER_OBSERVATION_ONLY' THEN NULL
                ELSE cert.expires_at END
    FROM n CROSS JOIN public.sentinel_automation_control c
    JOIN public.sentinel_automation_lease l ON l.id=c.id
    JOIN public.sentinel_automation_service_instances i ON i.instance_id=l.holder_id
    JOIN public.sentinel_execution_authority_state a ON a.id=1
    JOIN public.sentinel_signed_execution_certificates cert
        ON cert.certificate_sha256=a.active_certificate_sha256
        AND cert.certificate_sha256=c.certificate_sha256
    JOIN public.sentinel_execution_certificate_lifecycle life
        ON life.certificate_sha256=cert.certificate_sha256
    WHERE c.id=1 AND c.enabled AND NOT c.kill_switch_engaged AND c.broker='alpaca'
      AND (l.holder_id,l.fence_token,l.control_generation)=(%(holder)s,%(fence)s,%(generation)s)
      AND l.control_generation=c.generation AND l.acquired_at<=l.heartbeat_at
      AND l.heartbeat_at<=n.now AND i.heartbeat_at<=n.now
      AND i.callback_started_at IS NULL AND i.callback_deadline_at IS NULL AND i.last_error IS NULL
      AND c.authority_verdict='PASS' AND c.authority_checked_at<=n.now
      AND n.now<c.authority_checked_at+%(authority_age)s
      AND life.status='ACTIVE' AND cert.not_before<=n.now
      AND (cert.expires_at>n.now OR cert.claims->>'authorization_mode'='PAPER_OBSERVATION_ONLY')
      AND NOT EXISTS (SELECT FROM public.sentinel_execution_certificate_revocations r
                      WHERE r.certificate_sha256=cert.certificate_sha256)
      AND NOT EXISTS (SELECT FROM public.sentinel_execution_key_revocations r WHERE r.key_id=cert.key_id)
      AND CASE WHEN %(pending_due)s::timestamptz IS NOT NULL THEN
          i.next_wake_at=%(pending_due)s AND ({_WAKE_PENDING_SQL})
      WHEN %(parked)s THEN ({parked_wait.CURRENT_PROGRESS_SQL}) ELSE
          i.state='WAITING' AND l.heartbeat_at=i.heartbeat_at
          AND n.now<LEAST(l.expires_at,i.heartbeat_at+%(progress_age)s)
          AND i.next_wake_at>=i.heartbeat_at-%(progress_age)s
          AND i.next_wake_at<LEAST(l.expires_at,i.heartbeat_at+%(progress_age)s)
          AND NOT EXISTS (SELECT FROM public.sentinel_commands WHERE state IN ({_UNRESOLVED})) END
      AND (NOT %(discovery)s OR NOT EXISTS (SELECT FROM public.sentinel_automation_cycles x
          WHERE x.control_generation=c.generation OR EXISTS (
              SELECT 1 FROM public.sentinel_automation_cycle_events e
              WHERE e.cycle_id=x.cycle_id AND e.control_generation=c.generation)))
"""


def _discovery_wait(panel):
    cycle = panel.row('automation_cycle')
    return (cycle is not None and cycle.operational_fact is not None
            and (cycle.operational_fact.kind, cycle.operational_fact.state)
            == ('AUTOMATION_CYCLE', 'DISCOVERY_WAIT'))


def _read_progress(conn, term, *, parked, discovery, pending_due=None):
    holder, fence, generation = term[:3]
    return conn.execute(_READ_PROGRESS, dict(holder=holder, fence=fence, generation=generation,
        authority_age=FRESHNESS, progress_age=_ACTIVE_PROGRESS_AGE, parked=parked,
        discovery=discovery, pending_due=pending_due,
        pending_age=timedelta(seconds=parked_wait.OBSERVATION_SECONDS),
        parked_age=timedelta(seconds=parked_wait.MAX_PROGRESS_AGE_SECONDS))).fetchone()


def refresh(conn, panel: model.Panel, after: dict, *, now: datetime) -> tuple[model.Panel, datetime] | None:
    """Refresh scheduler-owned display rows from the caller's coherent read."""
    before = panel.display_basis
    old_leader = panel.row('automation_leader')
    if (not panel.local_paper_mode or panel.is_live_trading or not successor(before, after)
            or old_leader is None or old_leader.status != model.OK or old_leader.as_of is None):
        return None
    discovery = _discovery_wait(panel)
    parked = after.get('automation_parked')
    term = parked or after['automation_lease']
    holder, fence = term[:2]
    sample = _read_progress(conn, term, parked=parked is not None, discovery=discovery)
    if sample is None:
        return None
    sampled, acquired, heartbeat, transitioned, expires, pulse, wake, checked, certificate_expiry = sample
    if sampled < now:
        return None
    previous_parked = before.get('automation_parked')
    if previous_parked:
        due = datetime.fromisoformat(previous_parked[3])
        if (old_leader.value != 'PARKED' or due != datetime.fromisoformat(previous_parked[4])
                or not old_leader.as_of <= due <= acquired):
            return None
    if parked:
        deadline = parked_wait.progress_expiry(pulse, wake)
        if wake != datetime.fromisoformat(parked[3]) or not transitioned <= pulse:
            return None
        if previous_parked:
            # The new park retains the acquisition and the PASS proved during
            # the intervening tenure, after the previous scheduled wake.
            if not (acquired <= heartbeat <= transitioned and acquired <= checked <= transitioned):
                return None
        else:
            previous = before['automation_lease']
            prior_deadline = datetime.fromisoformat(previous[3])
            # The lease retains its last active heartbeat after the park.
            if (old_leader.value != f'{holder} · fence {previous[1]}'
                    or not acquired <= old_leader.as_of <= heartbeat <= transitioned < prior_deadline):
                return None
    else:
        deadline = expires
    if deadline != scheduler_deadline(after):
        return None
    bounds = [deadline, checked + FRESHNESS]
    if not parked:
        bounds.append(pulse + _ACTIVE_PROGRESS_AGE)
    if certificate_expiry is not None:
        bounds.append(certificate_expiry)
    liveness_deadline = min(bounds)

    leader = model.automation_leader_row(installed=True, enabled=True, killed=False,
        holder=holder, fence=fence, heartbeat_at=heartbeat, expires_at=expires, active=not parked,
        parked_heartbeat=pulse if parked else None, parked_due=wake if parked else None)
    replacements = {leader.key: replace(leader, valid_until=liveness_deadline)}
    if discovery:
        from sentinel.panel.sources import _discovery_poll_recovery

        recovery = _discovery_poll_recovery(None, dict(active=not parked, holder=holder, expires_at=expires),
            dict(instance_id=holder, state='PARKED' if parked else 'WAITING',
                 heartbeat_at=pulse, next_wake_at=wake), now=sampled)
        replacement = model.automation_cycle_row(installed=True, enabled=True,
            discovery_recovery=recovery, next_wake_at=wake)
        replacements[replacement.key] = replacement
        replacements.update((row.key, row) for row in model.automation_step_rows(
            installed=True, enabled=True, discovery_recovery=recovery))
    return display_dependencies.overlay(panel, replacements), liveness_deadline


def pending(conn, panel: model.Panel, after: dict, *, now: datetime) -> tuple[model.Panel, datetime] | None:
    """Report a due scheduled wake before the next permit exists, for display only."""
    before = panel.display_basis
    leader = panel.row('automation_leader')
    if (not panel.local_paper_mode or panel.is_live_trading or not wake_candidate(before, after)
            or leader is None or leader.status != model.OK or leader.value != 'PARKED'
            or leader.as_of is None):
        return None
    previous = before['automation_parked']
    due = datetime.fromisoformat(previous[3])
    discovery = _discovery_wait(panel)
    sample = _read_progress(conn, previous, parked=True, discovery=discovery, pending_due=due)
    if sample is None:
        return None
    sampled, acquired, heartbeat, transitioned, _, pulse, _, checked, certificate_expiry = sample
    if sampled < now or not acquired <= heartbeat <= transitioned <= leader.as_of <= pulse:
        return None
    deadline = parked_wait.wake_pending_expiry(pulse, due, checked, certificate_expiry)
    detail = 'Scheduled wake due. Waiting for the scheduler to acquire a new permit.'
    rows = [leader]
    if discovery:
        rows.extend(row for row in panel.rows
                    if row.key == 'automation_cycle' or row.key.startswith('automation_step_'))
    replacements = {row.key: model.Row(row.key, row.label, 'WAKING', model.PENDING,
        detail, pulse, valid_until=deadline) for row in rows}
    refreshed = display_dependencies.overlay(panel, replacements)
    return replace(refreshed, observation_current=False), deadline


def park_cutoff(conn, basis: dict, *, now: datetime) -> datetime | None:
    """Prove the reader's live native bounds extend strictly past a parked due."""
    term = basis.get('automation_parked')
    if term is None or term[3] != term[4]:
        return None
    due = datetime.fromisoformat(term[3])
    sample = _read_progress(conn, term, parked=True, discovery=False, pending_due=due if now >= due else None)
    if sample is None:
        return None
    sampled, acquired, heartbeat, transitioned, _, pulse, wake, checked, certificate_expiry = sample
    if sampled < now or wake != due or not acquired <= heartbeat <= transitioned <= pulse < due:
        return None
    horizon = parked_wait.wake_pending_expiry(pulse, due, checked, certificate_expiry)
    return horizon if max(sampled, due) < horizon else None
