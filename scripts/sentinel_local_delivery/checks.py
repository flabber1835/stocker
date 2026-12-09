"""Read-only server programs used by the resumable local PAPER installer.

These programs do not accept source code or SQL from an operation receipt.
Canonical comparison obtains a fresh server-enforced read-only connection on
all attempts. Only typed corpus contention is retried within original clocks."""

from .model import SUCCESSOR_MODES
from . import reactivated


AUTOMATION_CONFIG = r'''import json,sys
from sentinel.automation_runtime import config_from_env
print(config_from_env(json.load(sys.stdin)).fingerprint)
'''

INSTALL_OPERATIONAL_SCHEMA = r'''import json,time
from sentinel import operational_schema,mirror_projection
from sentinel.automation import notification_completion
from sentinel.execution import journal,evidence_projection
from sentinel.feed import store
import os
c=store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=15000)
try:
    installation=operational_schema.install_quiescent(c)
    assert notification_completion.require_schema(c)
    for component in operational_schema.access_path_components():
        assert getattr(component, 'require_installed', component.require_schema)(c)
    c.rollback()
    end=time.monotonic()+90
    complete=False
    while time.monotonic()<end:
        proof=journal.bootstrap_observation_integrity(c,limit=128)
        c.commit()
        if proof['body']['stage']!='COMPLETE':
            c.rollback()
            continue
        proof=journal.advance_observation_integrity(c,limit=128)
        c.commit()
        if proof['through']!=evidence_projection.head(c,'OBSERVATION')[1]:
            c.rollback()
            continue
        c.rollback()
        proof=mirror_projection.bootstrap_step(c,limit=128)
        c.commit()
        if proof['body']['stage']!='COMPLETE':
            continue
        version,through=c.execute('SELECT version,window_end FROM sentinel_corpus_publications ORDER BY version DESC LIMIT 1').fetchone()
        c.rollback()
        proof=mirror_projection.advance(c,checked_through=through,publication_version=version,limit=128)
        c.commit()
        if (proof['body']['stage']=='COMPLETE' and proof['through']==evidence_projection.head(c,'MIRROR')[1]
                and proof['body']['checked_publication']==version and proof['body']['checked_through']==through.isoformat()):
            c.rollback()
            journal.require_observation_integrity(c)
            mirror_projection.require_current(c,current_frontier=through,current_publication_version=version)
            c.rollback()
            complete=True
            break
        c.rollback()
    print(json.dumps(dict(installation=installation,complete=complete),default=str,sort_keys=True))
finally:
    c.rollback();c.close()
'''

READ_OPERATIONAL_SCHEMA = r'''import json,os
from sentinel import operational_schema
from sentinel.automation import notification_completion
from sentinel.feed import store
c=store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=15000)
try:
    c.execute('BEGIN TRANSACTION READ ONLY')
    assert operational_schema.require_schema(c)
    notification_completion.require_schema(c, allow_absent=True)
    for component in operational_schema.access_path_components():
        assert getattr(component, 'require_installed', component.require_schema)(c)
    installation=operational_schema.installation(c,required=True)
    print(json.dumps(dict(installation=installation,complete=True),sort_keys=True))
finally:
    c.rollback();c.close()
'''

READ_COMPAT_DRAIN = r'''import json,os,sys
from datetime import datetime,timezone
from pathlib import Path
from sentinel import shadow_drain_compat as bridge
state=Path(os.environ.get('SENTINEL_STATE_DIR','/var/lib/sentinel'))
value=bridge.validate(bridge._load(state),operation_id=sys.argv[1],request_sha256=sys.argv[2],
    container_id=sys.argv[3],image=sys.argv[4],now=datetime.now(timezone.utc))
print(json.dumps(value,sort_keys=True))
'''

ISSUER_EVIDENCE_PREFIXES = (
    'protected-buy-funding:v1:issuer-policy:v1:enrollment:',
    'protected-buy-funding:v1:issuer-policy:v1:source:',
    'protected-buy-funding:v1:issuer-policy:v1:plan:',
    'protected-buy-funding:v1:issuer-policy:v1:claim:',
    'protected-buy-funding:v1:issuer-policy:v1:shortfall:',
)
EMPTY_ISSUER_EVIDENCE_MD5 = 'd41d8cd98f00b204e9800998ecf8427e'
FILL_CASH_PREFIX = 'broker-cash-activity:v1:fill-cash:'
LEGACY_FILL_CASH_PREFIX = 'broker-fill-cash/v1:'
NOTIONAL_POSITION_LEAD_PREFIX = 'broker-cash-activity:v1:notional-position-lead:v1:'
PUBLICATION_CHANGED_KIND = 'ROLLING_PUBLICATION_ADVANCE_MISCLASSIFIED'
PUBLICATION_CHANGED_FAILURE = ('certified shadow status is invalid: shadow status refused: '
    'Refused: ROLLING_RUNTIME_PUBLICATION_CHANGED')
PREPARE_CASH_CORRECTION_KIND = 'PREPARE_CASH_CORRECTION_ORIGINAL_LINK_MISCLASSIFIED'
PREPARE_CASH_CORRECTION_FAILURE = ('unreviewed callback exception builtins.ValueError: '
    'CASH_CORRECTION_ORIGINAL_LINK_CHANGED')
_BLOCKED_DIAGNOSTIC_FIELDS = ('retry_phase', 'callback_failure', 'terminal_reason', 'exception_type')
_BLOCKED_SIGNATURES = {
    PUBLICATION_CHANGED_KIND: ('NonRetryableCallbackRefused', PUBLICATION_CHANGED_FAILURE,
        'REFRESH', 'PERMANENT_OPERATIONAL_REFUSAL', 'PERMANENT_OPERATIONAL_REFUSAL',
        'sentinel.automation.model.NonRetryableCallbackRefused'),
    PREPARE_CASH_CORRECTION_KIND: ('SoftwareDefect', PREPARE_CASH_CORRECTION_FAILURE,
        'PREPARE', 'SOFTWARE_DEFECT', 'SOFTWARE_DEFECT', 'sentinel.automation.model.SoftwareDefect'),
}
CASH_RETIRED_REASON = 'POST_PLAN_CASH_ACTIVITY_RECONCILED'
CASH_RETIRED_DETAIL = 'native cash activity changed; await the next ordinary decision'


def blocked_unsent_kind(cycle):
    """Match a retained diagnostic from either reviewed no-plan incident."""
    diagnostic = cycle.get('diagnostic')
    if not isinstance(diagnostic, dict):
        return None
    signature = (cycle.get('failure_code'), cycle.get('failure_detail'),
                 *(diagnostic.get(field) for field in _BLOCKED_DIAGNOSTIC_FIELDS))
    return next((kind for kind, reviewed in _BLOCKED_SIGNATURES.items() if signature == reviewed), None)


_BLOCKED_SQL_FIELDS = ('s.failure_code', 's.failure_detail',
                       *(f"s.diagnostic->>'{field}'" for field in _BLOCKED_DIAGNOSTIC_FIELDS))
_BLOCKED_FAILURE_SQL = ' OR '.join(
    '(' + ' AND '.join(f"{field}='{value}'" for field, value in zip(_BLOCKED_SQL_FIELDS, signature)) + ')'
    for signature in _BLOCKED_SIGNATURES.values())


def clean_cash_retirement(cycle):
    """Exact terminal outcome, never an execution or generic failure exception."""
    diagnostic = cycle.get('diagnostic') or {}
    return (cycle.get('state') == 'SUPERSEDED'
        and cycle.get('failure_code') == CASH_RETIRED_REASON
        and cycle.get('failure_detail') == CASH_RETIRED_DETAIL
        and diagnostic.get('clean') is True
        and diagnostic.get('runtime_state') == 'RUNNING'
        and diagnostic.get('cash_plan_superseded') is True
        and diagnostic.get('restricted_securities') == {}
        and diagnostic.get('observation_id') is not None
        and str(diagnostic['observation_id']) == str(cycle.get('last_clean_reconciliation_id'))
        and all(type(diagnostic.get(key)) is list and diagnostic[key] == []
            for key in ('unresolved', 'foreign_orders', 'foreign_positions')))


_CLEAN_CASH_RETIRED_SQL = ("s.state='SUPERSEDED' "
    "AND s.failure_code='"+CASH_RETIRED_REASON+"' "
    "AND s.failure_detail='"+CASH_RETIRED_DETAIL+"' "
    "AND s.diagnostic->'clean'='true'::jsonb "
    "AND s.diagnostic->>'runtime_state'='RUNNING' "
    "AND s.diagnostic->'cash_plan_superseded'='true'::jsonb "
    "AND s.diagnostic->'restricted_securities'='{}'::jsonb "
    "AND s.diagnostic->>'observation_id'=s.last_clean_reconciliation_id "
    "AND s.diagnostic->'unresolved'='[]'::jsonb "
    "AND s.diagnostic->'foreign_orders'='[]'::jsonb "
    "AND s.diagnostic->'foreign_positions'='[]'::jsonb")
# Exact operational prefixes preserve their complete rows in the existing
# bounded snapshot. LIKE keeps prefix meaning independent of database collation.
_ISSUER_EVIDENCE_FILTER = ' OR '.join(
    "x.cursor_name LIKE '"+prefix+"%'"
    for prefix in ISSUER_EVIDENCE_PREFIXES)
_EXECUTION_RECOVERY_FILTER = ' OR '.join(
    "x.cursor_name LIKE '"+prefix+"%'"
    for prefix in (FILL_CASH_PREFIX, LEGACY_FILL_CASH_PREFIX, NOTIONAL_POSITION_LEAD_PREFIX))
_CURSOR_EVIDENCE_FIELDS = ("'count',count(*),"
    "'md5',md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.cursor_name),''))")
ISSUER_LINEAGE_SQL = (f'SELECT json_build_object({_CURSOR_EVIDENCE_FIELDS},'
    "'lineage_overlap',coalesce(bool_or(x.state ?| ARRAY['wealth_core','strategy_identity']),false)) "
    'FROM sentinel_processed_sessions x WHERE '+_ISSUER_EVIDENCE_FILTER)

_SNAPSHOT_SQL = r'''WITH candidates AS (
 SELECT s.* FROM sentinel_automation_cycles s
 JOIN sentinel_automation_control c ON c.id=1
   AND s.deployment_id=c.deployment_id AND s.broker=c.broker
   AND s.broker_account_id=c.broker_account_id AND s.takeover_epoch=c.takeover_epoch
   AND {cycle_generation}
 WHERE {candidate} AND NOT s.historical_state_only
), latest_publication AS (
 SELECT * FROM sentinel_corpus_publications ORDER BY version DESC LIMIT 1
)
SELECT json_build_object(
 'system',(SELECT system_identifier::text FROM pg_control_system()),
 'archive_mode',current_setting('archive_mode'),
 'archive_command',current_setting('archive_command'),
 'fsync',current_setting('fsync'),'full_page_writes',current_setting('full_page_writes'),
 'candidate_count',(SELECT count(*) FROM candidates),
 'control',to_jsonb(c)-'authority_checked_at'-'authority_detail'-'updated_at',
 'binding',(SELECT to_jsonb(b) FROM sentinel_account_binding b WHERE b.id=1),
 'cycle',to_jsonb(s)-'updated_at'-'last_fence_token'-'next_wake_at',
 'plan',{plan_value},
 'ready',({ready}) {plan_ready},
 {facts}
 'inflight',(SELECT count(*) FROM sentinel_commands WHERE state IN
   ('SEND_PENDING','ACKNOWLEDGED','UNKNOWN','PARTIALLY_FILLED','CANCEL_PENDING')),
 'other_active',(SELECT count(*) FROM sentinel_automation_cycles x
   WHERE x.cycle_id<>s.cycle_id AND x.broker_account_id=c.broker_account_id
   AND x.state IN ('DISCOVERED','REFRESHING_DATA','PREPARING','PLAN_READY',
                   'WAITING_OPEN','EXECUTING','RECONCILING','RETRY_WAIT')),
 'jobs_active',(SELECT count(*) FROM sentinel_snapshot_jobs
   WHERE state NOT IN ('REFUSED','ABORTED','PUBLISHED')),
 'job_live_owners',(SELECT count(*) FROM sentinel_snapshot_jobs
   WHERE owner IS NOT NULL AND lease_until>clock_timestamp()),
 'jobs_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.job_id),''))
   FROM sentinel_snapshot_jobs x),
 'publication',json_build_object('version',pub.version,'window_end',pub.window_end,
   'identity_md5',md5(to_jsonb(pub)::text)),
 'source_binding',(SELECT json_build_object('job',b.job_id,'candidate',b.candidate_id,
   'validation',b.validation_sha256,'job_state',j.state,
   'job_publication',j.publication_version,'job_md5',md5(to_jsonb(j)::text))
   FROM sentinel_operational_snapshots b JOIN sentinel_snapshot_jobs j USING(job_id)
   WHERE b.publication_version=pub.version),
 'commands_count',(SELECT count(*) FROM sentinel_commands),
 'commands_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.client_key),''))
   FROM sentinel_commands x),
 'events_count',(SELECT count(*) FROM sentinel_command_events),
 'events_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.seq),''))
   FROM sentinel_command_events x),
 'fills_count',(SELECT count(*) FROM sentinel_fills),
 'fills_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.broker_order_id,x.fill_key),''))
   FROM sentinel_fills x),
 'execution_recovery_evidence',(SELECT json_build_object({cursor_fields})
   FROM sentinel_processed_sessions x WHERE {execution_recovery_filter}),
 'book_cursors_md5',(SELECT md5(coalesce(string_agg(md5(jsonb_build_array(
   x.cursor_name,x.session,x.xmin::text,x.ctid::text)::text),'' ORDER BY x.cursor_name),''))
   FROM sentinel_processed_sessions x WHERE x.cursor_name IN
     ('rolling-cold-start:v1','rolling-daily-checkpoint:v1')
     OR x.cursor_name LIKE 'rolling-daily-input:v1:%'
     OR x.cursor_name LIKE 'shadow-observation:v1:%'),
 'issuer_evidence',(SELECT json_build_object({cursor_fields})
   FROM sentinel_processed_sessions x WHERE {issuer_filter}),
 'push_subscriptions',(SELECT json_build_object(
   'active',count(*) FILTER (WHERE x.retired_at IS NULL),
   'retired',count(*) FILTER (WHERE x.retired_at IS NOT NULL),
   'identity_md5',md5(coalesce(string_agg(md5((
     to_jsonb(x)-'refreshed_at'-'last_successful_push_at'-'last_failed_push_at')::text),''
     ORDER BY x.subscription_id),''))) FROM sentinel_web_push_subscriptions x),
 'push_policy_md5',(SELECT md5(to_jsonb(x)::text) FROM sentinel_notification_policy x WHERE x.id=1),
 'authority_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
   WHERE cursor_name='dual-plan-sizing-authority:v1:'||s.plan_id),
 'projection_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
   WHERE cursor_name='plan-target-projection:v2:'||s.plan_id),
 'opening_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
   WHERE cursor_name='plan-opening-intents:v1:'||s.plan_id))
 FROM sentinel_automation_control c CROSS JOIN candidates s
 {plan_join}
 CROSS JOIN latest_publication pub WHERE c.id=1
'''

def handoff_filters(mode):
    if mode=='PRE_OPEN':
        candidate = "s.state='WAITING_OPEN'"
        ready = ("s.state='WAITING_OPEN' AND s.failure_code IS NULL AND s.failure_detail IS NULL "
            "AND s.completed_at IS NULL AND s.execute_at>clock_timestamp()+interval '15 minutes'")
    elif mode=='POST_TRADE' or mode in SUCCESSOR_MODES:
        terminal = "s.state='SUCCEEDED' AND s.failure_code IS NULL AND s.failure_detail IS NULL"
        if mode=='POST_TRADE':
            terminal = '('+terminal+') OR ('+_CLEAN_CASH_RETIRED_SQL+')'
        candidate = ("("+terminal+") AND s.effective_session="
            "(clock_timestamp() AT TIME ZONE 'America/New_York')::date")
        ready = ("("+terminal+") "
            "AND s.completed_at IS NOT NULL AND s.execute_at<=s.completed_at "
            "AND s.completed_at<=clock_timestamp() "
            "AND s.execution_close_at>clock_timestamp()+interval '15 minutes'")
    elif mode=='BLOCKED_UNSENT':
        candidate = "s.state='BLOCKED' AND s.plan_id IS NULL"
        ready = ("s.state='BLOCKED' AND s.plan_id IS NULL AND s.completed_at IS NOT NULL "
            "AND ("+_BLOCKED_FAILURE_SQL+") "
            "AND s.execution_open_at>clock_timestamp()+interval '15 minutes'")
    else:
        raise ValueError('unknown handoff mode')
    return candidate,ready


_SETTLED_FACTS = r''''reconciliation',(SELECT json_build_object('seq',o.seq,
            'fingerprint',md5(to_jsonb(o)::text),'provenance',md5(to_jsonb(r)::text))
            FROM sentinel_observations o JOIN sentinel_observation_provenance r ON r.observation_seq=o.seq
            WHERE o.seq::text=s.last_clean_reconciliation_id AND o.runtime_state='RUNNING'
              AND o.completeness='COMPLETE' AND r.broker=c.broker
              AND r.broker_account_id=c.broker_account_id AND r.canonical_payload_sha256 IS NOT NULL),'retired_plan_commands',(SELECT count(*) FROM sentinel_commands x
            WHERE x.plan_id=s.plan_id),'''
_BLOCKED_FACTS = r''''repair',json_build_object(
   'lease_live',(SELECT count(*) FROM sentinel_automation_lease WHERE expires_at>clock_timestamp()),
   'kill_event',(SELECT action FROM sentinel_automation_events WHERE generation=c.generation),
   'plain_kill',(SELECT detail->>'schema' IS DISTINCT FROM 'sentinel.unsent-recovery/1'
     FROM sentinel_automation_events WHERE generation=c.generation),
   'plans_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.plan_id),''))
     FROM sentinel_execution_plans x),
   'control_events_md5',(SELECT md5(coalesce(string_agg(md5(to_jsonb(x)::text),'' ORDER BY x.generation),''))
     FROM sentinel_automation_events x),
   'scoped_plans',(SELECT count(*) FROM sentinel_execution_plans x WHERE x.deployment_id=c.deployment_id
     AND x.broker=c.broker AND x.broker_account_id=c.broker_account_id AND x.takeover_epoch=c.takeover_epoch
     AND x.effective_session=s.effective_session),
   'scoped_commands',(SELECT count(*) FROM sentinel_commands x LEFT JOIN sentinel_execution_plans p USING(plan_id)
     WHERE x.deployment_id=c.deployment_id AND x.broker=c.broker AND x.broker_account_id=c.broker_account_id
     AND x.takeover_epoch=c.takeover_epoch AND (p.plan_id IS NULL OR p.effective_session=s.effective_session)),
   'transport_events',(SELECT count(*) FROM sentinel_automation_cycle_events x
     WHERE x.cycle_id=s.cycle_id AND (x.from_state IN ('EXECUTING','RECONCILING')
       OR x.to_state IN ('EXECUTING','RECONCILING')))),'''
_SUCCESSOR_FACTS = r''''successor',json_build_object(
   'original_plan',to_jsonb(original),
   'current_plan',to_jsonb(p),
   'current_authority_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
     WHERE cursor_name='dual-plan-sizing-authority:v1:'||p.plan_id),
   'current_projection_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
     WHERE cursor_name='plan-target-projection:v2:'||p.plan_id),
   'current_opening_md5',(SELECT md5(state::text) FROM sentinel_processed_sessions
     WHERE cursor_name='plan-opening-intents:v1:'||p.plan_id),
   'current_cycles',(SELECT count(*) FROM sentinel_automation_cycles x
     WHERE x.control_generation=c.generation AND x.deployment_id=c.deployment_id
       AND x.broker=c.broker AND x.broker_account_id=c.broker_account_id
       AND x.takeover_epoch=c.takeover_epoch),
   'current_plans',(SELECT count(*) FROM sentinel_execution_plans x
     WHERE x.superseded_by IS NULL AND x.deployment_id=c.deployment_id
       AND x.broker=c.broker AND x.broker_account_id=c.broker_account_id
       AND x.takeover_epoch=c.takeover_epoch)),
 'retained_incidents',(SELECT coalesce(jsonb_object_agg(x.alert_id,
   jsonb_build_object('event_type',x.event_type,'severity',x.severity,'payload',x.payload,
     'ack_state',x.ack_state,'created_at',x.created_at)),'{}'::jsonb)
   FROM sentinel_alert_outbox x WHERE x.severity='CRITICAL' AND x.ack_state='UNACKNOWLEDGED'),'''
_SUCCESSOR_READY = r'''AND p.superseded_by IS NULL
   AND original.deployment_id=s.deployment_id AND original.broker=s.broker
   AND original.broker_account_id=s.broker_account_id AND original.takeover_epoch=s.takeover_epoch
   AND original.decision_session=s.decision_session AND original.effective_session=s.effective_session
   AND original.rollout_mode=s.rollout_mode AND original.rollout_version=s.rollout_version
   AND original.rollout_certificate_sha256 IS NOT DISTINCT FROM s.certificate_sha256
   AND p.deployment_id=c.deployment_id AND p.broker=c.broker
   AND p.broker_account_id=c.broker_account_id AND p.takeover_epoch=c.takeover_epoch
   AND p.decision_session=original.decision_session AND p.effective_session=original.effective_session
   AND p.target_basket=original.target_basket AND p.target_exposure=original.target_exposure
   AND p.rollout_mode=c.rollout_mode AND p.rollout_version=c.rollout_version
   AND p.rollout_certificate_sha256 IS NOT DISTINCT FROM c.certificate_sha256'''

_PLAN_VALUE = """json_build_object('plan_id',p.plan_id,'fingerprint',md5(to_jsonb(p)::text),
   'target_basket',p.target_basket,'publication_fingerprint',p.publication_fingerprint)"""
_PLAN_JOIN = 'JOIN sentinel_execution_plans p ON p.plan_id=s.plan_id'


def snapshot_sql(mode='PRE_OPEN'):
    candidate, ready = handoff_filters(mode)
    generation = 's.control_generation=c.generation AND s.config_sha256=c.config_sha256'
    plan_value, plan_join = _PLAN_VALUE, _PLAN_JOIN
    plan_ready = 'AND p.superseded_by IS NULL'
    facts = _SETTLED_FACTS if mode=='POST_TRADE' or mode in SUCCESSOR_MODES else ''
    if mode == 'BLOCKED_UNSENT':
        generation = 's.control_generation=c.generation-1 AND s.config_sha256=c.config_sha256'
        plan_value = 'CASE WHEN p.plan_id IS NULL THEN NULL ELSE '+_PLAN_VALUE+' END'
        plan_join = 'LEFT '+_PLAN_JOIN
        plan_ready = 'AND p.plan_id IS NULL'
        facts += '\n '+_BLOCKED_FACTS
    elif mode in SUCCESSOR_MODES:
        generation = 's.control_generation<c.generation'
        plan_join = (
            'JOIN sentinel_execution_plans original ON original.plan_id=s.plan_id\n'
            ' JOIN sentinel_execution_plans p ON p.plan_id=original.superseded_by'
        )
        plan_ready = _SUCCESSOR_READY
        facts += '\n '+_SUCCESSOR_FACTS
        if mode == 'POST_TRADE_REACTIVATED':
            facts += reactivated.SNAPSHOT_FACTS
    return _SNAPSHOT_SQL.format(candidate=candidate, ready=ready, facts=facts,
        cursor_fields=_CURSOR_EVIDENCE_FIELDS, issuer_filter=_ISSUER_EVIDENCE_FILTER,
        execution_recovery_filter=_EXECUTION_RECOVERY_FILTER,
        cycle_generation=generation, plan_value=plan_value, plan_join=plan_join,
        plan_ready=plan_ready)


SNAPSHOT_SQL = snapshot_sql()


NOTIFICATION_SQL = r'''SELECT json_build_object(
 'alerts',(SELECT coalesce(jsonb_object_agg(a.alert_id,md5(jsonb_build_array(
   a.alert_id,a.idempotency_key,a.schema_version,a.event_type,a.severity,a.payload,
   a.created_at,a.ack_state,a.acknowledged_by,a.acknowledged_at,a.acknowledgement)::text)),
   '{}'::jsonb) FROM sentinel_alert_outbox a),
 'delivered_alerts',(SELECT coalesce(jsonb_object_agg(a.alert_id,
   md5(jsonb_build_array(a.state,a.delivered_at)::text)),'{}'::jsonb)
   FROM sentinel_alert_outbox a WHERE a.state='DELIVERED'),
 'events',(SELECT coalesce(jsonb_object_agg(x.seq::text,md5(to_jsonb(x)::text)),
   '{}'::jsonb) FROM sentinel_alert_delivery_events x),
 'fanouts',(SELECT coalesce(jsonb_object_agg(x.alert_id,md5(to_jsonb(x)::text)),
   '{}'::jsonb) FROM sentinel_web_push_fanouts x),
 'recipients',(SELECT coalesce(jsonb_object_agg(x.alert_id||':'||x.subscription_id,
   md5(jsonb_build_array(x.alert_id,x.subscription_id,x.created_at)::text)),
   '{}'::jsonb) FROM sentinel_web_push_deliveries x),
 'delivered_recipients',(SELECT coalesce(jsonb_object_agg(x.alert_id||':'||x.subscription_id,
   md5((to_jsonb(x)-'updated_at')::text)),'{}'::jsonb)
   FROM sentinel_web_push_deliveries x WHERE x.state='DELIVERED'))
'''

_CANONICAL_OBSERVATION = r'''import hashlib,json,os,sys,time
from decimal import Decimal
import psycopg
from psycopg.conninfo import make_conninfo
from sentinel import dual_plan_authority as authority, rolling_runtime, rolling_checkpoint
from sentinel.authority import canonical_sha256
from sentinel.cli.authority import _current_system_identities
from sentinel.cli.automation import _automation_authority
from sentinel.config import SentinelConfig
from sentinel.automation_runtime import config_from_env
from sentinel.core.production import SessionState
from sentinel.core.decision import shadow_target,publication_fingerprint
from sentinel.execution import journal,protected_limits,target_reprojection
from sentinel.feed import readers,operational_snapshot
from sentinel.feed.publication import CorpusLockUnavailable
from sentinel.panel.pwa import SERVICE_WORKER
from sentinel.panel.render import PUSH_SCRIPT
expected=json.loads(sys.argv[1])
def _classify_routed(proof, **options):
    row=proof.execute("SELECT state #>> '{checkpoint,observation_id}',"
        "state #>> '{checkpoint,starting_cash}' FROM sentinel_processed_sessions WHERE cursor_name=%s",
        (rolling_checkpoint.CURSOR,)).fetchone()
    assert row is not None and all(value is not None for value in row), 'canonical origin routing missing'
    observation_id,starting_cash=row
    # These scalars only route the existing fully authenticated status proof.
    return rolling_runtime._classify_owned(proof,observation_id=observation_id,
        starting_cash=Decimal(starting_cash),**options)

def _rolling_status(conn):
    if all(callable(getattr(rolling_runtime,name,None)) for name in (
            '_committed_status','_classify_owned','_verified_result')):
        conn.rollback()
        return rolling_runtime._verified_result(rolling_runtime._committed_status(conn,_classify_routed))
    # Older qualified images can still use their public rolling status owner.
    origin=rolling_checkpoint.read(conn)
    assert origin is not None
    observation_id,starting_cash=origin.observation_id,Decimal(origin.starting_cash)
    conn.rollback()
    return rolling_runtime.status(conn,observation_id=observation_id,starting_cash=starting_cash)

def verify_once():
    dsn=make_conninfo(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=5,
        options='-c default_transaction_read_only=on -c statement_timeout=15000 -c lock_timeout=1000')
    with psycopg.connect(dsn) as conn:
        conn.read_only=True
        assert conn.execute('SHOW transaction_read_only').fetchone()[0]=='on'
        bound,rollout,certificate=_automation_authority(conn,SentinelConfig.from_env(),config_from_env())
        assert bound.broker_account_id==expected['account']
        assert bound.to_dict()==expected['binding']
        assert config_from_env().fingerprint==expected['config']
        runtime,strategy=_current_system_identities()
        result=_rolling_status(conn)
        assert result is not None and result.session==expected['decision']
        assert result.shadow_verdict=='SHADOW_GO' and result.verification=='VERIFIED'
'''

_CANONICAL_PLAN = r'''        plan=journal.load_plan(conn,expected['plan'])
        assert plan is not None and plan.plan_id==expected['plan']
        assert str(plan.decision_session)==expected['decision'] and str(plan.effective_session)==expected['effective']
        assert plan.superseded_by is None
        proof=authority.rederive_plan(conn,plan=plan,binding=bound,rollout_state=rollout,
            expected_shadow_result=result)
        assert proof['verdict']=='MATCH'
        saved=authority.load_authority(conn,plan_id=plan.plan_id)
'''

_CANONICAL_SETTLED_POSITIONS = r'''            settled=journal.load_observation_payload(conn,expected['reconciliation_id'])
            assert settled['completeness']=='COMPLETE'
            assert settled['broker']==bound.broker and settled['account_id']==bound.broker_account_id
            settled_native_positions={}
            for position in settled['positions']:
                asset=position['broker_id']
                amount=Decimal(position['quantity'])
                assert asset and asset not in settled_native_positions and amount.is_finite() and amount>0
                settled_native_positions[asset]=str(amount)
'''

_CANONICAL_PRESERVATION = r'''        policy=protected_limits.ProtectedLimitPolicy.from_env()
        market=policy is None
        if market:
            from sentinel.execution.market_buy_policy import MarketBuyPolicy
            policy=MarketBuyPolicy.from_env()
            assert policy is not None, 'current BUY policy is absent'
            assert saved['schema']==authority.MARKET_SCHEMA
            authority.require_current_buy_policy(conn,plan=plan)
        else:
            assert saved['schema']=='sentinel.dual-plan-sizing-authority/2'
            assert policy.cap_bps==100 and policy.debug_window is None
        projection=target_reprojection.load_projection(conn,plan_id=plan.plan_id)
        # The existing execution contract creates this record at execution before
        # the first order. A future WAITING_OPEN plan legitimately has no projection;
        # preserve that absence rather than manufacturing a future opening state.
        if projection is not None:
            target_reprojection.assert_projection(conn,plan=plan,projection=projection,
                through_session=plan.effective_session)
        if market and projection is not None:
            from sentinel.execution import market_buy_sizing
            market_buy_sizing.validate_projection(projection,require_current_policy=True,plan=plan)
        if not market and projection is not None:
            state=SessionState.from_dict(saved['shadow_state'])
            target=shadow_target(state)
            projected=target_reprojection.project_target(plan,through_session=projection.through_session,
                action_multipliers=projection.action_multipliers,action_evidence=projection.action_evidence,
                canonical_target_shares=target.shares,pending_open_shares=target.pending_open_shares,
                held_shares=target.held_shares,pending_close_shares=target.pending_close_shares)
            retained_policy,refs=protected_limits.validate_projection(projection)
            assert retained_policy==policy
            retry_args={}
            if proof.get('retry_openings'):
                from sentinel.execution.plan import OpeningIntent
                retry_args['retry_openings']=tuple(OpeningIntent.from_dict(item) for item in proof['retry_openings'])
            replay=protected_limits.resolve_protected(state,plan,projected,refs,policy,
                retained_targets={k:Decimal(v) for k,v in proof['retained_targets'].items()},**retry_args)
            assert replay==projection
        with readers.pinned(conn,commit=False) as pub:
            assert str(readers.frontier(conn,pub))==expected['decision']
            source_binding=operational_snapshot.require_alpaca_openfigi(conn,pub)
            published=publication_fingerprint(pub)
        assert published==plan.publication_fingerprint and plan.data_version==expected['version']
        output=dict(plan=plan.plan_id,plan_fingerprint=plan.fingerprint(),
            targets={k:str(v) for k,v in sorted(plan.target_basket.items())},
            authority=saved['authority_sha256'],sizing_sha256=hashlib.sha256(json.dumps(
                saved,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()).hexdigest(),
            held_targets=saved['held_share_targets'],proof=proof,
            opening_intents=[item.to_dict() for item in plan.opening_intents],
            policy=policy.to_dict(),projection=projection.fingerprint() if projection is not None else None,
            publication=published,source_binding=source_binding,
            strategy=canonical_sha256(strategy),wealth=runtime['environment']['wealth_core_source']['hash'],
            book=result.to_dict(),
            book_state_sha256=result.state.state_hash,
            push_controller_sha256=hashlib.sha256(PUSH_SCRIPT.encode()).hexdigest(),
            service_worker_sha256=hashlib.sha256(SERVICE_WORKER.encode()).hexdigest(),
            transaction_read_only=conn.read_only)
        if settled_native_positions is not None:
            output['settled_native_positions']=settled_native_positions
'''

_CANONICAL_FINISH = r'''        conn.rollback()
    return output

started=time.monotonic()
outer_deadline=started+300
retry_deadline=None
while True:
    try:
        output=verify_once()
        assert time.monotonic()<=outer_deadline,'canonical proof exceeded its original deadline'
        break
    except CorpusLockUnavailable:
        now=time.monotonic()
        if retry_deadline is None:
            retry_deadline=min(outer_deadline,now+20)
        remaining=min(outer_deadline,retry_deadline)-now
        if remaining<=0:
            raise
        time.sleep(min(.5,remaining))
print(json.dumps(output,sort_keys=True))
'''

_SUCCESSOR_HISTORY = r'''        from datetime import datetime,timedelta,timezone
        from zoneinfo import ZoneInfo
        from sentinel.automation import store as automation_store
        from sentinel.paper_plan_preview import project_original_intent
        control=automation_store.load_control(conn)
        cycle=automation_store.load_cycle(conn,expected['cycle_id'])
        assert control.enabled and not control.kill_switch_engaged
        assert cycle is not None and cycle.state.value=='SUCCEEDED' and not cycle.historical_state_only
        assert cycle.failure_code is None and cycle.failure_detail is None
        assert cycle.control_generation<control.generation
        now=datetime.now(timezone.utc)
        assert cycle.effective_session==now.astimezone(ZoneInfo('America/New_York')).date()
        assert cycle.execute_at<=cycle.completed_at<=now
        assert cycle.execution_close_at>now+timedelta(minutes=15)
        original=journal.load_plan(conn,expected['original_plan']['plan_id'])
        assert original is not None and original.plan_id==cycle.plan_id
        assert original.fingerprint()==cycle.plan_fingerprint==expected['original_plan_fingerprint']
        assert original.superseded_by==plan.plan_id and original.plan_id!=plan.plan_id
        assert original.decision_session==plan.decision_session==cycle.decision_session
        assert original.effective_session==plan.effective_session==cycle.effective_session
        assert original.target_basket==plan.target_basket and original.target_exposure==plan.target_exposure
        for key in ('deployment_id','broker','broker_account_id','takeover_epoch'):
            assert getattr(original,key)==getattr(plan,key)==getattr(cycle,key)==getattr(bound,key)
        assert original.rollout_certificate_sha256==cycle.certificate_sha256
        assert original.rollout_mode==cycle.rollout_mode and original.rollout_version==cycle.rollout_version
        assert plan.rollout_certificate_sha256==control.certificate_sha256
        assert plan.rollout_mode==control.rollout_mode and plan.rollout_version==control.rollout_version
        latest=journal.latest_plan(conn)
        assert latest is not None and latest.plan_id==plan.plan_id
        original_saved=authority.load_authority(conn,plan_id=original.plan_id)
        assert original_saved is not None and original_saved['plan_fingerprint']==original.fingerprint()
        historical=original.to_dict()
        historical.update(cycle_id=cycle.cycle_id,plan_fingerprint=original.fingerprint(),
            broker=original.broker,broker_account_id=original.broker_account_id,
            deployment_id=original.deployment_id,takeover_epoch=original.takeover_epoch,
            execute_at=cycle.execute_at,
            created_at=datetime.fromisoformat(expected['original_plan']['created_at']))
        original_intent=project_original_intent(historical,original_saved)
        assert original_intent.plan_id==original.plan_id
        historical_completion=dict(cycle_id=cycle.cycle_id,plan_id=original.plan_id,
            plan_fingerprint=original.fingerprint(),authority=original_saved['authority_sha256'],
            sizing_sha256=hashlib.sha256(json.dumps(original_saved,sort_keys=True,
                separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()).hexdigest())
'''

_BLOCKED_PANEL_BODY = r'''assert not page['source_errors']
assert rows['automation']['value']=='ENABLED · KILLED' and rows['automation']['status']=='fail'
assert rows['automation_leader']['value']=='INACTIVE BY POLICY'
assert rows['automation_cycle']['value'] in {'BLOCKED','WAITING FOR NEXT DECISION'}
assert not rows.get('paper_plan',{}).get('paper_plan')
assert rows['shadow_verification']['status']=='ok'
assert rows['shadow_verification']['value']=='SHADOW VERIFIED THROUGH '+expected['decision']
assert rows['feed']['status']=='ok' and rows['feed']['value']==expected['decision']+' · 0 sessions behind'
assert rows['alert_dispatcher']['status']=='ok'
allowed={
 'automation':{'ENABLED · KILLED'},
 'automation_cycle':{'BLOCKED','WAITING FOR NEXT DECISION'},
 'automation_step_discovery':{'MISSING'},
 'automation_step_data':{'FAILED'},
 'automation_step_complete':{'BLOCKED'},
 'paper_reconciliation':{'PAPER NOT VERIFIED · LATEST CYCLE FAILED'},
}
cash_prepare=expected.get('recovery_kind')==''' + repr(PREPARE_CASH_CORRECTION_KIND) + r'''
for row in page['rows']:
 if row.get('color')!='red': continue
 if row['key']=='authority':
  import re
  certificate=expected.get('certificate')
  assert isinstance(certificate,str) and re.fullmatch('[0-9a-f]{64}',certificate)
  assert row['status']=='unknown' and row['value']=='UNKNOWN'
  prefix='no durable runtime authority verdict; lifecycle-only: ACTIVE · certificate '+certificate[:12]+' · expires '
  assert row['detail'].startswith(prefix)
  expiry,rest=row['detail'][len(prefix):].split(' · mode ',1)
  assert datetime.fromisoformat(expiry).utcoffset() is not None
  assert re.fullmatch(r'PAPER_OBSERVATION_ONLY · historical causality [^;·]+ · maximum exposure [^;·]+ · authority generation [0-9]+',rest)
 elif row['key']=='exposure':
  from decimal import Decimal
  assert isinstance(expected.get('core_exposure'),(str,int,float))
  exposure=Decimal(str(expected.get('core_exposure')))
  assert exposure.is_finite() and 0<=exposure<=1
  assert row['status']=='fail' and row['value']==format(exposure,'.2f')+' NOT ADOPTED'
  assert row['detail']=='canonical controller decision has no current plan · decision '+expected['decision']
 elif row['key']=='automation_alerts':
  import re
  assert re.fullmatch(r'0 pending · 0 DLQ · [0-9]+ unacked',row['value'])
 elif cash_prepare and row['key']=='automation_step_prepare':
  assert row['status']=='fail' and row['value']=='FAILED'
  assert row['detail']==''' + repr('SoftwareDefect: '+PREPARE_CASH_CORRECTION_FAILURE) + r'''
 elif cash_prepare and row['key']=='broker':
  native_count=expected['native_positions_count']
  assert type(native_count) is int and native_count>=0
  assert row['status']=='fail' and row['stale'] is True
  assert row['value']==f'{native_count} positions · 0 working'
  assert row['detail']==('saved observation COMPLETE · saved runtime classification reconciled (RUNNING) · '
    'all-plan journal: 0 PLANNED (unsent) · 0 in-flight · 0 uncertain (included in in-flight)')
  as_of=datetime.fromisoformat(row['as_of'])
  valid_until=datetime.fromisoformat(row['valid_until'])
  assert as_of.utcoffset() is not None and valid_until.utcoffset() is not None
  assert as_of<valid_until<=now
 else:
  assert row['value'] in allowed.get(row['key'],set()),'unrelated red check: '+row['key']
assert page['color']=='red'
print(json.dumps(dict(as_of=page['as_of'],color=page['color'],operational_ready=False,
 cycle=rows['automation_cycle']['value'],blocked_cycle_id=expected['cycle_id'],
 sender=rows['alert_dispatcher']['status'],source_errors=page['source_errors']),sort_keys=True))
'''

# Preserve the normal plan proof byte-for-byte. This finite no-plan branch
# authenticates the same canonical book/current authority and no trading plan.
_BLOCKED_BODY = r'''        from datetime import datetime,timedelta,timezone
        from sentinel.automation import store as automation_store
        from sentinel.automation import unsent_recovery
        from sentinel.feed import calendar
        control=automation_store.load_control(conn)
        cycle=automation_store.load_cycle(conn,expected['cycle_id'])
        assert control.enabled and control.kill_switch_engaged and control.generation==expected['generation']
        assert cycle.state.value=='BLOCKED' and not cycle.historical_state_only and cycle.plan_id is None
        assert cycle.control_generation==control.generation-1
        signatures = ''' + repr(_BLOCKED_SIGNATURES) + r'''
        diagnostic_fields = ''' + repr(_BLOCKED_DIAGNOSTIC_FIELDS) + r'''
        signature = (cycle.failure_code, cycle.failure_detail,
                     *(cycle.diagnostic.get(field) for field in diagnostic_fields))
        kind = expected['recovery_kind']
        assert signature == signatures[kind]
        assert str(cycle.decision_session)==expected['decision'] and str(cycle.effective_session)==expected['effective']
        assert expected['decision']==calendar.latest_closed_session(datetime.now(timezone.utc))
        assert cycle.execution_open_at>datetime.now(timezone.utc)+timedelta(minutes=15)
        assert all(getattr(cycle,key)==getattr(control.binding,key) for key in control.binding.model_fields)
        predecessors=unsent_recovery.fingerprints(automation_store._cycles_in_scope(conn,cycle))
        with readers.pinned(conn,commit=False) as pub:
            assert pub.version==expected['version'] and str(readers.frontier(conn,pub))==expected['decision']
            source_binding=operational_snapshot.require_alpaca_openfigi(conn,pub)
            published=publication_fingerprint(pub)
        policy=protected_limits.ProtectedLimitPolicy.from_env()
        assert policy is not None and policy.cap_bps==100 and policy.debug_window is None
        output=dict(plan=None,operational_ready=False,cycle_id=cycle.cycle_id,recovery_predecessors=predecessors,
            publication=published,source_binding=source_binding,policy=policy.to_dict(),
            strategy=canonical_sha256(strategy),wealth=runtime['environment']['wealth_core_source']['hash'],
            book=result.to_dict(),book_state_sha256=result.state.state_hash,
            push_controller_sha256=hashlib.sha256(PUSH_SCRIPT.encode()).hexdigest(),
            service_worker_sha256=hashlib.sha256(SERVICE_WORKER.encode()).hexdigest(),
            transaction_read_only=conn.read_only)
        if kind != ''' + repr(PUBLICATION_CHANGED_KIND) + r''':
            output['recovery_kind'] = kind
'''
def _canonical_plan_program(*, successor):
    settled_mode = ("in {'POST_TRADE','POST_TRADE_SUCCESSOR','POST_TRADE_REACTIVATED'}" if successor else "=='POST_TRADE'")
    historical = _SUCCESSOR_HISTORY if successor else ''
    historical_output = "        output['historical_completion']=historical_completion\n" if successor else ''
    return (_CANONICAL_OBSERVATION + _CANONICAL_PLAN + historical
        + "        settled_native_positions=None\n"
        + "        if expected.get('handoff_mode')"+(' ' if successor else '')+settled_mode+":\n"
        + _CANONICAL_SETTLED_POSITIONS + _CANONICAL_PRESERVATION
        + historical_output + _CANONICAL_FINISH)


CANONICAL = _canonical_plan_program(successor=False)
SUCCESSOR_CANONICAL = _canonical_plan_program(successor=True)
BLOCKED_CANONICAL = _CANONICAL_OBSERVATION + _BLOCKED_BODY + _CANONICAL_FINISH


def canonical_program(mode):
    if mode == 'BLOCKED_UNSENT':
        return BLOCKED_CANONICAL
    if mode in SUCCESSOR_MODES:
        return SUCCESSOR_CANONICAL
    if mode in {'PRE_OPEN', 'POST_TRADE'}:
        return CANONICAL
    raise ValueError('unknown handoff mode')


RECOVERY_LINEAGE = r'''import json,os,sys
from sentinel.feed import store
from sentinel.automation import store as automation,unsent_recovery
from sentinel.cli.automation import _automation_authority
from sentinel.automation_runtime import config_from_env
from sentinel.config import SentinelConfig
expected=json.loads(sys.argv[1])
c=store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=15000)
try:
 c.execute('BEGIN TRANSACTION READ ONLY')
 bound,rollout,certificate=_automation_authority(c,SentinelConfig.from_env(),config_from_env())
 control=automation.load_control(c)
 assert control.enabled and not control.kill_switch_engaged
 assert control.generation==expected['generation']+2
 assert control.binding.model_dump(mode='json')==expected['binding']
 assert certificate.certificate_sha256==expected['binding']['certificate_sha256']
 auth,at=unsent_recovery.load_authorization(c,expected['generation']+1)
 assert auth.kind==expected['kind']
 assert auth.blocked_cycle_id==expected['cycle_id']
 assert auth.predecessor_fingerprints==expected['fingerprints']
 prior=[automation.load_cycle(c,key) for key in sorted(expected['fingerprints'])]
 assert unsent_recovery.fingerprints(prior)==expected['fingerprints']
 unsent_recovery.require_predecessors(c,prior,generation=control.generation)
 ready=automation.load_cycle(c,expected['ready_cycle_id'])
 assert ready.state.value=='WAITING_OPEN' and ready.plan_id==expected['plan_id']
 assert ready.control_generation==control.generation and not ready.historical_state_only
 assert ready.failure_code is None and ready.failure_detail is None
 assert str(ready.decision_session)==expected['decision'] and str(ready.effective_session)==expected['effective']
 unsent_recovery.validate_authorization(c,spec=ready,cycles=prior,generation=expected['generation']+1)
 unsent_recovery.require_unsent(c,prior,binding=control.binding,effective_session=ready.effective_session)
 unsent_recovery.require_fresh_plan(c,ready,ready.plan_id)
 print(json.dumps(dict(generation=control.generation,blocked_cycle_id=auth.blocked_cycle_id,
   certificate=certificate.certificate_sha256,fingerprints=auth.predecessor_fingerprints,
   kind=auth.kind,binding=auth.binding.model_dump(mode='json')),sort_keys=True))
finally:
 c.rollback();c.close()
'''

IDLE = r'''import json,os
from pathlib import Path
from datetime import datetime,timedelta,timezone
from sentinel import shadow_service_status as status
state=Path(os.environ['SENTINEL_STATE_DIR'])
assert not (state/status.CRITICAL_NAME).exists(),'shadow has a critical incident'
assert status.pending(state/status.PENDING_NAME) is None,'shadow has a pending worker'
current=status._load(state/status.NAME)
assert current.binding_sha256==status.binding(os.environ['SENTINEL_DATABASE_URL'])
assert current.state=='RUNNING' and current.reason=='IDLE'
now=datetime.now(timezone.utc)
assert now-timedelta(seconds=60)<=current.observed_at<=now+timedelta(seconds=5)
busy=[]
for entry in Path('/proc').iterdir():
 if not entry.name.isdigit(): continue
 try: args=(entry/'cmdline').read_bytes().split(b'\0')
 except FileNotFoundError: continue
 if b'sentinel.shadow_worker' in args: busy.append(entry.name)
assert not busy,'a supervised shadow worker is active'
assert status.pending(state/status.PENDING_NAME) is None,'worker started during idle observation'
print(json.dumps(dict(observed_at=current.observed_at.isoformat(),incarnation=current.incarnation,
    reason='IDLE',process_check='NO_SHADOW_WORKER')))
'''

NATIVE_POSITIONS = r'''import json,os,urllib.request
from decimal import Decimal
base=os.environ['ALPACA_BASE_URL']
expected=os.environ['SENTINEL_LOCAL_PAPER_ACCOUNT_ID']
assert base=='https://paper-api.alpaca.markets' and expected
headers={'APCA-API-KEY-ID':os.environ['ALPACA_API_KEY'],'APCA-API-SECRET-KEY':os.environ['ALPACA_SECRET_KEY']}
def get(path):
    request=urllib.request.Request(base+path,headers=headers,method='GET')
    with urllib.request.urlopen(request,timeout=15) as response:
        return json.load(response)
account=get('/v2/account')
assert account['account_number']==expected and account['status']=='ACTIVE'
assert get('/v2/orders?status=open&limit=500')==[]
positions=get('/v2/positions')
assert isinstance(positions,list)
assert all(isinstance(row['asset_id'],str) and row['asset_id'] for row in positions)
assert len({row['asset_id'] for row in positions})==len(positions)
assert all(Decimal(row['qty']).is_finite() and Decimal(row['qty'])>0 for row in positions)
print(json.dumps({row['asset_id']:row['qty'] for row in positions},sort_keys=True))
'''

_PANEL_ARGUMENTS = r'''import json,re,sys,urllib.request
from datetime import datetime,timedelta,timezone
expected=json.loads(sys.argv[1])
'''

_PANEL_FETCH = r'''with urllib.request.urlopen('http://127.0.0.1:8000/panel.json',timeout=25) as response:
 page=json.load(response)
'''

_PANEL_OBSERVATION = r'''observed=datetime.fromisoformat(page['as_of'])
now=datetime.now(timezone.utc)
assert observed.utcoffset() is not None and now-timedelta(seconds=120)<=observed<=now+timedelta(seconds=5)
rows={row['key']:row for row in page['rows']}
'''

_PANEL_STANDARD = r'''post_trade=expected.get('handoff_mode')=='POST_TRADE'
def utc_clock(value):
 assert isinstance(value,str)
 bound=datetime.fromisoformat(value[:-1]+'+00:00' if value.endswith('Z') else value)
 assert bound.utcoffset()==timedelta(0)
 return bound
def current_boundaries(at):
 assert at<health_until<=observation_until<=observed+timedelta(seconds=30)
 if cutoff_row is not None: assert at<utc_clock(cutoff_row['valid_until'])
def opening_cutoff_history(fact):
 from datetime import time
 from zoneinfo import ZoneInfo
 from sentinel.panel.model import OPENING_CUTOFF,Row,TradingRun
 assert expected.get('handoff_mode') in {None,'PRE_OPEN'}
 assert fact['status']=='warn' and fact['color']=='amber' and fact['current'] is True
 assert fact['required_current'] is False and fact['stale'] is False and fact['future'] is False
 assert fact['recovery'] is None and fact['paper_alignment'] is None
 run=TradingRun.model_validate(fact['trading_run'])
 row=Row(fact['key'],fact['label'],fact['value'],fact['status'],
  as_of=utc_clock(fact['as_of']),valid_until=utc_clock(fact['valid_until']),
  trading_run=run,operational_fact=fact['operational_fact'])
 assert row.has_opening_cutoff(now) and row.can_show_trading_run(now)
 opening=row.operational_fact.opening
 assert opening.terminal_reason==OPENING_CUTOFF and opening.observation_id is not None
 assert run.intent.execute_at<=opening.reconciled_at<=run.updated_at<=run.completed_at<=now
 next_date=run.intent.effective_session+timedelta(days=1)
 day_end=datetime.combine(next_date,time.min,ZoneInfo('America/New_York'))
 assert opening.deadline==day_end-timedelta(microseconds=1)
 successor=rows['paper_plan']
 assert successor['status']=='ok' and successor['color']=='green' and successor['current'] is True
 assert successor['stale'] is False and successor['future'] is False
 plan=successor['paper_plan']
 assert plan['plan_id']==expected['plan'] and plan['plan_id']!=run.intent.plan_id
 assert plan['cycle_id'] and plan['cycle_id']!=run.intent.cycle_id
 assert plan['decision_session']==expected['decision']==run.intent.effective_session.isoformat()
 assert plan['effective_session']==expected['effective'] and plan['decision_session']<plan['effective_session']
 assert run.completed_at<=utc_clock(successor['as_of'])==utc_clock(plan['created_at'])<=now<utc_clock(plan['execute_at'])
 assert utc_clock(successor['valid_until'])==utc_clock(plan['execute_at'])
review_amber=None
cutoff_rows=([fact for fact in page['rows']
 if fact['key'] in {'trading_run','completed_trading_run'} and fact['status']=='warn']
 if expected.get('handoff_mode') in {None,'PRE_OPEN'} else [])
assert len(cutoff_rows)<=1
cutoff_row=cutoff_rows[0] if cutoff_rows else None
if cutoff_row is not None: opening_cutoff_history(cutoff_row)
if expected.get('handoff_mode') in {None,'PRE_OPEN','POST_TRADE'}:
 from sentinel.panel.review_model import OperatorReview
 assert observed.utcoffset()==timedelta(0)
 assert response.headers.get('X-Sentinel-Panel-Status')=='CURRENT'
 observation=page['observation']
 assert observation['current'] is True and observation['changed_scopes']==[]
 if 'strict_current' in observation: assert observation['strict_current'] is True
 assert observation['revalidated_keys']==[]
 observation_until=utc_clock(observation['valid_until'])
 review=OperatorReview.model_validate(page['operator_review'])
 assert review.status in {'CLEAN','REVIEW'} and not review.active and not review.warnings
 assert review.observed_at.utcoffset()==timedelta(0)
 if review.reviewed_at is not None: assert review.reviewed_at.utcoffset()==timedelta(0)
 assert now-timedelta(seconds=120)<=review.observed_at<=now+timedelta(seconds=5)
 health=page['dashboard_health']
 assert health['active_conditions']==[] and health['review_conditions']==[]
 health_until=utc_clock(health['valid_until'])
 current_boundaries(now)
 assert len(rows)==len(page['rows']) and not page['source_errors']
 if post_trade or review.status=='REVIEW' or cutoff_row is not None:
  from sentinel.panel.presentation import _HISTORY_CURRENT_FACTS
  for key in (*_HISTORY_CURRENT_FACTS,'trading_run' if post_trade else 'paper_plan'):
   fact=rows[key]
   assert fact['status']=='ok' and fact['color']=='green' and fact['current'] is True
   assert fact['stale'] is False and fact['future'] is False
   assert utc_clock(fact['as_of'])<=now+timedelta(seconds=5)
   if fact.get('valid_until') is not None: assert now<utc_clock(fact['valid_until'])
 if review.status=='REVIEW':
  assert review.head>review.reviewed_head
  if health['color']=='green':
   assert health['status']=='ok' and review.reviewed_head>0 and review.reviewed_at is not None
   assert health['trading_continuity']['reason_codes']==['CURRENT_PATH_READY']
  else:
   assert health['status']=='warn' and health['color']=='amber'
  assert page['color'] in {'green','amber'}
  if not post_trade:
   assert all(rows[key]['status']=='warn' for key in ('automation_cycle','automation_step_open'))
 if post_trade or review.status=='REVIEW' or cutoff_row is not None:
  for fact in page['rows']:
   assert fact['current'] is True
   assert fact['status'] in {'ok','warn','pending'}
   assert fact['color']=={'ok':'green','warn':'amber','pending':'amber'}[fact['status']]
   assert not (fact['required_current'] is True and fact['status']=='pending')
   if fact['required_current']:
    assert fact['stale'] is False and fact['future'] is False
    if fact['as_of'] is not None:
     assert utc_clock(fact['as_of'])<=now+timedelta(seconds=5)
    elif fact['key']=='paper_reconciliation':
     if post_trade:
      assert fact['recovery'] is None and fact['operational_fact']['kind']=='PAPER_VERIFICATION'
      assert fact['operational_fact']['state']=='PENDING' and now<utc_clock(fact['valid_until'])
     else:
      assert fact['paper_alignment'] in {'SCHEDULED','SCHEDULED_WITH_HISTORY'}
      assert utc_clock(fact['valid_until'])==utc_clock(rows['paper_plan']['paper_plan']['execute_at'])-timedelta(microseconds=1)
    else:
     assert fact['key'] in {'automation_cycle','automation_step_open'}
    if fact.get('valid_until') is not None: assert now<utc_clock(fact['valid_until'])
   if fact['status']=='warn':
    if fact is cutoff_row: continue
    assert fact['key'] in ({'paper_reconciliation','automation_alerts'} if post_trade else
     {'paper_reconciliation','automation_cycle','automation_step_open','automation_alerts'})
    if fact['key']=='automation_alerts':
     assert fact['required_current'] is False and fact['stale'] is False and fact['future'] is False
     if post_trade:
      assert re.fullmatch(r'0 pending · 0 DLQ · [1-9][0-9]* unacked',fact['value'])
      assert fact.get('recovery') is None
    elif fact['key']!='paper_reconciliation':
     assert fact['value']=='WAITING_OPEN' and fact['required_current'] is True
     workflow=fact['operational_fact']
     assert workflow['kind']=='AUTOMATION_CYCLE' and workflow['state']=='WAITING_OPEN'
     recovery=fact['recovery']
     assert recovery['phase']==('AUTOMATION_WAITING_OPEN' if fact['key']=='automation_cycle' else 'AUTOMATION_OPEN')
     assert recovery['automatic'] is True and recovery['operator_required'] is False
     assert recovery['active'] is True and now<utc_clock(recovery['deadline'])
  assert rows['automation']['value']=='ENABLED · KILL RELEASED'
  leader=rows['automation_leader']
  assert leader['required_current'] is True
  assert now-timedelta(seconds=30)<=utc_clock(leader['as_of'])<=now+timedelta(seconds=5)
  assert now<utc_clock(leader['valid_until'])
  assert rows['shadow_verification']['value']=='SHADOW VERIFIED THROUGH '+expected['decision']
 if review.status=='REVIEW':
  review_amber=dict(dashboard_health=health,observation={key:observation[key] for key in ('current','valid_until')},
   operator_review={key:page['operator_review'][key] for key in
    ('scope','head','reviewed_head','status','observed_at','reviewed_at')},
   operational_ready=False,installation_scope=('POST_TRADE_COMPATIBLE_APPLICATION_REPAIR_WITH_OPERATOR_REVIEW'
    if post_trade else 'PRE_OPEN_COMPATIBLE_APPLICATION_REPAIR_WITH_OPERATOR_REVIEW'))
  if post_trade:
   review_amber['installation_review_pending']=True
   review_amber['observation']['strict_current']=observation.get('strict_current',observation['current'])
 else:
  assert health['status']=='ok' and health['color']=='green'
plan=(rows.get('trading_run',{}).get('trading_run') or {}).get('intent') if post_trade else rows.get('paper_plan',{}).get('paper_plan')
assert isinstance(plan,dict) and plan.get('plan_id')==expected['plan']
assert str(plan.get('decision_session'))==expected['decision']
assert str(plan.get('effective_session'))==expected['effective']
assert rows['automation_cycle']['value']==('SUCCEEDED' if post_trade else 'WAITING_OPEN')
if post_trade:
 assert rows['automation_cycle']['status']=='ok' and rows['trading_run']['trading_run']['state']=='SUCCEEDED'
history_warning=None
if not post_trade and (rows['paper_reconciliation']['status']=='warn'
 or rows['paper_reconciliation'].get('paper_alignment')=='SCHEDULED_WITH_HISTORY'
 or page['color']=='amber' and review_amber is None):
 assert page['color']==(health['color'] if review_amber is not None else 'amber')
 assert len(rows)==len(page['rows'])
 assert page['operational']=='warn' and page['overall']=='warn' and not page['source_errors']
 history=rows['paper_reconciliation']
 assert history.get('paper_alignment')=='SCHEDULED_WITH_HISTORY'
 assert history['status']=='warn' and history['color']=='amber'
 assert history.get('required_current') is True and history.get('recovery') is None
 assert history.get('stale') is False and history.get('future') is False
 execute_at=utc_clock(plan['execute_at'])
 boundary=utc_clock(history['valid_until'])
 assert now<boundary==execute_at-timedelta(microseconds=1)
 assert plan.get('cycle_id') and rows['paper_plan']['status']=='ok'
 for key in ('paper_plan','automation','automation_leader','authority','shadow_verification','feed'):
  fact=rows[key]
  assert fact['status']=='ok' and fact['color']=='green'
  assert fact.get('stale') is False and fact.get('future') is False
 assert rows['automation']['value']=='ENABLED · KILL RELEASED'
 leader=rows['automation_leader']
 assert leader.get('required_current') is True
 assert now-timedelta(seconds=30)<=utc_clock(leader['as_of'])<=now+timedelta(seconds=5)
 assert now<utc_clock(leader['valid_until'])
 assert rows['shadow_verification']['value']=='SHADOW VERIFIED THROUGH '+expected['decision']
 allowed={'paper_reconciliation','automation_cycle','automation_step_open'}
 if review_amber is not None: allowed.add('automation_alerts')
 for fact in page['rows']:
  assert fact['status'] in {'ok','warn','pending'}
  assert fact['color']=={'ok':'green','warn':'amber','pending':'amber'}[fact['status']]
  assert not (fact.get('required_current') is True and fact['status']=='pending')
  if fact['status']=='warn':
   if fact is cutoff_row: continue
   assert fact['key'] in allowed
   if fact['key']=='automation_alerts':
    assert fact['required_current'] is False
   elif fact['key']!='paper_reconciliation':
    assert fact['value']=='WAITING_OPEN' and fact.get('required_current') is True
    assert fact.get('stale') is False and fact.get('future') is False
    recovery=fact['recovery']
    assert recovery['phase']==('AUTOMATION_WAITING_OPEN' if fact['key']=='automation_cycle' else 'AUTOMATION_OPEN')
    assert recovery.get('automatic') is True and recovery.get('operator_required') is False
    assert recovery.get('active') is True and now<utc_clock(recovery['deadline'])
 history_warning={key:history[key] for key in ('key','paper_alignment','status','color','value','valid_until')}
assert (page['color'] in (('green','amber') if post_trade else ('green',)) or history_warning is not None or review_amber is not None) and not page['source_errors']
assert not any(row.get('color')=='red' for row in page['rows'])
assert rows['alert_dispatcher']['status']=='ok'
assert rows['automation_alerts']['status']=='ok' or (review_amber is not None and rows['automation_alerts']['status']=='warn')
assert rows['feed']['status']=='ok' and rows['feed']['value']==expected['decision']+' · 0 sessions behind'
output=dict(as_of=page['as_of'],color=page['color'],source_errors=page['source_errors'],
 plan=dict(plan_id=plan['plan_id'],decision=plan['decision_session'],effective=plan['effective_session']),
 cycle=rows['automation_cycle']['value'],
 feed={key:rows['feed'][key] for key in ('status','value','detail')},
 sender={key:rows['alert_dispatcher'][key] for key in ('status','value','detail')},
 alerts={key:rows['automation_alerts'][key] for key in ('status','value','detail')},
 attention=[dict(key=row['key'],status=row['status'],value=row['value'])
  for row in page['rows'] if row.get('color')=='red'])
if history_warning is not None:
 output.update(retained_history_warning=history_warning,operational_ready=False,
  installation_scope='PRE_OPEN_COMPATIBLE_APPLICATION_REPAIR_WITH_HISTORY_WARNING')
output.update(review_amber or {})
if not post_trade: current_boundaries(datetime.now(timezone.utc))
if post_trade: current_boundaries(datetime.now(timezone.utc))
print(json.dumps(output,sort_keys=True))
'''


_SKIPPED_PANEL_BODY = r'''from sentinel.panel.review_model import OperatorReview
from sentinel.panel.presentation import _HISTORY_CURRENT_FACTS
from sentinel.panel.model import OperationalFact
assert expected.get('clean_retired') is True and expected['handoff_mode']=='POST_TRADE'
assert len(rows)==len(page['rows']) and not page['source_errors']
assert response.headers.get('X-Sentinel-Panel-Status')=='CURRENT'
observation=page['observation']
assert observation['current'] is True and observation.get('strict_current',True) is True
assert observation['changed_scopes']==[] and observation['revalidated_keys']==[]
def clock(value):
 at=datetime.fromisoformat(value.replace('Z','+00:00'))
 assert at.utcoffset()==timedelta(0)
 return at
assert observed.utcoffset()==timedelta(0)
health=page['dashboard_health'];review=OperatorReview.model_validate(page['operator_review'])
assert review.status in {'CLEAN','REVIEW'} and not review.active and not review.warnings
assert health['active_conditions']==[] and health['review_conditions']==[]
if review.status=='CLEAN' or health['color']=='green':
 assert health['color']=='green' and health['status']=='ok'
 assert review.reviewed_head>0 and review.reviewed_at is not None
else:
 assert health['color']=='amber' and health['status']=='warn'
assert now<clock(health['valid_until'])<=clock(observation['valid_until'])<=observed+timedelta(seconds=30)
for key in _HISTORY_CURRENT_FACTS:
 row=rows[key]
 assert row['status']=='ok' and row['current'] is True and row['color']=='green'
 assert row['stale'] is False and row['future'] is False
 assert clock(row['as_of'])<=now+timedelta(seconds=5)
 if row.get('valid_until') is not None:assert now<clock(row['valid_until'])
for row in page['rows']:
 assert row['status'] not in {'fail','unknown'} and row['color']!='red'
 if row['required_current']:
  assert row['current'] is True and row['status'] in {'ok','warn'}
  assert row['stale'] is False and row['future'] is False
  if row.get('valid_until') is not None:assert now<clock(row['valid_until'])
run=rows['trading_run']['trading_run'];intent=run['intent']
assert run['state']=='SUPERSEDED' and intent['plan_id']==expected['plan']
assert intent['cycle_id']==expected['cycle_id']
assert intent['decision_session']==expected['decision'] and intent['effective_session']==expected['effective']
assert clock(run['updated_at'])==clock(expected['completed_at'])
assert run['orders']==[]
assert rows['trading_run']['status']=='warn'
assert rows['automation_cycle']['value']=='WAITING FOR NEXT DECISION · PLAN SKIPPED'
assert rows['automation_cycle']['status']=='warn'
assert rows.get('paper_plan',{}).get('paper_plan') is None
paper=rows['paper_reconciliation']
assert paper['status']=='warn' and paper['required_current'] is True
fact=OperationalFact.model_validate(paper['operational_fact']);fact.require_key('paper_reconciliation')
assert fact.kind=='PAPER_VERIFICATION' and fact.state=='AWAITING_NEXT_DECISION'
assert fact.opening.cycle_id==expected['cycle_id'] and fact.opening.plan_id==expected['plan']
assert fact.opening.observation_id==int(expected['reconciliation_id'])
assert fact.opening.started_at==clock(expected['completed_at'])
assert fact.opening.started_at<=now<fact.opening.deadline==clock(paper['valid_until'])
recovery=paper['recovery']
assert recovery['phase']=='AWAITING_NEXT_DECISION' and recovery['automatic'] is True
assert recovery['operator_required'] is False and recovery['active'] is True
assert clock(recovery['deadline'])==fact.opening.deadline
assert rows['automation']['value']=='ENABLED · KILL RELEASED'
assert rows['feed']['value']==expected['decision']+' · 0 sessions behind'
assert rows['shadow_verification']['value']=='SHADOW VERIFIED THROUGH '+expected['decision']
assert rows['automation_alerts']['status'] in {'ok','warn'}
output=dict(as_of=page['as_of'],color=page['color'],source_errors=[],
 plan=dict(plan_id=intent['plan_id'],decision=intent['decision_session'],effective=intent['effective_session']),
 cycle=rows['automation_cycle']['value'],terminal_state='SUPERSEDED',
 terminal_reason='POST_PLAN_CASH_ACTIVITY_RECONCILED',reconciliation_id=fact.opening.observation_id,
 installation_panel_valid_until=min(clock(health['valid_until']),clock(observation['valid_until'])).isoformat(),
 operational_ready=review.status=='CLEAN',
 installation_scope='CLEAN_RETIRED_PLAN_COMPATIBLE_APPLICATION_REPAIR',
 dashboard_health=health,observation=observation)
if review.status=='REVIEW':
 assert review.head>review.reviewed_head
 output.update(installation_review_pending=True,operator_review={key:page['operator_review'][key]
  for key in ('scope','head','reviewed_head','status','observed_at','reviewed_at')})
assert datetime.now(timezone.utc)<clock(output['installation_panel_valid_until'])
print(json.dumps(output,sort_keys=True))
'''


_SUCCESSOR_PANEL_BODY = r'''assert not page['source_errors']
recorded=rows.get('completed_trading_run',{}).get('trading_run')
assert isinstance(recorded,dict) and recorded.get('state')=='SUCCEEDED'
intent=recorded.get('intent')
assert isinstance(intent,dict) and intent.get('cycle_id')==expected['cycle_id']
assert intent.get('plan_id')==expected['original_plan'] and intent.get('plan_id')!=expected['plan']
assert intent.get('decision_session')==expected['decision'] and intent.get('effective_session')==expected['effective']
assert rows['completed_trading_run']['status']=='ok'
assert rows['automation']['status']=='ok' and rows['automation_leader']['status']=='ok'
assert rows['automation_cycle']['value']=='WAITING FOR NEXT DECISION'
assert rows['alert_dispatcher']['status']=='ok'
assert rows['feed']['status']=='ok' and rows['feed']['value']==expected['decision']+' · 0 sessions behind'
from sentinel.feed import store
import os
conn=store.connect(os.environ['SENTINEL_DATABASE_URL'],connect_timeout=3,statement_timeout_ms=5000)
try:
 conn.execute('BEGIN TRANSACTION READ ONLY')
 actual=conn.execute("SELECT coalesce(jsonb_object_agg(x.alert_id,jsonb_build_object("
   "'event_type',x.event_type,'severity',x.severity,'payload',x.payload,"
   "'ack_state',x.ack_state,'created_at',x.created_at)),'{}'::jsonb) "
   "FROM sentinel_alert_outbox x WHERE x.severity='CRITICAL' AND x.ack_state='UNACKNOWLEDGED'").fetchone()[0]
 assert actual==expected['retained_incidents']
finally:
 conn.rollback();conn.close()
for row in page['rows']:
 if row.get('color')=='red':
  assert row['key']=='automation_alerts' and row['status']=='fail'
assert rows['automation_alerts']['status']=='fail' and page['color']=='red'
print(json.dumps(dict(as_of=page['as_of'],color=page['color'],operational_ready=False,
 current_plan=expected['plan'],completed_cycle=expected['cycle_id'],
 completed_plan=intent['plan_id'],sender=rows['alert_dispatcher']['status'],
 retained_incidents=sorted(actual),source_errors=page['source_errors']),sort_keys=True))
'''


def _panel_program(body, *, observed=False):
    acquisition = 'response=_response\npage=_page\n' if observed else _PANEL_FETCH
    return _PANEL_ARGUMENTS + acquisition + _PANEL_OBSERVATION + body


PANEL = _panel_program(_PANEL_STANDARD)
BLOCKED_PANEL = _panel_program(_BLOCKED_PANEL_BODY)
SKIPPED_PANEL = _panel_program(_SKIPPED_PANEL_BODY)
SUCCESSOR_PANEL = _panel_program(_SUCCESSOR_PANEL_BODY)


def panel_program(mode, *, clean_retired=False, observed=False):
    if clean_retired and mode == 'POST_TRADE':
        return _panel_program(_SKIPPED_PANEL_BODY, observed=True) if observed else SKIPPED_PANEL
    if mode == 'BLOCKED_UNSENT':
        return _panel_program(_BLOCKED_PANEL_BODY, observed=True) if observed else BLOCKED_PANEL
    if mode == 'POST_TRADE_REACTIVATED':
        return _panel_program(reactivated.PANEL_BODY, observed=observed)
    if mode == 'POST_TRADE_SUCCESSOR':
        return _panel_program(_SUCCESSOR_PANEL_BODY, observed=True) if observed else SUCCESSOR_PANEL
    if mode in {'PRE_OPEN', 'POST_TRADE'}:
        return _panel_program(_PANEL_STANDARD, observed=True) if observed else PANEL
    raise ValueError('unknown handoff mode')
