"""Rolling GO data preparation and read-only evidence; no runtime authority."""
from __future__ import annotations

from contextlib import contextmanager
from statistics import median

from sentinel import rolling_checkpoint
from sentinel.core.rolling_inputs import cold_start_inputs, readiness_inputs, summarize_readiness
from sentinel.feed import calendar, operational_snapshot as snapshots, publication
from sentinel.feed import preparation_wait, rolling_jobs, runtime_schema, writer_schedule
from sentinel.feed.rolling_contract import digest
from sentinel.feed.readiness_impl import Readiness, PASS, FAIL, MIN_FRONTIER_POPULATION_RATIO
from sentinel.feed.authority import MIN_FRONTIER_DOMAIN_COVERAGE
from sentinel.strategy import production_strategy

SCHEMA = "sentinel.rolling-go-inputs/1"
SCOPE = "ROLLING_CURRENT_INPUTS_ONLY"


class RollingGoRefused(RuntimeError):
    pass


class RollingSourceFrontierPending(RollingGoRefused):
    """Authenticated inputs trail only the current source-final close."""

    def __init__(self, detail, *, status_binding=None, available_session=None,
                 target_session=None):
        super().__init__(detail)
        self.status_binding = status_binding
        self.available_session = available_session
        self.target_session = target_session


def _require_ready(report, *, available_session, target, status_binding=None):
    if report.ready:
        return
    detail = "ROLLING_INPUTS_NOT_READY: " + ", ".join(c.name for c in report.failures)
    if ([c.name for c in report.failures] == ['rolling source-final frontier']
            and str(available_session) < str(target)):
        raise RollingSourceFrontierPending(detail, status_binding=status_binding,
            available_session=str(available_session), target_session=str(target))
    raise RollingGoRefused(detail)


def current(conn):
    """Explicit version-dispatched inspection; legacy readers stay unchanged."""
    return snapshots._current(conn)


def is_rolling(pub):
    return pub is not None and "rolling_snapshot" in pub.evidence


@contextmanager
def pinned(conn):
    with publication._core.pinned(conn, commit=False) as pub:
        publication._validate_publication(conn, pub, allow_snapshot=True)
        from sentinel.feed import readiness_scope
        with readiness_scope.pinned(conn, pub):
            yield pub


def require_first_deployment(conn):
    # Never reinterpret failed-attempt rows as a new book or remove evidence.
    rolling_checkpoint.require_fresh(conn)


def require_schemas(conn):
    """Validate both contracts from the same catalog before taking the publication pin."""
    runtime_schema.require_execution_schemas(conn)


def validate(conn, pub, *, now=None):
    """Verify selected content under the caller's schema-checked publication pin."""
    instant = now or snapshots._now()
    return _validate(conn, pub, target=snapshots.source_final_session(instant))


def validate_status(conn, pub, *, now=None):
    """Same readiness contract, with counts instead of retained strategy bars."""
    instant = now or snapshots._now()
    target = snapshots.source_final_session(instant)
    binding, summary, report = _assess(conn, pub, target=target, summary_only=True)
    _require_ready(report, available_session=summary.session, target=target,
                   status_binding=binding)
    return binding, report


def validate_reconstruction(conn, pub, *, summary_only=False):
    """Historical data readiness under actual authenticated availability evidence."""
    from sentinel import rolling_reconstruction_evidence
    rolling_reconstruction_evidence.require_inputs(conn, pub)
    return _validate(conn, pub, target=pub.window_end, summary_only=summary_only)


def _validate(conn, pub, *, target, summary_only=False):
    binding, material, report = _assess(conn, pub, target=target, summary_only=summary_only)
    _require_ready(report, available_session=material.session, target=target)
    return binding, material, report


def assessment(conn, pub, *, now=None):
    """Report failed clauses without converting integrity failures to readiness."""
    instant = now or snapshots._now()
    return _assess(conn, pub, target=snapshots.source_final_session(instant), summary_only=True)[2]


def _assessment_snapshot(conn, pub):
    """Recognize only the owning reader's exact stable PostgreSQL transaction."""
    from sentinel.feed import readiness_scope
    pin = readiness_scope.capture(conn)
    if pin is None or pin.owner is not conn or pin.publication_object.version != pub.version:
        return None
    snapshot = conn.execute(
        "SELECT transaction_timestamp(),pg_current_snapshot()::text,current_user "
        "WHERE current_setting('transaction_read_only')='on' "
        "AND current_setting('transaction_isolation') IN ('repeatable read','serializable') "
        "AND current_setting('session_replication_role')='origin' "
        "AND pg_current_xact_id_if_assigned() IS NULL AND pg_my_temp_schema()=0 "
        "AND current_schemas(true)=ARRAY['pg_catalog','public']::name[]").fetchone()
    if snapshot is None:
        return None
    readiness_scope.require_owned_publication(conn, pub)
    return id(pin), snapshot


def _assess(conn, pub, *, target, summary_only=False):
    from sentinel.feed import readiness_scope
    readiness_scope.require(conn)
    snapshot = _assessment_snapshot(conn, pub)
    if snapshot is None:
        binding = snapshots._bound(conn, pub)
    else:
        binding, manifest = snapshots._bound_and_manifest(conn, pub)
    snapshots.require_supersession(conn, pub)
    _, strategy = production_strategy()
    request = rolling_jobs.status(conn, binding["job_id"])["request"]
    if request["strategy_sha256"] != digest(strategy):
        from sentinel.feed.generation_admission import admitted
        if not admitted(conn,pub,strategy):
            from sentinel.runtime_admission import retained_publication_strategy
            retained_strategy = retained_publication_strategy(conn, pub)
            if retained_strategy is None or request["strategy_sha256"] != digest(retained_strategy):
                raise RollingGoRefused("ROLLING_DATA_GENERATION_STRATEGY_ADMISSION_REQUIRED")
    if snapshot is None:
        return _assess_material(conn, pub, target=target, summary_only=summary_only)
    result = _material_report(conn, pub, binding, target=target, summary_only=summary_only,
                              provider=manifest.provider)
    if _assessment_snapshot(conn, pub) != snapshot:
        raise publication.CorpusIncoherent('READINESS_ASSESSMENT_SNAPSHOT_CHANGED')
    return result


def _assess_material(conn, pub, *, target, summary_only=False):
    """Data-only evidence; acquisition strategy does not define source facts."""
    from sentinel.feed import readiness_scope
    readiness_scope.require(conn)
    binding = snapshots._bound(conn, pub)
    return _material_report(conn, pub, binding, target=target, summary_only=summary_only)


def _material_report(conn, pub, binding, *, target, summary_only, provider=None):
    from sentinel.feed import readiness_scope
    if publication.chain_gaps(conn):
        raise RollingGoRefused("ROLLING_PUBLICATION_CHAIN_GAP")
    reader = readiness_inputs if summary_only else cold_start_inputs
    load = lambda: reader(conn, candidate_id=binding["candidate_id"], snapshot_id=binding["snapshot_id"])
    if summary_only:
        material = readiness_scope.material(conn, pub, load)
    else:
        material = load()
    summary = material if summary_only else summarize_readiness(material)
    report = Readiness()
    report.add("rolling source-final frontier", PASS if material.session == target else FAIL,
               f"snapshot {material.session}; source-final frontier {target}")
    report.add("rolling immutable input closure", PASS,
               "receipt, sealed content, independent coverage, calendar, references and actions verified")
    defensive_complete = all(
        getattr(row, name) is not None and getattr(row, name) > 0
        for row in material.benchmarks[-2:]
        for name in ("bil_open_signal", "bil_close_signal", "bil_close_adjusted", "bil_close_unadjusted"))
    report.add("rolling current BIL domains", PASS if defensive_complete else FAIL,
               "current and preceding defensive price domains")
    frontier = summary.counts.get(summary.session, 0)
    prior_counts = [summary.counts[day] for day in summary.warmup_sessions[-20:]]
    baseline = median(prior_counts)
    report.add("rolling frontier population", PASS if frontier and frontier >= baseline * MIN_FRONTIER_POPULATION_RATIO else FAIL,
               "current cross-section compared with the preceding 20 sessions",
               {"frontier": frontier, "recent_median": baseline})
    for name in ("signal_close", "raw_close", "raw_open", "volume"):
        share = summary.frontier_positive[name] / frontier if frontier else 0
        report.add("rolling frontier " + name, PASS if share >= MIN_FRONTIER_DOMAIN_COVERAGE else FAIL,
                   "positive canonical domain coverage", share)
    for name in ("signal_close", "raw_close", "raw_open", "volume"):
        total = sum(summary.counts[day] for day in summary.warmup_sessions)
        share = summary.warmup_positive[name] / total if total else 0
        report.add("rolling warmup " + name, PASS if share >= .9 else FAIL,
                   "positive canonical domain coverage over the complete warmup", share)
    if provider is None:
        from sentinel.feed import rolling_store
        provider = rolling_store.manifest(conn, binding["candidate_id"]).provider
    if provider == "ALPACA_OPENFIGI":
        report.add("rolling issuer references", PASS,
                   "Alpaca asset IDs and OpenFIGI ordinary-equity admission; no issuer-family claim")
    else:
        report.add("rolling issuer references", PASS if summary.related_issuers else FAIL,
                   "current reference bundle includes related-ticker issuer evidence")
    return binding, material, report


def readiness(conn, *, now=None):
    """Call inside the caller's read-only transaction; never save a verdict."""
    with pinned(conn) as pub:
        _, report = validate_status(conn, pub, now=now)
        return report


def deadline_from_host(value):
    """Require an explicit UTC cutoff on the host-managed GO path."""
    from datetime import datetime, timedelta
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() != timedelta(0):
            raise ValueError
    except (TypeError, ValueError):
        raise RollingGoRefused("GO_PREPARATION_DEADLINE_INVALID") from None
    return result


def prepare(conn, *, target_session, budget_seconds=3600, resume_job_id=None,
            absolute_deadline=None):
    """First-deployment coordinator; retry reuses the durable exact request."""
    try:
        require_schemas(conn)
        require_first_deployment(conn)
        return _prepare(conn, target_session=target_session, budget_seconds=budget_seconds,
                        wait=True, resume_job_id=resume_job_id, absolute_deadline=absolute_deadline)
    except BaseException as exc:
        if not writer_schedule.connection_discarded(exc):
            conn.rollback()
        raise


def _prepare(conn, *, target_session, budget_seconds=3600, wait=False, resume_job_id=None,
             absolute_deadline=None, continuation=False, force_action_reobserve=False,
             price_completion_intent=None):
    """Shared acquisition; callers first prove fresh or attested runtime state."""
    try:
        if target_session != snapshots.source_final_session():
            raise RollingGoRefused("ROLLING_SOURCE_FINAL_TARGET_CHANGED")
        pub = current(conn)
        if is_rolling(pub) and pub.window_end == target_session:
            from sentinel.feed import rolling_store
            _, strategy = production_strategy()
            binding = snapshots._bound(conn, pub)
            manifest = rolling_store.manifest(conn, binding['candidate_id'])
            actual = manifest.window
            expected = snapshots.acquisition_window(conn, digest(strategy))
            # A pre-existing 300-session snapshot cannot silently satisfy fresh
            # Owned55 formation. Once an origin exists its original larger
            # generation remains usable until the next daily publication.
            from sentinel.feed.rolling_contract import FormationWindow
            from sentinel.core import window_policy
            from sentinel.feed.rolling_builder import ALPACA_NORMALIZATION
            from sentinel.feed.alpaca_source import SOURCE as ALPACA_SOURCE
            request = rolling_jobs.status(conn, binding['job_id'])['request']
            if (manifest.provider == 'ALPACA_NASDAQ'
                    or (manifest.provider == 'ALPACA_OPENFIGI'
                        and (manifest.normalization_version != ALPACA_NORMALIZATION
                             or rolling_store.load_evidence(conn, manifest.source_evidence_sha256).get('schema')
                                != ALPACA_SOURCE))
                    or (actual != expected and (window_policy.enabled(strategy)
                                                or isinstance(expected, FormationWindow)))):
                pub = None
        if (not force_action_reobserve and price_completion_intent is None and is_rolling(pub)
                and pub.window_end == target_session):
            with pinned(conn) as held:
                binding = snapshots._bound(conn,held)
                original = rolling_jobs.status(conn,binding['job_id'])['request']['strategy_sha256']
                _, selected = production_strategy()
                if original != digest(selected):
                    from sentinel.feed.generation_admission import admit_current
                    binding, _ = admit_current(conn,held,strategy=selected,target=target_session)
                elif not continuation:
                    binding, _ = validate_status(conn, held)
            conn.commit()
            return {"schema": SCHEMA, "status": "ALREADY_CURRENT", **binding}
        _, strategy = production_strategy()
        job = snapshots.enqueue(conn, strategy_sha256=digest(strategy),
                                dependencies_sha256=digest({"scope": SCHEMA}),
                                budget_seconds=budget_seconds, resume_job_id=resume_job_id,
                                absolute_deadline=absolute_deadline,
                                price_completion_intent=price_completion_intent)
        conn.commit()
        def check_target():
            if target_session != snapshots.source_final_session():
                raise RollingGoRefused("ROLLING_SOURCE_FINAL_TARGET_CHANGED")

        binding = (preparation_wait.run(conn, job, prepare=snapshots.prepare,
                                        check_target=check_target)
                   if wait else preparation_wait.once(conn, job, prepare=snapshots.prepare,
                                                      check_target=check_target))
        if not continuation:
            with pinned(conn) as held:
                checked, _ = validate_status(conn, held)
                if checked != binding or held.window_end != target_session:
                    raise RollingGoRefused("ROLLING_PREPARATION_PUBLICATION_CHANGED")
            conn.commit()
        return {"schema": SCHEMA, "status": "PUBLISHED", **binding}
    except BaseException as exc:
        if not writer_schedule.connection_discarded(exc):
            conn.rollback()
        raise
