"""Read-only evidence for one guarded local PAPER application handoff.

The host owns literal configuration, process execution and server-enforced SQL
read bounds. These readers never select a financial subject from a release
constant, mutate controls, or invoke preparation, orders or maintenance.
"""
from __future__ import annotations

import json
from datetime import timedelta
import re
import time

from . import checks, reactivated
from .model import COMPAT_DRAIN_PREDECESSOR, SUCCESSOR_MODES, DeliveryRefused, digest, handoff_mode, require, utcnow


_BINDING_KEYS = ('deployment_id', 'broker', 'broker_account_id', 'takeover_epoch')
_NOTIFICATION_GROUPS = frozenset({
    'alerts', 'delivered_alerts', 'events', 'fanouts', 'recipients', 'delivered_recipients'})
# Host readers stay stdlib-only. A regression binds this complete contract to
# the runtime read_projection.SUBJECT_ENV without importing runtime dependencies.
_VERIFICATION_SUBJECT_ENV = frozenset({
    'SENTINEL_GIT_COMMIT', 'SENTINEL_RUNTIME_IMAGE_DIGEST', 'SENTINEL_IMAGE_SOURCE_REVISION',
    'SENTINEL_TEST_IMAGE_DIGEST', 'SENTINEL_REVIEWED_DEPLOYMENT_MODE',
    'SENTINEL_SHADOW_OBSERVATION_ID', 'SENTINEL_SHADOW_STARTING_CASH',
    'SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256', 'SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256',
    'SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256', 'SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256',
    'SENTINEL_LOCAL_PAPER_MODE', 'SENTINEL_LOCAL_PAPER_ACCOUNT_ID',
    'SENTINEL_AUTHORIZED_RUNTIME', 'SENTINEL_RUNTIME_BACKUP_AUTHORITY',
    'SENTINEL_RECOVERED_ORDER_AUTHORITY', 'SENTINEL_PAPER_BUY_POLICY',
    'SENTINEL_PAPER_BUY_CAP_BPS', 'SENTINEL_PAPER_DEBUG_WINDOW',
    'SENTINEL_SHADOW_PUBLICATION_TIMING_POLICY'})
_PAPER_SUBJECT_ENV = frozenset({
    'SENTINEL_PAPER_BUY_POLICY', 'SENTINEL_PAPER_BUY_CAP_BPS', 'SENTINEL_PAPER_DEBUG_WINDOW'})
_AUTOMATION_PAPER_ENV = _PAPER_SUBJECT_ENV | frozenset({
    'ALPACA_BASE_URL', 'SENTINEL_LOCAL_PAPER_MODE', 'SENTINEL_LOCAL_PAPER_ACCOUNT_ID',
    'SENTINEL_LOCAL_PAPER_BACKUP_POLICY'})
_ROLE_AUTHORITY_ENV = frozenset({
    'SENTINEL_AUTHORIZED_RUNTIME', 'SENTINEL_RUNTIME_BACKUP_AUTHORITY',
    'SENTINEL_RECOVERED_ORDER_AUTHORITY'})


def _require_verification_subject(configuration):
    services = configuration['services']
    environments = {name: services[name]['environment'] for name in (
        'sentinel-panel', 'sentinel-verifier', 'sentinel-shadow', 'sentinel-authorized-cli')}
    panel, verifier = environments['sentinel-panel'], environments['sentinel-verifier']
    for key in sorted(_VERIFICATION_SUBJECT_ENV):
        require(panel.get(key, '') == verifier.get(key, ''), 'VERIFICATION_SUBJECT_MISMATCH: '+key)
    for key in sorted(_VERIFICATION_SUBJECT_ENV - _PAPER_SUBJECT_ENV - _ROLE_AUTHORITY_ENV):
        require(panel.get(key, '') == environments['sentinel-shadow'].get(key, ''),
                'VERIFICATION_BOOK_SUBJECT_MISMATCH: '+key)
    for key in sorted(_PAPER_SUBJECT_ENV):
        require(panel.get(key, '') == environments['sentinel-authorized-cli'].get(key, ''),
                'VERIFICATION_PAPER_SUBJECT_MISMATCH: '+key)


def compare_configuration(host, previous, candidate, state):
    """Compare rendered account/automation contracts in both exact images.

    This command parses configuration only: no database, credentials, volumes or
    broker network are passed to the fingerprint processes. Compose output stays
    private to the host and is never included in evidence records.
    """
    rendered = [json.loads(host.compose(values, 'config', '--format', 'json').stdout)
                for values in (previous, candidate)]
    environments = []
    for configuration, role in zip(rendered, ('predecessor', 'candidate')):
        services = (*host.predecessor_services(),'sentinel-authorized-cli') if role=='predecessor' else (
            'sentinel-shadow','sentinel-automation','sentinel-panel','sentinel-alert-dispatcher',
            'sentinel-authorized-cli','sentinel-verifier','sentinel-execution-collector')
        require(all(configuration['services'][service]['image'] == host.request[role]['image']
                    for service in services), 'Rendered application image does not match the reviewed role')
        panel_environment = configuration['services']['sentinel-panel']['environment']
        require('ALPACA_API_KEY' not in panel_environment and 'ALPACA_SECRET_KEY' not in panel_environment,
                'Panel unexpectedly receives broker credentials')
        if role=='candidate':
            sender=configuration['services']['sentinel-alert-dispatcher']['environment']
            collector=configuration['services']['sentinel-execution-collector']['environment']
            verifier=configuration['services']['sentinel-verifier']['environment']
            require(not sender.get('ALPACA_API_KEY') and not sender.get('ALPACA_SECRET_KEY')
                and not collector.get('SENTINEL_WEB_PUSH_VAPID_PRIVATE_KEY')
                and not verifier.get('ALPACA_API_KEY') and not verifier.get('ALPACA_SECRET_KEY'),
                'New operational roles have excessive credentials')
            _require_verification_subject(configuration)
        environment = configuration['services']['sentinel-automation']['environment']
        environments.append({key: value for key, value in environment.items()
            if key.startswith('SENTINEL_AUTOMATION_') or key in _AUTOMATION_PAPER_ENV})
    require(environments[0] == environments[1], 'Automation configuration changed between images')
    for role in ('predecessor', 'candidate'):
        result = host.run(['docker', 'run', '--rm', '-i', '--pull=never', '--network', 'none',
            '--cpus', '0.5', '--memory', '384m', '--entrypoint', 'python', host.request[role]['image'],
            '-B', '-c', checks.AUTOMATION_CONFIG], data=json.dumps(environments[0]).encode(), timeout=60)
        require(result.stdout.decode().strip() == state['control']['config_sha256'],
                'Image automation fingerprint does not match current control')


def valid_cursor_evidence(value):
    return (isinstance(value, dict) and set(value) == {'count', 'md5'}
            and type(value['count']) is int and value['count'] >= 0
            and isinstance(value['md5'], str)
            and re.fullmatch('[0-9a-f]{32}', value['md5']) is not None
            and (value['count'] != 0 or value['md5'] == checks.EMPTY_ISSUER_EVIDENCE_MD5))


def same_preserved_state(current, retained):
    """An authenticated legacy receipt compares its original snapshot fields."""
    if 'execution_recovery_evidence' not in retained:
        current = {key: value for key, value in current.items() if key != 'execution_recovery_evidence'}
    return current == retained


def same_canonical_proof(request, previous, candidate):
    if previous == candidate:
        return True
    worker = 'service_worker_sha256'
    # The installed launch document is embedded in the worker. This single
    # post-trade transition qualifies an exact byte pair, including push code.
    return (handoff_mode(request) == 'POST_TRADE'
            and request['predecessor']['commit'] == '1b4f2a60a132cbe46063807ecf39b0a12e939e07'
            and previous.get(worker) == 'ff65deb2935e07f0652f25013220213a213649a3616243c7aba3e7f41ef34a3a'
            and candidate.get(worker) == 'a2a5a2b7e99b89e1e5cc316f28d60318a6a72fd8e21fdee32374ec6ceeef8a08'
            and candidate == {**previous, worker: candidate[worker]})


def reactivated_observed_state(preserved, current, alert_id):
    """Allow only one witnessed alert append over the immutable preflight."""
    reason = 'REACTIVATED_STARTUP_PRESERVED_STATE_CHANGED'
    require(isinstance(preserved, dict) and isinstance(current, dict)
            and isinstance(alert_id, str), reason)
    before, after = preserved.get('retained_incidents'), current.get('retained_incidents')
    require(isinstance(before, dict) and isinstance(after, dict)
            and alert_id not in before and set(after) == set(before) | {alert_id}
            and all(after[key] == value for key, value in before.items()), reason)
    observed = dict(preserved, retained_incidents={**before, alert_id: after[alert_id]})
    require(current == observed, reason)
    return observed


REACTIVATED_RETAINED_INCIDENTS_SQL = """SELECT coalesce(jsonb_object_agg(x.alert_id,
  jsonb_build_object('event_type',x.event_type,'severity',x.severity,'payload',x.payload,
    'ack_state',x.ack_state,'created_at',x.created_at)),'{}'::jsonb)
  FROM sentinel_alert_outbox x WHERE x.severity='CRITICAL'
    AND x.ack_state='UNACKNOWLEDGED'"""


def reactivated_retained_incidents(host, expected):
    """Short post-panel recheck of the exact raw critical review subject."""
    actual = host.sql(REACTIVATED_RETAINED_INCIDENTS_SQL)
    require(isinstance(actual, dict) and actual == expected,
            'REACTIVATED_STARTUP_INCIDENT_CHANGED')


def snapshot(host, *, startup_alert_id=None):
    """Select exactly one current, prepared future cycle and its source closure."""
    mode = handoff_mode(host.request)
    require(startup_alert_id is None or mode == 'POST_TRADE_REACTIVATED',
            'REACTIVATED_STARTUP_MODE_REQUIRED')
    repair = mode=='BLOCKED_UNSENT'
    successor = mode in SUCCESSOR_MODES
    if mode=='POST_TRADE_REACTIVATED':
        require(getattr(host,'supports_post_trade_reactivated',False), 'REACTIVATED_BACKED_ADAPTER_REQUIRED')
    if repair:
        require(getattr(host,'supports_blocked_unsent',False)
            and host.load_values().get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY')=='REQUIRED_V1',
            'BLOCKED_UNSENT_BACKED_ADAPTER_REQUIRED')
    if mode=='POST_TRADE':
        require(getattr(host,'supports_post_trade',False)
            and host.load_values().get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY')=='REQUIRED_V1',
            'POST_TRADE_BACKED_ADAPTER_REQUIRED')
    if successor:
        require(getattr(host,'supports_post_trade_successor',False)
            and host.load_values().get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY')=='REQUIRED_V1',
            'POST_TRADE_SUCCESSOR_BACKED_ADAPTER_REQUIRED')
    current = host.sql(checks.snapshot_sql(mode))
    require(isinstance(current, dict) and current.get('candidate_count') == 1,
            'Exactly one current-generation plan matching the handoff mode is required')
    require(valid_cursor_evidence(current.get('issuer_evidence')),
            'ISSUER_EVIDENCE_PRESERVATION_MALFORMED')
    require(valid_cursor_evidence(current.get('execution_recovery_evidence')),
            'EXECUTION_RECOVERY_EVIDENCE_PRESERVATION_MALFORMED')
    control, cycle, plan = current['control'], current['cycle'], current['plan']
    bound = current.get('binding')
    values = host.load_values()
    require(current['system'] == host.request['predecessor']['system'],
            'PostgreSQL physical system identity changed')
    if values.get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY') == 'REQUIRED_V1':
        require(current['archive_mode'] == 'on' and bool(current['archive_command'])
            and 'archive_command='+current['archive_command'] in host.request['predecessor']['postgres']['command'],
            'Backed database archive policy changed')
    else:
        require(not values.get('SENTINEL_LOCAL_PAPER_BACKUP_POLICY')
            and current['archive_mode'] == 'off'
            and current['archive_command'] in ('', '(disabled)'),
            'Database suspended archive policy changed')
    require(current['fsync'] == 'on' and current['full_page_writes'] == 'on',
            'Database durability changed')
    require(control['enabled'] is True and control['kill_switch_engaged'] is repair
            and (repair or control['authority_verdict'] == 'PASS')
            and control['broker'] == 'alpaca'
            and control['broker_account_id'] == values['SENTINEL_LOCAL_PAPER_ACCOUNT_ID'],
            'Current control does not match the enabled local PAPER account')
    require(isinstance(bound, dict) and bound.get('ownership_state') == 'SENTINEL_OWNED'
            and all(bound.get(key) == control.get(key) for key in _BINDING_KEYS),
            'Durable account binding does not match current control')
    if repair:
        require(current['ready'] is True and plan is None and cycle.get('plan_id') is None
            and cycle.get('state')=='BLOCKED' and cycle.get('historical_state_only') is False
            and cycle.get('completed_at') is not None
            and checks.blocked_unsent_kind(cycle) is not None
            and cycle['control_generation']==control['generation']-1,
            'BLOCKED_UNSENT_INCIDENT_NOT_ELIGIBLE')
        proof=current.get('repair')
        require(isinstance(proof,dict) and proof.get('kill_event')=='KILL_ENGAGED'
            and proof.get('plain_kill') is True
            and all(type(proof.get(key)) is int and proof[key]==0 for key in
                ('lease_live','scoped_plans','scoped_commands','transport_events')),
            'BLOCKED_UNSENT_NOT_FENCED_OR_UNSENT')
    elif successor:
        require_post_trade_successor(current, healthy=mode=='POST_TRADE_REACTIVATED',
            startup_alert_id=startup_alert_id)
    else:
        require(current['ready'] is True and cycle['plan_id'] == plan['plan_id']
                and cycle['control_generation'] == control['generation'],
                'Saved plan is not ready with sufficient future execution margin')
    if mode=='POST_TRADE' or successor:
        skipped = mode=='POST_TRADE' and checks.clean_cash_retirement(cycle)
        successful = (cycle.get('state')=='SUCCEEDED'
            and cycle.get('failure_code') is None and cycle.get('failure_detail') is None)
        require((successful or skipped) and cycle.get('completed_at') is not None
            and isinstance(current.get('reconciliation'),dict)
            and str(current['reconciliation']['seq'])==str(cycle.get('last_clean_reconciliation_id')),
            'POST_TRADE_POSITIVE_RECONCILIATION_REQUIRED')
        if skipped:
            require(type(current.get('retired_plan_commands')) is int
                and current['retired_plan_commands']==0, 'RETIRED_PLAN_COMMANDS_EXIST')
    cycle_keys = _BINDING_KEYS if successor else (*_BINDING_KEYS, 'certificate_sha256',
        'rollout_mode', 'rollout_version', 'config_sha256')
    for key in cycle_keys:
        require(cycle[key] == control[key], 'Plan/control binding changed: '+key)
    require(current['inflight'] == 0 and current['other_active'] == 0,
            'An uncertain command or another active financial cycle exists')
    require(current['jobs_active'] == 0 and current['job_live_owners'] == 0,
            'Source acquisition/preparation remains active; leave it uninterrupted')
    source, publication = current['source_binding'], current['publication']
    require(publication['window_end'] == cycle['decision_session']
            and isinstance(source, dict) and source['job_state'] == 'PUBLISHED'
            and source['job_publication'] == publication['version'],
            'Current plan source publication is incomplete')
    require((repair or current['authority_md5'] is not None)
            and current['push_subscriptions']['active'] > 0
            and current['push_policy_md5'] is not None,
            'Prepared sizing authority or notification policy is absent')
    return current


def require_post_trade_successor(current, *, healthy=False, startup_alert_id=None):
    """Authenticate old completion without promoting its obsolete authority."""
    control,cycle,plan = current['control'],current['cycle'],current['plan']
    relation=current.get('successor')
    require(isinstance(relation,dict) and set(relation)=={
        'original_plan','current_plan','current_cycles','current_plans',
        'current_authority_md5','current_projection_md5','current_opening_md5'},
        'POST_TRADE_SUCCESSOR_SUBJECT_MALFORMED')
    require(relation['current_authority_md5'] is not None,
        'POST_TRADE_SUCCESSOR_CURRENT_AUTHORITY_ABSENT')
    original,active=relation['original_plan'],relation['current_plan']
    require(type(relation['current_cycles']) is int and relation['current_cycles']==0
        and type(relation['current_plans']) is int and relation['current_plans']==1,
        'POST_TRADE_SUCCESSOR_CURRENT_SCOPE_CHANGED')
    require(isinstance(original,dict) and isinstance(active,dict)
        and current['ready'] is True and cycle.get('historical_state_only') is False
        and type(cycle.get('control_generation')) is int
        and cycle['control_generation']<control['generation']
        and original.get('plan_id')==cycle.get('plan_id')
        and original.get('superseded_by')==plan.get('plan_id')==active.get('plan_id')
        and original['plan_id']!=active['plan_id'] and active.get('superseded_by') is None,
        'POST_TRADE_SUCCESSOR_DIRECT_LINEAGE_CHANGED')
    for key in _BINDING_KEYS:
        require(original.get(key)==active.get(key)==cycle.get(key)==control.get(key),
            'POST_TRADE_SUCCESSOR_ACCOUNT_CHANGED: '+key)
    for key in ('decision_session','effective_session'):
        require(original.get(key)==active.get(key)==cycle.get(key),
            'POST_TRADE_SUCCESSOR_SESSION_CHANGED: '+key)
    require(isinstance(original.get('target_basket'),dict)
        and original['target_basket']==active.get('target_basket')
        and original.get('target_exposure')==active.get('target_exposure'),
        'POST_TRADE_SUCCESSOR_TARGETS_CHANGED')
    for key in ('rollout_mode','rollout_version'):
        require(original.get(key)==cycle.get(key) and active.get(key)==control.get(key),
            'POST_TRADE_SUCCESSOR_ROLLOUT_CHANGED: '+key)
    require(original.get('rollout_certificate_sha256')==cycle.get('certificate_sha256')
        and active.get('rollout_certificate_sha256')==control.get('certificate_sha256'),
        'POST_TRADE_SUCCESSOR_CERTIFICATE_CHANGED')
    if healthy:
        reactivated.require_lineage(current, startup_alert_id=startup_alert_id)
        return
    incidents=current.get('retained_incidents')
    require(isinstance(incidents,dict) and bool(incidents),
        'POST_TRADE_SUCCESSOR_WORKER_INCIDENT_ABSENT')
    for alert_id,alert in incidents.items():
        payload=alert.get('payload') if isinstance(alert,dict) else None
        require(isinstance(alert_id,str) and re.fullmatch('[0-9a-f]{64}',alert_id)
            and alert.get('event_type')=='AUTOMATION_OPERATIONAL_RED'
            and alert.get('severity')=='CRITICAL' and alert.get('ack_state')=='UNACKNOWLEDGED'
            and isinstance(payload,dict) and payload.get('reason')=='WAITING_FOR_LEADER'
            and payload.get('control_generation')==control['generation']
            and type(payload.get('broker_outcome_unresolved')) is int
            and payload.get('broker_outcome_unresolved')==0,
            'POST_TRADE_SUCCESSOR_UNRELATED_INCIDENT')


def require_successor_worker_restart(host, item):
    """Only the identified old worker's fresh immutable-alert collision may wait."""
    require(handoff_mode(host.request)=='POST_TRADE_SUCCESSOR'
        and getattr(host,'supports_post_trade_successor',False)
        and item['Image']==host.request['predecessor']['image']
        and (item['State']['Running'] or item['State']['Restarting'])
        and not item['State']['OOMKilled'], 'POST_TRADE_SUCCESSOR_WORKER_NOT_OWNED')
    result=host.run(['docker','logs','--tail','80','--since','120s','--timestamps',item['Id']],timeout=15)
    def text(value):
        return value.decode(errors='replace') if isinstance(value,bytes) else value or ''
    lines=(text(result.stdout)+'\n'+text(getattr(result,'stderr',''))).splitlines()
    starts=[index for index,line in enumerate(lines) if 'Traceback (most recent call last):' in line]
    require(bool(starts),'POST_TRADE_SUCCESSOR_WORKER_INCIDENT_NOT_EXACT')
    lines=lines[starts[-1]:]
    errors=[line for line in lines if re.search(r'\b[A-Za-z_][A-Za-z_0-9.]*: ',line)
        and ('Error:' in line or 'Refused:' in line or 'Changed:' in line)]
    collision='ImmutableAlertChanged: alert idempotency key was reused with different content'
    traceback='\n'.join(lines)
    require(bool(errors) and errors[-1].endswith(collision)
        and re.search(r'File "[^"]*/sentinel/automation_runtime\.py", line [0-9]+, in notify\b',traceback)
        and re.search(r'File "[^"]*/sentinel/automation/outbox\.py", line [0-9]+, in enqueue\b',traceback),
        'POST_TRADE_SUCCESSOR_WORKER_INCIDENT_NOT_EXACT')
    return dict(container=item['Id'],image=item['Image'],exception='ImmutableAlertChanged')


def canonical_check(host, values, state, *, timeout=300):
    """Return the complete current-image proof for exact predecessor comparison."""
    bound = {key: state['binding'][key] for key in _BINDING_KEYS}
    bound.update(ownership_state=state['binding']['ownership_state'],
                 notes=state['binding'].get('notes') or '')
    mode = handoff_mode(host.request)
    repair = mode == 'BLOCKED_UNSENT'
    expected = dict(plan=None if repair else state['plan']['plan_id'], version=state['publication']['version'],
        account=state['control']['broker_account_id'], binding=bound,
        config=state['control']['config_sha256'],
        decision=state['cycle']['decision_session'], effective=state['cycle']['effective_session'])
    if mode == 'POST_TRADE':
        expected.update(handoff_mode='POST_TRADE',reconciliation_id=state['reconciliation']['seq'])
    if mode in SUCCESSOR_MODES:
        expected.update(handoff_mode=mode,
            reconciliation_id=state['reconciliation']['seq'],cycle_id=state['cycle']['cycle_id'],
            original_plan=state['successor']['original_plan'],
            original_plan_fingerprint=state['cycle']['plan_fingerprint'],
            original_execute_at=state['cycle']['execute_at'])
    if repair:
        kind = checks.blocked_unsent_kind(state['cycle'])
        require(kind is not None, 'BLOCKED_UNSENT_INCIDENT_NOT_ELIGIBLE')
        expected.update(handoff_mode='BLOCKED_UNSENT',cycle_id=state['cycle']['cycle_id'],
            generation=state['control']['generation'],recovery_kind=kind)
    result = host.compose(values, 'run', '--rm', '--no-deps', '--pull', 'never',
        '--entrypoint', 'python', 'sentinel-authorized-cli', '-B', '-c',
        checks.canonical_program(mode),
        json.dumps(expected, sort_keys=True), timeout=timeout)
    proof = json.loads(result.stdout)
    require(isinstance(proof, dict) and proof.get('transaction_read_only') is True,
            'Canonical evidence did not confirm server read-only execution')
    require(proof.get('plan') == expected['plan'], 'Canonical proof returned a different plan')
    if repair:
        require(proof.get('recovery_kind', checks.PUBLICATION_CHANGED_KIND) == kind,
            'BLOCKED_UNSENT_CANONICAL_KIND_CHANGED')
    return proof


def native_positions(host, values):
    """GET-only exact PAPER account identity, zero open orders, native quantities."""
    require(values.get('ALPACA_BASE_URL') == 'https://paper-api.alpaca.markets'
            and bool(values.get('SENTINEL_LOCAL_PAPER_ACCOUNT_ID')),
            'Native observation requires the explicit local PAPER account')
    result = host.compose(values, 'run', '--rm', '--no-deps', '--pull', 'never',
        '--entrypoint', 'python', 'sentinel-authorized-cli', '-B', '-c',
        checks.NATIVE_POSITIONS, timeout=60)
    positions = json.loads(result.stdout)
    require(isinstance(positions, dict), 'Native positions result is malformed')
    return positions


def notification_history(host):
    current = host.sql(checks.NOTIFICATION_SQL)
    require(isinstance(current, dict) and set(current) == _NOTIFICATION_GROUPS
            and all(isinstance(records, dict) for records in current.values()),
            'Notification history is incomplete')
    return current


def check_notification_history(host, previous):
    """Retain history; prove supported ACK progress separately from payloads."""
    require(isinstance(previous, dict) and set(previous) == _NOTIFICATION_GROUPS
            and all(isinstance(records, dict) for records in previous.values()),
            'Predecessor notification history is incomplete')
    current = notification_history(host)
    for group, records in previous.items():
        if group != 'alerts':
            require(all(current[group].get(key) == value for key, value in records.items()),
                    'Existing notification history changed: '+group)
    # Refuse altered delivery history before the rare authenticated ACK proof.
    records = previous['alerts']
    if not all(current['alerts'].get(key) == value for key, value in records.items()):
        from .notification_ack_progress import prove
        prove(host, records, current['alerts'])
    return {group: len(set(current[group])-set(previous[group])) for group in previous}


def leader(host):
    return host.sql("SELECT json_build_object('holder',holder_id,'fence',fence_token,"
        "'generation',control_generation,'heartbeat',heartbeat_at,"
        "'current',COALESCE(holder_id IS NOT NULL AND heartbeat_at>clock_timestamp()-interval '60 seconds' "
        "AND expires_at>clock_timestamp(),FALSE)) FROM sentinel_automation_lease WHERE id=1")


def idle(host, image):
    """Sample exact-image healthy IDLE and absence of a pending/active child."""
    data = host.container('sentinel-shadow')
    require(data['Image'] == image and data['State']['Running'] is True
            and data['State'].get('Health', {}).get('Status') == 'healthy'
            and not data['State']['Restarting'] and not data['State']['OOMKilled'],
            'The exact shadow runtime is not healthy')
    result = host.run(['docker', 'exec', data['Id'], 'python', '-B', '-c', checks.IDLE], timeout=15)
    return json.loads(result.stdout)


def drain_target(host):
    data=host.container('sentinel-shadow')
    require(data['Image']==host.request['predecessor']['image'] and data['State']['Running'],
            'DRAIN_PREDECESSOR_CHANGED')
    target=dict(container=data['Id'],image=data['Image'],restart_policy=data['HostConfig']['RestartPolicy'])
    if host.request['predecessor']['commit']!=COMPAT_DRAIN_PREDECESSOR:
        target.update(started_at=data['State']['StartedAt'],restart_count=data['RestartCount'])
        _cooperative_target(data,target,held=False,running=True)
    return target


NO_RESTART_POLICY = {'Name':'no','MaximumRetryCount':0}
ORIGINAL_RESTART_POLICY = {'Name':'unless-stopped','MaximumRetryCount':0}


def process_identity(data):
    started, count=data['State']['StartedAt'],data['RestartCount']
    require(isinstance(started,str) and bool(started) and not started.startswith('0001-')
        and type(count) is int and count>=0, 'DRAIN_PROCESS_IDENTITY_MALFORMED')
    return dict(started_at=started,restart_count=count)


def _cooperative_target(data, target, *, held=True, running=None):
    require(isinstance(target,dict) and set(target)=={
        'container','image','restart_policy','started_at','restart_count'},
        'DRAIN_CONTINUITY_TARGET_REQUIRED')
    require(target['restart_policy']==ORIGINAL_RESTART_POLICY,'DRAIN_RESTART_POLICY_UNREVIEWED')
    require(data['Id']==target['container'] and data['Image']==target['image'], 'DRAIN_TARGET_CHANGED')
    require(process_identity(data)=={key:target[key] for key in ('started_at','restart_count')},
            'DRAIN_PROCESS_CHANGED')
    require(not data['State']['Restarting'] and not data['State']['OOMKilled'],
            'DRAIN_PROCESS_UNSTABLE')
    if running is not None:
        require(data['State']['Running'] is running,'DRAIN_RUNNING_STATE_CHANGED')
    allowed=(NO_RESTART_POLICY,) if held else (target['restart_policy'],NO_RESTART_POLICY)
    require(data['HostConfig']['RestartPolicy'] in allowed,'DRAIN_RESTART_HOLD_CHANGED')


def hold_drain_restart(host, target):
    """DRAIN_REQUESTED already journals intent before this idempotent mutation."""
    data=host.container('sentinel-shadow')
    _cooperative_target(data,target,held=False,running=True)
    if data['HostConfig']['RestartPolicy']!=NO_RESTART_POLICY:
        host.run(['docker','update','--restart=no',target['container']],timeout=15)
    _cooperative_target(host.container('sentinel-shadow'),target,running=True)


def check_stopped_drain(host, target, proof):
    if proof['method']=='COOPERATIVE':
        _cooperative_target(host.container('sentinel-shadow'),target,running=False)


def _compat_barrier(host, values, target):
    config=json.loads(host.compose(values,'config','--format','json').stdout)
    env=config['services']['sentinel-shadow']['environment']
    private={'SENTINEL_PUBLICATION_RECEIPT_KEY':env['SENTINEL_PUBLICATION_RECEIPT_KEY'],
             'SENTINEL_STATE_DIR':'/var/lib/sentinel'}
    container=host.container('sentinel-shadow')
    require(container['Id']==target['container'] and container['Image']==target['image'],
            'COMPATIBILITY_DRAIN_CONTAINER_CHANGED')
    require(container['HostConfig']['RestartPolicy']=={'Name':'no','MaximumRetryCount':0},
            'COMPAT_RESTART_HOLD_CHANGED')
    mounts=[item for item in container['Mounts'] if item['Destination']=='/var/lib/sentinel']
    require(len(mounts)==1 and mounts[0]['Type']=='volume' and mounts[0]['Name']=='sentinel_sentinel_state',
            'COMPATIBILITY_DRAIN_STATE_VOLUME_CHANGED')
    with host.private_environment(private) as path:
        result=host.run(['docker','run','--rm','--pull=never','--network','none','--read-only',
            '--cpus','0.25','--memory','128m','--env-file',path,'--mount',
            'type=volume,src='+mounts[0]['Name']+',dst=/var/lib/sentinel,readonly',
            '--entrypoint','python',host.request['candidate']['image'],'-B','-c',checks.READ_COMPAT_DRAIN,
            host.request['operation_id'],digest(host.request),target['container'],target['image']],timeout=15)
    value=json.loads(result.stdout)
    container=host.container('sentinel-shadow')
    require(container['Id']==target['container'] and container['Image']==target['image'],
            'COMPATIBILITY_DRAIN_CONTAINER_CHANGED')
    require(container['HostConfig']['RestartPolicy']=={'Name':'no','MaximumRetryCount':0},
            'COMPAT_RESTART_HOLD_CHANGED')
    require(not container['State']['Running'] and not container['State']['Restarting'],
            'COMPATIBILITY_BARRIER_NOT_STOPPED')
    return dict(method='EXACT_B2_KERNEL_BARRIER',acknowledgement=value)


def request_drain(host, values, target):
    """Consume an incarnation-bound acknowledgement, never a sampled IDLE."""
    data=host.container('sentinel-shadow')
    require(data['Id']==target['container'] and data['Image']==target['image'],'DRAIN_TARGET_CHANGED')
    if host.request['predecessor']['commit']==COMPAT_DRAIN_PREDECESSOR:
        if not data['State']['Running']:
            return _compat_barrier(host,values,target)
        policy=target['restart_policy']
        require(policy=={'Name':'unless-stopped','MaximumRetryCount':0},'COMPAT_RESTART_POLICY_UNREVIEWED')
        require(data['HostConfig']['RestartPolicy'] in (policy,{'Name':'no','MaximumRetryCount':0}),
                'COMPAT_RESTART_POLICY_CHANGED')
        source=host.source/'sentinel/shadow_drain_compat.py'
        raw=source.read_bytes()
        import hashlib
        require(hashlib.sha256(raw).hexdigest()==host.request['qualification']['source_files']['sentinel/shadow_drain_compat.py'],
                'COMPATIBILITY_HELPER_NOT_QUALIFIED')
        host.run(['docker','update','--restart=no',target['container']],timeout=15)
        require(host.container('sentinel-shadow')['HostConfig']['RestartPolicy']=={'Name':'no','MaximumRetryCount':0},
                'COMPAT_RESTART_HOLD_NOT_INSTALLED')
        response=None
        try:
            result=host.run(['docker','exec','-i',target['container'],'python','-B','-',
                host.request['operation_id'],digest(host.request),target['container'],target['image']],data=raw,timeout=15)
            response=json.loads(result.stdout)
        except DeliveryRefused:
            # tini may tear down docker exec after the exact frozen parent dies.
            # Only an authenticated finite barrier AND stopped container admits it.
            pass
        if response=={'status':'BUSY_BEFORE_BARRIER'}:
            host.run(['docker','update','--restart=unless-stopped',target['container']],timeout=15)
            require(host.container('sentinel-shadow')['HostConfig']['RestartPolicy']==policy,
                    'COMPAT_RESTART_POLICY_NOT_RESTORED')
            require(False,'DRAIN_BUSY_BEFORE_BARRIER')
        return _compat_barrier(host,values,target)
    hold_drain_restart(host,target)
    request=json.loads(host.run(['docker','exec',target['container'],'python','-B','-m','sentinel.shadow_drain',
        'request','--operation-id',host.request['operation_id'],'--request-sha256',digest(host.request)],timeout=15).stdout)
    current=host.container('sentinel-shadow')
    _cooperative_target(current,target,running=True)
    started_at=utcnow();accept_until=started_at+timedelta(seconds=180)
    deadline=time.monotonic()+180
    acknowledgement=host.observe_drain(target,current,request,started_at=started_at,
        accept_until=accept_until,deadline=deadline)
    require(isinstance(acknowledgement,dict) and acknowledgement.get('request')==request,
        'DRAIN_REQUEST_REPLACED')
    _cooperative_target(host.container('sentinel-shadow'),target,running=True)
    require(time.monotonic()<deadline and started_at<=utcnow()<accept_until,
        'DRAIN_ACKNOWLEDGEMENT_DEADLINE')
    return dict(method='COOPERATIVE',acknowledgement=acknowledgement)


def check_drain(host, values, target, proof):
    data=host.container('sentinel-shadow')
    require(data['Id']==target['container'] and data['Image']==target['image'],'DRAIN_TARGET_CHANGED')
    if proof['method']=='EXACT_B2_KERNEL_BARRIER':
        require(_compat_barrier(host,values,target)==proof,'COMPATIBILITY_BARRIER_CHANGED')
    else:
        require(proof['method']=='COOPERATIVE','DRAIN_METHOD_UNREVIEWED')
        _cooperative_target(data,target)
        if not data['State']['Running']:
            # A stopped exact container cannot admit work; finite request still
            # binds the stage, rather than pretending its old live ack is fresh.
            from datetime import datetime,timezone
            expiry=datetime.fromisoformat(proof['acknowledgement']['request']['expires_at'])
            require(datetime.now(timezone.utc)<expiry,'DRAIN_ACKNOWLEDGEMENT_EXPIRED')
            return
        result=host.run(['docker','exec',target['container'],'python','-B','-m','sentinel.shadow_drain',
            'acknowledged','--operation-id',host.request['operation_id'],'--request-sha256',digest(host.request)],timeout=15)
        require(json.loads(result.stdout)==proof['acknowledgement'],'DRAIN_ACKNOWLEDGEMENT_CHANGED')
        _cooperative_target(host.container('sentinel-shadow'),target,running=True)


def migrate_operational_schema(host, candidate):
    result=host.compose(candidate,'run','--rm','--no-deps','--pull','never','--entrypoint','python',
        'sentinel-authorized-cli','-B','-c',
        checks.READ_OPERATIONAL_SCHEMA if handoff_mode(host.request) in ('BLOCKED_UNSENT', *SUCCESSOR_MODES)
        else checks.INSTALL_OPERATIONAL_SCHEMA,timeout=150)
    value=json.loads(result.stdout)
    require(isinstance(value,dict) and set(value)=={'installation','complete'}
        and type(value['complete']) is bool and isinstance(value['installation'],dict),
        'OPERATIONAL_MIGRATION_RESULT_MALFORMED')
    return value


def panel(host, state, *, wait_until=None, native_positions_count=None):
    """Require a current green page with the same saved plan and healthy sender."""
    data = host.container('sentinel-panel')
    repair=handoff_mode(host.request)=='BLOCKED_UNSENT'
    expected = dict(plan=None if repair else state['plan']['plan_id'],
        decision=state['cycle']['decision_session'], effective=state['cycle']['effective_session'])
    if handoff_mode(host.request)=='POST_TRADE':
        expected['handoff_mode']='POST_TRADE'
        if checks.clean_cash_retirement(state['cycle']):
            expected.update(clean_retired=True, cycle_id=state['cycle']['cycle_id'],
                completed_at=state['cycle']['completed_at'],
                reconciliation_id=state['reconciliation']['seq'])
    if handoff_mode(host.request) in SUCCESSOR_MODES:
        expected.update(handoff_mode=handoff_mode(host.request),
            cycle_id=state['cycle']['cycle_id'],original_plan=state['cycle']['plan_id'],
            retained_incidents=state['retained_incidents'])
    if repair:
        expected.update(handoff_mode='BLOCKED_UNSENT',cycle_id=state['cycle']['cycle_id'],
            certificate=state['control']['certificate_sha256'],core_exposure=host.repair_core_exposure(state))
        if checks.blocked_unsent_kind(state['cycle'])==checks.PREPARE_CASH_CORRECTION_KIND:
            require(type(native_positions_count) is int and native_positions_count>=0,
                'BLOCKED_UNSENT_NATIVE_POSITIONS_NOT_PROVEN')
            expected.update(recovery_kind=checks.PREPARE_CASH_CORRECTION_KIND,
                native_positions_count=native_positions_count)
    program = checks.panel_program(handoff_mode(host.request),
        clean_retired=expected.get('clean_retired') is True, observed=wait_until is not None)
    arguments=[json.dumps(expected, sort_keys=True)]
    timeout=35
    if wait_until is not None:
        from . import readiness
        remaining=(wait_until-utcnow()).total_seconds()
        require(0<remaining<=readiness.SECONDS+5,'APPLICATION_READINESS_DEADLINE')
        arguments.extend([program, wait_until.isoformat()])
        program=readiness.PANEL_WAIT
        timeout=remaining+5  # Owned child has the earlier original internal cutoff.
    result = host.run(['docker', 'exec', data['Id'], 'python', '-B', '-c',program,
        *arguments], timeout=timeout)
    return json.loads(result.stdout)
