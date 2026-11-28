"""Dated reconstruction evidence; never prospective execution authority."""
from datetime import datetime, timezone

from sentinel import rolling_initialization as initial, shadow_runtime
from sentinel.feed import calendar, publication, operational_snapshot

SCHEMA = "sentinel.rolling-reconstruction-timing/1"
STATUS = "RECONSTRUCTED_AFTER_OPEN"


class InputsUnavailable(RuntimeError):
    """A named historical input dependency is unavailable; preserve the book."""


def timing(conn, session):
    following = calendar.next_session(session)
    opened, _ = calendar.session_window(following)
    value = dict(schema=SCHEMA, status=STATUS, decision_session=session,
                 execution_session=following, execution_open_at=opened.isoformat(),
                 observed_at=initial._now(conn).astimezone(timezone.utc).isoformat())
    validate_timing(value, session)
    return value


def validate_timing(value, session):
    following = calendar.next_session(session)
    opened, _ = calendar.session_window(following)
    try:
        observed = datetime.fromisoformat(value["observed_at"])
        valid = (set(value) == {"schema", "status", "decision_session", "execution_session",
                               "execution_open_at", "observed_at"}
                 and value["schema"] == SCHEMA and value["status"] == STATUS
                 and value["decision_session"] == session and value["execution_session"] == following
                 and datetime.fromisoformat(value["execution_open_at"]) == opened
                 and observed.utcoffset() is not None and observed >= opened)
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise initial.RollingColdStartRefused("RECONSTRUCTION_TIMING_INVALID")


def require_dated(conn, pub):
    publication._validate_publication(conn, pub, allow_snapshot=True)
    row = conn.execute("SELECT published_at FROM sentinel_corpus_publications WHERE version=%s",
                       (pub.version,)).fetchone()
    opened, _ = calendar.session_window(calendar.next_session(pub.window_end))
    if row is None or not shadow_runtime.publication_not_before(pub.window_end) <= row[0] < opened:
        raise InputsUnavailable("DATED_PUBLICATION_REQUIRED:" + pub.window_end)
    binding = operational_snapshot._bound(conn, pub)
    if conn.execute("SELECT 1 FROM sentinel_snapshot_retirements WHERE candidate_id=%s",
                    (binding["candidate_id"],)).fetchone():
        raise InputsUnavailable("RETIRED_PUBLICATION_REQUIRED:" + pub.window_end)
    return binding


def require_inputs(conn, pub, *, expected_strategy_sha256=None):
    """Accept explicitly marked current-information recovery or strict dated inputs."""
    marker = pub.evidence.get('operational_recovery')
    if marker is None:
        if expected_strategy_sha256 is not None:
            raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED')
        try:
            return require_dated(conn, pub)
        except InputsUnavailable as exc:
            if not str(exc).startswith('DATED_PUBLICATION_REQUIRED:'):
                raise
        # Forming a current-information origin after the next open is state
        # preparation. It cannot be promoted to prospective execution evidence.
        from sentinel.feed import rolling_jobs
        from sentinel.feed.rolling_contract import CurrentFormationWindow, digest
        from sentinel.strategy import production_strategy
        binding = operational_snapshot._bound(conn, pub)
        request = rolling_jobs.PreparationRequest.model_validate(
            rolling_jobs.status(conn, binding['job_id'])['request'])
        if (type(request.window) is not CurrentFormationWindow
                or request.strategy_sha256 != digest(production_strategy()[1])
                or request.cursor is not None):
            raise InputsUnavailable('DATED_PUBLICATION_REQUIRED:' + pub.window_end)
        operational_snapshot.require_alpaca_openfigi(conn, pub)
        if conn.execute('SELECT 1 FROM sentinel_snapshot_retirements WHERE candidate_id=%s',
                        (binding['candidate_id'],)).fetchone():
            raise InputsUnavailable('RETIRED_PUBLICATION_REQUIRED:' + pub.window_end)
        return binding
    publication._validate_publication(conn, pub, allow_snapshot=True)
    binding = operational_snapshot._bound(conn, pub)
    from sentinel.feed import rolling_jobs
    request = rolling_jobs.PreparationRequest.model_validate(rolling_jobs.status(conn, binding['job_id'])['request'])
    from sentinel.feed.rolling_contract import PriceWindow, digest
    from sentinel.strategy import production_strategy
    selected_strategy_sha256 = (digest(production_strategy()[1]) if expected_strategy_sha256 is None
                                else expected_strategy_sha256)
    row = conn.execute('SELECT published_at FROM sentinel_corpus_publications WHERE version=%s', (pub.version,)).fetchone()
    if (row is None or marker != {
            'schema':'sentinel.current-information-recovery-inputs/1',
            'policy':'CURRENT_INFORMATION_RECOVERY_V1', 'cursor':str(request.cursor),
            'session':pub.window_end, 'observed_at':row[0].isoformat(),
            'historical_availability_claim':False, 'broker_authority':False}
            or request.cursor is None or calendar.next_session(str(request.cursor)) != pub.window_end
            or type(request.window) is not PriceWindow
            or request.strategy_sha256 != selected_strategy_sha256):
        raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED')
    witness = pub.evidence.get('selected_witness_recovery')
    intent = request.price_completion_intent
    if (intent is None) != (witness is None):
        raise InputsUnavailable('CURRENT_INFORMATION_SELECTED_WITNESS_BINDING_CHANGED')
    if intent is not None and (not isinstance(witness, dict)
            or set(witness) != {'selected_security_id', 'prior_state_sha256',
                                'checkpoint_record_sha256', 'source_predecessor_version'}
            or witness['selected_security_id'] != intent.security_id
            or witness['prior_state_sha256'] != intent.prior_state_sha256
            or not isinstance(witness['checkpoint_record_sha256'], str)
            or len(witness['checkpoint_record_sha256']) != 64
            or type(witness['source_predecessor_version']) is not int
            or not 0 < witness['source_predecessor_version'] < pub.version):
        raise InputsUnavailable('CURRENT_INFORMATION_SELECTED_WITNESS_BINDING_CHANGED')
    operational_snapshot.require_alpaca_openfigi(conn, pub)
    if conn.execute('SELECT 1 FROM sentinel_snapshot_retirements WHERE candidate_id=%s',
                    (binding['candidate_id'],)).fetchone():
        raise InputsUnavailable('RETIRED_PUBLICATION_REQUIRED:' + pub.window_end)
    return binding


def select_recovery(conn, *, session, previous_version, cursor, prior_state_sha256,
                    prior_strategy):
    """Find a marked source for an unconsumed decision after a lost reply."""
    from sentinel.feed.rolling_contract import digest
    from sentinel.feed import rolling_jobs
    from sentinel.strategy import production_strategy
    from sentinel import economic_migration

    opened, _ = calendar.session_window(calendar.next_session(session))
    rows = conn.execute(
        "SELECT p.version,p.previous_version,p.run_id,p.window_start,p.window_end,"
        "p.evidence,p.published_at FROM sentinel_corpus_publications p "
        "WHERE p.window_end=%s AND p.version>%s "
        "AND p.evidence ? 'operational_recovery' ORDER BY p.version DESC LIMIT 1",
        (session, previous_version)).fetchall()
    for row in rows:
        pub = publication.Publication(int(row[0]), row[1], str(row[2]) if row[2] else None,
                                      str(row[3]), str(row[4]), row[5])
        if conn.execute(
                'SELECT 1 FROM sentinel_corpus_publications '
                'WHERE window_end=%s AND version>%s LIMIT 1',
                (session, pub.version)).fetchone() is not None:
            raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_NEWER_TARGET_PUBLICATION:' + session)
        if row[6] < opened:
            raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_TOO_EARLY:' + session)
        if pub.evidence.get('operational_supersession') is not None:
            operational_snapshot.require_supersession(conn, pub)
        selected_strategy = production_strategy()[1]
        stale_prior_strategy = False
        try:
            binding = require_inputs(conn, pub)
        except InputsUnavailable as exc:
            if (str(exc) != 'CURRENT_INFORMATION_RECOVERY_BINDING_CHANGED'
                    or digest(prior_strategy) == digest(selected_strategy)
                    or not economic_migration.compatible(prior_strategy, selected_strategy)):
                raise
            # Recheck the entire latest marked publication under the exact
            # retained prior strategy. Any malformed marker or source still refuses.
            binding = require_inputs(conn, pub,
                expected_strategy_sha256=digest(prior_strategy))
            stale_prior_strategy = True
        request = rolling_jobs.PreparationRequest.model_validate(
            rolling_jobs.status(conn, binding['job_id'])['request'])
        if (str(request.cursor) != cursor
                or request.strategy_sha256 != (digest(prior_strategy) if stale_prior_strategy
                                               else digest(selected_strategy))):
            raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_CURSOR_CHANGED')
        if (request.price_completion_intent is not None
                and request.price_completion_intent.prior_state_sha256 != prior_state_sha256):
            raise InputsUnavailable('CURRENT_INFORMATION_SELECTED_WITNESS_STATE_CHANGED')
        if stale_prior_strategy:
            raise InputsUnavailable('CURRENT_INFORMATION_RECOVERY_STALE_STRATEGY')
        return pub, binding
    return None


def select(conn, *, session, previous_version):
    from sentinel.feed.rolling_contract import digest
    from sentinel.strategy import production_strategy
    opened, _ = calendar.session_window(calendar.next_session(session))
    # Include the original publication and each permitted correction edge.
    max_publications = operational_snapshot.MAX_SAME_SESSION_CORRECTION_EDGES + 1
    rows = conn.execute(
        "SELECT p.version,p.previous_version,p.run_id,p.window_start,p.window_end,p.evidence,p.published_at "
        "FROM sentinel_corpus_publications p "
        "JOIN sentinel_operational_snapshots s ON s.publication_version=p.version "
        "JOIN sentinel_snapshot_jobs j ON j.job_id=s.job_id "
        "WHERE p.window_end=%s AND p.version>%s "
        "AND p.published_at >= %s "
        "AND j.request->>'strategy_sha256'=%s ORDER BY p.version LIMIT %s",
        (session, previous_version, shadow_runtime.publication_not_before(session),
         digest(production_strategy()[1]), max_publications + 1)).fetchall()
    if len(rows) > max_publications:
        raise InputsUnavailable(f'AMBIGUOUS_DATED_PUBLICATION:{session}')
    candidates = []
    for row in rows:
        pub = publication.Publication(int(row[0]), row[1], str(row[2]) if row[2] else None,
                                      str(row[3]), str(row[4]), row[5])
        predecessor = operational_snapshot.require_supersession(conn, pub)
        candidates.append((pub, row[6], predecessor))
    if not candidates:
        raise InputsUnavailable(f'MISSING_DATED_PUBLICATION:{session}')
    for older, newer in zip(candidates, candidates[1:]):
        if (newer[2] is None or newer[2].version != older[0].version
                or newer[0].previous_version != older[0].version
                or newer[1] < older[1]):
            raise InputsUnavailable(f'AMBIGUOUS_DATED_PUBLICATION:{session}')
    tip, observed_at, _ = candidates[-1]
    if observed_at >= opened:
        # Later terms cannot be claimed as available before the missed open;
        # an older source superseded by them is no dated trading authority.
        raise InputsUnavailable(f'MISSING_DATED_PUBLICATION:{session}')
    return tip, require_dated(conn, tip)
