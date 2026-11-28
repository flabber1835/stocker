"""One preserved-state historical step per service wake. No broker authority."""
from dataclasses import asdict, replace

from sentinel import backup_runtime_authority, rolling_initialization as initial
from sentinel import rolling_daily as daily, rolling_daily_checkpoint as checkpoints
from sentinel import rolling_authority as authority, rolling_reconstruction_evidence as evidence
from sentinel.execution import journal
from sentinel.feed import calendar, rolling_go_inputs as inputs, operational_snapshot as snapshots, publication, writer_schedule
from sentinel.feed.rolling_contract import digest


def result_with_receipt(result, receipt):
    return replace(result, verification_scope=receipt.scope,
                   runtime_authority_sha256=digest(receipt.model_dump(by_alias=True)))


def advance_one(conn, *, through, observation_id, starting_cash):
    """Recover a trailing candidate or advance exactly one expired session."""
    from sentinel import rolling_runtime as runtime
    try:
        inputs.require_schemas(conn)
        context = initial._context(observation_id, starting_cash)
        _prepare_missing(conn, context=context, through=through)
        with journal.writer_lock(conn), snapshots.pinned(conn, commit=False):
            checkpoint, observer, prior, attested, previous = runtime._closure(conn, context)
            if checkpoint.session == through and isinstance(attested, authority.ReconstructionReceipt):
                conn.rollback()
                return result_with_receipt(prior, attested)
            session = checkpoint.session if attested is None else calendar.next_session(checkpoint.session)
            if session > through:
                raise evidence.InputsUnavailable("NEXT_FRESH_SESSION_REQUIRED:" + session)
            evidence.timing(conn, session)  # No reconstruction before the actual cutoff.
            if attested is None:
                raw = checkpoint.publication
                pub = publication.Publication(raw["version"], raw["previous_version"], raw["run_id"],
                                              *raw["window"], raw["evidence"])
                evidence.require_inputs(conn, pub)
                result = prior
            else:
                recovered = evidence.select_recovery(conn, session=session,
                    previous_version=prior.state.data_version, cursor=checkpoint.session,
                    prior_state_sha256=prior.state.state_hash,
                    prior_strategy=prior.state.strategy_identity)
                if recovered is not None:
                    pub, binding = recovered
                else:
                    pub, binding = evidence.select(conn, session=session,
                                                   previous_version=prior.state.data_version)
                inputs.validate_reconstruction(conn, pub, summary_only=True)
                result = daily.commit_next(
                    conn, checkpoint=checkpoint, observer=observer, prior=prior, pub=pub, binding=binding,
                    context=context, checkpoint_type=checkpoints.ReconstructionCheckpoint, timing=evidence.timing)
            # The canonical commit is durable before this clock/receipt. Re-read
            # the closure so retries after a lost acknowledgement never replay it.
            checkpoint, _, restored, attested, previous = runtime._closure(conn, context)
            if attested is not None:
                return result_with_receipt(restored, attested)
            _, _, report = inputs.validate_reconstruction(conn, pub, summary_only=True)
            backup_runtime_authority.require(conn, operation="rolling reconstruction receipt")
            value = authority.ReconstructionReceipt(
                observation_id=observation_id, session=session,
                checkpoint_sha256=digest(checkpoint.model_dump(by_alias=True)),
                record_sha256=checkpoint.record_sha256, state_sha256=checkpoint.state_sha256,
                input_sha256=digest(checkpoint.input_value), runtime_sha256=digest(checkpoint.runtime_identity),
                publication_sha256=digest(checkpoint.publication),
                previous_authority_sha256=digest(previous.model_dump(by_alias=True)) if previous else None,
                previous_record_sha256=previous.record_sha256 if previous else None,
                readiness_sha256=digest(asdict(report)), timing=evidence.timing(conn, session),
                pitr=publication._publication_recovery_target(conn))
            authority.append(conn, value)
            conn.commit()
            return result_with_receipt(result, value)
    except BaseException as exc:
        if not writer_schedule.connection_discarded(exc):
            conn.rollback()
        raise


def _prepare_missing(conn, *, context, through):
    """Release the read pin before acquisition; freeze against the retained cursor."""
    from sentinel import rolling_runtime as runtime, shadow_budget
    from sentinel.core import window_policy
    from sentinel.feed import preparation_wait, price_completion
    if not window_policy.enabled(context['strategy']):
        return
    # Retained admission binds reader provenance; preserve the caller's target.
    context = dict(context)
    with snapshots.pinned(conn, commit=False):
        checkpoint, _, prior, attested, _ = runtime._closure(conn, context)
        if attested is None:
            conn.rollback()
            return
        session = calendar.next_session(checkpoint.session)
        if session > through:
            conn.rollback()
            return
        current = snapshots._current(conn)
        target_pub = None
        if current is not None:
            try:
                target_pub = price_completion._recovery_predecessor(conn, session=session,
                    lower=prior.state.data_version, upper=current.version)
            except price_completion.PriceCompletionRefused as exc:
                if str(exc) != 'CURRENT_INFORMATION_SELECTED_WITNESS_PREDECESSOR_MISSING':
                    raise
        gap = (price_completion.recovery_gap(conn, prior.state, target_pub,
                                            previous_binding=checkpoint.snapshot)
               if target_pub is not None else set())
        intent = ({'security_id': sorted(gap)[0],
                   'prior_state_sha256': prior.state.state_hash} if gap else None)
        stale_strategy_tip = False
        try:
            recovered = evidence.select_recovery(conn, session=session,
                previous_version=prior.state.data_version, cursor=checkpoint.session,
                prior_state_sha256=prior.state.state_hash,
                prior_strategy=prior.state.strategy_identity)
        except evidence.InputsUnavailable as exc:
            if str(exc) != 'CURRENT_INFORMATION_RECOVERY_STALE_STRATEGY':
                raise
            stale_strategy_tip = True
            recovered = None
        if recovered is not None and not gap:
            conn.rollback()
            return
        if not gap and not stale_strategy_tip:
            try:
                dated, _ = evidence.select(conn, session=session,
                                           previous_version=prior.state.data_version)
                if (current is None or dated.version != current.version
                        or not snapshots.superseded_source(conn, dated)):
                    conn.rollback()
                    return
                # The current /3 capture cannot establish newly required merger
                # semantics. Acquire a /4 current-information successor.
            except evidence.InputsUnavailable as exc:
                if not str(exc).startswith('MISSING_DATED_PUBLICATION:'):
                    raise
    conn.rollback()
    job = snapshots.enqueue_reconstruction(conn, session=session, cursor=checkpoint.session,
        strategy_sha256=digest(initial._context(context['observation_id'], context['starting_cash'])['strategy']),
        dependencies_sha256=digest('operational-recovery/1'),
        absolute_deadline=shadow_budget.cutoff(),
        price_completion_intent=intent)
    conn.commit()
    try:
        preparation_wait.run(conn, job, prepare=snapshots.prepare, check_target=lambda:None)
    except snapshots.OperationalSnapshotRefused as exc:
        if intent is not None and str(exc) == 'CURRENT_INFORMATION_SELECTED_WITNESS_PENDING':
            raise evidence.InputsUnavailable(str(exc)) from exc
        raise
