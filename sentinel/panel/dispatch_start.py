"""Recollect the first PAPER dispatch while its original callback registers."""
from contextlib import closing
from datetime import timedelta

import psycopg

from sentinel.authority.verdict_timing import FRESHNESS
from sentinel.automation import callback_observation
from sentinel.execution.states import IN_FLIGHT
from sentinel.panel import model
from sentinel.panel.operational_snapshot import MAX_SECONDS


def _current(conn, run):
    live_callback = callback_observation.active_instance('sampled.at')
    return conn.execute(f"""
        WITH sampled AS MATERIALIZED (SELECT clock_timestamp() AS at)
        SELECT 1 {callback_observation.CURRENT_LEADER} CROSS JOIN sampled
        WHERE {callback_observation.ENABLED} AND c.broker='alpaca'
          AND (c.deployment_id,c.broker,c.broker_account_id,c.takeover_epoch)=
              (a.deployment_id,a.broker,a.broker_account_id,a.takeover_epoch)
          AND c.cycle_id=%s AND c.plan_id=%s AND c.updated_at=%s AND c.execute_at=%s
          AND c.state='EXECUTING' AND NOT c.historical_state_only
          AND c.failure_code IS NULL AND c.failure_detail IS NULL
          AND c.execute_at=c.execution_open_at+interval '1 minute' AND a.enabled_at<c.execution_open_at
          AND (c.rollout_mode,c.rollout_version)=(a.rollout_mode,a.rollout_version)
          AND c.execute_at<=c.updated_at AND c.updated_at<=sampled.at
          AND sampled.at<LEAST(c.execution_close_at,c.execute_at+%s)
          AND c.last_fence_token=l.fence_token AND l.expires_at>sampled.at
          AND a.authority_checked_at BETWEEN l.acquired_at AND sampled.at
          AND a.authority_checked_at>sampled.at-%s
          AND l.acquired_at<=s.heartbeat_at AND s.heartbeat_at<=sampled.at
          AND s.heartbeat_at>sampled.at-interval '30 seconds' AND s.last_error IS NULL
          AND ((s.state='WAITING' AND s.callback_started_at IS NULL AND s.callback_deadline_at IS NULL)
               OR ({live_callback}))
          AND (SELECT e.from_state='WAITING_OPEN' AND e.to_state='EXECUTING'
                    AND e.control_generation=c.control_generation AND e.fence_token=l.fence_token
               FROM sentinel_automation_cycle_events e WHERE e.cycle_id=c.cycle_id
               ORDER BY e.seq DESC LIMIT 1)
          AND NOT EXISTS (SELECT FROM sentinel_commands WHERE plan_id=c.plan_id)
          AND (SELECT o.seq::text=c.last_clean_reconciliation_id AND o.completeness='COMPLETE'
                  AND o.runtime_state='RUNNING' AND jsonb_array_length(o.orders)=0
               FROM sentinel_observations o ORDER BY o.seq DESC LIMIT 1)
          AND NOT EXISTS (SELECT FROM sentinel_commands WHERE state=ANY(%s)
              OR (state='PLANNED' AND updated_at>=c.execute_at))
    """, (run.intent.cycle_id, run.intent.plan_id, run.updated_at, run.intent.execute_at,
          timedelta(seconds=MAX_SECONDS), FRESHNESS, sorted(state.value for state in IN_FLIGHT))).fetchone() is not None


def recollect(panel, *, conn=None, database_url=None):
    from sentinel.panel import presentation as view

    trading = panel.row('trading_run')
    run = trading.trading_run if trading is not None else None
    now = panel.now
    if (run is None or run.state != 'EXECUTING' or run.orders or not panel.local_paper_mode or panel.is_live_trading
            or not run.intent.execute_at <= run.updated_at <= now < run.intent.execute_at + timedelta(seconds=MAX_SECONDS)
            or not trading.can_show_trading_run(now) or trading.status != model.WARN
            or not view._opening_capabilities(panel, broker=False)
            or not view._current_input_session(panel, str(run.intent.decision_session))):
        return False
    broker = panel.row('broker')
    if (broker is None or broker.status != model.OK or not broker.required_current
            or broker.as_of is None or broker.as_of >= run.intent.execute_at
            or broker.valid_until != broker.as_of + timedelta(minutes=10) or now < broker.valid_until
            or broker.effective_status(now) != model.FAIL or broker.recovery is not None
            or (broker.broker_working_orders, broker.broker_active_commands, broker.broker_uncertain_commands) != (0, 0, 0)
            or not model.checking_paper_row(panel.row('paper_reconciliation'), now=now)):
        return False
    for key, phase in (('automation_cycle', 'AUTOMATION_EXECUTING'),
                       ('automation_step_transport', 'AUTOMATION_TRANSPORT')):
        row = panel.row(key)
        if (not view._workflow(row, 'EXECUTING') or row.as_of != run.updated_at
                or row.status != model.WARN or row.effective_status(now) != model.WARN
                or row.recovery is None or row.recovery.phase != phase or not row.recovery.active(now)):
            return False
    if any(row.status in {model.UNKNOWN, model.FAIL} or row.is_future(now) for row in panel.rows):
        return False
    facts = view.health_facts(panel)
    if (set(facts['active']) - {'broker'} or set(facts['warnings']) -
            {'automation_cycle', 'automation_step_transport', 'trading_run', 'paper_reconciliation', 'broker'}):
        return False
    try:
        if conn is not None:
            # A failed optional read must leave the publication transaction usable.
            with conn.transaction():
                return _current(conn, run)
        from sentinel.feed import store
        with closing(store.connect(database_url, connect_timeout=2, statement_timeout_ms=500)) as native:
            return _current(native, run)
    except psycopg.Error:
        return False
