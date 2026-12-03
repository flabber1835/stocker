"""Broker-free rolling runtime: durable candidate first, then timed authority."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone

from sentinel import backup_runtime_authority, committed_read, rolling_initialization as initial
from sentinel import rolling_checkpoint as origin, rolling_daily as daily
from sentinel import rolling_daily_checkpoint as checkpoints, rolling_authority as authority
from sentinel import shadow_observation as shadow
from sentinel.execution import journal
from sentinel.feed import calendar, rolling_go_inputs as inputs, operational_snapshot as snapshots, publication
from sentinel.feed.rolling_contract import digest

SCHEMA = authority.SCHEMA
Refused = authority.Refused


@dataclass(frozen=True)
class _StatusBinding:
    session: str
    publication: dict
    snapshot: dict
    state_sha256: str
    runtime_identity: dict


@dataclass(frozen=True)
class HistoricalSourceFrontier:
    """The original dated shadow result from a frontier-only status refusal."""
    result: shadow.ShadowObservationResult
    session: str
    decision_session: str
    attested_at: datetime


@dataclass(frozen=True)
class _GuardState:
    last_processed_session: str
    data_version: int
    strategy_identity: dict
    last_decision: dict
    concordance_witness_origin: str | None


@dataclass(frozen=True)
class _GuardIntent:
    session: str
    state: _GuardState
    state_sha256: str
    record_sha256: str
    runtime_authority_sha256: str | None


def selected(conn):
    rolling = inputs.is_rolling(inputs.current(conn))
    if not rolling and origin.read(conn) is not None:
        raise Refused("ROLLING_PUBLICATION_REQUIRED")
    return rolling


def _closure(conn, context, *, status_only=False, cached_only=False):
    if status_only:
        from sentinel import runtime_admission, structural_verification
        process_context = dict(context)
        key = {**context, 'controller': context['controller'].to_dict()}
        def load():
            return structural_verification.material(conn, slot='rolling-checkpoint',
                key=key, load=lambda: _status_closure(conn, context), cached_only=cached_only)
        from sentinel.shadow_status_material import current_memo
        memo = current_memo.get()
        result = (memo.measure(conn, key, load)
                  if memo is not None and not cached_only and not structural_verification.active()
                  else load())
        runtime_admission._require_backed_owner_scope(
            conn, result[0].runtime_identity, process_context)
        return result
    return _load_closure(conn, context, status_only=False)


def _status_closure(conn, context):
    from sentinel import prepared_opening_material
    return prepared_opening_material.shadow(conn, context, lambda: _canonical_status_closure(conn, context))


def _canonical_status_closure(conn, context):
    checkpoint, _, result, attested, previous = _load_closure(conn, context, status_only=True)
    # Historical input has already been authenticated. Fresh status checks need
    # only these bindings; copying its entire origin input per broker guard is
    # unnecessary. The returned strategy state remains detached by the scope.
    bound = _StatusBinding(checkpoint.session, checkpoint.publication, checkpoint.snapshot,
                           checkpoint.state_sha256, checkpoint.runtime_identity)
    return bound, None, result, attested, previous


def _guard_projection(value):
    checkpoint, _, result, attested, _ = value
    state = result.state
    small = _GuardState(state.last_processed_session, state.data_version,
        state.strategy_identity, state.last_decision, state.concordance_witness_origin)
    intent = _GuardIntent(result.session, small, checkpoint.state_sha256,
        result.record_sha256,
        digest(attested.model_dump(by_alias=True)) if attested is not None else None)
    return checkpoint, intent, attested


def _guard_status(conn, *, observation_id, starting_cash):
    """Fresh status from private structural inputs; no full state escapes."""
    return _committed_status(conn, _guard_status_owned,
        observation_id=observation_id, starting_cash=starting_cash)


def _committed_status(conn, operation, **kwargs):
    from sentinel import structural_verification
    if structural_verification.has_material('rolling-checkpoint'):
        try:
            with committed_read.proof_connection(conn) as proof:
                return operation(proof, cached_only=True, **kwargs)
        except structural_verification.MaterialNotCached:
            pass
    with committed_read.proof_connection(conn, serialize_snapshot=True) as proof:
        return operation(proof, **kwargs)


def _guard_status_owned(conn, *, observation_id, starting_cash, cached_only=False):
    from sentinel import runtime_admission, structural_verification
    if not structural_verification.active():
        raise Refused('ROLLING_GUARD_SCOPE_REQUIRED')
    try:
        inputs.require_schemas(conn)
        context = initial._context(observation_id, starting_cash)
        with inputs.pinned(conn) as pub:
            if not inputs.is_rolling(pub):
                raise Refused('ROLLING_PUBLICATION_REQUIRED')
            if not conn.execute('SELECT EXISTS (SELECT 1 FROM sentinel_processed_sessions '
                                'WHERE cursor_name=%s)', (origin.CURSOR,)).fetchone()[0]:
                origin.require_fresh(conn)
                return None
            process_context = dict(context)
            checkpoint, intent, attested = structural_verification.projected_material(
                conn, slot='rolling-checkpoint',
                key={**context, 'controller': context['controller'].to_dict()},
                load=lambda: _status_closure(conn, context),
                projection_slot='rolling-guard-inputs', project=_guard_projection, cached_only=cached_only)
            runtime_admission._require_backed_owner_scope(
                conn, checkpoint.runtime_identity, process_context)
            if attested is None:
                raise Refused('ROLLING_RUNTIME_ATTESTATION_REQUIRED')
            if isinstance(attested, authority.ReconstructionReceipt):
                raise Refused('RECONSTRUCTION_IS_NOT_PROSPECTIVE_AUTHORITY')
            _current(conn, checkpoint, pub)
            return intent
    finally:
        conn.rollback()


def _load_closure(conn, context, *, status_only):
    checkpoint, observer, result = checkpoints.load(conn, context, status_only=status_only)
    values = authority.latest(conn, context["observation_id"])
    latest = values[0] if values else None
    if latest is not None and latest.session > checkpoint.session:
        raise Refused("ROLLING_AUTHORITY_AHEAD_OF_CHECKPOINT")
    attested = latest is not None and latest.session == checkpoint.session
    previous = values[1] if attested and len(values) == 2 else latest if not attested else None
    if hasattr(checkpoint, "history_anchor"):
        if (previous is None or calendar.next_session(previous.session) != checkpoint.session
                or previous.record_sha256 != checkpoint.history_anchor["previous_record_sha256"]
                or previous.runtime_sha256 != digest(checkpoint.runtime_identity)):
            raise Refused("ROLLING_PREDECESSOR_AUTHORITY_REQUIRED")
    elif previous is not None:
        raise Refused("ROLLING_UNEXPECTED_PREDECESSOR_AUTHORITY")
    if attested:
        authority.require_binding(latest, checkpoint)
        if (latest.previous_authority_sha256 != (digest(previous.model_dump(by_alias=True)) if previous else None)
                or latest.previous_record_sha256 != (previous.record_sha256 if previous else None)):
            raise Refused("ROLLING_AUTHORITY_CHAIN_CHANGED")
    return checkpoint, observer, result, latest if attested else None, previous


def _current(conn, checkpoint, pub, *, now=None):
    if checkpoint.publication != pub.to_dict():
        raise Refused("ROLLING_RUNTIME_PUBLICATION_CHANGED")
    binding, report = inputs.validate_status(conn, pub, now=now)
    if binding != checkpoint.snapshot:
        raise Refused("ROLLING_RUNTIME_SNAPSHOT_CHANGED")
    return report


def _result(result, value):
    if isinstance(value, authority.ReconstructionReceipt):
        raise Refused("RECONSTRUCTION_IS_NOT_PROSPECTIVE_AUTHORITY")
    return replace(result, shadow_verdict=shadow.SHADOW_GO, verification=shadow.VERIFIED,
                   runtime_authority_sha256=digest(value.model_dump(by_alias=True)),
                   live_frontier=result.session, verification_scope=authority.SCOPE)


def _historical_frontier(checkpoint, result, attested, pub, pending):
    if (type(pending) is not inputs.RollingSourceFrontierPending
            or type(attested) is not authority.Authority
            or pending.status_binding is None
            or pending.status_binding != checkpoint.snapshot
            or checkpoint.publication != pub.to_dict()
            or checkpoint.session != pub.window_end
            or checkpoint.session != pending.available_session
            or result.session != checkpoint.session
            or pending.target_session != calendar.next_session(checkpoint.session)):
        return None
    attested_at = datetime.fromisoformat(attested.timing['observed_at'])
    if attested_at.utcoffset() is None:
        raise Refused('ROLLING_HISTORICAL_ATTESTATION_CLOCK_INVALID')
    return HistoricalSourceFrontier(result, checkpoint.session,
        pending.target_session, attested_at.astimezone(timezone.utc))


def classify(conn, *, observation_id, starting_cash, structural_only=False, clock=None,
             unchanged_through=None):
    """Prove committed status without ending an active caller transaction."""
    return _committed_status(conn, _classify_owned, observation_id=observation_id,
        starting_cash=starting_cash, structural_only=structural_only,
        clock=clock, unchanged_through=unchanged_through)


def _classify_owned(conn, *, observation_id, starting_cash, structural_only=False, clock=None,
                    unchanged_through=None, cached_only=False, historical_frontier=False,
                    observe_handoff=None):
    from sentinel.snapshot_scan_admission import yield_if_contended
    try:
        inputs.require_schemas(conn)
        context = initial._context(observation_id, starting_cash)
        yield_if_contended(conn)
        with inputs.pinned(conn) as pub:
            if not inputs.is_rolling(pub):
                raise Refused("ROLLING_PUBLICATION_REQUIRED")
            # Dispatch without decoding the origin twice. _closure authenticates
            # it completely, including after a guarded row-version change.
            if not conn.execute("SELECT EXISTS (SELECT 1 FROM sentinel_processed_sessions "
                                "WHERE cursor_name=%s)", (origin.CURSOR,)).fetchone()[0]:
                origin.require_fresh(conn)
                return {"status": "NOT_STARTED"}
            checkpoint, _, result, attested, previous = _closure(
                conn, context, status_only=True, cached_only=cached_only)
            yield_if_contended(conn)
            if (observe_handoff is not None and historical_frontier and not structural_only
                    and (checkpoint.publication != pub.to_dict() or attested is None)):
                wait = observe_handoff(conn, pub, checkpoint, result, attested, previous)
                if wait is not None:
                    return {'status': 'PENDING_CLOSE_ATTESTATION', 'wait': wait}
            if attested is None:
                if structural_only:
                    return {"status": "RECONSTRUCTION_REQUIRED", "latest_session": checkpoint.session}
                _current(conn, checkpoint, pub, now=clock() if clock else None)
                timing = initial._timing(conn, checkpoint.session)
                return {"status": "RECOVERY_REQUIRED", "recovery_kind": "TRAILING_CANDIDATE",
                        "recovery_session": checkpoint.session, "execution_session": timing["execution_session"],
                        "recovery_cutoff_at": timing["execution_open_at"]}
            if structural_only:
                status = "RECONSTRUCTED_STRUCTURAL" if isinstance(attested, authority.ReconstructionReceipt) else "ATTESTED_STRUCTURAL"
                if status == "ATTESTED_STRUCTURAL" and checkpoint.session == unchanged_through:
                    report = _current(conn, checkpoint, pub, now=clock() if clock else None)
                    from sentinel.feed import readers
                    measured = readers.bound_readiness(pub, report)
                    from sentinel import shadow_health_projection
                    inventory, present = shadow_health_projection._inventory(conn)
                    if not present:
                        raise Refused('verified unchanged session has no origin inventory')
                    return {"status": "VERIFIED_UNCHANGED", "result": _result(result, attested),
                            "inventory_sha256": inventory,
                            "_readiness_snapshot": measured}
                return {"status": status, "latest_session": checkpoint.session}
            try:
                _current(conn, checkpoint, pub, now=clock() if clock else None)
            except inputs.RollingSourceFrontierPending as exc:
                history = (_historical_frontier(checkpoint, result, attested, pub, exc)
                           if historical_frontier else None)
                if history is None:
                    raise
                return {'status': 'HISTORICAL_SOURCE_FRONTIER', 'history': history}
            return {"status": "VERIFIED", "result": _result(result, attested)}
    finally:
        conn.rollback()


def _verified_result(classified):
    if classified["status"] == "NOT_STARTED":
        return None
    if classified["status"] != "VERIFIED":
        raise Refused("ROLLING_RUNTIME_ATTESTATION_REQUIRED")
    return classified["result"]


def status(conn, *, observation_id, starting_cash):
    return _verified_result(classify(conn, observation_id=observation_id,
                                     starting_cash=starting_cash))


def observe_status(conn, *, observation_id, starting_cash, observe_handoff=None):
    """Display observation can retain the same proof's historical evidence."""
    classified = _committed_status(conn, _classify_owned,
        observation_id=observation_id, starting_cash=starting_cash,
        historical_frontier=True, observe_handoff=observe_handoff)
    if classified['status'] == 'PENDING_CLOSE_ATTESTATION':
        return classified['wait']
    if classified['status'] == 'HISTORICAL_SOURCE_FRONTIER':
        return classified['history']
    return _verified_result(classified)


def advance(conn, *, through, observation_id, starting_cash, prepared_binding=None, committed=None):
    """Pin publication and behavioral ownership through both durable commits."""
    try:
        inputs.require_schemas(conn)
        context = initial._context(observation_id, starting_cash)
        with journal.writer_lock(conn):
            with inputs.pinned(conn) as pub:
                binding = snapshots._bound(conn, pub)
                if through != pub.window_end:
                    raise Refused("ROLLING_RUNTIME_TARGET_CHANGED")
                if prepared_binding is not None and any(
                        prepared_binding.get(key) != value for key, value in binding.items()):
                    raise Refused("ROLLING_PREPARATION_PUBLICATION_CHANGED")
                inputs.validate_status(conn, pub)
                if origin.read(conn) is None:
                    candidate = initial.initialize(conn, observation_id=observation_id, starting_cash=starting_cash)
                else:
                    checkpoint, observer, candidate, attested, _ = _closure(conn, context)
                    if checkpoint.session == through:
                        _current(conn, checkpoint, pub)
                        if attested is not None:
                            return _result(candidate, attested)
                        # Candidate already committed; do not replay its transition.
                        conn.commit()  # Finish only the retained-candidate validation read.
                    else:
                        if attested is None:
                            raise Refused("ROLLING_CANDIDATE_MUST_BE_ATTESTED_FIRST")
                        if calendar.next_session(checkpoint.session) != through:
                            raise Refused("ROLLING_RUNTIME_SESSION_GAP")
                        initial._timing(conn, through)
                        candidate = daily.commit_next(
                            conn, checkpoint=checkpoint, observer=observer, prior=candidate,
                            pub=pub, binding=binding, context=context)
                # Every path reaching here has a durable checkpoint. This clock
                # sample happens strictly after that commit or restart read.
                if committed is not None:
                    committed()
                completed = initial._timing(conn, through)
                # Loading a retained predecessor binds its book provenance.
                # Re-read the process identity after a policy transition so the
                # new checkpoint is authenticated under its admitted target.
                context = initial._context(observation_id, starting_cash)
                checkpoint, _, restored, attested, retained_previous = _closure(conn, context)
                if attested is not None:
                    return _result(restored, attested)
                previous = retained_previous
                report = _current(conn, checkpoint, pub)
                timing = dict(checkpoint.precommit_timing, schema="sentinel.shadow-session-timing/1",
                              candidate_committed_at=completed["observed_at"])
                shadow._timing_proof(timing, decision_session=through, committed=True,
                                     where="rolling runtime post-commit timing")
                backup_runtime_authority.require(conn, operation="rolling runtime attestation")
                value = authority.Authority(
                    observation_id=observation_id, session=through,
                    checkpoint_sha256=digest(checkpoint.model_dump(by_alias=True)),
                    record_sha256=checkpoint.record_sha256, state_sha256=checkpoint.state_sha256,
                    input_sha256=digest(checkpoint.input_value), runtime_sha256=digest(checkpoint.runtime_identity),
                    publication_sha256=digest(checkpoint.publication),
                    previous_authority_sha256=digest(previous.model_dump(by_alias=True)) if previous else None,
                    previous_record_sha256=previous.record_sha256 if previous else None,
                    readiness_sha256=digest(asdict(report)), timing=timing,
                    pitr=publication._publication_recovery_target(conn))
                initial._timing(conn, through)
                authority.append(conn, value)
                from sentinel.feed import readiness, readers
                readiness.save_snapshot(
                    conn, readers.bound_readiness(pub, report), commit=False)
                conn.commit()
                if committed is not None:
                    committed()
                return _result(candidate, value)
    except BaseException:
        conn.rollback()
        raise


def _refresh_unchanged_health(conn, result, verified_inventory):
    """Repair only the auxiliary hint under a short, nonfinancial writer lock."""
    import os, sys
    if os.environ.get('SENTINEL_FEED_SERVICE_MODE') != 'SHADOW':
        return
    try:
        from sentinel import shadow_health_projection as health, shadow_service
        config = shadow_service.ShadowServiceConfig.from_env()
        def unavailable(_):
            raise ValueError('verified origin health projection is unavailable')
        try:
            health.health(config, fallback=unavailable)
            return
        except Exception:
            pass
        # This writes no financial state. Full content verification completed
        # outside this lock and supplied its pinned snapshot's row inventory.
        with journal.writer_lock(conn, recovery_only=True):
            current_inventory, present = health._inventory(conn)
            if not present or current_inventory != verified_inventory:
                raise Refused('shadow inventory changed after read-only verification')
            health.publish(config, result.to_dict(), conn)
    except Exception as exc:
        print('WARNING: shadow health projection unavailable: ' +
              type(exc).__name__, file=sys.stderr, flush=True)
    finally:
        conn.rollback()


def prepare_adjacent(conn, *, previous, through, acquisition_deadline, continuation=False):
    """The common data-only advance after classifying the durable predecessor."""
    from sentinel import shadow_budget
    if calendar.next_session(previous) != through:
        raise Refused("ROLLING_RUNTIME_SESSION_GAP")
    initial._timing(conn, through)
    conn.rollback()
    shadow_budget.require_remaining(acquisition_deadline)
    return inputs._prepare(conn, target_session=through, absolute_deadline=acquisition_deadline,
                           continuation=continuation)


def service_advance(conn, *, through, observation_id, starting_cash, acquisition_deadline=None):
    """Acquire only after checking the previous runtime authority and adjacency."""
    from sentinel import shadow_budget
    if acquisition_deadline is None:
        acquisition_deadline = shadow_budget.cutoff()
    classified = classify(conn, observation_id=observation_id, starting_cash=starting_cash,
                          structural_only=True, unchanged_through=through)
    if classified["status"] == "VERIFIED_UNCHANGED":
        result = classified['result']
        # The canonical report was measured under the completed read-only pin.
        # This auxiliary INSERT renews evidence, never the life of an old PASS.
        from sentinel.feed import readiness
        readiness.save_snapshot(conn, classified['_readiness_snapshot'])
        _refresh_unchanged_health(conn, result, classified['inventory_sha256'])
        return result
    if classified['status'] == 'NOT_STARTED':
        context = initial._context(observation_id, starting_cash)
        from sentinel.core import window_policy
        opened, _ = calendar.session_window(calendar.next_session(through))
        late = initial._now(conn) >= opened
        conn.rollback()
        if late and window_policy.formed(context['strategy']):
            initial.initialize(conn, observation_id=observation_id, starting_cash=starting_cash)
            from sentinel import rolling_recovery
            return rolling_recovery.advance_one(conn, through=through,
                observation_id=observation_id, starting_cash=starting_cash)
    prepared = None
    if classified["status"] in {"ATTESTED_STRUCTURAL", "RECONSTRUCTED_STRUCTURAL", "RECONSTRUCTION_REQUIRED"}:
        previous = classified["latest_session"]
        next_step = previous if classified["status"] == "RECONSTRUCTION_REQUIRED" else calendar.next_session(previous)
        opened, _ = calendar.session_window(calendar.next_session(next_step))
        expired = initial._now(conn) >= opened
        conn.rollback()
        if next_step <= through and expired:
            from sentinel import rolling_recovery
            return rolling_recovery.advance_one(conn, through=through,
                observation_id=observation_id, starting_cash=starting_cash)
        if classified["status"] == "RECONSTRUCTED_STRUCTURAL" and previous == through:
            from sentinel.rolling_reconstruction_evidence import InputsUnavailable
            raise InputsUnavailable("NEXT_FRESH_SESSION_REQUIRED:" + next_step)
        if previous != through:
            if classified["status"] == "RECONSTRUCTION_REQUIRED":
                raise Refused("ROLLING_RUNTIME_SESSION_GAP")
            prepared = prepare_adjacent(conn, previous=previous, through=through,
                acquisition_deadline=acquisition_deadline, continuation=True)
    # A missing selected-only identity may warrant a fresh broker-free action
    # observation. The first failed transition rolls back before source work;
    # the second attempt consumes only the exact newly published correction.
    def commit(prepared_binding):
        with journal.writer_lock(conn):
            def committed():
                import os, sys
                if os.environ.get('SENTINEL_FEED_SERVICE_MODE') != 'SHADOW':
                    return
                try:
                    from sentinel import shadow_health_renewal, shadow_service, shadow_supervisor
                    config = shadow_service.ShadowServiceConfig.from_env()
                    shadow_health_renewal.publish(config, conn, session=through,
                        owner=shadow_supervisor._close_worker(config))
                except Exception as exc:
                    conn.rollback()  # Failed renewal reads follow a durable commit.
                    print('WARNING: shadow health renewal handoff unavailable: ' +
                          type(exc).__name__, file=sys.stderr, flush=True)
            result = advance(conn, through=through, observation_id=observation_id,
                             starting_cash=starting_cash, prepared_binding=prepared_binding, committed=committed)
            import os, sys
            if os.environ.get('SENTINEL_FEED_SERVICE_MODE') == 'SHADOW':
                try:
                    from sentinel import shadow_health_projection, shadow_service
                    shadow_health_projection.publish(
                        shadow_service.ShadowServiceConfig.from_env(), result.to_dict(), conn)
                except Exception as exc:
                    conn.rollback()  # Authority is already durable; discard auxiliary reads.
                    print('WARNING: shadow health projection unavailable: ' +
                          type(exc).__name__, file=sys.stderr, flush=True)
        return result

    from sentinel.core.window_continuity import MergerActionPending, SelectedWitnessPricePending
    try:
        return commit(prepared)
    except (MergerActionPending, SelectedWitnessPricePending) as pending:
        conn.rollback()
        opened, _ = calendar.session_window(calendar.next_session(through))
        opened = opened.astimezone(timezone.utc)
        if shadow_budget.now() >= opened:
            raise  # A later source may recover state, never this missed open.
        deadline = min(acquisition_deadline, opened)
        shadow_budget.require_remaining(deadline)
        correction = ({'security_id': pending.security_id,
                       'prior_state_sha256': pending.prior_state_sha256}
                      if isinstance(pending, SelectedWitnessPricePending) else None)
        try:
            refreshed = inputs._prepare(conn, target_session=through,
                absolute_deadline=deadline, continuation=True, force_action_reobserve=True,
                **({'price_completion_intent': correction} if correction else {}))
        except Exception as exc:
            from sentinel.feed.operational_snapshot import OperationalSnapshotRefused
            if (correction is not None and isinstance(exc, OperationalSnapshotRefused)
                    and str(exc) == 'SAME_SESSION_PRICE_COMPLETION_REQUIRED'):
                raise pending from exc
            raise
        return commit(refreshed)
