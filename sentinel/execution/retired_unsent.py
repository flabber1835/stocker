"""Durable proof that retired unfilled BUY stubs cannot require an order read."""
from collections.abc import Mapping

from sentinel.execution import journal
from sentinel.execution.states import IN_FLIGHT, TERMINAL, CommandState


_ACTIVE = sorted(state.value for state in IN_FLIGHT | {CommandState.PLANNED})

# Only retrospective panel proofs use this chain. Every hop stays in the
# completed decision/session and exact ownership domain; UNION bounds cycles.
_DISPLAY_PLAN_CHAIN = """EXISTS (
    WITH RECURSIVE display_plans(plan_id,superseded_by) AS (
        SELECT p.plan_id,p.superseded_by FROM sentinel_execution_plans p
        WHERE p.plan_id=waiting.plan_id
          AND (p.decision_session,p.effective_session,p.deployment_id,p.broker,p.broker_account_id,p.takeover_epoch)
             =(waiting.decision_session,waiting.effective_session,waiting.deployment_id,
               waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
        UNION
        SELECT p.plan_id,p.superseded_by FROM display_plans prior
        JOIN sentinel_execution_plans p ON p.plan_id=prior.superseded_by
        WHERE (p.decision_session,p.effective_session,p.deployment_id,p.broker,p.broker_account_id,p.takeover_epoch)
             =(waiting.decision_session,waiting.effective_session,waiting.deployment_id,
               waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
    ) SELECT 1 FROM display_plans WHERE plan_id=current.plan_id
)"""


def no_planned_buy_native_match(payload, planned_keys):
    """A restored checkpoint is not proof if native list or exact GET found it."""
    if not planned_keys:
        return True
    orders, exact = payload.get('orders'), payload.get('exact_evidence')
    if not isinstance(orders, list) or not isinstance(exact, list):
        return False
    if any(not isinstance(order, Mapping)
           or not isinstance(order.get('client_key'), str)
           or order['client_key'] in planned_keys for order in orders):
        return False
    return not any(not isinstance(item, Mapping)
        or not isinstance(item.get('client_key'), str)
        or item['client_key'] in planned_keys and item.get('order') is not None
        or isinstance(item.get('order'), Mapping)
            and item['order'].get('client_key') in planned_keys
        for item in exact)


def only_retired_unsent_buys(conn, cycle, observation, counts, *, now):
    """Prove the global PLANNED set cannot require broker reconciliation."""
    planned_count = counts.get('PLANNED', 0)
    if (not cycle or cycle.get('state') != 'WAITING_OPEN'
            or not 0 < planned_count <= 100
            or counts != {'PLANNED': planned_count}
            or observation['completeness'] != 'COMPLETE'
            or observation['runtime_state'] != 'RUNNING'):
        return False

    return _retired_evidence(conn, cycle['cycle_id'], cycle.get('plan_id'), planned_count,
        current_keys=(), required_keys=None, waiting=(cycle.get('next_wake_at'), now,
        observation['sequence'], observation['observed_at']))


def only_retired_opening_display(conn, cycle, observation, counts, *, now):
    """Identify old unsent stubs while the opening display's original anchor survives."""
    if not cycle or cycle.get('state') != 'EXECUTING':
        return only_retired_unsent_buys(conn, cycle, observation, counts, now=now)
    planned = counts.get('PLANNED', 0)
    if (not 0 < planned <= 100 or counts != {'PLANNED': planned}
            or observation['completeness'] != 'COMPLETE' or observation['runtime_state'] != 'RUNNING'):
        return False
    return _retired_evidence(conn, cycle['cycle_id'], cycle.get('plan_id'), planned,
        current_keys=(), required_keys=None, opening=(now, observation['sequence'], observation['observed_at']))


def retired_at_cutoff(conn, cycle, *, current_keys, retired_keys, deadline):
    """Exclude only identified, never-transported commands from a superseded plan."""
    if not retired_keys or len(current_keys | retired_keys) > 100 or current_keys & retired_keys:
        return False
    if conn.execute("SELECT 1 FROM sentinel_fills WHERE client_key=ANY(%s) LIMIT 1",
                    (sorted(retired_keys),)).fetchone():
        return False
    return _retired_evidence(conn, cycle.cycle_id, cycle.plan_id, len(retired_keys),
                             current_keys=current_keys, required_keys=retired_keys, deadline=deadline)


def only_retired_for_display(conn, cycle, observation, counts, *, now):
    """Retain the existing idle lifetime after a proved successful opening.

    This is a panel-only proof. Collection and execution keep their narrower
    phase contracts, and neither observation clocks nor deadlines are renewed.
    """
    if only_retired_opening_display(conn, cycle, observation, counts, now=now):
        return True
    if cycle and not cycle.get('plan_id'):
        cycle = _completed_close_anchor(conn, cycle, now=now)
    planned = counts.get('PLANNED', 0)
    if (not cycle or cycle.get('state') != 'SUCCEEDED'
            or not 0 < planned <= 100 or counts != {'PLANNED': planned}
            or observation['completeness'] != 'COMPLETE'
            or observation['runtime_state'] != 'RUNNING'):
        return False
    row = conn.execute("""
        SELECT clean.seq FROM sentinel_automation_cycles c
        JOIN sentinel_observations clean ON clean.seq::text=c.last_clean_reconciliation_id
        JOIN sentinel_observations latest ON latest.seq=(SELECT max(seq) FROM sentinel_observations)
        WHERE c.cycle_id=%s AND c.plan_id=%s AND c.state='SUCCEEDED'
          AND c.failure_code IS NULL AND c.failure_detail IS NULL
          AND c.execute_at<=clean.observed_at AND clean.observed_at<=c.completed_at
          AND c.completed_at<=%s AND latest.observed_at<=%s
          AND latest.seq=%s AND latest.observed_at=%s
          AND clean.seq<=latest.seq AND clean.observed_at<=latest.observed_at
          AND clean.completeness='COMPLETE' AND clean.runtime_state='RUNNING'
    """, (cycle['cycle_id'], cycle.get('plan_id'), now, now,
          observation['sequence'], observation['observed_at'])).fetchone()
    if row is None or conn.execute("""SELECT 1 FROM sentinel_fills f
        JOIN sentinel_commands c USING(client_key) WHERE c.state='PLANNED' LIMIT 1""").fetchone():
        return False
    if not _retired_evidence(conn, cycle['cycle_id'], cycle.get('plan_id'), planned,
            current_keys=(), required_keys=None, completed=True):
        return False
    clean = journal.load_observation_payload(conn, row[0])
    latest = journal.load_observation_payload(conn, observation['sequence'])
    return (clean.get('positions') is not None and clean['positions'] == latest.get('positions')
            and clean.get('completeness') == 'COMPLETE'
            and (clean.get('broker'), clean.get('account_id'))
                == (latest.get('broker'), latest.get('account_id'))
            and no_planned_buy_native_match(clean, {
                key for key, in conn.execute("SELECT client_key FROM sentinel_commands WHERE state='PLANNED'")})
            and all(order.get('state') in {s.value for s in TERMINAL} for order in clean['orders']))


def _completed_close_anchor(conn, cycle, *, now):
    """The current plan's successful opening still proves old stub retirement."""
    from sentinel.feed import calendar
    session = calendar.latest_closed_session(now)
    following = calendar.next_session(session)
    opened = calendar.session_window(following)[0]
    rows = conn.execute(f"""
        SELECT waiting.cycle_id,waiting.plan_id,waiting.state
        FROM sentinel_automation_cycles closing
        JOIN sentinel_automation_control control ON control.id=1
          AND closing.control_generation=control.generation
          AND closing.certificate_sha256=control.certificate_sha256
          AND closing.config_sha256=control.config_sha256
          AND (closing.deployment_id,closing.broker,closing.broker_account_id,closing.takeover_epoch)
              =(control.deployment_id,control.broker,control.broker_account_id,control.takeover_epoch)
        JOIN sentinel_execution_plans current ON current.superseded_by IS NULL
          AND (current.deployment_id,current.broker,current.broker_account_id,current.takeover_epoch)
              =(closing.deployment_id,closing.broker,closing.broker_account_id,closing.takeover_epoch)
        JOIN sentinel_automation_cycles waiting ON {_DISPLAY_PLAN_CHAIN}
          AND waiting.state='SUCCEEDED' AND waiting.completed_at<=closing.prepare_at
          AND waiting.effective_session=closing.decision_session
          AND waiting.decision_session<closing.decision_session
        WHERE closing.cycle_id=%s AND closing.plan_id IS NULL AND NOT closing.historical_state_only
          AND closing.decision_session=%s AND closing.effective_session=%s AND closing.execution_open_at=%s
          AND closing.prepare_at<=%s AND %s<closing.execution_open_at
          AND ((closing.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING','PLAN_READY')
                AND closing.failure_code IS NULL AND closing.failure_detail IS NULL)
            OR (closing.state='RETRY_WAIT'
                AND closing.diagnostic->>'retry_phase' IN ('PREFLIGHT_RECOVER','REFRESH','PREPARE')
                AND closing.failure_code IN ('ClosingDataPending','SourceDataPending',
                    'PreflightPublicationPinUnavailable','RefreshPublicationPinUnavailable')))
        LIMIT 2
    """, (cycle['cycle_id'], session, following, opened, now, now)).fetchall()
    return dict(zip(('cycle_id', 'plan_id', 'state'), rows[0])) if len(rows) == 1 else None


def _retired_evidence(conn, cycle_id, plan_id, retired_count, *, current_keys,
                      required_keys, waiting=None, deadline=None, completed=False, opening=None):
    # A pre-open display must still be anchored to the exact scheduled wake.
    # At cutoff the caller separately verifies both its saved and latest observations.
    if completed:
        phase = "waiting.state='SUCCEEDED'"
        phase_args = ()
    elif opening is not None:
        now, sequence, observed = opening
        phase = """waiting.state='EXECUTING' AND waiting.broker='alpaca'
              AND waiting.failure_code IS NULL AND waiting.failure_detail IS NULL
              AND waiting.execute_at<=waiting.updated_at AND waiting.updated_at<=%s
              AND %s<LEAST(waiting.execution_close_at,waiting.execute_at+interval '10 minutes')
              AND newest.seq=%s AND newest.observed_at=%s AND newest.observed_at<waiting.execute_at
              AND newest.seq::text=waiting.last_clean_reconciliation_id
              AND EXISTS (SELECT FROM sentinel_automation_lease l WHERE l.id=1
                  AND l.control_generation=control.generation AND l.fence_token=waiting.last_fence_token
                  AND l.holder_id IS NOT NULL AND l.acquired_at<=%s AND l.expires_at>%s)
              AND NOT EXISTS (SELECT FROM sentinel_commands WHERE plan_id=waiting.plan_id)
              AND NOT EXISTS (SELECT FROM sentinel_fills f JOIN sentinel_commands c USING(client_key)
                  WHERE c.state='PLANNED')"""
        phase_args = (now, now, sequence, observed, now, now)
    elif waiting is None:
        phase = "waiting.state IN ('EXECUTING','RECONCILING','RETRY_WAIT','SUPERSEDED')"
        phase_args = ()
    else:
        phase = """waiting.state='WAITING_OPEN' AND waiting.failure_code IS NULL
              AND waiting.next_wake_at=waiting.execute_at AND waiting.next_wake_at=%s
              AND %s<waiting.execute_at AND newest.seq=%s AND newest.observed_at=%s
              AND newest.seq::text=waiting.last_clean_reconciliation_id"""
        phase_args = waiting
    control_generation = ('waiting.control_generation BETWEEN 1 AND control.generation'
                          if completed else 'waiting.control_generation=control.generation')
    control_identity = ('(waiting.control_generation<control.generation OR '
                        '(waiting.certificate_sha256=control.certificate_sha256 '
                        'AND waiting.config_sha256=control.config_sha256))' if completed else
                        'waiting.certificate_sha256=control.certificate_sha256 '
                        'AND waiting.config_sha256=control.config_sha256')
    plan_anchor = _DISPLAY_PLAN_CHAIN if completed else 'current.plan_id=waiting.plan_id'
    rows = conn.execute(f"""
        SELECT cmd.client_key, old.execute_at, old.completed_at, prior.seq,
               waiting.broker, waiting.broker_account_id, newest.seq
        FROM sentinel_automation_cycles waiting
        JOIN sentinel_automation_control control ON control.id=1
          AND {control_generation} AND {control_identity}
          AND (waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
             =(control.deployment_id,control.broker,control.broker_account_id,control.takeover_epoch)
        JOIN sentinel_account_binding binding ON binding.id=1
          AND binding.ownership_state='SENTINEL_OWNED'
          AND (binding.deployment_id,binding.broker,binding.broker_account_id,binding.takeover_epoch)
             =(waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
        JOIN sentinel_execution_plans current ON {plan_anchor}
          AND current.superseded_by IS NULL
          AND (current.decision_session,current.effective_session)
             =(waiting.decision_session,waiting.effective_session)
          AND (current.deployment_id,current.broker,current.broker_account_id,current.takeover_epoch)
             =(waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
          JOIN sentinel_commands cmd ON cmd.state='PLANNED'
            AND (cmd.deployment_id,cmd.broker,cmd.broker_account_id,cmd.takeover_epoch)
               =(waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
          JOIN sentinel_execution_plans expired ON expired.plan_id=cmd.plan_id
            AND expired.effective_session<=current.decision_session
          AND (expired.deployment_id,expired.broker,expired.broker_account_id,expired.takeover_epoch)
             =(waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
        JOIN sentinel_automation_cycles old ON old.plan_id=expired.plan_id
            AND old.control_generation BETWEEN 1 AND waiting.control_generation
          AND (old.decision_session,old.effective_session)
             =(expired.decision_session,expired.effective_session)
          AND (old.deployment_id,old.broker,old.broker_account_id,old.takeover_epoch)
             =(waiting.deployment_id,waiting.broker,waiting.broker_account_id,waiting.takeover_epoch)
        JOIN sentinel_observations newest ON newest.seq=(SELECT max(seq) FROM sentinel_observations)

        JOIN sentinel_observations prior ON prior.seq::text=old.last_clean_reconciliation_id
          AND prior.seq<newest.seq AND prior.observed_at BETWEEN old.execute_at AND old.completed_at
        WHERE waiting.cycle_id=%s AND waiting.plan_id=%s AND ({phase})
          AND control.enabled AND NOT control.kill_switch_engaged
          AND control.authority_verdict='PASS'
          AND NOT waiting.historical_state_only AND NOT old.historical_state_only
          AND NOT (cmd.client_key=ANY(%s::text[]))
          AND old.state='SUPERSEDED' AND old.failure_code=%s
          AND old.completed_at<=newest.observed_at
          AND old.diagnostic->'clean'='true'::jsonb AND old.diagnostic->>'terminal_reason' IS NULL
          AND old.diagnostic->'unresolved'='[]'::jsonb
          AND old.diagnostic->'foreign_orders'='[]'::jsonb
          AND old.diagnostic->'foreign_positions'='[]'::jsonb
          AND old.diagnostic->'restricted_securities'='{{}}'::jsonb
          AND old.diagnostic->'expected'=old.diagnostic->'observed'

          AND newest.completeness='COMPLETE' AND newest.runtime_state='RUNNING'
          AND prior.completeness='COMPLETE' AND prior.runtime_state='RUNNING'
          AND cmd.side='BUY' AND cmd.filled_quantity=0 AND cmd.broker_order_id IS NULL
          AND (SELECT count(*) FROM sentinel_commands WHERE state=ANY(%s))=%s
            AND EXISTS (
                WITH RECURSIVE successors(plan_id,superseded_by,decision_session,effective_session) AS (
                    SELECT expired.plan_id,expired.superseded_by,
                           expired.decision_session,expired.effective_session
                    UNION
                    SELECT next_plan.plan_id,next_plan.superseded_by,
                           next_plan.decision_session,next_plan.effective_session
                    FROM successors
                    JOIN sentinel_execution_plans next_plan ON next_plan.plan_id=successors.superseded_by
                    WHERE next_plan.decision_session>=successors.decision_session
                      AND next_plan.effective_session>=successors.effective_session
                      AND next_plan.decision_session<=current.decision_session
                      AND next_plan.effective_session<=current.effective_session
                      AND (next_plan.deployment_id,next_plan.broker,next_plan.broker_account_id,next_plan.takeover_epoch)
                         =(current.deployment_id,current.broker,current.broker_account_id,current.takeover_epoch)
                )
                SELECT 1 FROM successors WHERE plan_id=current.plan_id
            )
        LIMIT 101
        """, (cycle_id, plan_id, *phase_args, sorted(current_keys),
              'MAX_EXECUTION_LATENESS_EXCEEDED', _ACTIVE, retired_count + len(current_keys))).fetchall()
    keys = {row[0] for row in rows}
    anchor = {tuple(row[3:]) for row in rows}
    if (len(rows) != retired_count or len(keys) != retired_count or len(anchor) != 1
            or (required_keys is not None and keys != required_keys)):
        return False
    prior, broker, account, newest = anchor.pop()
    from sentinel.automation.missed_buy_alert import no_transport_chain
    if not all(no_transport_chain(conn, key, execute_at=opened, as_of=completed, deadline=deadline)
               for key, opened, completed, *_ in rows):
        return False

    terminal = {state.value for state in TERMINAL}
    for sequence in (prior, newest):
        payload = journal.load_observation_payload(conn, sequence)
        if (payload.get('completeness') != 'COMPLETE'
                or (payload.get('broker'), payload.get('account_id')) != (broker, account)
                or not no_planned_buy_native_match(payload, keys)
                or any(order.get('state') not in terminal for order in payload['orders'])):
            return False
    return True
