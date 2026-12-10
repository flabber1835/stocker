"""Bounded signed operational snapshots; never financial execution authority.

Connection-owning callers supply their existing read/publication transaction.
These helpers never commit, roll back, migrate, collect sources or start work.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import os
import re

from pydantic import TypeAdapter
from psycopg.types.json import Jsonb

from sentinel.panel import model, operational_schema as schema, read_projection
from sentinel.panel import review_store

SCHEMA = 'sentinel.operational-dashboard/1'
SCOPE = 'DASHBOARD'
PURPOSE = 'sentinel.operational-dashboard-snapshot/1'
MAX_BYTES = 256 * 1024
MAX_SECONDS = 30
_PANEL = TypeAdapter(model.Panel)
_FIELDS = frozenset({'schema', 'scope', 'context_sha256', 'subjects',
                     'generated_at', 'valid_until', 'panel'})
_FIELDS_WITH_STABLE_DISPLAY = _FIELDS | {'stable_display_until'}
_DIGEST = re.compile('[a-f0-9]{64}')


class SnapshotUnavailable(ValueError):
    """A controlled refusal code without source/driver/configuration contents."""


@dataclass(frozen=True)
class Snapshot:
    panel: model.Panel
    subjects: dict[str, str]
    context_sha256: str
    generated_at: datetime
    valid_until: datetime
    stable_display_until: datetime | None = None


def _require(value, code):
    if not value:
        raise SnapshotUnavailable(code)


def _utc(value):
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _subjects(value):
    return (isinstance(value, dict) and set(value) == {'SHADOW', 'PAPER'}
            and all(_digest(item) for item in value.values()))


def _canonical(value):
    try:
        encoded = review_store.canonical(value)
    except (ValueError, TypeError, OverflowError):
        raise SnapshotUnavailable('SNAPSHOT_ENCODING_INVALID') from None
    _require(len(encoded) <= MAX_BYTES, 'SNAPSHOT_SIZE_EXCEEDED')
    return encoded


def context(conn, database_url):
    """Bind physical incarnation, exact runtime/configuration and bound account."""
    row = conn.execute(f"""
        SELECT s.system_identifier::text,current_database(),pg_postmaster_start_time(),
               b.deployment_id,b.broker,b.broker_account_id,b.takeover_epoch,b.ownership_state,
               (SELECT ARRAY[owner_id::text] FROM {schema.OWNER} WHERE id=1)
        FROM pg_control_system() s LEFT JOIN sentinel_account_binding b ON b.id=1
        """).fetchone()
    _require(row is not None, 'SNAPSHOT_PHYSICAL_SCOPE_MISSING')
    environment = {key: os.environ.get(key, '') for key in sorted(read_projection.SUBJECT_ENV)}
    for key in ('ALPACA_BASE_URL', 'SENTINEL_PUBLIC_ORIGIN',
                'SENTINEL_WEB_PUSH_VAPID_PUBLIC_KEY'):
        environment[key] = os.environ.get(key, '')
    environment['SENTINEL_STATE_DIR'] = os.environ.get('SENTINEL_STATE_DIR', '/var/lib/sentinel')
    material = {'database': database_url, 'physical': [str(item) for item in row[:3]],
                'account': review_store.scope_from_binding(row[3:8]), 'environment': environment,
                'producer': row[8]}
    return hashlib.sha256(review_store.canonical(material)).hexdigest()


def subjects(conn, database_url, *, facts=None):
    """Bind native subjects and exact financial receipt versions independently.

    A newly negative receipt can replace a positive one for an unchanged native
    subject. Receipt signature and physical row version must invalidate that old
    display too; these tokens are invalidation hints, never financial authority.
    """
    from sentinel.panel import display_dependencies

    read_projection._require_display_schema(conn)
    facts = read_projection._subject_facts(conn) if facts is None else facts
    result = {}
    for scope in ('SHADOW', 'PAPER'):
        native = read_projection._subject(conn, database_url, scope, facts=facts)
        receipt = conn.execute(f'SELECT signature,xmin::text,ctid::text FROM {schema.RECEIPTS} '
                               'WHERE scope=%s', (scope,)).fetchone()
        lease, parked = display_dependencies.automation_progress(conn) if scope == 'PAPER' else (None, None)
        result[scope] = display_dependencies.dashboard_subject(scope, native, receipt, lease, parked=parked)
    return result


def source_boundaries(row, *, at):
    """Keep independently relevant clocks without renewing any source fact."""
    from sentinel.panel.presentation import _row_boundary
    stamps = [_row_boundary(row), row.paper_plan.execute_at if row.paper_plan is not None else None]
    if row.recovery is not None:
        stamps.append(_row_boundary(replace(row, recovery=None)))
    if (row.required_current and row.status in {model.OK, model.WARN}
            and row.recovery is not None and row.recovery.active(at)):
        stamps.append(row.recovery.deadline)
    return tuple(stamp for stamp in stamps if stamp is not None)


def original_boundary(panel, *, maximum_seconds=MAX_SECONDS):
    """Bound collection without renewing any underlying evidence deadline.

    An already expired row remains an observed negative fact. A future boundary
    can change its effective verdict and must end this snapshot first.
    """
    from sentinel.panel.presentation import dashboard_health
    bounds = [panel.now + timedelta(seconds=maximum_seconds)]
    for row in panel.rows:
        bounds.extend(stamp for stamp in source_boundaries(row, at=panel.now) if stamp > panel.now)
    health_boundary = dashboard_health(panel).get('valid_until')
    if health_boundary is not None:
        boundary = datetime.fromisoformat(health_boundary)
        if boundary > panel.now:
            bounds.append(boundary)
    return min(bounds).astimezone(timezone.utc)


def _validate_panel(raw):
    producer_fields = {item.name for item in fields(model.Panel)} - {'activation_fee_wait', 'close_tick_refresh_until'}
    _require(isinstance(raw, dict) and set(raw) - {'activation_fee_wait', 'close_tick_refresh_until'} == producer_fields,
             'SNAPSHOT_PANEL_SHAPE_INVALID')
    rows = raw.get('rows')
    _require(isinstance(rows, list) and len(rows) <= 128, 'SNAPSHOT_ROWS_INVALID')
    errors = raw.get('source_errors')
    owned = raw.get('financial_source_errors')
    _require(isinstance(errors, list) and all(isinstance(error, str) for error in errors)
             and isinstance(owned, dict) and set(owned) <= {'SHADOW', 'PAPER', 'GLOBAL'}
             and all(isinstance(value, list) and all(isinstance(error, str) for error in value)
                     for value in owned.values()), 'SNAPSHOT_SOURCE_ERRORS_INVALID')
    remaining = list(errors)
    for values in owned.values():
        for error in values:
            _require(error in remaining, 'SNAPSHOT_SOURCE_ERRORS_INVALID')
            remaining.remove(error)
    _require(type(raw.get('local_paper_mode')) is bool, 'SNAPSHOT_PANEL_FLAGS_INVALID')
    _require(raw.get('observation_current') is True
             and raw.get('observation_changed_scopes') == []
             and raw.get('observation_revalidated_keys') == []
             and raw.get('observation_valid_until') is None
             and raw.get('observation_retained') is False
             and raw.get('observation_generated_at') is None
             and raw.get('observation_display_current') is None
             and raw.get('observation_display_keys') == []
             and raw.get('close_tick_refresh_until') is None
             and raw.get('activation_fee_wait') is None,
             'SNAPSHOT_CONSUMER_STATE_REFUSED')
    expected = {item.name for item in fields(model.Row)}
    _require(all(isinstance(row, dict) and set(row) == expected for row in rows),
             'SNAPSHOT_ROW_SHAPE_INVALID')
    _require(len({row.get('key') for row in rows if isinstance(row.get('key'), str)}) == len(rows),
             'SNAPSHOT_ROW_KEYS_INVALID')
    for row in rows:
        _require(all(isinstance(row.get(key), str) for key in ('key', 'label', 'value', 'detail'))
                 and 0 < len(row['key']) <= 100 and isinstance(row.get('status'), str)
                 and row['status'] in {
                     model.OK, model.WARN, model.FAIL, model.UNKNOWN, model.PENDING}
                 and type(row.get('required_current')) is bool, 'SNAPSHOT_ROW_INVALID')
        recovery = row.get('recovery')
        if recovery is not None:
            _require(isinstance(recovery, dict)
                     and set(recovery) == {item.name for item in fields(model.RecoveryEvidence)}
                     and type(recovery.get('automatic')) is bool
                     and type(recovery.get('operator_required')) is bool
                     and all(recovery.get(key) is None or type(recovery[key]) is int
                             for key in ('attempt', 'maximum_attempts')),
                     'SNAPSHOT_RECOVERY_INVALID')
    try:
        panel = _PANEL.validate_json(json.dumps(raw, allow_nan=False))
        from sentinel.panel.display_dependencies import validate_basis
        validate_basis(panel.display_basis)
    except (ValueError, TypeError, OverflowError):
        raise SnapshotUnavailable('SNAPSHOT_PANEL_INVALID') from None
    _require(_utc(panel.now), 'SNAPSHOT_PANEL_CLOCK_INVALID')
    for row in panel.rows:
        for field in ('as_of', 'valid_until'):
            clock = getattr(row, field)
            if clock is not None and not _utc(clock):
                # Closed identifiers only; neither row payloads nor clock values
                # (nor arbitrary producer text) enter this diagnostic.
                known = {'feed', 'ingest', 'shadow_verification', 'paper_reconciliation',
                    'book', 'exposure', 'terminals', 'shadow_nav', 'shadow_return',
                    'broker', 'alpaca_account', 'paper_plan', 'trading_run',
                    'completed_trading_run', 'shadow_worker', 'backup_restore'}
                logging.getLogger(__name__).warning('snapshot row clock refused key=%s field=%s kind=%s',
                    row.key if row.key in known else 'OTHER', field,
                    'NAIVE' if clock.utcoffset() is None else 'NON_UTC')
        _require(all(value is None or _utc(value) for value in (row.as_of, row.valid_until)),
                 'SNAPSHOT_ROW_CLOCK_INVALID')
        _require(row.freshness is None or row.freshness >= timedelta(0),
                 'SNAPSHOT_ROW_FRESHNESS_INVALID')
        if row.recovery is not None:
            _require(all(value is None or _utc(value) for value in (
                row.recovery.next_attempt_at, row.recovery.deadline)), 'SNAPSHOT_RECOVERY_CLOCK_INVALID')
        # Reuse the financial wire guard for its special alignment invariants.
        if row.paper_alignment is not None:
            from sentinel.panel.observer_codec import row_from_observation
            from dataclasses import asdict
            try:
                row_from_observation(asdict(row))
            except (ValueError, TypeError, OverflowError):
                raise SnapshotUnavailable('SNAPSHOT_ALIGNMENT_INVALID') from None
    return panel


def _recorded_panel(panel):
    from sentinel.panel.postclose_feed_wait import project_panel
    native = panel.display_basis.get('native', {})
    return project_panel(panel, now=panel.now, subject=native.get('SHADOW'))


def _recorded_boundary(panel):
    return original_boundary(_recorded_panel(panel))


def stable_display_boundary(panel):
    """The original display deadline with independently sampled leadership removed."""
    recorded = _recorded_panel(panel)
    return original_boundary(replace(recorded, rows=[row for row in recorded.rows
                                                     if row.key != 'automation_leader']))


def _require_stable_display(panel, expiry, stable):
    from sentinel.panel.scheduler_display import scheduler_deadline
    _require(_utc(stable) and expiry == scheduler_deadline(panel.display_basis)
             and expiry < stable <= stable_display_boundary(panel), 'SNAPSHOT_STABLE_DISPLAY_INVALID')


def _envelope(panel, *, context_sha256, subjects, valid_until, stable_display_until):
    _require(_digest(context_sha256) and _subjects(subjects), 'SNAPSHOT_SCOPE_INVALID')
    _require(_utc(panel.now), 'SNAPSHOT_PANEL_CLOCK_INVALID')
    try:
        raw = _PANEL.dump_python(panel, mode='json', warnings='error',
                                 exclude={'activation_fee_wait', 'close_tick_refresh_until'})
    except (ValueError, TypeError, OverflowError):
        raise SnapshotUnavailable('SNAPSHOT_PANEL_INVALID') from None
    panel = _validate_panel(raw)
    if panel.display_basis:
        from sentinel.panel import display_dependencies
        _require(display_dependencies.combined_subjects(panel.display_basis) == subjects,
                 'SNAPSHOT_DISPLAY_BASIS_CHANGED')
    boundary = _recorded_boundary(panel)
    expiry = valid_until if valid_until is not None else boundary
    _require(_utc(expiry) and panel.now < expiry <= boundary, 'SNAPSHOT_EXPIRY_INVALID')
    value = dict(schema=SCHEMA, scope=SCOPE, context_sha256=context_sha256,
                 subjects=dict(subjects), generated_at=panel.now.isoformat(),
                 valid_until=expiry.isoformat(), panel=raw)
    if stable_display_until is not None:
        _require_stable_display(panel, expiry, stable_display_until)
        value['stable_display_until'] = stable_display_until.isoformat()
    return value, expiry


def encode(panel, *, context_sha256, subjects, valid_until=None, stable_display_until=None):
    value, _ = _envelope(panel, context_sha256=context_sha256, subjects=subjects,
                         valid_until=valid_until, stable_display_until=stable_display_until)
    encoded = _canonical(value)
    return value, review_store.signature_canonical(encoded, purpose=PURPOSE)


def _prepare_owned(panel, *, context_sha256, subjects, valid_until, stable_display_until):
    """Prepare the local producer's snapshot and defer signing until it needs a write."""
    value, expiry = _envelope(panel, context_sha256=context_sha256, subjects=subjects,
                              valid_until=valid_until, stable_display_until=stable_display_until)
    generated = panel.now

    def publish(conn, *, owner_id, now):
        _require(_utc(now) and generated <= now < expiry
                 and timedelta(0) < expiry-generated <= timedelta(seconds=MAX_SECONDS),
                 'SNAPSHOT_EXPIRED_OR_CLOCK_INVALID')
        encoded = _canonical(value)
        signed = review_store.signature_canonical(encoded, purpose=PURPOSE)
        _write_owned(conn, owner_id=owner_id, context_sha256=context_sha256,
                     generated=generated, expiry=expiry, body=Jsonb(encoded, dumps=lambda raw: raw),
                     signature=signed)

    return value, expiry, publish


def decode(value, signature, *, context_sha256, now):
    encoded = _canonical(value)
    _require(isinstance(value, dict) and set(value) in (_FIELDS, _FIELDS_WITH_STABLE_DISPLAY)
             and value['schema'] == SCHEMA and value['scope'] == SCOPE
             and _digest(context_sha256) and value['context_sha256'] == context_sha256
             and _subjects(value['subjects']), 'SNAPSHOT_SCOPE_INVALID')
    _require(_digest(signature) and hmac.compare_digest(signature,
        review_store.signature_canonical(encoded, purpose=PURPOSE)), 'SNAPSHOT_AUTHENTICATION_FAILED')
    try:
        generated = datetime.fromisoformat(value['generated_at'])
        expiry = datetime.fromisoformat(value['valid_until'])
    except (ValueError, TypeError):
        raise SnapshotUnavailable('SNAPSHOT_CLOCK_INVALID') from None
    _require(all(_utc(item) for item in (now, generated, expiry))
             and generated <= now < expiry
             and timedelta(0) < expiry-generated <= timedelta(seconds=MAX_SECONDS),
             'SNAPSHOT_EXPIRED_OR_CLOCK_INVALID')
    panel = _validate_panel(value['panel'])
    if panel.display_basis:
        from sentinel.panel import display_dependencies
        _require(display_dependencies.combined_subjects(panel.display_basis) == value['subjects'],
                 'SNAPSHOT_DISPLAY_BASIS_CHANGED')
    _require(panel.now == generated and expiry <= _recorded_boundary(panel),
             'SNAPSHOT_ORIGINAL_BOUNDARY_CHANGED')
    stable = None
    if 'stable_display_until' in value:
        try:
            stable = datetime.fromisoformat(value['stable_display_until'])
        except (ValueError, TypeError):
            raise SnapshotUnavailable('SNAPSHOT_STABLE_DISPLAY_INVALID') from None
        _require_stable_display(panel, expiry, stable)
    return Snapshot(panel, dict(value['subjects']), context_sha256, generated, expiry, stable)


def decode_display(value, signature, *, context_sha256, now):
    """Authenticate once; retain display facts only inside their original window."""
    try:
        generated = datetime.fromisoformat(value['generated_at'])
    except (KeyError, TypeError, ValueError):
        raise SnapshotUnavailable('SNAPSHOT_CLOCK_INVALID') from None
    snapshot = decode(value, signature, context_sha256=context_sha256, now=generated)
    _require(_utc(now) and snapshot.generated_at <= now
             < snapshot.generated_at + timedelta(seconds=MAX_SECONDS),
             'SNAPSHOT_DISPLAY_WINDOW_EXHAUSTED')
    return snapshot


def read_owned(conn, *, context_sha256, now, lock=False, display=False):
    """Read only, without changing the caller's transaction or any evidence."""
    row = conn.execute(f'SELECT subject_sha256,observed_at,valid_until,envelope,signature '
        f'FROM {schema.RECEIPTS} WHERE scope=%s'+(' FOR SHARE' if lock else ''), (SCOPE,)).fetchone()
    _require(row is not None, 'SNAPSHOT_MISSING')
    value, signed = row[3], row[4]
    _require(isinstance(value, dict) and row[0] == context_sha256
             and _utc(row[1]) and _utc(row[2])
             and row[1].isoformat() == value.get('generated_at')
             and row[2].isoformat() == value.get('valid_until'), 'SNAPSHOT_METADATA_CHANGED')
    decoder = decode_display if display else decode
    return decoder(value, signed, context_sha256=context_sha256, now=now)


def publish_owned(conn, *, owner_id, value, signature, context_sha256, subjects, now):
    """Fence and publish in the caller's transaction, never commit either half."""
    current = decode(value, signature, context_sha256=context_sha256, now=now)
    _require(_subjects(subjects) and current.subjects == subjects, 'SNAPSHOT_SUBJECT_CHANGED')
    _write_owned(conn, owner_id=owner_id, context_sha256=context_sha256,
                 generated=current.generated_at, expiry=current.valid_until, body=Jsonb(value),
                 signature=signature)


def _write_owned(conn, *, owner_id, context_sha256, generated, expiry, body, signature):
    owner = conn.execute(f'SELECT owner_id FROM {schema.OWNER} WHERE id=1 AND owner_id=%s '
        'AND expires_at>clock_timestamp() FOR UPDATE', (owner_id,)).fetchone()
    _require(owner is not None, 'SNAPSHOT_OWNER_LOST')
    conn.execute(f'INSERT INTO {schema.RECEIPTS} '
        '(scope,subject_sha256,observed_at,valid_until,envelope,signature) VALUES (%s,%s,%s,%s,%s,%s) '
        'ON CONFLICT (scope) DO UPDATE SET subject_sha256=EXCLUDED.subject_sha256,'
        'observed_at=EXCLUDED.observed_at,valid_until=EXCLUDED.valid_until,'
        'envelope=EXCLUDED.envelope,signature=EXCLUDED.signature '
        f'WHERE ({schema.RECEIPTS}.subject_sha256,{schema.RECEIPTS}.observed_at,'
        f'{schema.RECEIPTS}.valid_until,{schema.RECEIPTS}.envelope,{schema.RECEIPTS}.signature) '
        'IS DISTINCT FROM (EXCLUDED.subject_sha256,EXCLUDED.observed_at,'
        'EXCLUDED.valid_until,EXCLUDED.envelope,EXCLUDED.signature)',
        (SCOPE, context_sha256, generated, expiry, body, signature))
