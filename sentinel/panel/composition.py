"""Authenticated, finite display composition between two owned subprocesses."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import uuid

from sentinel.panel import operational_schema as schema, operational_snapshot as snapshots, review_store

MAX_BYTES = 2*1024*1024
SECONDS = 30
PARKED_SECONDS = 60
PURPOSE = 'sentinel-operational-composition-v1'
HEAD_SCOPE = 'COMPOSITION'


class Pending(ValueError):
    pass


class Failed(ValueError):
    def __init__(self, diagnostic):
        self.diagnostic = diagnostic
        super().__init__('full operational composition unavailable')


@dataclass
class Attempt:
    """Native version of the committed input sampled by this publication."""

    version: tuple | None = None
    captured: bool = False
    authenticated: bool = False

    def capture(self, row):
        self.version = tuple(row[:4]) if row is not None else None
        self.captured = True
        self.authenticated = False

    def observe(self, conn):
        if not self.captured:
            self.capture(_head(conn))


def _head(conn, *, document=False):
    from sentinel.panel.operational_schema import RECEIPTS

    fields = 'subject_sha256,signature,xmin::text,ctid::text,observed_at,valid_until'
    if document:
        fields += ',envelope'
    return conn.execute(f'SELECT {fields} FROM {RECEIPTS} WHERE scope=%s', (HEAD_SCOPE,)).fetchone()


@dataclass(frozen=True)
class WakeSample:
    now: datetime
    inputs: tuple
    generation: tuple | None
    expires: datetime | None

    def unchanged(self, later, *, reserve):
        return (later is not None and self.generation is not None
                and self.now <= later.now
                and later.now + reserve < self.expires
                and self.generation == later.generation and self.inputs == later.inputs)


def wake_sample(connect, database_url, owner_id):
    """Cheap change hints from one native snapshot. The regular path proves all inputs."""
    import psycopg

    try:
        conn = connect(database_url)
        with conn.transaction(force_rollback=True):
            row = conn.execute(f"""
                WITH clock AS MATERIALIZED (SELECT clock_timestamp() AS now)
                SELECT clock.now, r.valid_until,
                       ARRAY[r.signature,r.xmin::text,r.ctid::text],
                       pg_postmaster_start_time(),
                       ARRAY(SELECT ROW(scope,incarnation,revision,xmin,ctid)::text
                             FROM {schema.REVISION} ORDER BY scope),
                       ARRAY(SELECT ROW(scope,signature,xmin,ctid)::text FROM {schema.RECEIPTS}
                             WHERE scope IN ('PAPER','SHADOW','DIAGNOSTIC:PAPER','DIAGNOSTIC:SHADOW')
                             ORDER BY scope),
                       (SELECT ROW(incarnation,epoch,xmin,ctid)::text
                        FROM sentinel_operational_ddl_epoch WHERE id=1),
                       (SELECT ROW(a.seq,a.tableoid,a.xmin,a.ctid)::text
                        FROM sentinel_broker_account_evidence a
                        ORDER BY a.observed_at DESC,a.seq DESC LIMIT 1),
                       ARRAY(SELECT (SELECT ROW(b.seq,b.tableoid,b.xmin,b.ctid)::text
                                    FROM sentinel_backup_evidence b
                                    WHERE b.kind=k.kind ORDER BY b.observed_at DESC,b.seq DESC LIMIT 1)
                             FROM (VALUES ('RUNTIME_CHAIN'),('BASE_BACKUP'),('RESTORE_DRILL')) k(kind)),
                       (SELECT ROW(active_identity,occurrence,xmin,ctid)::text
                        FROM sentinel_alert_health_cursor WHERE id=1)
                FROM clock JOIN {schema.OWNER} o ON o.id=1 AND o.owner_id=%s AND o.expires_at>clock.now
                LEFT JOIN {schema.RECEIPTS} r ON r.scope='COMPOSITION'
                WHERE current_schemas(true)=ARRAY['pg_catalog','public']::name[]
                  AND current_setting('session_replication_role')='origin'
                """, (owner_id,)).fetchone()
    except psycopg.Error:
        return None
    if row is None or len(row[4]) != 2 or row[6] is None:
        return None
    now, expires, generation, *inputs = row
    return WakeSample(now, tuple(inputs), tuple(generation) if expires is not None else None, expires)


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
    row = _head(conn)
    if not attempt.captured or attempt.version != (tuple(row[:4]) if row is not None else None):
        raise Pending('composition generation changed before publication')
    if row is None:
        return None
    if not attempt.authenticated:
        # A connection/read can fail before a document has been checked. Only
        # a verified current observation may supply the negative view's expiry.
        full = _head(conn, document=True)
        value = _authenticate(full)
        if value.get('owner') != owner_id:
            return None
        if value.get('instance') != instance:
            raise Pending('composition instance changed before publication')
    if not row[4] <= now < row[5]:
        raise Pending('composition generation expired before publication')
    return row[5]


def stable_boundary(panel, *, started_at=None, parked=False):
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
    boundary = snapshots.original_boundary(replace(panel, rows=rows),
        maximum_seconds=PARKED_SECONDS if parked else SECONDS)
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


def _write(database_url, owner_id, instance, value, *, plans=(), parked=False):
    from psycopg.types.json import Jsonb
    from sentinel.panel.operational_schema import RECEIPTS

    with _replacement_fence(database_url, owner_id) as (conn, owner_expiry, now):
        expiry = min(owner_expiry, now + timedelta(seconds=PARKED_SECONDS if parked else SECONDS))
        if value['outcome'] == 'PUBLISHED':
            expiry = min(expiry, datetime.fromisoformat(value['valid_until']))
        if expiry <= now:
            raise Pending('composition generation expired before replacement')
        value = dict(value, generation=str(uuid.uuid4()), observed_at=now.isoformat(),
                     expires_at=expiry.isoformat())
        raw = review_store.canonical(value)
        if len(raw) > MAX_BYTES:
            raise ValueError('composition exceeds bound')
        signature = review_store.signature_canonical(raw, purpose=PURPOSE)
        conn.execute(f'INSERT INTO {RECEIPTS} '
            '(scope,subject_sha256,observed_at,valid_until,envelope,signature) VALUES (%s,%s,%s,%s,%s,%s) '
            'ON CONFLICT (scope) DO UPDATE SET subject_sha256=EXCLUDED.subject_sha256,'
            'observed_at=EXCLUDED.observed_at,valid_until=EXCLUDED.valid_until,'
            'envelope=EXCLUDED.envelope,signature=EXCLUDED.signature',
            (HEAD_SCOPE, hashlib.sha256(raw).hexdigest(), now, expiry, Jsonb(value, dumps=lambda _: raw), signature))
        if plans:
            from sentinel.panel import saved_plan
            saved_plan.publish(conn, plans)
        conn.commit()
        return expiry, signature


def failure(database_url, owner_id, instance, exc):
    from sentinel.panel import observer_failure
    _write(database_url,owner_id,instance,dict(schema=PURPOSE,owner=owner_id,instance=instance,outcome='FAILED',
        diagnostic=observer_failure.classify(exc).model_dump(mode='json',by_alias=True)))


def collect(database_url, owner_id, state_dir, instance, *, shadow_observer=None, candidate_memo=None,
            coherent_display=False, connect=None, check_parked_inputs=None):
    from sentinel.panel import delivery, dispatch_start, projection_service as producer, readiness_handoff, saved_plan, segment_disclosure, sources
    started_at = datetime.now(timezone.utc)
    coordinates = {'connect': connect} if connect is not None else {}
    context,subjects,basis = producer._display_coordinates(database_url, **coordinates)
    with saved_plan.collecting() as plans:
        panel = sources.build_panel(state_dir=Path(state_dir), database_url=database_url,
            shadow_observer=shadow_observer, **({'coherent_display': True} if coherent_display else {}))
        panel = segment_disclosure.disclose(panel, database_url)
    panel = replace(panel, display_basis=basis)
    witness = readiness_handoff.compose_candidate(database_url, owner_id, panel,
        memo=candidate_memo if candidate_memo is not None else readiness_handoff.CandidateMemo())
    if witness is not None:
        panel = replace(panel, trial_details={**panel.trial_details, 'composition_candidate':witness})
    if producer._coordinates(database_url, **coordinates) != (context,subjects):
        raise producer.CollectionSuperseded('composition inputs changed')
    raw = snapshots._PANEL.dump_python(panel,mode='json',warnings='error')
    snapshots._validate_panel(raw)
    if delivery.opening_due_handoff(panel) or dispatch_start.recollect(panel, database_url=database_url):
        raise producer.CollectionSuperseded('scheduled opening handoff requires recollection')
    wait = coherent_display and scheduled_wait(panel)
    parked = wait and check_parked_inputs is not None and check_parked_inputs()
    boundary = stable_boundary(panel, started_at=started_at, parked=parked)
    if datetime.now(timezone.utc) >= boundary:
        raise producer.CollectionSuperseded('composition expired before completion')
    committed_until, signature = _write(database_url,owner_id,instance,dict(schema=PURPOSE,owner=owner_id,instance=instance,outcome='PUBLISHED',
        context=context,subjects=subjects,panel=raw,valid_until=boundary.isoformat()), plans=plans, parked=parked)
    return dict(outcome='PUBLISHED',valid_until=committed_until.isoformat(),
                **({'scheduled_wait': wait} if coherent_display else {}),
                **({'parked_signature': signature} if parked else {}))


def _authenticate(row):
    subject, signature, _, _, observed, expires, value = row
    if isinstance(value, dict) and value.get('schema') == 'sentinel-operational-composition-head-v1':
        raise Pending('awaiting first observation from this release')
    if not isinstance(value, dict) or value.get('schema') != PURPOSE:
        raise ValueError('composition schema invalid')
    raw = review_store.canonical(value)
    maximum = PARKED_SECONDS if value.get('outcome') == 'PUBLISHED' else SECONDS
    if (len(raw) > MAX_BYTES or not isinstance(signature, str)
            or subject != hashlib.sha256(raw).hexdigest()
            or not hmac.compare_digest(signature, review_store.signature_canonical(raw, purpose=PURPOSE))
            or value.get('observed_at') != observed.astimezone(timezone.utc).isoformat()
            or value.get('expires_at') != expires.astimezone(timezone.utc).isoformat()
            or not observed < expires <= observed + timedelta(seconds=maximum)):
        raise ValueError('composition authentication failed')
    generation = value.get('generation')
    if not isinstance(generation, str) or str(uuid.UUID(generation)) != generation:
        raise ValueError('composition generation invalid')
    return value


@dataclass
class ReadMemo:
    """One decoded, authenticated input in the sequential fast worker."""
    key: tuple | None = None
    result: tuple | None = None


def read(conn, owner_id, instance, *, now, attempt=None, memo=None):
    # A warm read only transfers native row metadata in the same transaction.
    # A replacement, signing-key change or new owner must decode a fresh input.
    warm = memo is not None and memo.key is not None
    row = _head(conn, document=not warm)
    if attempt is not None:
        attempt.capture(row)
    if row is None:
        raise Pending('composition not yet available')
    observed, expires = row[4:6]
    key = None
    if memo is not None:
        signer = review_store.signature_canonical(b'composition-reader', purpose=PURPOSE)
        key = (owner_id, instance, signer, *row[:6])
        if key == memo.key and memo.result is not None:
            if not observed <= now < memo.result[-1] or now < memo.result[0].now:
                raise Pending('composition expired or clock reversed')
            if attempt is not None:
                attempt.authenticated = True
            return deepcopy(memo.result)
    if warm:
        row = _head(conn, document=True)
        if row is None or tuple(row[:6]) != key[3:]:
            raise Pending('composition changed while reading')
    value = _authenticate(row)
    if value.get('owner') != owner_id or value.get('instance') != instance:
        raise Pending('composition owner changed')
    if not observed <= now < expires:
        raise Pending('composition expired or clock reversed')
    if attempt is not None:
        attempt.authenticated = True
    if value.get('outcome')=='FAILED':
        from sentinel.panel.observer_failure import Failure
        if set(value)!={'schema','owner','instance','outcome','diagnostic','generation','expires_at','observed_at'}:
            raise ValueError('composition failure shape invalid')
        raise Failed(Failure.model_validate(value['diagnostic']).model_dump(mode='json',by_alias=True))
    if (set(value)!={'schema','owner','instance','outcome','context','subjects','panel','valid_until','generation','expires_at','observed_at'}
            or value['outcome']!='PUBLISHED'):
        raise ValueError('composition shape invalid')
    panel=snapshots._validate_panel(value['panel'])
    expiry=datetime.fromisoformat(value['valid_until'])
    parked = expiry > panel.now+timedelta(seconds=SECONDS) and scheduled_wait(panel)
    if (expiry.utcoffset()!=timedelta(0) or not panel.now<=now<expiry
        or expiry>stable_boundary(panel, parked=parked)):
        raise Pending('composition expired or clock reversed')
    result = (panel, value['context'], value['subjects'], min(expiry, expires))
    if memo is not None:
        memo.key, memo.result = key, deepcopy(result)
    return result
