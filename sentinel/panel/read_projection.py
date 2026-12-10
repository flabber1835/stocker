"""Authenticated finite read receipts, independent of HTTP and producer liveness."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from functools import partial

import psycopg

from sentinel import receipt_authentication
from sentinel.panel import catalog_proof
from sentinel.panel import authority_reader as financial, model, observer_codec
from sentinel.panel import operational_schema as schema
from sentinel.panel.verification_health import OWNER_SECONDS, OWNER_PROGRESS_AGE

SCHEMA = 'sentinel.operational-verification/1'
SCOPES = frozenset({'SHADOW', 'PAPER'})
RECEIPT_FAILURE_SITES = frozenset({
    'SUBJECT_FACTS', 'SUBJECT_READ', 'RECEIPT_MISSING',
    'RECEIPT_CLOCK_MISMATCH', 'RECEIPT_REBASE', 'RECEIPT_SUBJECT_WAIT',
    'RECEIPT_SUBJECT_STALE', 'RECEIPT_DECODE', 'SHADOW_PROJECTION',
    'PAPER_ACTIVATION',
})
SHADOW_KEYS = frozenset({'shadow_verification','shadow_nav','shadow_return','exposure','book','terminals'})
PAPER_KEYS = frozenset({'paper_reconciliation'})
# Only facts read by independent financial verification belong here. Public
# browser/VAPID settings, poll rates and role-specific process options do not.
SUBJECT_ENV = frozenset({
    'SENTINEL_GIT_COMMIT','SENTINEL_RUNTIME_IMAGE_DIGEST','SENTINEL_IMAGE_SOURCE_REVISION',
    'SENTINEL_TEST_IMAGE_DIGEST','SENTINEL_REVIEWED_DEPLOYMENT_MODE',
    'SENTINEL_SHADOW_OBSERVATION_ID','SENTINEL_SHADOW_STARTING_CASH',
    'SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256','SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256',
    'SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256','SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256',
    'SENTINEL_LOCAL_PAPER_MODE','SENTINEL_LOCAL_PAPER_ACCOUNT_ID',
    'SENTINEL_AUTHORIZED_RUNTIME','SENTINEL_RUNTIME_BACKUP_AUTHORITY',
    'SENTINEL_RECOVERED_ORDER_AUTHORITY','SENTINEL_PAPER_BUY_POLICY',
    'SENTINEL_PAPER_BUY_CAP_BPS','SENTINEL_PAPER_DEBUG_WINDOW',
    'SENTINEL_SHADOW_PUBLICATION_TIMING_POLICY',
})


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def subject(conn, database_url, scope):
    """Constant-size current key, only after the exact invalidation contract."""
    _require_display_schema(conn)
    return _subject(conn,database_url,scope)


def _subject_facts(conn):
    """Common facts reused only inside this caller's coherent read snapshot."""
    from sentinel import operational_ddl_epoch, operational_schema
    physical=conn.execute('SELECT system_identifier::text,current_database() FROM pg_control_system()').fetchone()
    installation=operational_schema.installation(conn,required=False,verifier=catalog_proof.require)
    return (physical,installation,operational_ddl_epoch.current(conn,catalog_proof.require),
            {key: os.environ.get(key, '') for key in sorted(SUBJECT_ENV)})


def _require_display_schema(conn):
    return schema.require_schema(conn, verifier=catalog_proof.require)


def _transaction_marker(conn):
    if conn.info.transaction_status.name != 'INTRANS':
        raise ValueError('read frame requires an active transaction')
    marker = conn.execute("SELECT pg_catalog.transaction_timestamp(),"
        "pg_catalog.current_setting('transaction_isolation'),pg_catalog.pg_current_snapshot()::text,"
        "current_user,session_user,pg_catalog.current_setting('search_path'),"
        "pg_catalog.current_setting('transaction_read_only')").fetchone()
    if marker[1] not in {'repeatable read', 'serializable'}:
        raise ValueError('read frame requires a coherent snapshot')
    return marker


@dataclass
class ReadFrame:
    """Read setup owned by one caller's transaction; never a financial verdict."""
    connection: object
    database_url: str
    marker: tuple
    facts: tuple
    basis: dict
    active: bool = True

    def require(self, conn, database_url):
        if (not self.active or conn is not self.connection or database_url != self.database_url
                or _transaction_marker(conn) != self.marker):
            raise ValueError('read frame left its owning transaction')


@contextmanager
def owned_frame(conn, database_url, *, facts, basis):
    marker = _transaction_marker(conn)
    with catalog_proof.read_frame(conn):
        _require_display_schema(conn)
        frame = ReadFrame(conn, database_url, marker, facts, basis)
        try:
            yield frame
        finally:
            frame.active = False


def _subject(conn, database_url, scope, *, facts=None):
    if scope not in SCOPES:
        raise ValueError('unknown operational verification scope')
    row = conn.execute(f'SELECT incarnation::text,revision,xmin::text FROM {schema.REVISION} WHERE scope=%s',
                       (scope,)).fetchone()
    if row is None:
        raise ValueError('verification invalidation state unavailable')
    return _subject_for_revision(conn,database_url,scope,row,facts=facts)


def _subject_for_revision(conn, database_url, scope, row, *, facts=None):
    """Bind a supplied revision to this transaction's current physical facts."""
    if scope not in SCOPES:
        raise ValueError('unknown operational verification scope')
    if row is None:
        raise ValueError('verification invalidation state unavailable')
    physical,installation,epoch,environment = facts if facts is not None else _subject_facts(conn)
    if scope == 'SHADOW':
        # Plan/rollout are projected fresh by the consumer. Include every
        # non-PAPER cursor, including unknown namespaces, without decoding state.
        inventory = (partial(_current_shadow_inventory_digest, conn)
                     if isinstance(conn, psycopg.Connection) else _shadow_inventory(conn))
        return _shadow_subject(database_url, row,
            (physical,installation,epoch,environment), inventory)
    if scope == 'PAPER':
        # This compatibility scope contains account evidence. URL changes must
        # invalidate it without invalidating broker-independent SHADOW facts.
        from sentinel.trading_environment import TradingEndpoint
        raw_url = os.environ.get('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
        try:
            selected_url = TradingEndpoint.parse(raw_url).base_url
        except ValueError:
            selected_url = 'INVALID'
        environment = {**environment, 'ALPACA_BASE_URL': selected_url}
    return _digest([SCHEMA, database_url, scope, list(row),list(physical),
                    installation['installation_id'] if installation is not None else None,
                    epoch,environment])


def _shadow_subject(database_url, revision, facts, inventory):
    physical, installation, epoch, environment = facts
    before = [SCHEMA, 'SHADOW_CONTENT_AND_FRESH_EXECUTION_V1', database_url, revision[0], list(physical)]
    after = [installation['installation_id'] if installation is not None else None, epoch, environment]
    if callable(inventory):
        return inventory(_canonical(before)[:-1] + ',', ',' + _canonical(after)[1:])
    return _digest([*before, inventory, *after])


def shadow_publication_subjects(conn, database_url, *, version, previous_version):
    """Current subject and exact hypothetical predecessor from one inventory.

    Removing only the newly published row must reproduce the old signed
    subject. Any other invalidation makes the old receipt ineligible to wait.
    """
    _require_display_schema(conn)
    row = conn.execute(f'SELECT incarnation::text,revision,xmin::text FROM {schema.REVISION} '
        'WHERE scope=%s', ('SHADOW',)).fetchone()
    if row is None:
        raise ValueError('verification invalidation state unavailable')
    facts = _subject_facts(conn)
    inventory = _shadow_inventory(conn)
    publications = inventory[2]
    if (len(publications) < 2 or publications[-1][0] != version
            or publications[-2][0] != previous_version):
        raise ValueError('publication-only subject transition unavailable')
    return (_shadow_subject(database_url, row, facts, inventory),
        _shadow_subject(database_url, row, facts,
            [inventory[0], inventory[1], publications[:-1]]))


_SHADOW_RELATIONS = ("SELECT 'sentinel_processed_sessions'::regclass::oid::text,"
    "pg_relation_filenode('sentinel_processed_sessions')::text,"
    "'sentinel_corpus_publications'::regclass::oid::text,"
    "pg_relation_filenode('sentinel_corpus_publications')::text,"
    "floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296)::bigint")


def _shadow_cursor_filter():
    from sentinel.execution.journal import LEGACY_FILL_CASH_PREFIX
    from sentinel.retained_input_namespaces import PAPER_CURSOR_NAMES, PAPER_CURSOR_PREFIXES

    return (list(PAPER_CURSOR_NAMES),
            [prefix+'%' for prefix in (*PAPER_CURSOR_PREFIXES, LEGACY_FILL_CASH_PREFIX)])


def _shadow_inventory(conn):
    relation = conn.execute(_SHADOW_RELATIONS).fetchone()
    cursors = conn.execute('SELECT cursor_name,session::text,tableoid::text,xmin::text,ctid::text '
        'FROM sentinel_processed_sessions WHERE cursor_name<>ALL(%s) AND NOT (cursor_name LIKE ANY(%s)) '
        'ORDER BY cursor_name LIMIT 10001', _shadow_cursor_filter()).fetchall()
    publications = conn.execute('SELECT version,tableoid::text,xmin::text,ctid::text '
        'FROM sentinel_corpus_publications ORDER BY version LIMIT 10001').fetchall()
    if len(cursors) > 10000 or len(publications) > 10000:
        raise ValueError('shadow content inventory exceeds bound')
    return [relation, cursors, publications]


# Retain one exact inventory per process. Replacing this immutable pair is
# atomic. Independent readers may compute the same digest without sharing a
# database transaction or a mutable result.
_retained_shadow_inventory = None


def _current_shadow_inventory_digest(conn, prefix, suffix):
    global _retained_shadow_inventory
    # This is a physical row-version observation, not a revision counter.
    # It detects changes even when another writer bypasses ordinary triggers.
    marker = conn.execute("""
        SELECT pg_catalog.pg_postmaster_start_time(), current_user, session_user,
               pg_catalog.current_setting('client_encoding'),
               pg_catalog.current_setting('session_replication_role'),
               floor(pg_catalog.pg_snapshot_xmax(pg_catalog.pg_current_snapshot())::text::numeric/4294967296),
               a.oid, pg_catalog.pg_relation_filenode(a.oid),
               b.oid, pg_catalog.pg_relation_filenode(b.oid),
               ARRAY(SELECT ROW(s.tableoid,s.xmin,s.ctid)::text FROM public.sentinel_processed_sessions s
                     WHERE s.cursor_name<>ALL(%s) AND NOT (s.cursor_name LIKE ANY(%s))
                     ORDER BY s.cursor_name LIMIT 10001),
               ARRAY(SELECT ROW(p.tableoid,p.xmin,p.ctid)::text FROM public.sentinel_corpus_publications p
                     ORDER BY p.version LIMIT 10001),
               pg_catalog.current_setting('DateStyle')
        FROM pg_catalog.pg_class a, pg_catalog.pg_class b
        WHERE a.oid='public.sentinel_processed_sessions'::regclass
          AND b.oid='public.sentinel_corpus_publications'::regclass
          AND a.relkind='r' AND b.relkind='r'
          AND a.relpersistence='p' AND b.relpersistence='p'
          AND NOT (a.relrowsecurity OR b.relrowsecurity)
          AND pg_catalog.current_schemas(true)=ARRAY['pg_catalog','public']::name[]
          AND pg_catalog.current_setting('transaction_isolation') IN ('repeatable read','serializable')
          AND pg_catalog.current_setting('transaction_read_only')='on'
          AND pg_catalog.pg_current_xact_id_if_assigned() IS NULL
        """, _shadow_cursor_filter()).fetchone()
    if (marker is None or marker[7] is None or marker[9] is None
            or len(marker[10]) > 10000 or len(marker[11]) > 10000):
        return _shadow_inventory_digest(conn, prefix, suffix)
    key = (*marker[:10], tuple(marker[10]), tuple(marker[11]), marker[12], prefix, suffix)
    previous = _retained_shadow_inventory
    if previous is not None and previous[0] == key:
        return previous[1]
    digest = _shadow_inventory_digest(conn, prefix, suffix)
    _retained_shadow_inventory = key, digest
    return digest


def _shadow_inventory_digest(conn, prefix, suffix):
    # PostgreSQL's compact JSON array encoding matches Python for printable
    # ASCII cursors. Other names use the original canonical encoder, including
    # its Unicode escapes. Physical tuple versions and bounds are identical.
    count_cursors, count_publications, compact, digest = conn.execute(f"""
        WITH relations(cursor_oid, cursor_file, publication_oid, publication_file, xid_epoch)
            AS ({_SHADOW_RELATIONS}),
        cursors AS (
            SELECT cursor_name, session::text AS session, tableoid::text AS relation,
                xmin::text AS version, ctid::text AS location
            FROM sentinel_processed_sessions
            WHERE cursor_name<>ALL(%s) AND NOT (cursor_name LIKE ANY(%s))
            ORDER BY cursor_name LIMIT 10001
        ),
        publications AS (
            SELECT version, pg_catalog.pg_typeof(version) = 'bigint'::pg_catalog.regtype AS integer_version,
                '[' || version::text || ',' || pg_catalog.substr(pg_catalog.array_to_json(
                    ARRAY[tableoid::text,xmin::text,ctid::text])::text, 2) AS value
            FROM sentinel_corpus_publications ORDER BY version LIMIT 10001
        ),
        cursor_material AS (
            SELECT count(*) AS size,
                coalesce(sum(octet_length(cursor_name)) <= 1048576 AND bool_and(
                    cursor_name COLLATE "C" !~ '[^ -~]' AND session COLLATE "C" !~ '[^ -~]'
                ), true) AS compact
            FROM cursors
        ),
        publication_material AS (
            SELECT count(*) AS size, coalesce(string_agg(value, ',' ORDER BY version), '') AS value,
                coalesce(bool_and(integer_version), true) AS compact
            FROM publications
        )
        SELECT c.size, p.size, admission.compact,
            CASE WHEN admission.compact AND c.size <= 10000 AND p.size <= 10000
            THEN pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                %s || '[' || pg_catalog.left(pg_catalog.array_to_json(ARRAY[
                r.cursor_oid,r.cursor_file,r.publication_oid,r.publication_file])::text,-1)
                || ',' || r.xid_epoch::text || '],[' || coalesce((
                    SELECT pg_catalog.string_agg(pg_catalog.array_to_json(
                        ARRAY[cursor_name,session,relation,version,location])::text, ',' ORDER BY cursor_name)
                    FROM cursors
                ), '') || '],[' || p.value || ']]'
                || %s, 'UTF8')), 'hex') END
        FROM relations r CROSS JOIN cursor_material c CROSS JOIN publication_material p
        CROSS JOIN LATERAL (SELECT c.compact AND p.compact
            AND pg_catalog.current_setting('server_encoding') = 'UTF8'
            AND pg_catalog.current_schemas(true) = ARRAY['pg_catalog','public']::name[] AS compact
        ) admission
        """, (*_shadow_cursor_filter(), prefix, suffix)).fetchone()
    if count_cursors > 10000 or count_publications > 10000:
        raise ValueError('shadow content inventory exceeds bound')
    if compact:
        return digest
    return hashlib.sha256((prefix + _canonical(_shadow_inventory(conn)) + suffix).encode()).hexdigest()


def subject_for(database_url, include_paper):
    from sentinel.feed import store
    conn = store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)
    try:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        with catalog_proof.read_frame(conn):
            return subject(conn, database_url, 'PAPER' if include_paper else 'SHADOW')
    finally:
        conn.rollback(); conn.close()


def _json_row(row):
    raw = observer_codec.pack([row], [], observed_at=datetime.now(timezone.utc))['rows'][0]
    for key in ('as_of', 'valid_until', 'next_eligible_decision_at'):
        if raw.get(key) is not None:
            raw[key] = raw[key].isoformat()
    if raw.get('freshness') is not None:
        raw['freshness'] = raw['freshness'].total_seconds()
    if raw.get('recovery') is not None:
        for key in ('next_attempt_at','deadline'):
            if raw['recovery'].get(key) is not None:
                raw['recovery'][key] = raw['recovery'][key].isoformat()
    return raw


def _decode_row(value):
    raw = dict(value)
    for key in ('as_of','valid_until','next_eligible_decision_at'):
        if raw.get(key) is not None:
            raw[key] = datetime.fromisoformat(raw[key])
    if raw.get('freshness') is not None:
        if type(raw['freshness']) not in {int,float} or not 0 <= raw['freshness'] <= financial.FRESH_SECONDS:
            raise ValueError('verification row freshness malformed')
        raw['freshness'] = timedelta(seconds=raw['freshness'])
    if raw.get('recovery') is not None:
        raw['recovery'] = dict(raw['recovery'])
        for key in ('next_attempt_at','deadline'):
            if raw['recovery'].get(key) is not None:
                raw['recovery'][key] = datetime.fromisoformat(raw['recovery'][key])
    return observer_codec.row_from_observation(raw)


def make(scope, current_subject, rows, errors, *, observed_at, valid_until=None,
         valuation_basis=None):
    expiry = valid_until or observed_at+timedelta(seconds=financial.FRESH_SECONDS)
    value = {'schema':SCHEMA,'scope':scope,'subject_sha256':current_subject,
             'observed_at':observed_at.isoformat(),'valid_until':expiry.isoformat(),
             'rows':[_json_row(row) for row in rows],'errors':list(errors)}
    if valuation_basis is not None:
        value['valuation_basis'] = valuation_basis
    if len(json.dumps(value, allow_nan=False).encode()) > observer_codec.MAX_BYTES:
        raise ValueError('verification receipt exceeds bound')
    signature = receipt_authentication.sign(value)
    # Same shape and original-clock checks apply before publishing and reading.
    decode(value, signature, current_subject=current_subject, scope=scope, now=observed_at)
    return value, signature


def decode(value, signature, *, current_subject, scope, now):
    fields = {'schema','scope','subject_sha256','observed_at','valid_until','rows','errors'}
    if (not isinstance(value,dict) or set(value) not in (fields, fields | {'valuation_basis'})
            or value['schema'] != SCHEMA or value['scope'] != scope or scope not in SCOPES
            or value['subject_sha256'] != current_subject or not isinstance(signature,str)
            or len(json.dumps(value, allow_nan=False).encode()) > observer_codec.MAX_BYTES
            or not hmac.compare_digest(signature, receipt_authentication.sign(value))):
        raise ValueError('verification receipt identity or authentication refused')
    observed = datetime.fromisoformat(value['observed_at'])
    expiry = datetime.fromisoformat(value['valid_until'])
    if (observed.utcoffset() != timedelta(0) or expiry.utcoffset() != timedelta(0)
            or not observed <= now <= expiry
            or not timedelta(0) < expiry-observed <= timedelta(seconds=financial.FRESH_SECONDS)):
        raise ValueError('verification receipt expired or malformed')
    envelope = {'rows':value['rows'],'errors':value['errors'],'observed_at':observed}
    observer_codec.validate_envelope(envelope, PAPER_KEYS if scope == 'PAPER' else SHADOW_KEYS)
    rows = [_decode_row(row) for row in value['rows']]
    if any(row.is_future(observed) for row in rows):
        raise ValueError('verification receipt fact is future dated')
    if 'valuation_basis' in value:
        from sentinel.panel import display_dependencies
        basis = value['valuation_basis']
        display_dependencies.validate_basis(basis)
        if (scope != 'PAPER' or not basis or basis['native']['PAPER'] != current_subject
                or basis['account_anchor'] is None or value['errors']
                or not reusable_paper_outcome(rows, now=observed)):
            raise ValueError('verification valuation basis is not completed PAPER evidence')
    return rows, {}, [], list(value['errors'])


def completed_history(rows, *, now):
    return (len(rows) == 1 and rows[0].key == 'paper_reconciliation'
            and rows[0].paper_alignment == 'COMPLETED_WITH_HISTORY'
            and rows[0].effective_status(now) == model.WARN)


def reusable_paper_outcome(rows, *, now):
    return (completed_history(rows, now=now)
            or scheduled_paper_observation(rows, now=now)
            or len(rows) == 1 and model.observed_opening_cutoff(rows[0], now=now))


def scheduled_paper_observation(rows, *, now):
    """Keep a proved pre-open observation, including its historical warning."""
    if not isinstance(now, datetime) or now.utcoffset() != timedelta(0) or len(rows) != 1:
        return False
    row = rows[0]
    expected = {'SCHEDULED': model.OK, 'SCHEDULED_WITH_HISTORY': model.WARN}
    return (row.key == 'paper_reconciliation' and row.paper_alignment in expected
            and row.status == expected[row.paper_alignment]
            and row.required_current is True and row.recovery is None
            and isinstance(row.valid_until, datetime)
            and row.valid_until.utcoffset() == timedelta(0) and now < row.valid_until
            and (row.as_of is None or isinstance(row.as_of, datetime)
                 and row.as_of.utcoffset() == timedelta(0) and row.as_of <= now))


def rebase_completed_paper(conn, database_url, stored, *, now, facts=None,
                           current_basis=None, owner_check=False):
    """Revalidate a finished read across one positively proved valuation append."""
    from sentinel.panel import display_dependencies
    value, signature = stored
    before = value.get('valuation_basis')
    if not before:
        return None
    try:
        rows, _, _, _ = decode(value, signature, current_subject=value['subject_sha256'],
                               scope='PAPER', now=now)
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    if not reusable_paper_outcome(rows, now=now):
        return None
    if (owner_check and current_basis is None
            and subject(conn, database_url, 'PAPER') == value['subject_sha256']):
        return value, rows
    current = (display_dependencies.capture(conn, database_url, facts=facts, dashboard=False)
               if current_basis is None else display_dependencies.valuation_basis(current_basis))
    if current['native']['PAPER'] == value['subject_sha256']:
        return value, rows
    if (before['native']['SHADOW'] != current['native']['SHADOW']
            or not display_dependencies.valuation_only_advance(
                conn, database_url, before, current, facts=facts, completed_now=now)):
        return None
    # Only the subject advances. Original evidence clocks and rows stay signed.
    next_value = {**value, 'subject_sha256': current['native']['PAPER'],
                  'valuation_basis': current}
    return next_value, rows


def publish(conn, *, owner_id, value, signature):
    """Only the still-live finite owner can replace a scoped result."""
    row = conn.execute(f'UPDATE {schema.OWNER} SET expires_at=clock_timestamp()+INTERVAL \'{OWNER_SECONDS} seconds\' '
        'WHERE id=1 AND owner_id=%s AND expires_at>clock_timestamp() RETURNING owner_id', (owner_id,)).fetchone()
    if row is None:
        raise ValueError('verification producer ownership expired')
    conn.execute(f'INSERT INTO {schema.RECEIPTS} '
        '(scope,subject_sha256,observed_at,valid_until,envelope,signature) VALUES (%s,%s,%s,%s,%s::jsonb,%s) '
        'ON CONFLICT (scope) DO UPDATE SET subject_sha256=EXCLUDED.subject_sha256,observed_at=EXCLUDED.observed_at,'
        'valid_until=EXCLUDED.valid_until,envelope=EXCLUDED.envelope,signature=EXCLUDED.signature '
        f'WHERE ({schema.RECEIPTS}.subject_sha256,{schema.RECEIPTS}.observed_at,'
        f'{schema.RECEIPTS}.valid_until,{schema.RECEIPTS}.envelope,{schema.RECEIPTS}.signature) '
        'IS DISTINCT FROM (EXCLUDED.subject_sha256,EXCLUDED.observed_at,'
        'EXCLUDED.valid_until,EXCLUDED.envelope,EXCLUDED.signature)',
        (value['scope'],value['subject_sha256'],value['observed_at'],value['valid_until'],json.dumps(value),signature))


def changed_subject_wait(conn, row, *, scope, now):
    """A changed input is checking, never a renewal of its old financial proof."""
    rows, _, _, errors = decode(row[3],row[4],current_subject=row[0],scope=scope,now=now)
    failed_paper = (scope == 'PAPER' and not errors and len(rows) == 1
                    and rows[0].key == 'paper_reconciliation'
                    and rows[0].status == model.FAIL)
    if not failed_paper and (errors or any(item.status in {model.FAIL,model.UNKNOWN}
                    or item.paper_alignment=='PRIOR_CYCLE_FAILED' for item in rows)):
        return None
    owner = conn.execute(f'SELECT expires_at FROM {schema.OWNER} WHERE id=1').fetchone()
    if owner is None:
        return None
    heartbeat = owner[0]-timedelta(seconds=OWNER_SECONDS)
    if not now-OWNER_PROGRESS_AGE <= heartbeat <= now+timedelta(seconds=5):
        return None
    if failed_paper:
        failed = replace(rows[0], value='LAST CHECK FAILED · RECHECKING',
            status=model.FAIL,
            detail=('LAST KNOWN FAILURE · '+rows[0].detail
                    +'; inputs changed; waiting for the current bounded check'),
            as_of=rows[0].as_of or row[1], required_current=True,
            valid_until=min(row[2],rows[0].valid_until or row[2]), recovery=None,
            shadow_book=None,paper_plan=None,paper_account=None,order_outcomes=[],
            trading_run=None,paper_alignment=None)
        return [failed], {}, [], []
    result = financial._unknown(scope=='PAPER',
        'account or verification inputs changed; waiting for the current bounded check',
        rows,checking_until=row[2])
    selected = PAPER_KEYS if scope=='PAPER' else SHADOW_KEYS
    checking = [item for item in result[0] if item.key in selected]
    if scope == 'SHADOW':
        from sentinel.panel.shadow_source_wait import attestation_source
        prior = next(item for item in rows if item.key == 'shadow_verification')
        source = attestation_source(prior, now=now)
        if source is not None:
            boundary = min(prior.valid_until, row[2])
            # Carry only the original bounded progress metadata. The old
            # receipt cannot supply current financial values for this subject.
            checking = [replace(item, as_of=prior.as_of, valid_until=boundary,
                source_publication_version=source[0], source_session=source[1],
                recovery=replace(item.recovery, deadline=boundary))
                if item.key == 'shadow_verification' else item for item in checking]
    return checking, {}, [], result[3]


def _selected_scopes(include_paper, only_scope):
    if (only_scope is not None and (not isinstance(only_scope, str) or only_scope not in SCOPES
                                   or only_scope == 'PAPER' and not include_paper)):
        raise ValueError('unknown or contradictory verification receipt scope')
    return ((only_scope,) if only_scope is not None else
            ('SHADOW', 'PAPER') if include_paper else ('SHADOW',))


def read(database_url, *, include_paper=True, now=None, only_scope=None,
         with_error_scopes=False):
    """Consume bounded receipts in one owned read-only transaction."""
    _selected_scopes(include_paper,only_scope)
    from sentinel.feed import store
    instant = now or datetime.now(timezone.utc)
    conn = store.connect(database_url, connect_timeout=3, statement_timeout_ms=3000)
    try:
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        return read_owned(conn,database_url,include_paper=include_paper,
                          now=instant,only_scope=only_scope,
                          with_error_scopes=with_error_scopes)
    finally:
        conn.rollback(); conn.close()


def _activation_renewal_exposure(conn, rows, mismatch, *, now, valid_until):
    """Explain withdrawn adoption only for the exact fee-wait lineage."""
    from sentinel import activation_fee_wait
    from sentinel.feed import calendar

    wait = activation_fee_wait.read_owned(conn, now=now)
    if wait is None:
        return None
    plan, rollout = mismatch.plan, mismatch.rollout
    basis = next(row.shadow_projection for row in rows if row.key == 'book')
    session = wait.decision_session.isoformat()
    old_version, current_version = plan['rollout_version'], rollout['version']
    old_certificate, current_certificate = (plan['rollout_certificate_sha256'],
                                             rollout['certificate_sha256'])
    if (plan['decision_session'] != session or basis.session != session
            or plan['effective_session'] != calendar.next_session(session)
            or plan['target_exposure'] != basis.target_core_exposure
            or plan['rollout_mode'] != 'CONTROLLER' or rollout['mode'] != 'CONTROLLER'
            or not 1 < old_version < current_version or not old_certificate
            or current_certificate != wait.certificate_sha256
            or old_certificate == current_certificate):
        return None
    proof = conn.execute("""
        SELECT count(*)=%s,
            bool_and(to_mode='CONTROLLER' AND (version=%s OR from_mode='CONTROLLER')
                     AND coalesce(certificate_sha256 ~ '^[0-9a-f]{64}$', false)),
            bool_or(version=%s AND certificate_sha256=%s),
            bool_or(version=%s AND certificate_sha256=%s),
            NOT EXISTS (SELECT 1 FROM sentinel_commands WHERE plan_id=%s
                AND (state<>'PLANNED' OR filled_quantity<>0 OR broker_order_id IS NOT NULL
                    OR recovered))
        FROM sentinel_rollout_events WHERE version BETWEEN %s AND %s
        """, (current_version-old_version+1, old_version, old_version, old_certificate,
              current_version, current_certificate, plan['plan_id'],
              old_version, current_version)).fetchone()
    if proof != (True, True, True, True, True):
        return None
    return model.Row('exposure', 'Exposure', 'CURRENT PLAN NOT ADOPTED', model.UNKNOWN,
        'The preceding plan remains recorded under its own certificate. Current adoption is pending.',
        as_of=basis.observed_at, required_current=True, valid_until=min(valid_until, wait.valid_until),
        operational_fact=model.OperationalFact(kind='CONTROLLER_DECISION',
            state='ROLLOUT_RENEWAL_PENDING', session=session, exposure=basis.target_core_exposure))


def _activation_paper_rows(conn, rows, *, now):
    if len(rows) != 1 or not model.activation_fee_paper_pending(rows[0]):
        return rows
    from sentinel import activation_fee_wait

    row = rows[0]
    wait = activation_fee_wait.read_owned(conn, now=now)
    if wait is not None and row.operational_fact.session == wait.decision_session:
        until = min(row.valid_until, wait.valid_until)
        if row.as_of <= now < until:
            return [replace(row, valid_until=until)]
    return [replace(row, status=model.FAIL, operational_fact=None,
                    value='PAPER NOT VERIFIED · MISMATCH · BLOCKED')]


def read_owned(conn, database_url, *, include_paper=True, now=None, only_scope=None, facts=None,
               native_subjects=None, display_basis=None, with_error_scopes=False, frame=None):
    """Read through the caller's snapshot without owning its transaction.

    Optional facts, native subjects and display basis come from this same transaction's
    coordinate capture. No connection, observer, commit, rollback or isolation change.
    """
    scopes=_selected_scopes(include_paper,only_scope)
    instant = now or datetime.now(timezone.utc)
    if frame is None:
        _require_display_schema(conn)
    else:
        if not isinstance(frame, ReadFrame) or any(
                item is not None for item in (facts, native_subjects, display_basis)):
            raise ValueError('read frame must supply all shared coordinates')
        frame.require(conn, database_url)
        facts, display_basis = frame.facts, frame.basis
        native_subjects = display_basis['native']
    facts_error = None
    if facts is None and native_subjects is None:
        try:
            facts=_subject_facts(conn)
        except (ValueError,TypeError,KeyError,OverflowError) as exc:
            facts_error=exc
    results = []
    for scope in scopes:
        key = row = None
        failure_site = 'SUBJECT_READ'
        try:
            if facts_error is not None:
                failure_site = 'SUBJECT_FACTS'
                raise facts_error
            key = (native_subjects[scope] if native_subjects is not None
                   else _subject(conn, database_url, scope, facts=facts))
            failure_site = 'RECEIPT_MISSING'
            row = conn.execute(f'SELECT subject_sha256,observed_at,valid_until,envelope,signature FROM {schema.RECEIPTS} WHERE scope=%s', (scope,)).fetchone()
            if row is None:
                raise ValueError('current verification receipt unavailable')
            failure_site = 'RECEIPT_CLOCK_MISMATCH'
            if (row[1].isoformat() != row[3].get('observed_at')
                    or row[2].isoformat() != row[3].get('valid_until')):
                raise ValueError('current verification receipt unavailable')
            if row[0] != key:
                failure_site = 'RECEIPT_REBASE'
                advanced = (rebase_completed_paper(
                    conn, database_url, (row[3], row[4]), now=instant, facts=facts,
                    current_basis=display_basis)
                    if scope == 'PAPER' else None)
                if advanced is not None and advanced[0]['subject_sha256'] == key:
                    results.append((advanced[1], {}, [], []))
                    continue
                failure_site = 'RECEIPT_SUBJECT_WAIT'
                waiting = changed_subject_wait(conn,row,scope=scope,now=instant)
                if waiting is not None:
                    results.append(waiting)
                    continue
                failure_site = 'RECEIPT_SUBJECT_STALE'
                raise ValueError('current verification receipt unavailable')
            failure_site = 'RECEIPT_DECODE'
            result = decode(row[3], row[4], current_subject=key, scope=scope, now=instant)
            if scope == 'SHADOW':
                failure_site = 'SHADOW_PROJECTION'
                from sentinel.panel.sources import PlanRolloutMismatch
                from sentinel.panel.shadow_execution_projection import book_with_plan_pricing, project
                try:
                    projected = project(conn, result[0], observed_at=row[1], valid_until=row[2], now=instant)
                except PlanRolloutMismatch as mismatch:
                    exposure = _activation_renewal_exposure(
                        conn, result[0], mismatch, now=instant, valid_until=row[2])
                    if exposure is None:
                        detail = str(mismatch)
                        exposure = model.Row('exposure', 'Exposure', 'CURRENT PLAN NOT ADOPTED', model.UNKNOWN, detail,
                            as_of=instant, required_current=True, valid_until=row[2])
                        result[3].append('current plan adoption: '+detail)
                    replacements = {'exposure': exposure, 'book': book_with_plan_pricing(
                        next(item for item in result[0] if item.key == 'book'), mismatch.plan)}
                    projected = [replacements.get(item.key, item) for item in result[0]]
                result = (projected, result[1], result[2], result[3])
            if scope == 'PAPER':
                failure_site = 'PAPER_ACTIVATION'
                result = (_activation_paper_rows(conn, result[0], now=instant),
                          result[1], result[2], result[3])
        except (ValueError,TypeError,KeyError,OverflowError) as exc:
            retained = None
            if row is not None and row[0] == key:
                try:
                    retained = decode(row[3],row[4],current_subject=key,scope=scope,
                        now=datetime.fromisoformat(row[3]['observed_at']))[0]
                except (ValueError,TypeError,KeyError,OverflowError):
                    pass
            detail = ('durable '+scope.lower()+' verification unavailable: '
                      +failure_site+': '+type(exc).__name__)
            result = financial._unknown(scope == 'PAPER', detail, retained)
            scoped = [r for r in result[0] if (r.key == 'paper_reconciliation') == (scope == 'PAPER')]
            if failure_site == 'RECEIPT_SUBJECT_STALE':
                # The old receipt authenticated under its original inputs. It
                # proves neither current verification nor an active recheck.
                scoped = [replace(r, value='Inputs changed · current verification unavailable')
                          if r.key in {'paper_reconciliation', 'shadow_verification'} else r
                          for r in scoped]
            result = (scoped, {}, [], result[3])
        results.append(result)
    rows = {row.key:row for result in results for row in result[0]}
    order = ('shadow_verification','shadow_nav','shadow_return','paper_reconciliation','exposure','book','terminals')
    selected = ([rows[key] for key in order if key in rows], {}, [],
                [error for result in results for error in result[3]])
    if with_error_scopes:
        return (*selected, {scope: list(result[3]) for scope, result in zip(scopes, results)})
    return selected
