"""Authenticated, finite display composition between two owned subprocesses."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import tempfile
import uuid

from sentinel.panel import operational_snapshot as snapshots, review_store

MAX_BYTES = 2*1024*1024
SECONDS = 30
PURPOSE = 'sentinel-operational-composition-v1'
HEAD_SCOPE = 'COMPOSITION'
HEAD_PURPOSE = 'sentinel-operational-composition-head-v1'


class Pending(ValueError):
    pass


class Failed(ValueError):
    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__('full operational composition unavailable')


def path(instance):
    if str(uuid.UUID(instance)) != instance:
        raise ValueError('composition instance invalid')
    return Path(tempfile.gettempdir())/('sentinel-composition-'+instance+'.json')


def _raw(instance):
    target = path(instance)
    try:
        descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('composition file invalid')
        return stream.read(MAX_BYTES+1)


def _generation(raw):
    return None if raw is None else hashlib.sha256(raw).digest()


@dataclass
class Attempt:
    """Exact private artifact sampled by one fast publication attempt."""

    generation: bytes | None = None
    captured: bool = False

    def capture(self, raw):
        self.generation = _generation(raw)
        self.captured = True

    def observe(self, instance):
        if not self.captured:
            self.capture(_raw(instance))


@contextmanager
def _replacement_fence(database_url, owner_id):
    from psycopg.errors import LockNotAvailable, QueryCanceled
    from sentinel.feed import store
    from sentinel.panel.operational_schema import OWNER

    conn = store.connect(database_url, connect_timeout=2, statement_timeout_ms=500)
    try:
        conn.execute("SET LOCAL lock_timeout='250ms'")
        conn.execute(f'LOCK TABLE {OWNER} IN ROW SHARE MODE')
        current = conn.execute(f'WITH owned AS MATERIALIZED (SELECT expires_at FROM {OWNER} '
            'WHERE id=1 AND owner_id=%s FOR SHARE) '
            'SELECT expires_at FROM owned WHERE expires_at>clock_timestamp()', (owner_id,)).fetchone()
        if current is None:
            raise Pending('composition owner changed before replacement')
        yield conn, current[0].astimezone(timezone.utc), review_store.database_now(conn)
    except (LockNotAvailable, QueryCanceled) as exc:
        raise Pending('composition generation fence busy') from exc
    finally:
        conn.close()


def require_current_generation(conn, owner_id, instance, attempt, *, now):
    """Only call inside the fast publisher's OWNER table EXCLUSIVE fence."""
    from sentinel.panel.operational_schema import RECEIPTS

    row = conn.execute(f'SELECT subject_sha256,observed_at,valid_until,envelope,signature '
        f'FROM {RECEIPTS} WHERE scope=%s', (HEAD_SCOPE,)).fetchone()
    if not attempt.captured:
        raise Pending('composition generation changed before publication')
    if row is None:
        if attempt.generation is None:
            return None
        raise Pending('composition generation has no committed head')
    digest, observed, expiry, value, signature = row
    observed, expiry = observed.astimezone(timezone.utc), expiry.astimezone(timezone.utc)
    if (not isinstance(value, dict) or set(value) != {
            'schema', 'owner', 'instance', 'sha256', 'observed_at', 'valid_until'}
            or value['schema'] != HEAD_PURPOSE
            or not isinstance(signature, str)
            or not hmac.compare_digest(signature, review_store.signature(value, purpose=HEAD_PURPOSE))
            or value['sha256'] != digest or value['observed_at'] != observed.isoformat()
            or value['valid_until'] != expiry.isoformat()
            or not observed <= now or not observed < expiry <= observed + timedelta(seconds=SECONDS)):
        raise Pending('composition generation head invalid')
    if attempt.generation is None and value['owner'] != owner_id:
        return None  # A prior verifier's head cannot speak for this owner.
    if (attempt.generation is None or value['owner'] != owner_id or value['instance'] != instance
            or not hmac.compare_digest(digest, attempt.generation.hex())):
        raise Pending('composition generation changed before publication')
    if now >= expiry:
        raise Pending('composition generation expired before publication')
    return expiry


def _commit_prepared(database_url, owner_id, instance, value, raw, temporary, target):
    from psycopg.types.json import Jsonb
    from sentinel.panel.operational_schema import RECEIPTS

    with _replacement_fence(database_url, owner_id) as (conn, owner_expiry, now):
        expiry = min(owner_expiry, now+timedelta(seconds=SECONDS),
            datetime.fromisoformat(value['valid_until']) if value['outcome']=='PUBLISHED' else owner_expiry)
        if expiry <= now:
            raise Pending('composition generation expired before replacement')
        digest = _generation(raw).hex()
        head = dict(schema=HEAD_PURPOSE, owner=owner_id, instance=instance, sha256=digest,
                    observed_at=now.isoformat(), valid_until=expiry.isoformat())
        signature = review_store.signature(head, purpose=HEAD_PURPOSE)
        conn.execute(f'INSERT INTO {RECEIPTS} '
            '(scope,subject_sha256,observed_at,valid_until,envelope,signature) VALUES (%s,%s,%s,%s,%s,%s) '
            'ON CONFLICT (scope) DO UPDATE SET subject_sha256=EXCLUDED.subject_sha256,'
            'observed_at=EXCLUDED.observed_at,valid_until=EXCLUDED.valid_until,'
            'envelope=EXCLUDED.envelope,signature=EXCLUDED.signature',
            (HEAD_SCOPE, digest, now, expiry, Jsonb(head), signature))
        os.replace(temporary, target)
        conn.commit()


def stable_boundary(panel, *, started_at=None):
    from sentinel.panel import model
    from sentinel.panel.postclose_feed_wait import project_panel
    from sentinel.panel.presentation import health_facts
    panel = project_panel(panel, now=panel.now)
    discovery = any(row.key == 'automation_cycle' and row.operational_fact is not None
        and row.operational_fact.state == 'DISCOVERY_WAIT' for row in panel.rows)
    rows = [row for row in panel.rows if row.key not in {'automation_leader','shadow_worker','alert_dispatcher'}
        and not (discovery and (row.key == 'automation_cycle' or row.key.startswith('automation_step_')))]
    reference = started_at if started_at is not None else panel.now
    source_times = [(row, stamp) for row in rows
                    for stamp in snapshots.source_boundaries(row, at=reference)]
    boundary = min(panel.now+timedelta(seconds=SECONDS),
        snapshots.original_boundary(replace(panel, rows=rows)))
    if started_at is not None and not panel.source_errors:
        crossed = [stamp for row, stamp in source_times if row.status in {model.OK, model.WARN}
            and started_at < stamp <= panel.now]
        if crossed:
            active = set(health_facts(panel)['active'])
            if not any(row.key in active and (row.status in {model.FAIL, model.UNKNOWN}
                       or row.is_future(panel.now)) for row in panel.rows):
                boundary = min(boundary, *crossed)
    return boundary


def scheduled_wait(panel):
    """Use the quiet renewal timer for proved scheduled or completed work."""
    from sentinel.feed import calendar
    from sentinel.panel import model, presentation

    if not panel.local_paper_mode or panel.is_live_trading or panel.source_errors:
        return False
    plan, broker, worker = (panel.row(key) for key in ('paper_plan', 'broker', 'shadow_worker'))
    if (plan is None or broker is None or broker.recovery is not None
            or (broker.broker_working_orders, broker.broker_active_commands,
                broker.broker_uncertain_commands) != (0, 0, 0)
            or worker is None or worker.operational_fact is not None
            or worker.effective_status(panel.now) != model.OK):
        return False
    horizon = panel.now + timedelta(minutes=2)
    if plan.paper_plan is not None:
        if (plan.paper_plan.execution_open_at is None
                or min(plan.paper_plan.execution_open_at, plan.paper_plan.execute_at) <= horizon
                or not presentation._scheduled_work_normal(panel)):
            return False
    else:
        if plan.status != model.PENDING or not presentation._completed_work_normal(panel):
            return False
        session = panel.row('trading_run').trading_run.intent.effective_session
        try:
            opened, closed = calendar.session_window(session)
        except (ValueError, OverflowError):
            return False
        if not (opened <= panel.now and horizon < closed):
            return False
    health = presentation.health_facts(panel)
    return not health['active'] and not health['warnings']


def native_services(conn, rows, *, worker=None):
    from sentinel.panel import model, sources
    replacements={}
    if worker is not None:
        replacements['shadow_worker']=worker
    if any(row.key=='alert_dispatcher' for row in rows):
        alerts=next((row for row in rows if row.key=='automation_alerts'),None)
        recovery=alerts.recovery if alerts is not None else None
        required=bool(os.environ.get('SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY','').strip())
        counts=sources._push_subscription_counts(conn) if required else {}
        replacements['alert_dispatcher']=model.alert_dispatcher_row(installed=True,
            dispatchers=sources._alert_dispatchers(conn),push_required=required,**counts,
            retry_attempt=recovery.attempt if recovery is not None else None,
            retry_max_attempts=recovery.maximum_attempts if recovery is not None else None,
            next_attempt_at=recovery.next_attempt_at if recovery is not None else None)
    return [replacements.get(row.key,row) for row in rows]


def _write(database_url, owner_id, instance, value):
    value = dict(value, generation=str(uuid.uuid4()))
    payload = dict(value=value, signature=review_store.signature(value, purpose=PURPOSE))
    raw = json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError('composition exceeds bound')
    target = path(instance)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name+'.',dir=target.parent)
    try:
        with os.fdopen(descriptor,'wb') as stream:
            os.fchmod(stream.fileno(),0o600)
            stream.write(raw)
        _commit_prepared(database_url, owner_id, instance, value, raw, temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def failure(database_url, owner_id, instance, exc):
    from sentinel.panel import observer_failure
    _write(database_url,owner_id,instance,dict(schema=PURPOSE,owner=owner_id,instance=instance,outcome='FAILED',
        diagnostic=observer_failure.classify(exc).model_dump(mode='json',by_alias=True)))


def collect(database_url, owner_id, state_dir, instance, *, shadow_observer=None, candidate_memo=None,
            coherent_display=False, connect=None):
    from sentinel.panel import delivery, projection_service as producer, readiness_handoff, segment_disclosure, sources
    from sentinel.panel.serialization import preflight
    started_at = datetime.now(timezone.utc)
    coordinates = {'connect': connect} if connect is not None else {}
    context,subjects,basis = producer._display_coordinates(database_url, **coordinates)
    panel = segment_disclosure.disclose(sources.build_panel(state_dir=Path(state_dir),
        database_url=database_url,shadow_observer=shadow_observer,
        **({'coherent_display': True} if coherent_display else {})),database_url)
    panel = replace(panel, display_basis=basis)
    witness = readiness_handoff.compose_candidate(database_url, owner_id, panel,
        memo=candidate_memo if candidate_memo is not None else readiness_handoff.CandidateMemo())
    if witness is not None:
        panel = replace(panel, trial_details={**panel.trial_details, 'composition_candidate':witness})
    if producer._coordinates(database_url, **coordinates) != (context,subjects):
        raise producer.CollectionSuperseded('composition inputs changed')
    preflight(panel)
    raw = snapshots._PANEL.dump_python(panel,mode='json',warnings='error')
    snapshots._validate_panel(raw)
    if delivery.opening_due_handoff(panel):
        raise producer.CollectionSuperseded('scheduled opening handoff requires recollection')
    boundary = stable_boundary(panel, started_at=started_at)
    if datetime.now(timezone.utc) >= boundary:
        raise producer.CollectionSuperseded('composition expired before completion')
    wait = coherent_display and scheduled_wait(panel)
    _write(database_url,owner_id,instance,dict(schema=PURPOSE,owner=owner_id,instance=instance,outcome='PUBLISHED',
        context=context,subjects=subjects,panel=raw,valid_until=boundary.isoformat()))
    return dict(outcome='PUBLISHED',valid_until=boundary.isoformat(),
                **({'scheduled_wait': wait} if coherent_display else {}))


def read(owner_id, instance, *, now, attempt=None):
    raw = _raw(instance)
    if attempt is not None:
        attempt.capture(raw)
    if raw is None:
        raise Pending('composition not yet available') from None
    if len(raw)>MAX_BYTES:
        raise ValueError('composition file invalid')
    envelope=json.loads(raw)
    if not isinstance(envelope,dict) or set(envelope)!={'value','signature'}:
        raise ValueError('composition envelope invalid')
    value=envelope['value']
    if (not isinstance(value,dict) or value.get('schema')!=PURPOSE
        or value.get('owner')!=owner_id or value.get('instance')!=instance
        or not isinstance(envelope['signature'],str)
        or not hmac.compare_digest(envelope['signature'],review_store.signature(value,purpose=PURPOSE))):
        raise ValueError('composition authentication failed')
    generation = value.get('generation')
    if not isinstance(generation, str) or str(uuid.UUID(generation)) != generation:
        raise ValueError('composition generation invalid')
    if value.get('outcome')=='FAILED':
        from sentinel.panel.observer_failure import Failure
        if set(value)!={'schema','owner','instance','outcome','diagnostic','generation'}:
            raise ValueError('composition failure shape invalid')
        raise Failed(Failure.model_validate(value['diagnostic']).model_dump(mode='json',by_alias=True))
    if (set(value)!={'schema','owner','instance','outcome','context','subjects','panel','valid_until','generation'}
            or value['outcome']!='PUBLISHED'):
        raise ValueError('composition shape invalid')
    panel=snapshots._validate_panel(value['panel'])
    expiry=datetime.fromisoformat(value['valid_until'])
    if (expiry.utcoffset()!=timedelta(0) or not panel.now<=now<expiry
        or expiry>stable_boundary(panel)):
        raise Pending('composition expired or clock reversed')
    return panel,value['context'],value['subjects'],expiry
