"""Bounded display cause witnesses; never financial verification authority."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import re
import uuid

from sentinel.panel import model, read_projection, review_store

SCHEMA = 'sentinel.dashboard-display-dependencies/2'
_LEGACY = 'sentinel.dashboard-display-dependencies/1'
_PARKED = 'sentinel.dashboard-display-dependencies/3'
_DIGEST = re.compile('[a-f0-9]{64}')
_VERSION = re.compile(r'\d+')
_TID = re.compile(r'\(\d+,\d+\)')


def _version(value):
    return (isinstance(value, list) and len(value) == 3
            and isinstance(value[0], str) and isinstance(value[1], str)
            and isinstance(value[2], str) and _VERSION.fullmatch(value[1])
            and _TID.fullmatch(value[2]))


def validate_basis(value):
    """Closed producer metadata; an empty basis retains legacy conservative reads."""
    if value == {}:
        return
    fields = {'schema', 'native', 'receipts', 'paper_revision', 'account_table', 'account_anchor'}
    schema = value.get('schema') if isinstance(value, dict) else None
    if isinstance(value, dict) and 'valuation_revision' in value:
        fields.add('valuation_revision')
        counter = value['valuation_revision']
        if (not isinstance(counter, list) or len(counter) != 3
                or not isinstance(counter[0], str) or str(uuid.UUID(counter[0])) != counter[0]
                or type(counter[1]) is not int or counter[1] < 0
                or not isinstance(counter[2], str) or not _VERSION.fullmatch(counter[2])):
            raise ValueError('display valuation revision malformed')
    if schema in (SCHEMA, _PARKED):
        fields.update(('observation_anchor', 'automation_lease'))
    if schema == _PARKED:
        fields.add('automation_parked')
    if (not isinstance(value, dict) or set(value) != fields
            or schema not in (SCHEMA, _LEGACY, _PARKED)
            or not isinstance(value['native'], dict) or set(value['native']) != {'SHADOW', 'PAPER'}
            or not all(isinstance(v, str) and _DIGEST.fullmatch(v) for v in value['native'].values())
            or not isinstance(value['receipts'], dict) or set(value['receipts']) != {'SHADOW', 'PAPER'}):
        raise ValueError('display dependency basis malformed')
    for token in value['receipts'].values():
        if token is not None and (not _version(token) or not _DIGEST.fullmatch(token[0])):
            raise ValueError('display receipt token malformed')
    revision = value['paper_revision']
    if (not isinstance(revision, list) or len(revision) != 3
            or not isinstance(revision[0], str) or str(uuid.UUID(revision[0])) != revision[0]
            or type(revision[1]) is not int or revision[1] < 0
            or not isinstance(revision[2], str) or not _VERSION.fullmatch(revision[2])):
        raise ValueError('display revision malformed')
    table = value['account_table']
    if (not isinstance(table, list) or len(table) != 2
            or not all(isinstance(v, str) and _VERSION.fullmatch(v) for v in table)):
        raise ValueError('display account table malformed')
    anchor = value['account_anchor']
    if anchor is not None and (not _version(anchor) or not _VERSION.fullmatch(anchor[0])):
        raise ValueError('display account anchor malformed')
    observation = value.get('observation_anchor')
    if observation is not None and (not isinstance(observation, list) or len(observation) != 5
            or not _version(observation[:3]) or not _VERSION.fullmatch(observation[0])
            or not all(isinstance(v, str) and _VERSION.fullmatch(v) for v in observation[3:])):
        raise ValueError('display observation anchor malformed')
    lease = value.get('automation_lease')
    if lease is not None and (not isinstance(lease, list) or len(lease) != 4
            or not isinstance(lease[0], str) or not lease[0]
            or any(type(v) is not int or v < 1 for v in lease[1:3])
            or not isinstance(lease[3], str) or datetime.fromisoformat(lease[3]).utcoffset() != timedelta(0)):
        raise ValueError('display automation lease malformed')
    if schema == _PARKED:
        parked = value['automation_parked']
        if (lease is not None or not isinstance(parked, list) or len(parked) != 5
                or not isinstance(parked[0], str) or not parked[0]
                or any(type(item) is not int or item < 1 for item in parked[1:3])
                or not all(isinstance(item, str) and datetime.fromisoformat(item).utcoffset() == timedelta(0)
                           for item in parked[3:])
                or datetime.fromisoformat(parked[4]) > datetime.fromisoformat(parked[3])):
            raise ValueError('display automation parked term malformed')


def automation_progress(conn):
    """Keep released scheduler progress distinct from a current active lease."""
    from sentinel.automation import parked_wait

    row = conn.execute("""
        SELECT l.holder_id,l.fence_token,l.control_generation,l.expires_at,
            l.expires_at>clock_timestamp()
        FROM sentinel_automation_lease l JOIN sentinel_automation_control c ON c.id=l.id
        WHERE l.id=1 AND c.enabled AND NOT c.kill_switch_engaged
          AND l.control_generation=c.generation AND l.holder_id IS NOT NULL
        """).fetchone()
    if row is None:
        return None, None
    holder, fence, generation, expiry, active = row
    if active:
        return [holder, fence, generation, expiry.isoformat()], None
    if expiry != parked_wait.RELEASED_AT:
        return None, None
    released = conn.execute(f"""
        SELECT i.heartbeat_at,i.next_wake_at
        FROM sentinel_automation_lease l JOIN sentinel_automation_control c ON c.id=l.id
        JOIN sentinel_automation_service_instances i ON i.instance_id=l.holder_id
        CROSS JOIN (SELECT clock_timestamp() AS now) n
        WHERE l.id=1 AND (l.holder_id,l.fence_token,l.control_generation)=(%s,%s,%s)
          AND ({parked_wait.CURRENT_PROGRESS_SQL})
        """, (holder, fence, generation)).fetchone()
    if released is None:
        return None, None
    heartbeat, due = released
    return None, [holder, fence, generation, due.isoformat(),
                  parked_wait.progress_expiry(heartbeat, due).isoformat()]


def dashboard_subject(scope, native, receipt, lease, *, legacy=False, parked=None):
    values = [native, receipt]
    if scope == 'PAPER' and not legacy:
        values.append(lease[:3] if lease else None)
        if parked is not None:
            values.append(parked[:4])
    return hashlib.sha256(review_store.canonical(values)).hexdigest()


def combined_subjects(basis):
    validate_basis(basis)
    return {scope: dashboard_subject(scope, basis['native'][scope], basis['receipts'][scope],
        basis.get('automation_lease'), legacy=basis['schema'] == _LEGACY,
        parked=basis.get('automation_parked'))
        for scope in ('SHADOW', 'PAPER')}


def capture(conn, database_url, *, facts=None, dashboard=True):
    """Constant-size indexed coordinates, owned by the caller's coherent snapshot."""
    read_projection._require_display_schema(conn)
    facts = read_projection._subject_facts(conn) if facts is None else facts
    coordinates = ("SELECT 'sentinel_broker_account_evidence'::regclass::oid::text,"
                   "pg_relation_filenode('sentinel_broker_account_evidence')::text")
    if dashboard:
        coordinates += (", (SELECT ARRAY[o.seq::text,o.xmin::text,o.ctid::text,o.tableoid::text,"
                        "pg_relation_filenode(o.tableoid)::text] FROM sentinel_observations o ORDER BY o.seq DESC LIMIT 1)")
    table = conn.execute(coordinates + ", to_regclass('public.sentinel_paper_valuation_revision') IS NOT NULL").fetchone()
    revision_sql = ('SELECT scope,incarnation::text,revision,xmin::text '
                    'FROM sentinel_operational_read_revisions')
    if table[-1]:
        revision_sql += (" UNION ALL SELECT 'VALUATION',incarnation::text,revision,tableoid::text "
                         "FROM public.sentinel_paper_valuation_revision WHERE id=1")
    revisions = {r[0]: list(r[1:]) for r in conn.execute(revision_sql).fetchall()}
    native = {scope: read_projection._subject_for_revision(conn, database_url, scope,
        revisions[scope], facts=facts) for scope in ('SHADOW', 'PAPER')}
    receipts = {r[0]: list(r[1:]) for r in conn.execute(
        "SELECT scope,signature,xmin::text,ctid::text FROM sentinel_operational_verification_receipts "
        "WHERE scope IN ('SHADOW','PAPER') ORDER BY scope").fetchall()}
    anchor = conn.execute('SELECT a.seq::text,a.xmin::text,a.ctid::text '
        'FROM sentinel_broker_account_evidence a ORDER BY a.observed_at DESC,a.seq DESC LIMIT 1').fetchone()
    maximum = conn.execute('SELECT a.seq::text FROM sentinel_broker_account_evidence a ORDER BY a.seq DESC LIMIT 1').fetchone()
    basis = dict(schema=_LEGACY, native=native,
        receipts={scope: receipts.get(scope) for scope in ('SHADOW', 'PAPER')},
        paper_revision=revisions['PAPER'], account_table=list(table[:2]),
        account_anchor=list(anchor) if anchor is not None and maximum == (anchor[0],) else None)
    if table[-1]:
        basis['valuation_revision'] = revisions['VALUATION']
    if dashboard:
        lease, parked = automation_progress(conn)
        basis.update(schema=SCHEMA, observation_anchor=table[2], automation_lease=lease)
        if parked is not None:
            basis.update(schema=_PARKED, automation_parked=parked)
    validate_basis(basis)
    return basis


def valuation_basis(basis):
    """Keep dashboard liveness and broker delivery coordinates out of financial receipts."""
    return {**{key: value for key, value in basis.items()
               if key not in {'observation_anchor','automation_lease','automation_parked'}},
            'schema': _LEGACY}


def valuation_only_advance(conn, database_url, before, after, *, facts=None,
                           completed_now=None):
    """Prove a bounded chain of valuation appends exhausts every invalidation."""
    return _account_advance(conn, database_url, before, after, facts=facts,
                            completed_now=completed_now, added_opening=False)


def _account_advance(conn, database_url, before, after, *, facts, completed_now, added_opening):
    validate_basis(before); validate_basis(after)
    if not before or not after:
        return False
    prior, current = before['paper_revision'], after['paper_revision']
    anchor, latest = before['account_anchor'], after['account_anchor']
    if (anchor is None or latest is None or before['account_table'] != after['account_table']
            or prior[0] != current[0] or not 1 <= current[1]-prior[1] <= 16
            or added_opening and current[1] != prior[1] + 1
            or int(latest[0]) <= int(anchor[0])):
        return False
    if read_projection._subject_for_revision(conn, database_url, 'PAPER', prior,
            facts=facts) != before['native']['PAPER']:
        return False
    appended = conn.execute('SELECT a.seq::text,a.xmin::text,a.ctid::text '
        'FROM sentinel_broker_account_evidence a WHERE a.seq>%s ORDER BY a.seq LIMIT 17',
        (int(anchor[0]),)).fetchall()
    if appended[-1:] != [tuple(latest)]:
        return False
    mixed = len(appended) != current[1]-prior[1]
    if mixed:
        # Identical physical appends can precede or follow the last revision.
        # Only the guarded account writer can attribute all bumps to valuation.
        old_counter, new_counter = before.get('valuation_revision'), after.get('valuation_revision')
        if (added_opening or not current[1]-prior[1] < len(appended) <= 16
                or not old_counter or not new_counter or old_counter[::2] != new_counter[::2]
                or new_counter[1]-old_counter[1] != current[1]-prior[1]):
            return False
    elif latest[1] != current[2]:
        return False
    anchors = [anchor, *appended[:-1]]
    proofs = _account_edges(conn, anchors, appended, added_opening=added_opening)
    return (len(proofs) == len(appended) and all(
        proof[0] == index and _valid_account_edge(proof[1:], old, new, completed_now=completed_now,
                                                  neutral_allowed=mixed)
        for index, (proof, old, new) in enumerate(zip(proofs, anchors, appended, strict=True), 1)))


def _account_edges(conn, anchors, latest, *, added_opening):
    """At most sixteen edges, evaluated together in the caller's snapshot."""
    return conn.execute(
        'SELECT edges.ordinal,old.xmin::text,old.ctid::text,new.xmin::text,new.ctid::text,NOT '
        "(new.observed_at>=old.observed_at AND new.observed_at-old.observed_at<=interval '10 "
        "minutes' AND (new.observed_at AT TIME ZONE 'America/New_York')::date=(old.observed_at AT "
        "TIME ZONE 'America/New_York')::date AND (to_jsonb(new)-'seq'-'observed_at') IS NOT "
        "DISTINCT FROM (to_jsonb(old)-'seq'-'observed_at')),(CASE WHEN %s THEN "
        "(to_jsonb(new)-'seq'-'observed_at'-'equity') #- '{flags,operator_opening_observation}' "
        "ELSE to_jsonb(new)-'seq'-'observed_at'-'equity' END) IS NOT DISTINCT FROM "
        "(to_jsonb(old)-'seq'-'observed_at'-'equity'),new.observed_at>=old.observed_at,new.observed_at,new.observed_at-old.observed_at<=interval "
        "'10 minutes' AND (new.observed_at AT TIME ZONE 'America/New_York')::date=(old.observed_at "
        "AT TIME ZONE 'America/New_York')::date,CASE WHEN old.equity NOT IN "
        "('NaN'::numeric,'Infinity'::numeric) AND new.equity NOT IN "
        "('NaN'::numeric,'Infinity'::numeric) THEN old.equity>0 AND new.equity>0 ELSE false END "
        'FROM unnest(%s::bigint[],%s::bigint[]) WITH ORDINALITY AS edges(old_seq,new_seq,ordinal) '
        'JOIN sentinel_broker_account_evidence old ON old.seq=edges.old_seq JOIN '
        'sentinel_broker_account_evidence new ON new.seq=edges.new_seq ORDER BY edges.ordinal',
        (added_opening, [int(row[0]) for row in anchors],
         [int(row[0]) for row in latest])).fetchall()


def _valid_account_edge(proof, anchor, latest, *, completed_now, neutral_allowed=False):
    if completed_now is not None and (proof is None or proof[8:] != (True, True)
                                      or proof[7] > completed_now):
        return False
    return (proof is not None and tuple(proof[:2]) == tuple(anchor[1:])
            and tuple(proof[2:4]) == tuple(latest[1:])
            and (neutral_allowed or proof[4]) and proof[5:7] == (True, True))


def _account_edge(conn, anchor, latest, *, completed_now, added_opening):
    proofs = _account_edges(conn, [anchor], [latest], added_opening=added_opening)
    return (len(proofs) == 1 and _valid_account_edge(proofs[0][1:], anchor, latest,
                                                   completed_now=completed_now))


def native_reuse(conn, database_url, before, after, *, facts=None, now=None):
    """Independent display permission; strict financial subjects remain untouched."""
    validate_basis(before); validate_basis(after)
    if not same_automation_term(before, after):
        return False
    if before['native']['SHADOW'] != after['native']['SHADOW']:
        return False
    return (before['native']['PAPER'] == after['native']['PAPER']
            or valuation_only_advance(conn, database_url, before, after, facts=facts, completed_now=now))


def same_automation_term(before, after):
    return ('automation_lease' in before and 'automation_lease' in after and
            (before['automation_lease'] or [])[:3] == (after['automation_lease'] or [])[:3]
            and (before.get('automation_parked') or [])[:4] == (after.get('automation_parked') or [])[:4])


def preopen_observation_deadline(conn, database_url, before, after, panel, *, facts, now):
    """Prove one added, independently verified opening receipt for dated UI facts."""
    from sentinel import local_paper
    from sentinel.execution import opening_display

    saved, cycle, broker = (panel.row(key) for key in ('paper_plan', 'automation_cycle', 'broker'))
    plan = saved.paper_plan if saved is not None else None
    stage = cycle.operational_fact if cycle is not None else None
    anchor = before.get('observation_anchor')
    if (not panel.local_paper_mode or panel.source_errors or panel.observation_retained
            or saved is None or saved.status != model.OK or plan is None
            or stage is None or (stage.kind, stage.state) != ('AUTOMATION_CYCLE', 'WAITING_OPEN')
            or plan.execution_open_at is None
            or not plan.execute_at-opening_display.START_LEAD <= now < plan.execution_open_at
            or broker is None or broker.effective_status(now) != model.OK or broker.is_future(now)
            or broker.is_stale(now) or panel.observation_valid_until is None
            or not after.get('automation_lease') or not same_automation_term(before, after)
            or before['native']['SHADOW'] != after['native']['SHADOW']
            or before['receipts'] != after['receipts'] or not all(after['receipts'].values())
            or anchor is None or anchor != after.get('observation_anchor') or after['account_anchor'] is None):
        return None
    row = conn.execute('SELECT broker,broker_account_id,flags->%s FROM sentinel_broker_account_evidence '
                       'WHERE seq=%s', (opening_display.FLAG, int(after['account_anchor'][0]))).fetchone()
    if row is None or row[2] is None:
        return None
    try:
        receipt = opening_display.Receipt.model_validate(row[2])
        owner = local_paper.bound_account(conn)
    except (ValueError, RuntimeError):
        return None
    scope = receipt.scope
    if (owner is None or not owner.is_owned or (owner.broker,owner.broker_account_id) != row[:2]
            or (scope.cycle_id, scope.plan_id, scope.execute_at, str(scope.reconciliation))
                != (plan.cycle_id, plan.plan_id, plan.execute_at, anchor[0])
            or not receipt.current_at(now)):
        return None
    bound = (owner.deployment_id, owner.broker, owner.broker_account_id, owner.takeover_epoch)
    if opening_display.confirm(conn, bound, receipt) != row[2]:
        return None
    if not _account_advance(conn, database_url, before, after, facts=facts, completed_now=now,
                            added_opening=True):
        return None
    count, financial_expiry = conn.execute(
        "SELECT count(*),min(valid_until) FROM sentinel_operational_verification_receipts "
        "WHERE scope IN ('PAPER','SHADOW') AND observed_at<=%s AND valid_until>%s", (now, now)).fetchone()
    if count != 2:
        return None
    deadlines = [plan.execution_open_at, receipt.observed_at+opening_display.FRESHNESS, financial_expiry,
                 panel.observation_valid_until, datetime.fromisoformat(after['automation_lease'][3])]
    if broker.valid_until is not None:
        deadlines.append(broker.valid_until)
    if broker.freshness is not None and broker.as_of is not None:
        deadlines.append(broker.as_of+broker.freshness)
    deadline = min(deadlines)
    return deadline if now < deadline else None


def close_cycle_advance(conn, database_url, before, after, panel, *, facts, now):
    """Account for both PAPER revisions of one planless close-cycle transition."""
    from sentinel.feed import calendar

    prior, current = before['paper_revision'], after['paper_revision']
    term = after.get('automation_lease')
    if (not panel.local_paper_mode or not term or not same_automation_term(before, after)
            or before['native']['SHADOW'] != after['native']['SHADOW']
            or before['account_table'] != after['account_table']
            or before['account_anchor'] != after['account_anchor']
            or before['observation_anchor'] != after['observation_anchor']
            or prior[0] != current[0] or current[1] != prior[1] + 2
            or read_projection._subject_for_revision(conn, database_url, 'PAPER', prior, facts=facts)
                != before['native']['PAPER']):
        return False
    cycle, plan = panel.row('automation_cycle'), panel.row('paper_plan')
    stage = cycle.operational_fact if cycle is not None else None
    stages = ('DISCOVERED', 'REFRESHING_DATA', 'RETRY_WAIT', 'PREPARING')
    generated = panel.observation_generated_at
    if (stage is None or stage.kind != 'AUTOMATION_CYCLE' or stage.state not in stages
            or cycle.status != model.WARN or cycle.as_of is None or generated is None
            or plan is None or plan.status != model.PENDING or plan.paper_plan is not None):
        return False
    session = calendar.latest_closed_session(now)
    closed = calendar.session_window(session)[1]
    opened = calendar.session_window(calendar.next_session(session))[0]
    if not closed <= cycle.as_of <= generated < now < opened:
        return False
    # The projected cycle update and its event insert necessarily bump once
    # each. Their common transaction must exhaust the whole guarded advance.
    row = conn.execute("""
        WITH event AS (
            SELECT cycle_id,from_state,to_state,control_generation,fence_token,at,xmin
            FROM sentinel_automation_cycle_events ORDER BY seq DESC LIMIT 1
        )
        SELECT 1 FROM event e JOIN sentinel_automation_cycles c USING(cycle_id)
        WHERE c.xmin::text=%s AND e.xmin=c.xmin AND e.from_state=%s
          AND e.to_state=c.state AND e.to_state<>e.from_state AND e.to_state=ANY(%s)
          AND c.control_generation=e.control_generation AND e.control_generation=%s
          AND c.last_fence_token=e.fence_token AND e.fence_token=%s
          AND c.decision_session=%s AND c.execution_open_at=%s
          AND c.plan_id IS NULL AND NOT c.historical_state_only
          AND %s<c.updated_at AND c.updated_at<=e.at AND e.at<=%s
          AND (c.state<>'RETRY_WAIT' OR c.failure_code IN (
              'PreflightPublicationPinUnavailable','ClosingDataPending'))
        """, (current[2], stage.state, list(stages), term[2], term[1], session, opened,
              generated, now)).fetchone()
    return row == (1,)


def clean_observation_advance(conn, database_url, before, after, *, facts, now):
    """A clean broker observation accounts for the entire native revision advance."""
    from sentinel.panel.sources import _ACTIVE_COMMAND_STATES

    old, new = before.get('observation_anchor'), after.get('observation_anchor')
    prior, current = before['paper_revision'], after['paper_revision']
    if (not same_automation_term(before, after) or old is None or new is None
            or old[3:] != new[3:] or int(new[0]) <= int(old[0])
            or before['native']['SHADOW'] != after['native']['SHADOW']
            or before['account_anchor'] is None or before['account_anchor'] != after['account_anchor']
            or prior[0] != current[0] or current[1] - prior[1] not in (2, 3) or new[1] != current[2]
            or read_projection._subject_for_revision(conn, database_url, 'PAPER', prior, facts=facts)
                != before['native']['PAPER']):
        return False
    # The immutable three-row change suffix names the append transaction.
    # The observation and its cursor necessarily bump PAPER independently.
    # A different final tuple xid proves an additional update. A payload edit
    # would displace the insert from this exact suffix. Runtime finalization
    # skips that audit trigger and still bumps PAPER once.
    latest = conn.execute("""
        WITH changes AS (
            SELECT source,evidence_key,operation,xmin,seq
            FROM sentinel_execution_evidence_changes
            WHERE domain='OBSERVATION' ORDER BY seq DESC LIMIT 3
        )
        SELECT n.seq::text,n.xmin::text,n.ctid::text FROM sentinel_observations n
          JOIN sentinel_observations o ON o.seq=%s AND o.xmin::text=%s AND o.ctid::text=%s
          JOIN sentinel_observation_provenance p ON p.observation_seq=n.seq
          JOIN sentinel_observation_provenance previous ON previous.observation_seq=o.seq
          JOIN sentinel_account_binding b ON b.id=1 AND b.ownership_state='SENTINEL_OWNED'
            AND (b.broker,b.broker_account_id)=(p.broker,p.broker_account_id)
          JOIN sentinel_processed_sessions w ON w.cursor_name='broker-observation:v4:'||n.seq
            AND w.xmin=p.xmin AND w.state->>'canonical_payload_sha256'=p.canonical_payload_sha256
        WHERE n.seq=%s AND (previous.broker,previous.broker_account_id)=(p.broker,p.broker_account_id)
          AND 2+(n.xmin<>p.xmin)::int=%s
          AND ARRAY(SELECT source FROM changes WHERE operation='INSERT' AND xmin=p.xmin
                    AND evidence_key=CASE WHEN source='sentinel_processed_sessions' THEN w.cursor_name
                                          ELSE n.seq::text END ORDER BY seq)=
              ARRAY['sentinel_observations','sentinel_observation_provenance','sentinel_processed_sessions']
          AND p.observed_at=n.observed_at AND previous.observed_at=o.observed_at
          AND o.observed_at<=n.observed_at AND n.observed_at<=%s
          AND o.completeness='COMPLETE' AND n.completeness='COMPLETE'
          AND o.runtime_state='RUNNING' AND n.runtime_state='RUNNING'
          AND o.orders='[]'::jsonb AND n.orders=o.orders AND n.positions=o.positions
          AND (o.terminal_recovery_through IS NULL OR n.terminal_recovery_through>=o.terminal_recovery_through)
          AND p.positions->'positions'=previous.positions->'positions'
          AND p.positions->'exact_evidence'='[]'::jsonb
          AND NOT EXISTS (SELECT 1 FROM sentinel_commands WHERE state=ANY(%s))
          AND NOT EXISTS (SELECT 1 FROM sentinel_observations x WHERE x.seq>o.seq AND x.seq<n.seq)
        """, (int(old[0]), *old[1:3], int(new[0]), current[1]-prior[1], now,
              list(_ACTIVE_COMMAND_STATES))).fetchall()
    return latest == [tuple(new[:3])]


def recorded_account_row(conn, panel, *, now, retain_posting):
    """Read the latest bound account independently of the execution phase."""
    from sentinel.panel import sources, overview_data
    try:
        account = sources._latest_account_evidence(conn)
        bound = sources._bound_account_id(conn)
        broker = sources._selected_trading_endpoint().broker_namespace
        row = model.alpaca_account_row(available=account is not None,
            expected_account_id=bound, expected_broker=broker, **(account or {}))
        overview = overview_data.account_overview(account, expected_account_id=bound,
            expected_broker=broker)
        effective = row.effective_status(now)
        if row.status == model.OK and overview is None:
            raise ValueError('current account overview unavailable')
        if effective not in {model.FAIL, model.UNKNOWN}:
            prior = panel.row('alpaca_account')
            if (effective != model.OK or prior is None or prior.status != model.OK
                    or prior.recovery is not None or prior.as_of is None
                    or row.as_of is None or not prior.as_of <= row.as_of <= now):
                return None
            previous = prior.paper_account
            if (retain_posting and previous is not None and previous.account_id == overview.account_id
                    and previous.cash == overview.cash and previous.buying_power == overview.buying_power):
                overview = overview.model_copy(update={'cash_posting':previous.cash_posting,
                                                       'inferred_fee':previous.inferred_fee})
            return replace(row, paper_account=overview)
        # A cash hold can be legitimate. Without its existing exact proof, a
        # buying-power deficit alone stays partial rather than becoming a false
        # failure. Other typed negatives still dominate immediately.
        if account is not None:
            cash, power = account.get('cash'), account.get('buying_power')
            if (cash is not None and power is not None and cash.is_finite() and power.is_finite()
                    and 0 <= power < cash and cash-power > Decimal('1')):
                without_hold = model.alpaca_account_row(available=True,
                    expected_account_id=bound, expected_broker=broker,
                    **{**account, 'buying_power':cash})
                if without_hold.effective_status(now) == model.OK and overview is not None:
                    return None
        return replace(row, status=effective) if effective != row.status else row
    except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
        return model.Row('alpaca_account', 'Alpaca Account', 'CURRENT EVIDENCE UNREADABLE',
            model.UNKNOWN, 'Recorded account evidence could not be validated.',
            as_of=now, required_current=True)


def overlay(panel, replacements):
    existing = {row.key for row in panel.rows}
    return replace(panel, rows=[*[replacements.get(row.key, row) for row in panel.rows],
        *[row for key,row in replacements.items() if key not in existing]])
