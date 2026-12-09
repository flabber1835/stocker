"""Durable operator review inside the existing page-build owner; no worker."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

from sentinel.panel import review_store as store
from sentinel.panel.review_model import OperatorReview

TOKEN_SCHEMA = 'sentinel.operator-review-view/1'
TOKEN_SECONDS = 30


def condition_evidence(panel, keys):
    """Diagnostic metadata only; never persist raw prose or change a verdict."""
    from sentinel.panel.model import UNKNOWN
    from sentinel.panel.presentation import _row_boundary
    result = {}
    for key in sorted(set(keys))[:32]:
        row = panel.row(key)
        if row is None:
            result[key] = {'code': 'BACKEND_SOURCE_UNAVAILABLE' if key == 'backend_sources'
                           else 'CURRENT_FACT_MISSING'}
            continue
        code = 'ROW_CONDITION'
        if row.is_future(panel.now):
            code = 'ROW_CLOCK_FUTURE'
        elif row.is_stale(panel.now):
            code = 'ROW_PROOF_EXPIRED'
        elif key == 'feed':
            if row.feed_readiness == 'AWAITING_VERDICT':
                code = 'FEED_BOUND_VERDICT_PENDING'
            elif 'CorpusLockUnavailable:' in row.detail:
                code = 'FEED_PUBLICATION_PIN_REFUSED'
            elif row.detail == 'could not read the feed — frontier timed out':
                code = 'FEED_FRONTIER_READ_TIMEOUT'
            elif row.value == 'UNREADABLE':
                code = 'FEED_READ_UNAVAILABLE'
            elif row.detail.startswith('contract NOT READY '):
                code = 'FEED_CONTRACT_FAILED'
            else:
                code = 'FEED_UNCLASSIFIED'
        boundary = _row_boundary(row)
        phase = row.recovery.phase if row.recovery is not None else None
        result[key] = {'code': code, 'raw_status': row.status,
            'effective_status': row.effective_status(panel.now),
            'sampled_at': panel.now.isoformat(),
            'as_of': row.as_of.isoformat() if row.as_of is not None else None,
            'original_valid_until': boundary.isoformat() if boundary is not None else None,
            'recovery_phase': phase if phase is not None and re.fullmatch('[A-Z0-9_]{1,64}', phase) else None,
            'value_sha256': hashlib.sha256(row.value.encode('utf-8')).hexdigest(),
            'detail_sha256': hashlib.sha256(row.detail.encode('utf-8')).hexdigest()}
        if key in {'shadow_verification', 'paper_reconciliation'} and row.status == UNKNOWN:
            scope = 'shadow' if key == 'shadow_verification' else 'paper'
            match = re.fullmatch(
                'durable '+scope+r' verification unavailable: ([A-Z_]+): '
                r'(ValueError|TypeError|KeyError|OverflowError)', row.detail)
            if match is not None:
                from sentinel.panel.read_projection import RECEIPT_FAILURE_SITES
                if match.group(1) in RECEIPT_FAILURE_SITES:
                    result[key].update(
                        code='FINANCIAL_RECEIPT_'+match.group(1),
                        exception_type=match.group(2))
        if key == 'feed' and row.feed_readiness == 'AWAITING_VERDICT':
            from sentinel.panel.readiness_handoff import HandoffDiagnostic
            try:
                handoff = HandoffDiagnostic.model_validate_json(json.dumps(
                    panel.trial_details.get('readiness_handoff_diagnostic')))
                if handoff.observed_at == panel.now:
                    result[key]['handoff'] = handoff.model_dump(mode='json', by_alias=True)
            except (TypeError, ValueError):
                pass
        failure = panel.trial_details.get('worker_observation_failure')
        if key == 'operational_projection' and row.status == UNKNOWN:
            from sentinel.panel.observer_failure import Failure
            try:
                diagnostic = Failure.model_validate(panel.trial_details.get('operational_failure'))
            except (ValueError,TypeError):
                diagnostic = None
            if diagnostic is not None:
                result[key].update(code='OPERATIONAL_COLLECTION_'+diagnostic.code,
                    exception_type=diagnostic.exception_type,
                    diagnostic_sha256=diagnostic.fingerprint)
                context = panel.trial_details.get('operational_failure_context')
                if (isinstance(context,dict) and set(context)=={'schema','stage','attempts','elapsed_ms'}
                        and context['schema']=='sentinel.operational-failure-context/1'
                        and context['stage'] in {'NOT_STARTED','COORDINATES','COLLECT','CONNECT',
                            'OWNER','INPUT_FENCE','FINAL_CONTEXT','LIVENESS','HANDOFF','WORKER_OBSERVATION',
                            'REVIEW','ENCODE','PUBLISH','COMMIT'}
                        and type(context['attempts']) is int and 1<=context['attempts']<=2
                        and type(context['elapsed_ms']) is int and 0<=context['elapsed_ms']<=30000):
                    result[key].update(collector_stage=context['stage'],
                        attempts=context['attempts'],elapsed_ms=context['elapsed_ms'])
        if (key == 'shadow_worker' and row.status == UNKNOWN
                and isinstance(failure, dict)
                and set(failure) == {'schema', 'code', 'stage'}
                and failure.get('schema') == 'sentinel.worker-observation-failure/1'
                and failure.get('code') == 'TIMEOUT'
                and isinstance(failure.get('stage'), str)
                and failure.get('stage') in {
                    'ADMISSION', 'LAUNCH', 'SEND', 'RECEIVE', 'DECODE', 'REAP'}):
            result[key].update(code='WORKER_OBSERVATION_TIMEOUT',
                               probe_stage=failure['stage'])
    if len(set(keys)) > 32:
        result['_limit'] = {'code': 'DIAGNOSTIC_LIMIT', 'condition_count': len(set(keys))}
    return result


def failure_detail(error):
    """Actionable refusal copy without exposing driver/connection contents."""
    from sentinel.operational_catalog import OperationalCatalogRefused
    from psycopg import Error as DatabaseError
    if isinstance(error, OperationalCatalogRefused):
        return 'Dashboard review schema is missing or changed; qualified installation is required.'
    if isinstance(error, store.ReviewRefused):
        # These are only the finite static refusal messages in this boundary.
        return 'Review history refused: '+str(error)[:200]+'.'
    if isinstance(error, DatabaseError):
        return 'Dashboard review database is unavailable or exceeded its finite read/write budget.'
    return 'Dashboard review data could not be read or decoded.'


def view_subject(panel):
    from sentinel.panel.presentation import health_facts
    return hashlib.sha256(store.canonical({
        'facts': health_facts(panel),
        'rows': [(row.key, row.value if row.key == 'runtime_identity' else None,
                  row.source_publication_version, str(row.source_session),
                  row.paper_alignment,
                  row.paper_plan.plan_id if row.paper_plan else None,
                  row.trading_run.intent.plan_id if row.trading_run else None)
                 for row in panel.rows],
    })).hexdigest()


def _token(value):
    envelope = dict(view=value, signature=store.signature(value, purpose=TOKEN_SCHEMA))
    return base64.urlsafe_b64encode(store.canonical(envelope)).decode('ascii')


def decode_token(raw, now):
    store.require(isinstance(raw, str) and 0 < len(raw) <= 8192, 'operator review token missing')
    try:
        envelope = json.loads(base64.b64decode(raw, altchars=b'-_', validate=True))
        store.require(set(envelope) == {'view', 'signature'}, 'operator review token malformed')
        value = envelope['view']
        store.require(isinstance(value, dict) and set(value) == {
            'schema', 'scope', 'head', 'subject', 'issued_at', 'expires_at'},
            'operator review view malformed')
        store.authenticate(value, envelope['signature'], purpose=TOKEN_SCHEMA)
        issued = datetime.fromisoformat(value['issued_at'])
        expires = datetime.fromisoformat(value['expires_at'])
        store.require(value['schema'] == TOKEN_SCHEMA and issued.utcoffset() == timedelta(0)
                      and expires.utcoffset() == timedelta(0)
                      and expires - issued == timedelta(seconds=TOKEN_SECONDS)
                      and issued - timedelta(seconds=5) <= now < expires,
                      'operator review token expired or future')
        return value
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise store.ReviewRefused('operator review token invalid') from exc


def _notices(conn):
    from sentinel.notification_policy import CANCELLED_TEST_SQL
    rows = conn.execute('SELECT alert_id FROM sentinel_alert_outbox a '
        "WHERE severity='CRITICAL' AND ack_state='UNACKNOWLEDGED' "
        f"AND state<>'CANCELLED' AND NOT {CANCELLED_TEST_SQL} ORDER BY alert_id LIMIT 1001").fetchall()
    store.require(len(rows) <= 1000, 'operator review notification inventory exceeds bound')
    return [row[0] for row in rows]


def _result(conn, key, state, now, *, subject):
    active, warnings = state['active'], state['warnings']
    status = ('FAILED' if active else 'REVIEW' if warnings or state['head'] != state['reviewed_head']
              else 'CLEAN')
    reviewed = datetime.fromisoformat(state['reviewed_at']) if state['reviewed_at'] else None
    token = (_token(dict(schema=TOKEN_SCHEMA, scope=key, head=state['head'], subject=subject,
                        issued_at=now.isoformat(), expires_at=(now+timedelta(seconds=TOKEN_SECONDS)).isoformat()))
             if status == 'REVIEW' and not active and not warnings else None)
    return OperatorReview(scope=key, head=state['head'], reviewed_head=state['reviewed_head'],
        status=status, observed_at=now, reviewed_at=reviewed, active=active, warnings=warnings,
        events=store.recent(conn, key), token=token)


def acknowledged_view_owned(conn, panel, now):
    """Read a pure metadata ACK of this exact previously published view."""
    previous = panel.operator_review
    if previous is None or previous.scope != store.scope(conn):
        return None
    state = store._read_state(conn, previous.scope, now)
    if (state['head'] != previous.head + 1
            or state['reviewed_head'] != state['head']
            or state['active'] or state['warnings'] or state['incidents']
            or state['view_sha256'] != view_subject(panel)):
        return None
    tail = store.recent(conn, previous.scope, limit=1)
    if len(tail) != 1:
        return None
    event, = tail
    details = event['details']
    if (event['sequence'] != state['head'] or event['kind'] != 'ACKNOWLEDGED'
            or event['at'] != state['reviewed_at']
            or not isinstance(details, dict)
            or set(details) != {'actor', 'reviewed_head', 'alert_ids'}
            or details['reviewed_head'] != previous.head
            or not isinstance(details['actor'], str) or not 0 < len(details['actor']) <= 120
            or not isinstance(details['alert_ids'], list) or len(details['alert_ids']) > 1000
            or not all(isinstance(identity, str) and re.fullmatch('[a-f0-9]{64}', identity)
                       for identity in details['alert_ids'])
            or details['alert_ids'] != sorted(set(details['alert_ids']))
            or _notices(conn)):
        return None
    return _result(conn, previous.scope, state, now, subject=state['view_sha256'])


def record_verification_failure_owned(conn, *, scope, attempt, episode):
    """Record a native historical incident; current active facts stay separate."""
    from sentinel.panel import observer_failure, review_schema
    store.require(scope in {'SHADOW', 'PAPER'}, 'verification review scope invalid')
    raw = (attempt.model_dump(mode='json', by_alias=True)
           if isinstance(attempt, observer_failure.Attempt) else attempt)
    current = observer_failure.Attempt.model_validate_json(store.canonical(raw))
    store.require(current.outcome == 'FAILED', 'verification failure required')
    store.require(current.diagnostic is not None and current.diagnostic.outcome == 'FAILED',
                  'verification failure diagnostic missing')
    if not review_schema.require_schema(conn, allow_absent=True):
        return None, False
    key, now = store.scope(conn), store.database_now(conn)
    state = store.load_locked(conn, key, now)
    event_key = 'verification-failure:'+scope+':'+current.attempt_id
    archive = hashlib.sha256(store.canonical(
        ['sentinel.verification-repeat-history/1', key, scope])).hexdigest()
    if store.has_event(conn, key, event_key) or store.has_event(conn, archive, event_key):
        return episode, False
    details = {'component': 'verifier', 'reason': 'Verification attempt failed',
               'conditions': ['shadow_verification' if scope == 'SHADOW' else 'paper_reconciliation'],
               'verification_scope': scope, 'attempt': current.model_dump(mode='json', by_alias=True)}
    continuing = (episode is not None and episode.subject_sha256 == current.subject_sha256
                  and episode.diagnostic == current.diagnostic and conn.execute(
                      f'SELECT 1 FROM {review_schema.EVENTS} WHERE scope_sha256=%s AND event_key=%s '
                      'AND sequence>%s', (key, 'verification-failure:'+scope+':'+episode.attempt_id,
                                         state['reviewed_head'])).fetchone() is not None)
    if continuing:
        # Preserve every original failure while the same outstanding review stays actionable.
        details['first_attempt_id'] = episode.attempt_id
        key = archive
        state = store.load_locked(conn, archive, now)
    else:
        episode = current
    store.append(conn, key, state, kind='REVIEW', event_key=event_key, details=details, now=now)
    if not state['view_sha256']:
        state['view_sha256'] = hashlib.sha256(store.canonical(
            {'schema': 'sentinel.unobserved-operational-view/1',
             'scope': key, 'attempt_id': current.attempt_id})).hexdigest()
    store.save(conn, key, state, now)
    return episode, True


class Recorder:
    """One process incarnation, retaining a failed observation until DB recovery.

    A lost process cannot silently lose the latch: its successor always appends
    an unreviewed incarnation event. This class starts no thread or monitor.
    """

    def __init__(self, *, component='dashboard', instance=None):
        if component not in {'dashboard', 'verifier'}:
            raise ValueError('unknown operational review component')
        self.component = component
        self.instance = instance or str(uuid.uuid4())
        self.lock = threading.Lock()
        self.pending_failure = False

    def read_failed(self):
        with self.lock:
            self.pending_failure = True

    def observe(self, panel, database_url):
        """Compatibility API; production collection uses observe_owned atomically."""
        try:
            with store.transaction(database_url) as conn:
                result = self.observe_owned(conn, panel, database_url)
            self.committed()
            return result
        except Exception as error:
            self.read_failed()
            return OperatorReview(scope='0'*64, head=0, reviewed_head=0, status='UNAVAILABLE',
                observed_at=panel.now, detail=failure_detail(error))

    def committed(self):
        """Clear the process latch only after the caller commits its transaction."""
        with self.lock:
            self.pending_failure = False

    def observe_owned(self, conn, panel, database_url):
        """Caller owns fencing, transaction and commit; never open another session."""
        from sentinel.panel.presentation import _missed_open_witness, health_facts
        facts = health_facts(panel)
        required = {'runtime_identity', 'automation', 'automation_leader', 'authority',
                    'feed', 'broker', 'alpaca_account', 'backup_restore',
                    'automation_alerts', 'alert_dispatcher'}
        missing = required - {row.key for row in panel.rows}
        facts['active'] = sorted(set(facts['active']) | {'missing:'+key for key in missing})
        with self.lock:
            pending = self.pending_failure
        key, now = store.scope(conn), store.database_now(conn)
        state = store.load_locked(conn, key, now)
        persisted = state.copy()
        incarnation = conn.execute('SELECT pg_postmaster_start_time()').fetchone()[0].isoformat()
        configuration = hashlib.sha256(store.canonical({
            'database': database_url,
            'commit': os.environ.get('SENTINEL_GIT_COMMIT', ''),
            'image': os.environ.get('SENTINEL_RUNTIME_IMAGE_DIGEST', ''),
        })).hexdigest()
        started = self.component+':'+self.instance+':'+configuration[:24]
        if not store.has_event(conn, key, started):
            store.append(conn, key, state, kind='STARTED', event_key=started,
                details={'component':self.component, 'reason':'Deployment or restart',
                         'commit':os.environ.get('SENTINEL_GIT_COMMIT', '')}, now=now)
        if state['database_incarnation'] and state['database_incarnation'] != incarnation:
            store.append(conn, key, state, kind='STARTED',
                event_key='database:'+incarnation,
                details={'component':'database', 'reason':'Database restart'}, now=now)
        state['database_incarnation'] = incarnation
        if pending:
            store.append(conn, key, state, kind='FAILED', event_key='deferred:'+str(state['head']+1),
                details={'conditions':['dashboard_read_unavailable'], 'recovered_before_recording':True}, now=now)
            store.append(conn, key, state, kind='RECOVERED', event_key='recovered:'+str(state['head']+1),
                details={'conditions':['dashboard_read_unavailable']}, now=now)
        for severity, kind, prefix in (('active', 'FAILED', 'condition'), ('warnings', 'REVIEW', 'warning')):
            entered = sorted(set(facts[severity]) - set(state[severity]))
            if entered:
                store.append(conn, key, state, kind=kind, event_key=prefix+':'+str(state['head']+1),
                    details={'conditions':entered, 'previous':state[severity],
                             'evidence':condition_evidence(panel, entered)}, now=now)
        previous_conditions = set(state['active']) | set(state['warnings'])
        current_conditions = set(facts['active']) | set(facts['warnings'])
        resolved = sorted(previous_conditions - current_conditions)
        if resolved:
            store.append(conn, key, state, kind='RECOVERED', event_key='recovered:'+str(state['head']+1),
                details={'conditions':[], 'previous':resolved, 'transition':'RESOLVED',
                         'evidence':condition_evidence(panel, resolved)}, now=now)
        missed = _missed_open_witness(panel)
        if missed is not None and missed.paper_alignment == 'MISSED_OPEN_BUY_ONLY':
            opening = missed.operational_fact.opening
            identity = dict(cycle_id=opening.cycle_id, plan_id=opening.plan_id,
                            terminal_at=opening.started_at.isoformat())
            event_key = 'missed-buy:'+hashlib.sha256(store.canonical(identity)).hexdigest()
            if not store.has_event(conn, key, event_key):
                store.append(conn, key, state, kind='REVIEW', event_key=event_key,
                    details={'conditions':['MISSED_BUY_ONLY'], 'identity':identity}, now=now)
        notices = _notices(conn)
        unseen = sorted(set(notices) - set(state['incidents']))
        if unseen:
            store.append(conn, key, state, kind='REVIEW', event_key='notices:'+str(state['head']+1),
                         details={'alert_ids':unseen}, now=now)
        state.update(active=facts['active'], warnings=facts['warnings'], incidents=notices,
                     view_sha256=view_subject(panel))
        if state != persisted:
            store.save(conn, key, state, now)
        result = _result(conn, key, state, now, subject=state['view_sha256'])
        return result

    def acknowledge(self, panel, database_url, raw_token, *, actor, snapshot_guard=None):
        from sentinel.panel.presentation import health_facts
        facts = health_facts(panel)
        store.require(not facts['active'] and not facts['warnings'],
                      'resolve active conditions before acknowledging recovery')
        store.require(isinstance(actor, str) and 0 < len(actor) <= 120, 'operator identity missing')
        with store.transaction(database_url) as conn:
            if snapshot_guard is not None:
                snapshot_guard(conn, panel)
            key, now = store.scope(conn), store.database_now(conn)
            view = decode_token(raw_token, now)
            store.require(view['scope'] == key and view['subject'] == view_subject(panel),
                          'operator review scope or current state changed')
            state = store.load_locked(conn, key, now)
            # Freeze only notification metadata for this short explicit action,
            # so an unseen notification cannot cross the reviewed baseline.
            conn.execute('LOCK TABLE sentinel_alert_outbox IN SHARE ROW EXCLUSIVE MODE')
            token_key = 'ack:'+hashlib.sha256(raw_token.encode('ascii')).hexdigest()
            if store.has_event(conn, key, token_key):
                store.require(not state['active'] and not state['warnings']
                              and state['head'] == state['reviewed_head'],
                              'a new incident arrived after acknowledgement')
                return _result(conn, key, state, now, subject=view['subject'])
            store.require(type(view['head']) is int and view['head'] == state['head']
                          and not state['active'] and not state['warnings']
                          and state['view_sha256'] == view['subject']
                          and _notices(conn) == state['incidents'],
                          'operator review changed; refresh and review the current state')
            for alert_id in state['incidents']:
                conn.execute("UPDATE sentinel_alert_outbox SET ack_state='ACKNOWLEDGED',"
                    'acknowledged_by=%s,acknowledged_at=%s,acknowledgement=%s,updated_at=%s '
                    "WHERE alert_id=%s AND ack_state='UNACKNOWLEDGED'",
                    (actor, now, 'Reviewed healthy dashboard state; historical payloads and verdicts unchanged.',
                     now, alert_id))
            store.append(conn, key, state, kind='ACKNOWLEDGED', event_key=token_key,
                details={'actor':actor, 'reviewed_head':view['head'], 'alert_ids':state['incidents']}, now=now)
            state.update(reviewed_head=state['head'], reviewed_at=now.isoformat(), incidents=[])
            store.save(conn, key, state, now)
            if snapshot_guard is not None:
                snapshot_guard(conn, panel)
            return _result(conn, key, state, now, subject=view['subject'])


recorder = Recorder()
