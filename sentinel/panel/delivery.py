"""Scope-aware current styling, separate from native facts and transport age."""
from dataclasses import replace
from datetime import timedelta

from sentinel.panel import model

_FINANCIAL_SHADOW = model.SHADOW_ROW_KEYS | {'exposure', 'book', 'terminals'}
_SHADOW = _FINANCIAL_SHADOW | {'feed', 'ingest', 'shadow_segment',
    'paper_plan', 'trading_run', 'completed_trading_run', 'authority', 'automation_cycle'}
_PAPER = frozenset({'financial_activation', 'paper_reconciliation', 'paper_plan', 'trading_run',
    'completed_trading_run', 'alpaca_account', 'actual_account', 'broker',
    'ownership', 'automation', 'automation_leader', 'automation_cycle',
    'authority', 'runtime_identity', 'issuer_reference', *model.TRIAL_ROW_KEYS})
_INDEPENDENT = frozenset({'backup_restore', 'shadow_worker', 'automation_alerts',
    'alert_dispatcher', 'trading_environment'})
_KNOWN = _SHADOW | _PAPER | _INDEPENDENT
_CLOSE_STABLE_PAPER = frozenset({'ownership', 'authority', 'alpaca_account', 'broker',
    'automation', 'automation_leader', 'runtime_identity', 'issuer_reference'})
_SHADOW_VALUATION = model.SHADOW_ROW_KEYS - {'shadow_verification'}


def display_current(panel):
    """Human delivery can be proved independently of strict financial subjects."""
    return (panel.observation_current if panel.observation_display_current is None
            else panel.observation_display_current)


def display_keys(panel):
    return tuple(row.key for row in panel.rows
                 if row.key in _KNOWN or row.key.startswith('automation_step_'))


def close_cycle_display_keys(panel):
    return tuple(row.key for row in panel.rows
                 if row.key in _CLOSE_STABLE_PAPER and row.recovery is None)


def complete_receipt_handoff(panel):
    """Every changed receipt was reread inside the full display handoff's own clock."""
    scopes = set(panel.observation_changed_scopes)
    expiry = panel.observation_valid_until
    if (not scopes or scopes - {'SHADOW', 'PAPER'} or panel.observation_retained
            or not panel.observation_display_current or expiry is None or expiry.utcoffset() is None
            or panel.now >= expiry):
        return False
    required = {'paper_reconciliation'} if 'PAPER' in scopes else set()
    if 'SHADOW' in scopes:
        required.update(('shadow_verification', 'book', 'exposure', 'terminals'))
        required.update(row.key for row in panel.rows if row.key in _FINANCIAL_SHADOW)
    return required.issubset(panel.observation_revalidated_keys)


def current_review_handoff(panel):
    """The display reader authenticated the unchanged review and its handoff."""
    if not display_current(panel):
        return False
    if not panel.observation_retained:
        return panel.observation_changed_scopes == ('PAPER',) or complete_receipt_handoff(panel)
    # Only the native bell handoff grants full retained display on unchanged subjects.
    saved = panel.row('paper_plan')
    plan = saved.paper_plan if saved is not None else None
    generated, until = panel.observation_generated_at, panel.observation_valid_until
    return (not panel.observation_changed_scopes and panel.observation_display_current is True
            and plan is not None and generated is not None and plan.execution_open_at is not None
            and until is not None and generated < plan.execution_open_at <= panel.now < min(until, plan.execute_at)
            and panel.observation_display_keys == display_keys(panel))


def history_only_review(review):
    return (review is not None and review.status == 'REVIEW' and not review.active
            and not review.warnings and 0 < review.reviewed_head < review.head
            and review.reviewed_at is not None)


def finish_display_handoff(panel, *, now, owner_expiry, snapshot_expiry, account_keys):
    """Expire each proved row independently, then determine whole-page currency."""
    if owner_expiry <= now:
        return replace(panel, observation_display_current=False, observation_display_keys=account_keys)
    finished = replace(panel, now=now)
    keys = tuple(row.key for row in finished.rows
                 if row.key in finished.observation_display_keys and _source_current(finished, row))
    complete = all(row.key in keys or (
        row.key in _SHADOW_VALUATION and row.key in finished.observation_display_keys
        and 'SHADOW' not in finished.observation_changed_scopes
        and row.status in {model.OK, model.WARN} and row.is_stale(now) and not row.is_future(now))
        for row in finished.rows)
    return replace(finished, observation_display_keys=keys,
                   observation_display_current=now < snapshot_expiry and complete)


def opening_due_handoff(panel):
    """Recollect a due waiting view; this grants no current financial evidence."""
    from sentinel.panel.operational_snapshot import MAX_SECONDS
    from sentinel.panel.presentation import (
        _HISTORY_CURRENT_FACTS, _aware, _current_health_fact, _current_input_session,
        _enabled_policy, _row_boundary, _workflow, health_facts,
    )

    saved = panel.row('paper_plan')
    plan = saved.paper_plan if saved is not None else None
    if (not panel.local_paper_mode or panel.is_live_trading or panel.source_errors
            or len({row.key for row in panel.rows}) != len(panel.rows)
            or plan is None or saved.status != model.OK
            or not plan.execute_at <= panel.now
            or not panel.now < plan.execute_at + timedelta(seconds=MAX_SECONDS)
            or saved.valid_until != plan.execute_at or not _aware(saved.as_of)
            or saved.as_of >= plan.execute_at
            or saved.freshness is not None and panel.now >= saved.as_of+saved.freshness
            or any(leg.action == 'UNAVAILABLE' for leg in plan.legs)
            or not _enabled_policy(panel.row('automation'))
            or not all(_current_health_fact(panel, key) for key in _HISTORY_CURRENT_FACTS
                       if key != 'broker')
            or not panel.row('alpaca_account').can_show_paper_account(panel.now)
            or not _current_input_session(panel, str(plan.decision_session))):
        return False
    for key, phase in (('automation_cycle', 'AUTOMATION_WAITING_OPEN'),
                       ('automation_step_open', 'AUTOMATION_OPEN')):
        row = panel.row(key)
        recovery = row.recovery if row is not None else None
        schedule = row.operational_fact.schedule if row is not None and row.operational_fact else None
        if (row is None or not _workflow(row, 'WAITING_OPEN') or row.status != model.WARN
                or row.effective_status(panel.now) != model.WARN or not row.required_current
                or not _aware(row.as_of) or row.as_of >= plan.execute_at or row.is_stale(panel.now)
                or recovery is None or recovery.phase != phase or not recovery.automatic
                or recovery.operator_required or not recovery.active(panel.now)
                or not _aware(recovery.deadline) or panel.now >= recovery.deadline
                or recovery.next_attempt_at != plan.execute_at or schedule is None
                or schedule.execution_start != plan.execute_at
                or schedule.market_open != plan.execution_open_at
                or schedule.recovery_deadline != recovery.deadline):
            return False
    broker, paper = panel.row('broker'), panel.row('paper_reconciliation')
    if (broker is None or broker.status != model.OK or not broker.required_current
            or broker.recovery is not None or broker.valid_until != plan.execute_at
            or not _aware(broker.as_of) or broker.as_of >= plan.execute_at
            or broker.freshness is not None and panel.now >= broker.as_of+broker.freshness
            or broker.broker_working_orders != 0 or broker.broker_active_commands != 0
            or broker.broker_uncertain_commands != 0
            or paper is None):
        return False
    scheduled = (paper.required_current and paper.recovery is None
        and paper.paper_alignment in {'SCHEDULED','SCHEDULED_WITH_HISTORY'}
        and paper.status == (model.OK if paper.paper_alignment == 'SCHEDULED' else model.WARN)
        and paper.valid_until == plan.execute_at-timedelta(microseconds=1)
        and _aware(paper.as_of) and paper.as_of < paper.valid_until
        and (paper.freshness is None or panel.now < paper.as_of+paper.freshness))
    if not (scheduled or model.checking_paper_row(paper, now=panel.now)):
        return False
    expected = {'broker', 'paper_reconciliation', 'paper_plan',
                'automation_cycle', 'automation_step_open'}
    for row in panel.rows:
        boundary = _row_boundary(row)
        if (row.status in {model.FAIL, model.UNKNOWN} or row.is_future(panel.now)
                or row.key not in expected and row.required_current
                and (row.is_stale(panel.now) or boundary is not None and panel.now >= boundary)):
            return False
    facts = health_facts(panel)
    return not (set(facts['active']) | set(facts['warnings'])) - expected


def _waiting_run_matches(panel, plan, bell):
    row = panel.row('trading_run')
    if row is None:
        return True
    run = row.trading_run
    if run is None or run.state != 'WAITING_OPEN':
        return False
    # The recorded run projects original sizing and can omit the bell and
    # display estimates. Its immutable plan and dispatch must agree.
    intent = run.intent
    return ((intent.cycle_id, intent.plan_id, intent.decision_session, intent.effective_session,
             intent.execute_at, intent.created_at) ==
            (plan.cycle_id, plan.plan_id, plan.decision_session, plan.effective_session,
             plan.execute_at, plan.created_at) and intent.execution_open_at in (None, bell))


def opening_refresh_deadline(panel):
    """Bound an opening refresh label to the original signed display window."""
    from sentinel.panel.operational_snapshot import MAX_SECONDS

    generated = panel.observation_generated_at
    until = panel.observation_valid_until
    review = panel.operator_review
    if (not panel.local_paper_mode or panel.is_live_trading or panel.source_errors
            or set(panel.observation_changed_scopes) - {'PAPER'}
            or generated is None or until is None or review is None
            or review.status not in {'CLEAN', 'REVIEW'}):
        return None
    boundary = min(until, generated + timedelta(seconds=MAX_SECONDS))
    if not generated <= panel.now < boundary:
        return None
    cycle = panel.row('automation_cycle')
    if (cycle is None or cycle.operational_fact is None
            or cycle.operational_fact.kind != 'AUTOMATION_CYCLE'):
        return None
    state = cycle.operational_fact.state
    plan_row = panel.row('paper_plan')
    plan = plan_row.paper_plan if plan_row is not None else None
    if state == 'WAITING_OPEN' and plan is not None and plan_row.status == model.OK:
        bell = plan.execution_open_at
        schedule = cycle.operational_fact.schedule
        if schedule is not None:
            if schedule.execution_start != plan.execute_at or bell not in (None, schedule.market_open):
                return None
            bell = schedule.market_open
        if not _waiting_run_matches(panel, plan, bell):
            return None
        if (bell is not None and bell-timedelta(minutes=3) <= generated <= panel.now < bell
                and set(panel.observation_changed_scopes) == {'PAPER'}):
            return boundary
        if any(stamp is not None and generated < stamp <= panel.now for stamp in (bell, plan.execute_at)):
            return boundary
    trading = panel.row('trading_run')
    run = trading.trading_run if trading is not None else None
    broker = panel.row('broker')
    recovery = broker.recovery if broker is not None else None
    if (state in {'EXECUTING', 'RECONCILING'} and run is not None and run.state == state
            and trading.status == model.WARN and run.intent.execute_at <= run.updated_at <= generated
            and recovery is not None and recovery.phase == 'BROKER_CALLBACK_REFRESH'
            and recovery.deadline is not None and panel.now < recovery.deadline
            and recovery.active(panel.now)):
        return min(boundary, recovery.deadline)
    return None


def bell_handoff(conn, panel, *, expired_at, now):
    """Cross only the market clock tick with independently current waiting facts."""
    from sentinel.execution import opening_display
    from sentinel.panel.operational_snapshot import MAX_SECONDS
    from sentinel.panel.presentation import _missed_open_witness, _row_boundary, _scheduled_work_normal, health_facts

    saved = panel.row('paper_plan')
    plan = saved.paper_plan if saved is not None else None
    broker = panel.row('broker')
    review = panel.operator_review
    if (plan is None or plan.execution_open_at != expired_at
            or not panel.local_paper_mode or panel.is_live_trading or panel.source_errors
            or review is None or (review.status != 'CLEAN' and
                                  not (history_only_review(review) and _missed_open_witness(panel) is None))
            or not panel.now < expired_at <= now < plan.execute_at
            or now >= panel.now + timedelta(seconds=MAX_SECONDS)
            or not _waiting_run_matches(panel, plan, expired_at)
            or broker is None or broker.effective_status(now) != model.OK
            or broker.is_stale(now) or broker.is_future(now)
            or not _scheduled_work_normal(replace(panel, now=now))):
        return None
    for key in ('automation_cycle', 'automation_step_open'):
        schedule = panel.row(key).operational_fact.schedule
        if schedule is None or (schedule.market_open, schedule.execution_start) != (expired_at, plan.execute_at):
            return None
    for row in panel.rows:
        boundary = _row_boundary(row)
        if row.required_current and (row.is_future(now) or boundary is not None and now >= boundary):
            return None
    if any(health_facts(replace(panel, now=now)).values()):
        return None
    observed = opening_display.observed_at(
        conn, cycle_id=plan.cycle_id, plan_id=plan.plan_id, waiting=True)
    return display_keys(panel) if (observed is not None and broker.as_of is not None
                                   and broker.as_of <= observed <= now) else None


def close_tick_refresh_deadline(previous, panel, *, expired_at, owner_expiry, now):
    """Describe the exact signed close boundary while its successor is composed."""
    from sentinel.feed import calendar
    from sentinel.panel.operational_snapshot import MAX_SECONDS
    from sentinel.panel.presentation import dashboard_health

    if (not previous.local_paper_mode or previous.is_live_trading or not panel.observation_retained
            or owner_expiry is None or panel.source_errors
            or set(panel.observation_changed_scopes) - {'PAPER'}
            or any(row.status in {model.FAIL, model.UNKNOWN} and row_current(panel, row)
                   for row in panel.rows)):
        return None
    session = calendar.latest_closed_session(now)
    closed = calendar.session_window(session)[1]
    deadline = min(owner_expiry, previous.now + timedelta(seconds=MAX_SECONDS))
    if (closed != expired_at or not previous.now < closed <= now < deadline
            or dashboard_health(previous)['color'] != 'green'):
        return None
    return deadline


def closing_refresh_deadline(panel):
    """Bound partial close delivery to already proved operational progress."""
    from sentinel.feed import calendar
    from sentinel.panel.operational_snapshot import MAX_SECONDS
    from sentinel.panel.presentation import _fresh_worker, _row_boundary, visible_preparation

    generated, until = panel.observation_generated_at, panel.observation_valid_until
    review = panel.operator_review
    changed = set(panel.observation_changed_scopes)
    if (not panel.local_paper_mode or panel.is_live_trading or panel.source_errors
            or changed - {'SHADOW', 'PAPER'} or generated is None or until is None
            or review is None or review.status not in {'CLEAN', 'REVIEW'}):
        return None
    now = panel.now
    tick = panel.close_tick_refresh_until
    if tick is not None and now < min(until, tick):
        return min(until, tick)
    boundary = min(until, generated + timedelta(seconds=MAX_SECONDS))
    if not generated <= now < boundary or not _fresh_worker(panel, 'shadow_worker'):
        return None
    worker = panel.row('shadow_worker')
    if not row_current(panel, worker):
        return None
    feed = panel.row('feed')
    if feed is None or not row_current(panel, feed) or feed.is_future(now) or feed.is_stale(now):
        return None
    fact, recovery = feed.operational_fact, feed.recovery
    ready = (feed.effective_status(now) == model.OK and fact is not None
             and fact.kind == 'MARKET_DATA' and fact.state == 'READY' and fact.sessions_behind == 0)
    preparing = (feed.effective_status(now) == model.WARN and recovery is not None
                 and recovery.phase in {'FEED_INGEST', 'POST_CLOSE_SOURCE_WAIT',
                                        'SOURCE_PUBLICATION', 'SHADOW_ATTESTATION', 'READINESS_HANDOFF'}
                 and recovery.active(now))
    if not ready and not preparing:
        return None
    session = calendar.latest_closed_session(now)
    closed = calendar.session_window(session)[1]
    opened = calendar.session_window(calendar.next_session(session))[0]
    if not closed <= now < opened or ready and str(fact.session) != session:
        return None
    if not changed:
        ingest = panel.row('ingest')
        work = visible_preparation(panel)
        cycle = panel.row('automation_cycle')
        queued = cycle.recovery if cycle is not None else None
        stage = cycle.operational_fact if cycle is not None else None
        plan = panel.row('paper_plan')
        acquisition = (preparing and recovery.phase == 'FEED_INGEST'
            and queued is not None and queued.phase == 'AUTOMATION_PREFLIGHT_RECOVER_AVAILABILITY'
            and queued.automatic and not queued.operator_required
            and queued.next_attempt_at is not None
            and queued.deadline == queued.next_attempt_at
            and generated < queued.deadline <= now
            and stage is not None and stage.kind == 'AUTOMATION_CYCLE' and stage.state == 'RETRY_WAIT'
            and cycle.as_of is not None and closed <= cycle.as_of <= generated
            and (stage.schedule is None or stage.schedule.market_open == opened)
            and plan is not None and plan.status == model.PENDING and plan.paper_plan is None)
        if (not panel.observation_retained or not preparing
                or not (recovery.phase == 'POST_CLOSE_SOURCE_WAIT' or acquisition)
                or generated < closed or work is None or str(work.decision_session) != session
                or not row_current(panel, ingest) or not work.active_at(now)):
            return None
        boundary = min(boundary, work.active_until)
    if ready:
        cycle = panel.row('automation_cycle')
        stage = cycle.operational_fact if cycle is not None else None
        if (stage is None or stage.kind != 'AUTOMATION_CYCLE' or str(stage.session) != session
                or stage.state not in {'DISCOVERED', 'REFRESHING_DATA', 'PREPARING'}
                or cycle.as_of is None or not closed <= cycle.as_of <= generated
                or cycle.effective_status(now) != model.WARN or cycle.recovery is None
                or not cycle.recovery.active(now)):
            return None
        boundary = min(boundary, cycle.recovery.deadline or boundary)
    boundary = min(boundary, opened, worker.valid_until, _row_boundary(feed) or boundary)
    return boundary if now < boundary else None


def row_current(panel, row):
    # An absent report is neither a dated worker observation nor a stop. Full
    # display eligibility is decided from source scopes before this projection.
    if (row.key == 'shadow_worker' and row.status == model.UNKNOWN and row.required_current
            and row.operational_fact is not None and row.operational_fact.state == 'NOT_REPORTED'
            and row.as_of is None and row.valid_until is None and row.recovery is None
            and panel.local_paper_mode and not panel.is_live_trading
            and not panel.observation_current and not display_current(panel)):
        return False
    return _source_current(panel, row)


def _source_current(panel, row):
    if panel.observation_current:
        return True
    if row.key in panel.observation_display_keys and (
            row.key in _KNOWN or row.key.startswith('automation_step_')):
        return _within_display_bounds(panel, row)
    changed = set(panel.observation_changed_scopes)
    if (not changed and not panel.observation_retained) or changed - {'SHADOW', 'PAPER'}:
        return False
    negative = row.status in {model.FAIL, model.UNKNOWN}
    if row.key not in _KNOWN and not row.key.startswith('automation_step_') and not (
            panel.observation_retained and negative):
        return False
    revalidated = row.key in panel.observation_revalidated_keys and (
            'SHADOW' in changed and row.key in _FINANCIAL_SHADOW
            or 'PAPER' in changed and row.key == 'paper_reconciliation')
    current = revalidated or not (('SHADOW' in changed and (row.key in _SHADOW or row.key.startswith('automation_step_')))
                or ('PAPER' in changed and (row.key in _PAPER
                    or row.key.startswith('automation_step_'))))
    if not current or not panel.observation_retained:
        return current
    return _within_display_bounds(panel, row)


def _within_display_bounds(panel, row):
    if row.status in {model.FAIL, model.UNKNOWN}:
        return True
    if row.is_future(panel.now) or row.is_stale(panel.now):
        return False
    if row.key == 'feed' and panel.observation_retained and row.status == model.OK:
        from sentinel.feed import calendar
        fact = row.operational_fact
        if (fact is not None and fact.kind == 'MARKET_DATA' and fact.state == 'READY'
                and fact.sessions_behind == 0 and str(fact.session) != calendar.latest_closed_session(panel.now)):
            return False
    from sentinel.panel.presentation import _row_boundary
    boundary = _row_boundary(row)
    if row.paper_plan is not None:
        boundary = min(boundary, row.paper_plan.execute_at) if boundary else row.paper_plan.execute_at
    return panel.now < boundary if boundary is not None else not panel.observation_retained


def row_status(panel, row):
    from sentinel.panel.presentation import activation_wait_withdraws

    if activation_wait_withdraws(panel, row):
        return model.PENDING
    native = row.effective_status(panel.now)
    return native if row_current(panel, row) else model.PENDING


def row_color(panel, row):
    from sentinel.operational_status import color
    return color(row_status(panel, row)) if row_current(panel, row) else 'neutral'


def payload_panel(panel):
    """A detached presentation view cannot expose stale payloads as current."""
    return replace(panel, rows=[row if row_current(panel, row) else replace(row,
        shadow_book=None, paper_plan=None, paper_account=None, trading_run=None,
        preparation=None, order_outcomes=[]) for row in panel.rows])
