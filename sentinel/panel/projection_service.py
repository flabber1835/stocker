"""Finite operational publication inside the existing verifier role.

The child collects broker-free facts and commits review plus snapshot together.
The parent retains the sole verifier session lock and its original owner clock.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import os
import json
import math
from pathlib import Path
from threading import Event, Thread
import time
import uuid

from sentinel import supervisor_io
from sentinel.panel import operational_schema as schema, projection_worker
from sentinel.panel.verification_health import OPERATIONAL_HEARTBEAT

DEADLINE_SECONDS = 20
FAST_DEADLINE_SECONDS = 5
POLL_SECONDS = 5
SUPERSEDED_RETRY_SECONDS = 1
MIN_REFRESH_SECONDS = .25
MAX_REFRESH_SECONDS = 30
REFRESH_MARGIN_SECONDS = 2
WAITING_COMPOSITION_LEAD_SECONDS = 7
WAITING_COMPOSITION_SAMPLE_SECONDS = 4
PARKED_CHANGE_SECONDS = 8
HEARTBEAT = OPERATIONAL_HEARTBEAT
_COLLECTION_STAGE = ContextVar('operational_collection_stage', default='NOT_STARTED')
_READ_STAGES = frozenset({'COORDINATES','COLLECT','CONNECT','OWNER','INPUT_FENCE','FINAL_CONTEXT','LIVENESS','HANDOFF'})


class CollectionSuperseded(ValueError):
    pass


def _stage(name):
    _COLLECTION_STAGE.set(name)
    projection_worker.mark_stage(name)


def refresh_delay(expiry, *, now, elapsed):
    """Reserve the original call ceiling, not an optimistic previous runtime."""
    remaining = (expiry-now).total_seconds()
    if remaining <= 0 or not math.isfinite(elapsed) or elapsed < 0:
        raise TimeoutError('operational publication has no remaining delivery budget')
    budget = max(FAST_DEADLINE_SECONDS, elapsed)
    return max(MIN_REFRESH_SECONDS, min(MAX_REFRESH_SECONDS, remaining-budget-REFRESH_MARGIN_SECONDS))


def composition_delay(expiry, *, now, elapsed, scheduled_wait=False):
    """A quiet timer may start later without changing the collection deadline."""
    lead = DEADLINE_SECONDS
    if scheduled_wait is True and 0 <= elapsed <= WAITING_COMPOSITION_SAMPLE_SECONDS:
        lead = WAITING_COMPOSITION_LEAD_SECONDS
    return max(1, min(MAX_REFRESH_SECONDS,
        (expiry-now).total_seconds()-lead-REFRESH_MARGIN_SECONDS))


def _report_parent_deadline(publisher, error, expiry):
    from sentinel.panel.projection_worker import WorkerDeadline
    if not isinstance(error, WorkerDeadline):
        return False
    try:
        value = dict(schema='sentinel.projection-deadline/1', publisher=publisher,
                     stage=error.stage, collection_stage=error.collection_stage, budget_seconds=error.budget_seconds,
                     deadline_monotonic=error.deadline_monotonic,
                     elapsed_seconds=(error.elapsed_seconds if math.isfinite(error.elapsed_seconds)
                                      and error.elapsed_seconds >= 0 else None),
                     checked_at=(error.checked_at.isoformat() if error.checked_at is not None else None),
                     original_valid_until=(expiry.isoformat() if expiry is not None else None),
                     reap_outcome=error.reap_outcome)
        message = 'SENTINEL_PROJECTION_DEADLINE=' + json.dumps(
            value, sort_keys=True, separators=(',', ':'), allow_nan=False)
        supervisor_io._pipe_report(message)
    except Exception:
        pass  # Diagnostic delivery has no effect on ownership or retry.
    return True


def _coordinates(database_url, *, connect=None):
    return _coordinate_read(database_url, connect=connect)[:2]


def _display_coordinates(database_url, *, connect=None):
    return _coordinate_read(database_url, display=True, connect=connect)


def _coordinate_read(database_url, *, display=False, connect=None):
    from sentinel.feed import store

    if connect is None:
        with closing(store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)) as conn:
            return _read_coordinates(conn, database_url, display)
    conn = connect(database_url, fresh=not display)
    try:
        return _read_coordinates(conn, database_url, display)
    except Exception:
        if not display or not (conn.closed or conn.broken):
            raise
        # An idle backend may have disconnected since the preceding build.
        return _read_coordinates(connect(database_url, fresh=True), database_url, display)


def _read_coordinates(conn, database_url, display):
    from sentinel.panel import catalog_proof, operational_snapshot as snapshots, read_projection, display_dependencies
    try:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        with catalog_proof.read_frame(conn):
            context = snapshots.context(conn, database_url)
            facts = read_projection._subject_facts(conn)
            if display:
                basis = display_dependencies.capture(conn, database_url, facts=facts)
                return context, display_dependencies.combined_subjects(basis), basis
            return context, snapshots.subjects(conn, database_url, facts=facts)
    finally:
        try:
            conn.rollback()
        except BaseException:
            conn.close()
            raise


def _lock_owner(conn, owner_id):
    from sentinel.panel.operational_snapshot import SnapshotUnavailable

    owner = conn.execute(f'SELECT expires_at FROM {schema.OWNER} '
        'WHERE id=1 AND owner_id=%s AND expires_at>clock_timestamp() FOR UPDATE',
        (owner_id,)).fetchone()
    if owner is None:
        raise SnapshotUnavailable('operational projection owner changed')
    return owner[0]


def _input_scopes(include_attempts):
    return ['SHADOW', 'PAPER', *(['DIAGNOSTIC:SHADOW', 'DIAGNOSTIC:PAPER'] if include_attempts else [])]


def lock_inputs(conn, *, include_attempts=False):
    """Short publication/ACK boundary; never lock plans, commands or authority."""
    conn.execute("SET LOCAL lock_timeout='1000ms'")
    conn.execute(f'SELECT scope FROM {schema.REVISION} '
                 "WHERE scope IN ('SHADOW','PAPER') ORDER BY scope FOR KEY SHARE").fetchall()
    conn.execute(f'SELECT scope FROM {schema.RECEIPTS} '
                 'WHERE scope=ANY(%s) ORDER BY scope FOR SHARE', (_input_scopes(include_attempts),)).fetchall()


def _receipt_versions(conn, *, include_attempts):
    return conn.execute(f'SELECT scope,signature,xmin::text,ctid::text FROM {schema.RECEIPTS} '
        'WHERE scope=ANY(%s) ORDER BY scope', (_input_scopes(include_attempts),)).fetchall()


def _publication_fence(conn, database_url, owner_id, *, context, subjects,
                       receipt_versions, include_attempts):
    """Start the short write snapshot after collection; retain exact input versions."""
    from sentinel.panel import display_dependencies, operational_snapshot as snapshots, read_projection

    conn.rollback()
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
    conn.execute("SET LOCAL lock_timeout='1000ms'")
    _stage('OWNER')
    # Wait for owner and receipt writers before taking the first snapshot.
    # Scope the input locks to rows so native revision updates can proceed.
    conn.execute(f'LOCK TABLE {schema.OWNER} IN EXCLUSIVE MODE')
    try:
        expiry = _lock_owner(conn, owner_id)
    except snapshots.SnapshotUnavailable as exc:
        raise CollectionSuperseded('operational projection owner changed before publication') from exc
    _stage('INPUT_FENCE')
    lock_inputs(conn, include_attempts=include_attempts)
    _stage('FINAL_CONTEXT')
    facts = read_projection._subject_facts(conn)
    basis = display_dependencies.capture(conn, database_url, facts=facts)
    if (snapshots.context(conn, database_url) != context
            or display_dependencies.combined_subjects(basis) != subjects
            or _receipt_versions(conn, include_attempts=include_attempts) != receipt_versions):
        raise CollectionSuperseded('operational projection inputs changed before publication')
    conn.execute(f'SELECT scope FROM {schema.RECEIPTS} '
                 "WHERE scope='DASHBOARD' FOR UPDATE").fetchall()
    return expiry


def _with_activation_fee_wait(conn, panel, *, now, state_dir=None):
    from sentinel import activation_fee_wait
    from sentinel.panel.model import ActivationFeeWaitDisplay

    if not panel.local_paper_mode:
        return panel
    wait = activation_fee_wait.read_owned(conn, now=now, state_dir=state_dir)
    return replace(panel, activation_fee_wait=(ActivationFeeWaitDisplay(
        wait.decision_session, wait.observed_at, wait.valid_until,
        getattr(wait, 'reason', 'FEE_POSTING_PENDING')) if wait is not None else None))


def _replace_financial_source_errors(panel, refreshed):
    """Replace signed receipt-owned errors without losing another source's text."""
    unrelated = list(panel.source_errors)
    for values in panel.financial_source_errors.values():
        for error in values:
            unrelated.remove(error)
    # A whole-read error is retired only when the full resample explicitly
    # reports GLOBAL=[]; a failed full resample retains the prior error.
    owned = {scope: list(values) for scope, values in panel.financial_source_errors.items()}
    for scope, values in refreshed.items():
        if scope == 'GLOBAL' and not values:
            owned.pop('GLOBAL', None)
        else:
            owned[scope] = list(values)
    return replace(panel, financial_source_errors=owned,
        source_errors=[*unrelated, *(error for values in owned.values() for error in values)])


def _financial_receipt_overlay(conn, database_url, panel, *, now, changed, facts, basis):
    """Read changed scopes, or all scopes when a prior whole-read failed."""
    from psycopg.errors import SerializationFailure

    from sentinel.panel import read_projection

    if panel.row('financial_activation') is not None:
        # This composition has no selected financial observer. Its control and
        # account evidence still follow the ordinary native refresh paths.
        return {}, {}
    if not basis:
        return _read_financial_scopes(conn, database_url, panel, now=now, changed=changed,
                                     frame=None, facts=facts)
    with read_projection.owned_frame(conn, database_url, facts=facts, basis=basis) as frame:
        return _read_financial_scopes(conn, database_url, panel, now=now, changed=changed, frame=frame)


def _read_financial_scopes(conn, database_url, panel, *, now, changed, frame, facts=None):
    from psycopg.errors import SerializationFailure
    from sentinel.panel import read_projection

    arguments = dict(now=now, frame=frame, with_error_scopes=True)
    if frame is None:
        arguments['facts'] = facts
    if 'GLOBAL' in panel.financial_source_errors:
        include_paper = panel.row('paper_reconciliation') is not None
        conn.execute('SAVEPOINT financial_global_refresh')
        try:
            rows, _, _, _, scoped = read_projection.read_owned(
                conn, database_url, include_paper=include_paper, **arguments)
        except SerializationFailure:
            raise
        except Exception:
            conn.execute('ROLLBACK TO SAVEPOINT financial_global_refresh')
        else:
            conn.execute('RELEASE SAVEPOINT financial_global_refresh')
            return {row.key: row for row in rows}, {**scoped, 'GLOBAL': []}
        conn.execute('RELEASE SAVEPOINT financial_global_refresh')
    replacements, scoped = {}, {}
    for scope in changed:
        rows, _, _, _, errors = read_projection.read_owned(
            conn, database_url, only_scope=scope, **arguments)
        replacements.update((row.key, row) for row in rows)
        scoped.update(errors)
    return replacements, scoped


@dataclass(frozen=True)
class PriorPublication:
    material: tuple
    version: tuple
    expires: datetime


def _publication_material(envelope):
    panel = envelope['panel']
    review = panel['operator_review']
    body = {key: value for key, value in panel.items() if key not in {'now', 'operator_review'}}
    details = body['trial_details']
    diagnostic = details.get('readiness_handoff_diagnostic') or {}
    if not details.get('readiness_handoff') and diagnostic.get('stage') == 'CHECK':
        body['trial_details'] = {**details, 'readiness_handoff_diagnostic': {
            key: value for key, value in diagnostic.items() if key != 'observed_at'}}
    return (envelope['context_sha256'], envelope['subjects'],
            body,
            {key: value for key, value in review.items() if key not in {'observed_at', 'token'}})


def _dashboard_version(conn):
    return conn.execute(f'SELECT signature,xmin::text,ctid::text FROM {schema.RECEIPTS} '
                        "WHERE scope='DASHBOARD'").fetchone()


def _retain_publication(conn, previous, material, *, now, expiry):
    # Keep the independent next retry budget and every inherited clock.
    return (previous is not None and previous.version is not None and previous.material == material
            and now + timedelta(seconds=FAST_DEADLINE_SECONDS+REFRESH_MARGIN_SECONDS) < previous.expires <= expiry
            and _dashboard_version(conn) == previous.version)


def publish_once(database_url, owner_id, state_dir, instance, prior_failed=False,
                 *, shadow_observer=None, composition_attempt=None, connect=None, publication=None):
    from sentinel.feed import store
    from sentinel.panel import attempt_store, composition, operational_snapshot as snapshots, review, sources
    from sentinel.panel import (
        catalog_proof, delivery, display_dependencies, postclose_feed_wait, read_projection,
        scheduler_display,
    )

    _stage('COORDINATES')
    worker_row = None
    attempt = composition_attempt if composition_attempt is not None else composition.Attempt()
    recorder = review.Recorder(component='verifier', instance=instance)
    if prior_failed:
        recorder.read_failed()
    _stage('CONNECT')
    conn = (store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)
            if connect is None else connect(database_url))
    try:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        panel,context,subjects,stable_expiry = composition.read(conn, owner_id, instance,
            now=review.store.database_now(conn), attempt=attempt,
            memo=getattr(publication, 'composition_memo', None))
        if panel.row('shadow_worker') is not None:
            conn.rollback()
            _stage('WORKER_OBSERVATION')
            worker_row=sources._shadow_worker_row(state_dir,database_url,observer=shadow_observer)
            conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        conn.execute("SET LOCAL lock_timeout='1000ms'")
        _stage('OWNER')
        owner = conn.execute(f'SELECT owner_id,expires_at FROM {schema.OWNER} '
            'WHERE id=1 AND owner_id=%s AND expires_at>clock_timestamp()',
            (owner_id,)).fetchone()
        if owner is None:
            raise snapshots.SnapshotUnavailable('operational projection owner changed')
        _stage('FINAL_CONTEXT')
        with catalog_proof.read_frame(conn):
            facts = read_projection._subject_facts(conn)
            current_basis = display_dependencies.capture(conn, database_url, facts=facts)
            current_subjects = display_dependencies.combined_subjects(current_basis)
            if snapshots.context(conn, database_url) != context:
                raise CollectionSuperseded('operational projection inputs changed')
        changed = tuple(scope for scope in ('SHADOW','PAPER')
                        if current_subjects[scope] != subjects[scope])
        composed = panel
        handoff = None
        if changed == ('PAPER',):
            handoff = scheduler_display.refresh(conn, panel, current_basis,
                now=review.store.database_now(conn))
        if handoff is not None:
            if set(delivery.display_keys(panel)) != {row.key for row in panel.rows}:
                raise CollectionSuperseded('composition has unproved display dependencies')
            panel, scheduler_expiry = handoff
        elif changed:
            now = review.store.database_now(conn)
            if not display_dependencies.native_reuse(
                    conn, database_url, panel.display_basis, current_basis, facts=facts, now=now):
                raise CollectionSuperseded('operational projection inputs changed')
            if set(delivery.display_keys(panel)) != {row.key for row in panel.rows}:
                raise CollectionSuperseded('composition has unproved display dependencies')
            replacements, errors = _financial_receipt_overlay(
                conn, database_url, panel, now=now, changed=changed, facts=facts,
                basis=current_basis)
            panel = _replace_financial_source_errors(
                display_dependencies.overlay(panel, replacements), errors)
        if panel.display_basis.get('account_anchor') != current_basis.get('account_anchor'):
            now = review.store.database_now(conn)
            account = display_dependencies.recorded_account_row(conn, panel, now=now, retain_posting=True)
            if account is not None:
                panel = display_dependencies.overlay(panel, {account.key:account})
            elif 'PAPER' in changed:
                raise CollectionSuperseded('changed account requires full composition')
        subjects = current_subjects
        panel = replace(panel, display_basis=current_basis)
        # Full automation composition can outlive a 12-second leader lease.
        # Sample its bounded native liveness facts without
        # repeating full alert and cycle-history composition.
        _stage('LIVENESS')
        if handoff is None:
            panel = replace(panel, rows=sources._late_automation_rows(conn, panel.rows))
        authority = next((row for row in panel.rows if row.key == 'authority'), None)
        if authority is not None:
            current = sources._late_authority_display(conn, authority,
                now=review.store.database_now(conn))
            panel = display_dependencies.overlay(panel, {current.key: current})
        panel=replace(panel,rows=composition.native_services(conn,panel.rows,worker=worker_row))
        _stage('HANDOFF')
        now = review.store.database_now(conn)
        if now >= stable_expiry:
            raise CollectionSuperseded('composition expired before publication')
        receipt_versions = _receipt_versions(conn, include_attempts=True)
        diagnostics = attempt_store.read_pair_owned(conn, now=now)
        details = dict(panel.trial_details)
        prepared = details.pop('composition_candidate', None)
        panel = replace(panel, now=now, trial_details={**details,
            'verification_attempts': {key: value for key, value in diagnostics.items() if value is not None}})
        from sentinel.panel import readiness_handoff
        handoff_diagnostic = {}
        progress = readiness_handoff.capture(conn, panel, subject=current_basis['native']['SHADOW'],
            owner_expiry=owner[1], now=now, prepared_candidate=prepared, diagnostic=handoff_diagnostic)
        panel = replace(panel, trial_details={**panel.trial_details, 'readiness_handoff': progress,
            'readiness_handoff_diagnostic': handoff_diagnostic})
        # Fresh receipt/native overlays enter after build_panel's producer
        # boundary. Apply the same known-instant contract to this final handoff.
        panel = replace(panel, rows=[sources._utc_row(row) for row in panel.rows])
        view = postclose_feed_wait.project_panel(panel, now=now, subject=current_basis['native']['SHADOW'])
        from sentinel.panel import dispatch_start
        if delivery.opening_due_handoff(view) or dispatch_start.recollect(view, conn=conn):
            raise CollectionSuperseded('scheduled opening handoff requires recollection')
        view = _with_activation_fee_wait(conn, view, now=now, state_dir=state_dir)
        # Collection remains coherent without holding a renewable owner row.
        # The fresh, equally coherent write snapshot locks ownership first and
        # accepts the candidate only for the exact captured input versions.
        fenced_expiry = _publication_fence(conn, database_url, owner_id,
            context=context, subjects=subjects, receipt_versions=receipt_versions,
            include_attempts=True)
        now = review.store.database_now(conn)
        generation_expiry = composition.require_current_generation(conn, owner_id, instance, attempt, now=now)
        stable_expiry = min(stable_expiry, generation_expiry)
        if now >= stable_expiry:
            raise CollectionSuperseded('composition expired before publication')
        if handoff is not None:
            current_handoff = scheduler_display.refresh(conn, composed, current_basis, now=now)
            if current_handoff != handoff:
                raise CollectionSuperseded('scheduler handoff changed before publication')
        _stage('REVIEW')
        result = recorder.observe_owned(conn, view, database_url)
        panel = replace(panel, operator_review=result)
        view = replace(view, operator_review=result)
        _stage('ENCODE')
        owner_limit = min(owner[1], fenced_expiry, stable_expiry)
        expiry_limit = min(snapshots.original_boundary(view), owner_limit)
        if handoff is not None:
            expiry_limit = min(expiry_limit, scheduler_expiry)
        stable_display_until = None
        if (view.local_paper_mode and not view.is_live_trading
                and expiry_limit == scheduler_display.scheduler_deadline(current_basis)):
            stable_limit = min(owner_limit, snapshots.stable_display_boundary(view),
                               snapshots.stable_display_boundary(panel))
            if expiry_limit < stable_limit:
                stable_display_until = stable_limit
        envelope, expiry, publish = snapshots._prepare_owned(panel, context_sha256=context, subjects=subjects,
            valid_until=expiry_limit, stable_display_until=stable_display_until)
        material = (_publication_material(envelope) if publication is not None and not prior_failed
                    and composition.scheduled_wait(view) else None)
        if material is not None and _retain_publication(
                conn, publication.previous, material, now=review.store.database_now(conn), expiry=expiry):
            _stage('COMMIT')
            conn.commit()
            recorder.committed()
            return {'valid_until': publication.previous.expires.isoformat()}
        from sentinel.panel.serialization import preflight
        preflight(view)
        cutoff_until = None
        if (stable_display_until is not None and current_basis.get('automation_parked')
                and result.status in {'CLEAN', 'REVIEW'} and not result.warnings
                and now < expiry <= now + timedelta(seconds=FAST_DEADLINE_SECONDS)):
            native_until = scheduler_display.park_cutoff(conn, current_basis, now=now)
            if native_until is not None:
                cutoff_until = min(stable_display_until, native_until)
        _stage('PUBLISH')
        publish(conn, owner_id=owner_id, now=now)
        saved = (PriorPublication(material, _dashboard_version(conn), expiry) if material is not None else None)
        if review.store.database_now(conn) >= expiry:
            raise CollectionSuperseded('operational collection expired before commit')
        _stage('COMMIT')
        conn.commit()
        recorder.committed()
        if publication is not None:
            publication.previous = saved
        published = {'valid_until': envelope['valid_until']}
        if cutoff_until is not None:
            published['scheduled_cutoff_until'] = cutoff_until.isoformat()
        return published
    except BaseException:
        conn.rollback()
        raise
    finally:
        if connect is None:
            conn.close()


def publish_failure(database_url, owner_id, instance, diagnostic, *, context=None,
                    composition_attempt=None):
    """Publish an explicit negative collector fact, never retained positive rows."""
    from sentinel.feed import store
    from sentinel.panel import composition, model, observer_failure, operational_snapshot as snapshots, review
    failure = observer_failure.Failure.model_validate(diagnostic)
    attempt = composition_attempt if composition_attempt is not None else composition.Attempt()
    conn = store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)
    try:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        conn.execute("SET LOCAL lock_timeout='1000ms'")
        attempt.observe(conn)
        context_sha256, subjects = snapshots.context(conn, database_url), snapshots.subjects(conn, database_url)
        receipt_versions = _receipt_versions(conn, include_attempts=False)
        owner_expiry = _publication_fence(conn, database_url, owner_id,
            context=context_sha256, subjects=subjects, receipt_versions=receipt_versions,
            include_attempts=False)
        now = review.store.database_now(conn)
        generation_expiry = composition.require_current_generation(conn, owner_id, instance, attempt, now=now)
        detail = 'Operational collection failed · '+failure.safe_detail()
        panel = model.Panel(now=now, rows=[model.Row('operational_projection',
            'Operational observation', 'OBSERVATION UNAVAILABLE', model.UNKNOWN,
            detail=detail, as_of=now, required_current=True)],
            source_errors=['Operational collection unavailable'],
            trial_details={'operational_failure':failure.model_dump(mode='json', by_alias=True),
                           'operational_failure_context':context})
        recorder = review.Recorder(component='verifier', instance=instance)
        panel = replace(panel, operator_review=recorder.observe_owned(conn, panel, database_url))
        value, signature = snapshots.encode(panel, context_sha256=context_sha256, subjects=subjects,
            valid_until=min(snapshots.original_boundary(panel), owner_expiry, generation_expiry or owner_expiry))
        snapshots.publish_owned(conn, owner_id=owner_id, value=value, signature=signature,
            context_sha256=context_sha256, subjects=subjects, now=now)
        if review.store.database_now(conn) >= datetime.fromisoformat(value['valid_until']):
            raise CollectionSuperseded('negative operational observation expired before commit')
        conn.commit()
        return {'valid_until':value['valid_until']}
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def collect_result(database_url, owner_id, state_dir, instance, prior_failed=False,
                   *, shadow_observer=None, connect=None, publication=None):
    """Classify child refusals before the generic process wrapper loses type."""
    from psycopg.errors import LockNotAvailable, QueryCanceled, SerializationFailure
    from sentinel.panel import composition
    started = time.monotonic()
    deadline = started + FAST_DEADLINE_SECONDS
    attempts = 0
    attempt = composition.Attempt()
    token = _COLLECTION_STAGE.set('NOT_STARTED')
    try:
        # Actual child execution is liveness; only publication creates readiness.
        # The existing parent deadline also bounds this filesystem write.
        HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(), encoding='ascii')
        while True:
            attempts += 1
            attempt = composition.Attempt()
            try:
                options = {}
                if connect is not None:
                    options['connect'] = connect
                if publication is not None:
                    options['publication'] = publication
                return {'outcome':'PUBLISHED', **publish_once(
                    database_url, owner_id, state_dir, instance, prior_failed,
                    shadow_observer=shadow_observer, composition_attempt=attempt, **options)}
            except (QueryCanceled, LockNotAvailable):
                # One fresh read attempt, never a new transport/call allowance.
                # COMMIT/REVIEW failures and unknown outcomes are not replayed.
                if (attempts >= 2 or _COLLECTION_STAGE.get() not in _READ_STAGES
                        or time.monotonic() >= deadline-3):
                    raise
                time.sleep(min(.25, max(0, deadline-3-time.monotonic())))
                if time.monotonic() >= deadline-3:
                    raise
    except (CollectionSuperseded, composition.Pending, SerializationFailure):
        return {'outcome':'SUPERSEDED'}
    except Exception as exc:
        from sentinel.panel import observer_failure
        diagnostic = (exc.diagnostic if isinstance(exc,composition.Failed) else
            observer_failure.classify(exc).model_dump(mode='json', by_alias=True))
        try:
            context = dict(schema='sentinel.operational-failure-context/1',
                stage=_COLLECTION_STAGE.get(),attempts=attempts,
                elapsed_ms=max(0,int((time.monotonic()-started)*1000)))
            projection_worker.mark_stage('FAILURE_PUBLICATION')
            return {'outcome':'PUBLISHED', **publish_failure(database_url, owner_id, instance,
                diagnostic, context=context, composition_attempt=attempt)}
        except (CollectionSuperseded, composition.Pending, SerializationFailure):
            return {'outcome':'SUPERSEDED'}
        except Exception:
            return {'outcome':'FAILED', 'type':type(exc).__name__}
    finally:
        _COLLECTION_STAGE.reset(token)


class Collector:
    """Own the reusable filesystem observer only inside the spawned collector."""

    def __init__(self):
        # This object is pickled by spawn. Allocate no child or descriptor here.
        self.observer = None
        self.connection = None
        self.database_url = None

    def connect(self, database_url, *, fresh=False):
        from sentinel.feed import store

        if self.database_url is not None and database_url != self.database_url:
            raise ValueError('collector database identity changed')
        if fresh or self.connection is None or self.connection.closed or self.connection.broken:
            if self.connection is not None:
                self.connection.close()
            self.connection = store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)
            self.database_url = database_url
        return self.connection

    def prepare(self):
        """Initialize immutable dependencies once, without IO or evidence."""
        from sentinel.feed import calendar
        from sentinel.panel import attempt_store, composition, segment_disclosure, serialization, sources  # noqa: F401
        # Pinned tables are process-local. This earns no market/currentness
        # verdict and is not a database, filesystem observer or broker probe.
        calendar._calendar()

    def observer_for(self, state_dir):
        path = Path(state_dir)
        if self.observer is None:
            from sentinel.shadow_service_probe import Observer
            self.observer = Observer(path)
        elif self.observer.state_dir != path:
            raise ValueError('collector observer state directory changed')
        return self.observer

    def close(self):
        try:
            if self.connection is not None:
                self.connection.close()
                self.connection = None
        finally:
            if self.observer is not None:
                self.observer.close()
                self.observer = None


class CompositionCollector(Collector):
    def __init__(self):
        super().__init__()
        self.candidate_memo = None
        self.parked = None

    def __call__(self,database_url,owner_id,state_dir,instance,prior_failed=False):
        from sentinel.panel import composition
        sample = composition.wake_sample(self.connect, database_url, owner_id)
        reserve = timedelta(seconds=WAITING_COMPOSITION_LEAD_SECONDS+REFRESH_MARGIN_SECONDS)
        if not prior_failed and self.parked is not None and self.parked.unchanged(sample, reserve=reserve):
            self.parked = sample
            return {'outcome': 'UNCHANGED', 'valid_until': sample.expires.isoformat()}
        self.parked = None
        observer = self.observer_for(state_dir)
        if self.candidate_memo is None:
            from sentinel.panel.readiness_handoff import CandidateMemo
            self.candidate_memo = CandidateMemo()

        def confirm_inputs():
            current = composition.wake_sample(self.connect, database_url, owner_id)
            return (sample is not None and current is not None
                    and sample.now <= current.now and sample.inputs == current.inputs)

        try:
            result = composition.collect(database_url,owner_id,state_dir,instance,shadow_observer=observer,
                candidate_memo=self.candidate_memo, coherent_display=True, connect=self.connect,
                check_parked_inputs=confirm_inputs if sample is not None else None)
            signature = result.pop('parked_signature', None)
            if signature is not None:
                result['watch_parked_changes'] = True
                current = composition.wake_sample(self.connect, database_url, owner_id)
                if (sample is not None and current is not None and sample.now <= current.now
                        and sample.inputs == current.inputs
                        and current.generation is not None and current.generation[0] == signature
                        and current.expires == datetime.fromisoformat(result['valid_until'])):
                    self.parked = current
            return result
        except (CollectionSuperseded, composition.Pending):
            return {'outcome':'SUPERSEDED'}
        except Exception as exc:
            try:
                composition.failure(database_url,owner_id,instance,exc)
            except composition.Pending:
                return {'outcome':'SUPERSEDED'}
            return {'outcome':'FAILED','type':type(exc).__name__}


class FastCollector(Collector):
    def __init__(self):
        super().__init__()
        from sentinel.panel.composition import ReadMemo
        self.composition_memo = ReadMemo()
        self.previous = None

    def close(self):
        self.composition_memo = None
        self.previous = None
        super().close()

    def __call__(self,database_url,owner_id,state_dir,instance,prior_failed=False):
        observer = self.observer_for(state_dir)
        return collect_result(database_url,owner_id,state_dir,instance,prior_failed,
            shadow_observer=observer, connect=self.connect, publication=self)


class Publisher:
    """One bounded child at a time; no HTTP admission and no new runtime role."""

    def __init__(self, database_url, owner_id, *, stopped=None, runner=None,
                 wake_on_publication=False):
        self.database_url = database_url
        self.owner_id = owner_id
        self.state_dir = os.environ.get('SENTINEL_STATE_DIR', '/var/lib/sentinel')
        self.instance = str(uuid.uuid4())
        self.stopped = stopped or Event()
        self.publication_wake = Event() if wake_on_publication else None
        self.runner = runner
        from sentinel.panel.projection_worker import Worker
        self.worker = Worker(FastCollector(), self.database_url, self.owner_id,
                             self.state_dir, self.instance) if runner is None else None
        self.composition_worker = Worker(CompositionCollector(),self.database_url,self.owner_id,
            self.state_dir,self.instance) if runner is None else None
        self.composition_wake=Event()
        self.awaiting_composition=Event()
        self.composition_thread=Thread(target=self.run_composition,name='sentinel-full-composition',daemon=True)
        self.composition_started=False
        self.component_attempted=Event()
        self.thread = Thread(target=self.run, name='sentinel-operational-projection', daemon=True)
        self.started = False

    def request_refresh(self):
        """Coalesce committed verifier changes into one prompt publication."""
        if self.publication_wake is not None:
            self.publication_wake.set()

    def request_inputs_refresh(self):
        """A committed verification change can affect both dashboard stages."""
        self.composition_wake.set()
        self.request_refresh()

    def start(self):
        if self.composition_worker is not None:
            self.composition_thread.start()
            self.composition_started=True
        self.thread.start()
        self.started = True

    def run(self):
        from sentinel.panel.projection_worker import WorkerDeadline
        failed = False
        published_expiry = None
        while not self.stopped.is_set():
            # The next collection sees all commits preceding this point. Keep
            # any wake arriving during that collection for one follow-up pass.
            if self.publication_wake is not None:
                self.publication_wake.clear()
            delay = POLL_SECONDS
            started = time.monotonic()
            result_expiry = None
            try:
                if self.worker is not None:
                    if not self.component_attempted.wait(.1):
                        continue
                    if self.stopped.is_set():
                        break
                    self.worker.start(timeout=DEADLINE_SECONDS)
                    if self.stopped.is_set():
                        break
                    started = time.monotonic()
                result = (self.worker.call(failed, timeout=FAST_DEADLINE_SECONDS) if self.worker is not None
                    else self.runner(collect_result, self.database_url, self.owner_id,
                        self.state_dir, self.instance, failed,
                        timeout=FAST_DEADLINE_SECONDS, start_method='spawn'))
                if result.get('outcome') == 'PUBLISHED':
                    result_expiry = datetime.fromisoformat(result['valid_until'])
                    checked_at = datetime.now(timezone.utc)
                    elapsed = time.monotonic()-started
                    cutoff = result.get('scheduled_cutoff_until')
                    if (cutoff is not None and result_expiry <= checked_at < datetime.fromisoformat(cutoff)
                            and 0 <= elapsed < FAST_DEADLINE_SECONDS):
                        # COMMIT is known, including review for any prior failure.
                        # Re-read promptly without health credit for this expired receipt.
                        failed = False
                        delay = MIN_REFRESH_SECONDS
                    else:
                        try:
                            delay = refresh_delay(result_expiry, now=checked_at, elapsed=elapsed)
                        except TimeoutError as error:
                            stage = ('PUBLICATION_EXPIRY' if result_expiry <= checked_at
                                     else 'PUBLICATION_CLOCK_INVALID')
                            deadline = WorkerDeadline(stage, started=started,
                                timeout=FAST_DEADLINE_SECONDS, checked_at=checked_at, elapsed=elapsed)
                            if self.worker is not None:
                                deadline.reap_outcome = 'WORKER_RETAINED'
                            raise deadline from error
                        published_expiry = result_expiry
                        self.awaiting_composition.clear()
                        failed = False
                        HEARTBEAT.write_text(datetime.now(timezone.utc).isoformat(), encoding='ascii')
                elif result.get('outcome') == 'SUPERSEDED':
                    delay = SUPERSEDED_RETRY_SECONDS
                    self.awaiting_composition.set()
                    self.composition_wake.set()
                else:
                    failed = True
            except Exception as exc:
                if not failed and isinstance(exc, WorkerDeadline) and exc.stage == 'COLLECTION_WAIT':
                    delay = SUPERSEDED_RETRY_SECONDS
                failed = True
                if not _report_parent_deadline('FAST', exc, result_expiry or published_expiry):
                    supervisor_io.report('operational projection unavailable: '+type(exc).__name__)
            if self.publication_wake is None:
                self.stopped.wait(delay)
            else:
                self.publication_wake.wait(delay)

    def run_composition(self):
        from sentinel.panel import composition
        published_expiry = None
        while not self.stopped.is_set():
            self.composition_wake.clear()
            delay=POLL_SECONDS
            try:
                self.composition_worker.start(timeout=DEADLINE_SECONDS)
                if self.stopped.is_set():
                    break
                started = time.monotonic()
                result=self.composition_worker.call(False,timeout=DEADLINE_SECONDS)
                if result.get('outcome') in {'PUBLISHED', 'UNCHANGED'}:
                    published_expiry = datetime.fromisoformat(result['valid_until'])
                    delay = composition_delay(published_expiry, now=datetime.now(timezone.utc),
                        elapsed=time.monotonic()-started,
                        scheduled_wait=result.get('scheduled_wait') or result['outcome']=='UNCHANGED')
                    if result.get('watch_parked_changes') or result['outcome']=='UNCHANGED':
                        delay = min(delay, PARKED_CHANGE_SECONDS)
                    if result['outcome']=='PUBLISHED':
                        # Only changed or due source collection wakes the renderer.
                        self.awaiting_composition.clear()
                        self.request_refresh()
                elif result.get('outcome')=='SUPERSEDED':
                    delay=1
                elif result.get('outcome')=='FAILED':
                    self.request_refresh()
                if result.get('outcome') in {'PUBLISHED','FAILED'}:
                    self.component_attempted.set()
            except Exception as exc:
                _report_parent_deadline('COMPOSITION', exc, published_expiry)
                try:
                    composition.failure(self.database_url,self.owner_id,self.instance,exc)
                except Exception as recording_error:
                    supervisor_io.report('operational composition failure could not be recorded: '
                                         + type(recording_error).__name__)
                finally:
                    self.component_attempted.set()
                    self.request_refresh()
            self.composition_wake.wait(delay)

    def close(self):
        self.stopped.set()
        if self.publication_wake is not None:
            self.publication_wake.set()
        self.composition_wake.set()
        self.component_attempted.set()
        shutdown_seconds=2*DEADLINE_SECONDS+3
        end=time.monotonic()+shutdown_seconds
        if self.started:
            self.thread.join(shutdown_seconds)
            if self.thread.is_alive():
                raise TimeoutError('operational projection did not finish its bounded shutdown')
        if self.composition_started:
            self.composition_thread.join(max(0,end-time.monotonic()))
            if self.composition_thread.is_alive():
                raise TimeoutError('full composition did not finish its bounded shutdown')
        if self.worker is not None:
            self.worker.close()
        if self.composition_worker is not None:
            self.composition_worker.close()
        HEARTBEAT.unlink(missing_ok=True)


def read(database_url, *, display=False):
    """SELECT-only current snapshot; requests never discover or record incidents."""
    from sentinel.feed import store
    from sentinel.panel import model, operational_snapshot as snapshots, review, read_projection, display_dependencies, delivery
    from sentinel.panel import catalog_proof, postclose_feed_wait, scheduler_display
    with closing(store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)) as conn, \
            conn.transaction(force_rollback=True), catalog_proof.read_frame(conn):
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        context = snapshots.context(conn, database_url)
        now = review.store.database_now(conn)
        value = snapshots.read_owned(conn, context_sha256=context, now=now,
                                     **({'display':True} if display else {}))
        if value.panel.operator_review is None:
            raise snapshots.SnapshotUnavailable('operational review observation missing')
        facts = read_projection._subject_facts(conn)
        current_basis = (display_dependencies.capture(conn, database_url, facts=facts)
                         if value.panel.display_basis else {})
        current_subjects = (display_dependencies.combined_subjects(current_basis) if current_basis
                            else snapshots.subjects(conn, database_url, facts=facts))
        changed = tuple(scope for scope in ('SHADOW', 'PAPER')
                        if value.subjects[scope] != current_subjects[scope])
        scheduler_wake = (display and value.stable_display_until is not None
                          and scheduler_display.wake_candidate(value.panel.display_basis, current_basis))
        scheduler_only = (display and changed == ('PAPER',) and (scheduler_wake
                          or scheduler_display.successor(value.panel.display_basis, current_basis)))
        recorded = conn.execute('SELECT payload,signature FROM sentinel_dashboard_review_state '
                                'WHERE scope_sha256=%s', (value.panel.operator_review.scope,)).fetchone()
        if recorded is None:
            raise snapshots.SnapshotUnavailable('operational review state missing')
        review.store.authenticate(dict(scope=value.panel.operator_review.scope, state=recorded[0]),
                                  recorded[1], purpose=review.store.SCHEMA)
        head_changed = recorded[0].get('head') != value.panel.operator_review.head
        current_review = value.panel.operator_review
        if head_changed and not changed and now < value.valid_until:
            ack_view = postclose_feed_wait.project_panel(value.panel, now=now,
                subject=current_basis.get('native', {}).get('SHADOW'))
            ack_view = _with_activation_fee_wait(conn, ack_view, now=now)
            if ack_view.activation_fee_wait is None:
                acknowledged = review.acknowledged_view_owned(conn, ack_view, now)
                if acknowledged is not None:
                    current_review = acknowledged
                    head_changed = False
        if head_changed and not changed and not display:
            raise snapshots.SnapshotUnavailable('operational review head changed')
        retained = display and (now >= value.valid_until or head_changed)
        panel = replace(value.panel, now=now, operator_review=None if display and head_changed else current_review,
            observation_current=not changed and not retained,
            observation_changed_scopes=changed, observation_valid_until=value.valid_until)
        if display:
            panel = replace(panel, observation_generated_at=value.generated_at)
        if display and head_changed and recorded[0].get('active'):
            panel = replace(panel, source_errors=[*panel.source_errors,
                'Current signed review records active conditions; current display composition is pending.'])
        if changed and not scheduler_only:
            # Cheap receipt consumption only. A PAPER update must not discard
            # the independent SHADOW proof, and a newly negative receipt must
            # take precedence immediately even before the next full snapshot.
            replacements, selected_errors = _financial_receipt_overlay(
                conn, database_url, panel, now=now, changed=changed, facts=facts,
                basis=current_basis)
            panel = replace(_replace_financial_source_errors(
                display_dependencies.overlay(panel, replacements), selected_errors),
                observation_revalidated_keys=tuple(replacements))
        account_keys = ()
        balance = None
        anchor_changed = bool(display and value.panel.display_basis and
            value.panel.display_basis.get('account_anchor') != current_basis.get('account_anchor'))
        owner_expiry = None
        reusable = False
        cycle_advance = False
        opening = None
        handoff = None
        stable_display_until = value.stable_display_until or value.valid_until
        if display and changed and value.panel.display_basis and not head_changed:
            owner = conn.execute(f'SELECT expires_at FROM {schema.OWNER} WHERE id=1').fetchone()
            owner_expiry = owner[0] if owner is not None else None
            if owner_expiry is not None and owner_expiry > now:
                before = value.panel.display_basis
                if scheduler_only and not scheduler_wake and now < stable_display_until:
                    handoff = scheduler_display.refresh(conn, panel, current_basis, now=now)
                reusable = display_dependencies.native_reuse(conn, database_url, before, current_basis, facts=facts, now=now)
                if not reusable and changed == ('PAPER',) and panel.local_paper_mode:
                    reusable = display_dependencies.clean_observation_advance(
                        conn, database_url, before, current_basis, facts=facts, now=now)
                    if not reusable and not retained:
                        opening = display_dependencies.preopen_observation_deadline(
                            conn, database_url, before, current_basis, panel, facts=facts, now=now)
                        if opening is not None:
                            opening = min(owner_expiry, opening)
                            owner_expiry = opening
                            reusable = True
            if reusable:
                panel = replace(panel, observation_display_keys=delivery.display_keys(panel))
            elif (not retained and changed == ('PAPER',) and owner_expiry is not None
                    and owner_expiry > now and display_dependencies.close_cycle_advance(
                        conn, database_url, before, current_basis, panel, facts=facts, now=now)):
                keys = delivery.close_cycle_display_keys(panel)
                panel = replace(panel, observation_display_keys=keys)
                cycle_advance = True
        if anchor_changed or (display and changed == ('PAPER',) and not reusable and not head_changed
                              and current_basis.get('account_anchor') is not None):
            balance = display_dependencies.recorded_account_row(conn, panel, now=now,
                retain_posting=reusable or not changed and not retained)
            if balance is None and anchor_changed and changed:
                panel = replace(panel, observation_display_keys=tuple(
                    key for key in panel.observation_display_keys if key != 'alpaca_account'))
            elif balance is not None:
                negative = balance.status in {model.UNKNOWN, model.FAIL}
                owner_current = owner_expiry is not None and now < owner_expiry
                if negative or panel.observation_current or owner_current:
                    panel = display_dependencies.overlay(panel, {balance.key:balance})
                    if negative:
                        account_keys = (balance.key,)
                    panel = replace(panel, observation_display_keys=tuple(dict.fromkeys(
                        (*panel.observation_display_keys, balance.key))))
        from sentinel.panel import postclose_feed_wait
        shadow_subject = current_basis.get('native', {}).get('SHADOW')
        if (display and changed == ('SHADOW', 'PAPER') and not reusable and not retained
                and not head_changed and owner_expiry is not None and owner_expiry > now):
            from sentinel.panel import readiness_handoff
            panel = readiness_handoff.publication_refresh(
                conn, panel, subject=shadow_subject, owner_expiry=owner_expiry, now=now)
        prepare_witness = None
        if display and not reusable and not retained and not head_changed and changed == ('PAPER',):
            exposure, cycle, plan = (panel.row(key) for key in ('exposure', 'automation_cycle', 'paper_plan'))
            if (panel.local_paper_mode and not panel.source_errors and exposure is not None
                    and exposure.status == model.WARN and exposure.operational_fact is not None
                    and exposure.operational_fact.kind == 'CONTROLLER_DECISION'
                    and cycle is not None and cycle.recovery is not None
                    and cycle.recovery.phase in {'AUTOMATION_REFRESHING_DATA', 'AUTOMATION_PREPARING'}
                    and plan is not None and plan.status == model.PENDING and plan.paper_plan is None):
                from sentinel.automation.callback_observation import planless_prepare_boundary
                prepare_witness = planless_prepare_boundary(conn, exposure.operational_fact.session)
        panel = postclose_feed_wait.project_panel(panel, now=now,
            subject=shadow_subject, prepare_witness=prepare_witness)
        finished = review.store.database_now(conn)
        lease = current_basis.get('automation_lease')
        parked = current_basis.get('automation_parked')
        lease_expiry = (datetime.fromisoformat(lease[3]) if lease else
                        datetime.fromisoformat(parked[4]) if parked else None)
        if lease_expiry is not None and finished >= lease_expiry:
            if not display:
                raise snapshots.SnapshotUnavailable('automation lease expired during read')
            changed = tuple(scope for scope in ('SHADOW','PAPER') if scope == 'PAPER' or scope in changed)
            panel = replace(panel, observation_current=False, observation_display_current=False,
                            observation_changed_scopes=changed, observation_display_keys=account_keys)
            reusable = False
            handoff = None
        if (scheduler_wake and not head_changed and value.valid_until <= finished < stable_display_until):
            if owner_expiry is None:
                owner = conn.execute(f'SELECT expires_at FROM {schema.OWNER} WHERE id=1').fetchone()
                owner_expiry = owner[0] if owner is not None else None
            if owner_expiry is not None and finished < owner_expiry:
                handoff = scheduler_display.pending(conn, panel, current_basis, now=finished)
                finished = review.store.database_now(conn)
        if display:
            display_until = value.generated_at + timedelta(seconds=snapshots.MAX_SECONDS)
            if not value.generated_at <= finished < display_until:
                raise snapshots.SnapshotUnavailable('SNAPSHOT_DISPLAY_WINDOW_EXHAUSTED')
            retained = retained or finished >= value.valid_until
            panel = replace(panel, observation_retained=retained,
                observation_current=panel.observation_current and not retained,
                observation_valid_until=display_until if retained else value.valid_until)
            if cycle_advance and (retained or finished >= owner_expiry):
                panel = replace(panel, observation_display_keys=account_keys)
            if (balance is not None and not account_keys and owner_expiry is not None
                    and finished >= owner_expiry):
                panel = replace(panel, observation_display_keys=tuple(
                    key for key in panel.observation_display_keys if key != balance.key))
            if reusable:
                panel = delivery.finish_display_handoff(panel, now=finished, owner_expiry=owner_expiry,
                    snapshot_expiry=value.valid_until, account_keys=account_keys)
            if handoff is not None:
                refreshed, scheduler_until = handoff
                deadline = min(stable_display_until, scheduler_until, owner_expiry)
                if finished < deadline:
                    refreshed = postclose_feed_wait.project_panel(refreshed, now=finished, subject=shadow_subject)
                    candidate = replace(refreshed, observation_current=False, observation_retained=False,
                        observation_valid_until=deadline, observation_display_keys=delivery.display_keys(refreshed))
                    candidate = delivery.finish_display_handoff(candidate, now=finished,
                        owner_expiry=owner_expiry, snapshot_expiry=deadline, account_keys=account_keys)
                    if candidate.observation_display_current:
                        panel = candidate
            if retained and not head_changed and set(changed) <= {'PAPER'}:
                owner = conn.execute(f'SELECT expires_at FROM {schema.OWNER} WHERE id=1').fetchone()
                if owner is not None and owner[0] is not None and owner[0] > finished:
                    close_tick = delivery.close_tick_refresh_deadline(value.panel, panel,
                        expired_at=value.valid_until, owner_expiry=owner[0], now=finished)
                    if close_tick is not None:
                        panel = replace(panel, close_tick_refresh_until=close_tick)
                    handoff = (delivery.bell_handoff(conn, value.panel, expired_at=value.valid_until,
                                                    now=finished) if not changed else None)
                    if handoff is not None:
                        # The native receipt read can itself cross a source or lease deadline.
                        clock = review.store.database_now(conn)
                        if clock >= display_until:
                            raise snapshots.SnapshotUnavailable('SNAPSHOT_DISPLAY_WINDOW_EXHAUSTED')
                        deadline = min(display_until, owner[0], lease_expiry or display_until,
                            value.panel.row('paper_plan').paper_plan.execute_at,
                            *(bound for row in value.panel.rows if row.required_current
                              for bound in snapshots.source_boundaries(row, at=finished)))
                        if clock < deadline:
                            panel = replace(panel, observation_display_current=True,
                                observation_display_keys=handoff, observation_valid_until=deadline)
                        finished = clock
            if lease_expiry is not None and finished < lease_expiry:
                panel = replace(panel, observation_valid_until=min(panel.observation_valid_until, lease_expiry))
            if opening is not None:
                panel = replace(panel, observation_valid_until=min(panel.observation_valid_until, opening))
        elif finished >= value.valid_until:
            raise snapshots.SnapshotUnavailable('operational snapshot expired during read')
        panel = replace(panel, now=finished)
        if display:
            from sentinel.panel import freshness_diagnostics
            freshness_diagnostics.report(panel, generated_at=value.generated_at,
                valid_until=value.valid_until, head_changed=head_changed)
        return _with_activation_fee_wait(conn, panel, now=finished) if display else panel


def guard_acknowledgement(conn, panel, database_url):
    from sentinel.panel import operational_snapshot as snapshots, postclose_feed_wait, review
    if not panel.observation_current:
        raise review.store.ReviewRefused('operational snapshot is not current during acknowledgement')
    owner = conn.execute(f'SELECT owner_id FROM {schema.OWNER} '
                         'WHERE id=1 AND expires_at>clock_timestamp() FOR SHARE').fetchone()
    if owner is None:
        raise review.store.ReviewRefused('operational owner unavailable during acknowledgement')
    lock_inputs(conn)
    conn.execute('SELECT id FROM sentinel_automation_lease WHERE id=1 FOR SHARE').fetchone()
    now = review.store.database_now(conn)
    if _with_activation_fee_wait(conn, panel, now=now).activation_fee_wait is not None:
        raise review.store.ReviewRefused('PAPER activation is still waiting for Alpaca')
    latest = snapshots.read_owned(conn, context_sha256=snapshots.context(conn, database_url),
                                  now=now, lock=True)
    latest_view = postclose_feed_wait.project_panel(latest.panel, now=latest.generated_at,
        subject=latest.panel.display_basis.get('native', {}).get('SHADOW'))
    if (latest.subjects != snapshots.subjects(conn, database_url)
            or latest.panel.operator_review != panel.operator_review
            or review.view_subject(latest_view) != review.view_subject(panel)):
        raise review.store.ReviewRefused('operational snapshot changed during acknowledgement')


def register_panel_incarnation(database_url, instance):
    """Explicit startup metadata, independent of requests and financial facts."""
    from sentinel.panel import review
    with review.store.transaction(database_url) as conn:
        key, now = review.store.scope(conn), review.store.database_now(conn)
        state = review.store.load_locked(conn, key, now)
        event = 'dashboard:'+instance
        if not review.store.has_event(conn, key, event):
            review.store.append(conn, key, state, kind='STARTED', event_key=event,
                details={'component':'dashboard', 'reason':'Deployment or restart'}, now=now)
            if not state['view_sha256']:
                import hashlib
                state['view_sha256'] = hashlib.sha256(review.store.canonical(
                    {'schema':'sentinel.unobserved-operational-view/1',
                     'scope':key, 'incarnation':instance})).hexdigest()
            review.store.save(conn, key, state, now)
