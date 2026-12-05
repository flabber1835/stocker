"""Read-only display proof for an adopted planless native-cash callback."""
from sentinel.automation.model import NativeCashAmountWait
from sentinel.automation.callback_observation import active_instance


def read_owned(conn, cycle_id):
    from sentinel import activation_fee_wait

    now = conn.execute('SELECT clock_timestamp()').fetchone()[0]
    wait = activation_fee_wait.read_owned(conn, now=now)
    if wait is None or not wait.scheduler_owned or wait.reason != 'CASH_AMOUNT_PENDING':
        return None
    # This does not change execution's CURRENT_LEADER join. An old cycle is
    # observed only under a current-generation adoption and live read-only
    # callback, with the current account's independently authenticated wait.
    row = conn.execute(f"""
        WITH sampled AS MATERIALIZED (SELECT clock_timestamp() AS at)
        SELECT s.callback_started_at,s.callback_deadline_at
        FROM sentinel_automation_cycles c
        JOIN sentinel_automation_control a ON a.id=1
        JOIN sentinel_automation_lease l ON l.id=1 AND l.control_generation=a.generation
        JOIN sentinel_automation_service_instances s ON s.instance_id=l.holder_id
        CROSS JOIN sampled
        WHERE c.cycle_id=%s AND c.state='RETRY_WAIT' AND c.plan_id IS NULL
          AND c.decision_session=%s AND a.generation=%s AND a.certificate_sha256=%s
          AND a.enabled AND NOT a.kill_switch_engaged AND a.authority_verdict='PASS'
          AND c.deployment_id=a.deployment_id AND c.broker=a.broker
          AND c.broker_account_id=a.broker_account_id AND c.takeover_epoch=a.takeover_epoch
          AND c.config_sha256=a.config_sha256
          AND (c.control_generation=a.generation AND c.certificate_sha256=a.certificate_sha256
            OR EXISTS (SELECT 1 FROM sentinel_automation_cycle_events e
                WHERE e.cycle_id=c.cycle_id AND e.control_generation=a.generation))
          AND c.failure_code IS NULL AND c.failure_detail IS NULL
          AND c.diagnostic->>'exception_type'=%s
          AND c.diagnostic->>'retry_phase'='PREFLIGHT_RECOVER'
          AND c.diagnostic->>'availability_retry_unbounded'='true'
          AND c.diagnostic->>'callback_failure'='TRANSIENT_INFRASTRUCTURE'
          AND c.diagnostic->>'terminal_reason' IS NULL
          AND ({active_instance('sampled.at')})
          AND c.next_wake_at<=s.callback_started_at AND sampled.at<c.execution_open_at
        """, (cycle_id, wait.decision_session, wait.control_generation, wait.certificate_sha256,
              f'{NativeCashAmountWait.__module__}.{NativeCashAmountWait.__qualname__}')).fetchone()
    return {'started_at': row[0], 'deadline': row[1]} if row is not None else None
