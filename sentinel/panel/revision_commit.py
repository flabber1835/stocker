"""Qualified commit-time invalidation for long canonical source transactions.

The original installation and its DDL contract remain immutable. This separately
authenticated extension replaces only the four shared source DML triggers.
Every changed row still invalidates; counters become visible atomically with
their source commit, without locking the account collector during computation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import uuid

from sentinel.panel import operational_schema as base

SCHEMA = 'sentinel.revision-commit/1'
CURSOR = 'revision-commit:v1'
FUNCTION = 'sentinel_revision_commit_installation_guard'
ROW_GUARD = FUNCTION
TRUNCATE_GUARD = FUNCTION + '_truncate'
REPLACED = frozenset({('sentinel_processed_sessions', 'sentinel_operational_cursor_revision'),
    *((table, 'op_read_' + table.removeprefix('sentinel_')) for table in base.BOTH_DEPENDENCIES)})
_BODY = f"""
BEGIN
    IF TG_OP='TRUNCATE' OR (TG_OP IN ('UPDATE','DELETE') AND OLD.cursor_name='{CURSOR}')
       OR (TG_OP='UPDATE' AND NEW.cursor_name='{CURSOR}') THEN
        RAISE EXCEPTION 'revision commit installation authority is immutable';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END
"""
extension_tables = frozenset()
extension_functions = frozenset({FUNCTION})
extension_triggers = frozenset({('sentinel_processed_sessions', ROW_GUARD),
    ('sentinel_processed_sessions', TRUNCATE_GUARD),
    *((table, 'op_commit_' + table.removeprefix('sentinel_')) for table, _ in REPLACED),
    *((table, 'op_commit_truncate_' + table.removeprefix('sentinel_'))
      for table in base.BOTH_DEPENDENCIES)})
DDL = (
    f'CREATE FUNCTION {FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $revision${_BODY}$revision$',
    f'CREATE TRIGGER {ROW_GUARD} BEFORE UPDATE OR DELETE ON sentinel_processed_sessions '
    f'FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()',
    f'CREATE TRIGGER {TRUNCATE_GUARD} BEFORE TRUNCATE ON sentinel_processed_sessions '
    f'FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()',
    *(f'DROP TRIGGER {trigger} ON {table}' for table, trigger in sorted(REPLACED)),
    *(f'CREATE CONSTRAINT TRIGGER op_commit_{table.removeprefix("sentinel_")} '
      f'AFTER INSERT OR UPDATE OR DELETE ON {table} DEFERRABLE INITIALLY DEFERRED '
      f'FOR EACH ROW EXECUTE FUNCTION {"sentinel_operational_cursor_bump()" if table == "sentinel_processed_sessions" else "sentinel_operational_revision_bump(\'BOTH\')"}'
      for table, _ in sorted(REPLACED)),
    *(f'CREATE TRIGGER op_commit_truncate_{table.removeprefix("sentinel_")} '
      f'AFTER TRUNCATE ON {table} FOR EACH STATEMENT '
      "EXECUTE FUNCTION sentinel_operational_revision_bump('BOTH')" for table in base.BOTH_DEPENDENCIES),
)


class RevisionCommitRefused(RuntimeError):
    pass


def _require(value, reason):
    if not value:
        raise RevisionCommitRefused(reason)


def _contract():
    from sentinel.operational_catalog import canonical
    return hashlib.sha256(canonical(list(DDL))).hexdigest()


def _signature(value):
    from sentinel.feed.publication import _receipt_hmac
    return _receipt_hmac({'purpose': SCHEMA, 'installation': value})


def require_schema(conn, *, allow_absent=False):
    from sentinel.operational_catalog import require_extension
    exists = conn.execute("SELECT to_regclass('public.sentinel_processed_sessions') IS NOT NULL").fetchone()[0]
    row = (conn.execute('SELECT session,state FROM sentinel_processed_sessions WHERE cursor_name=%s',
                       (CURSOR,)).fetchone() if exists else None)
    named = conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname=ANY(%s)",
        (sorted(name for _, name in extension_triggers),)).fetchone()[0]
    function = conn.execute("SELECT to_regprocedure(%s) IS NOT NULL", (FUNCTION+'()',)).fetchone()[0]
    if row is None:
        _require(not named and not function, 'REVISION_COMMIT_ORPHANED')
        _require(allow_absent, 'REVISION_COMMIT_ABSENT')
        return False
    raw = row[1]
    from hmac import compare_digest
    _require(isinstance(raw, dict) and set(raw) == {'installation', 'hmac_sha256'},
             'REVISION_COMMIT_MARKER_CHANGED')
    value = raw['installation']
    _require(isinstance(value, dict) and set(value) == {
        'schema', 'authority_effect', 'contract_sha256', 'installation_id', 'at', 'system_identifier'},
        'REVISION_COMMIT_MARKER_CHANGED')
    _require(value['schema'] == SCHEMA and value['authority_effect'] == 'NONE'
        and value['contract_sha256'] == _contract()
        and compare_digest(str(raw['hmac_sha256']), _signature(value)), 'REVISION_COMMIT_AUTHENTICATION')
    try:
        instant = datetime.fromisoformat(value['at'])
        identifier = str(uuid.UUID(value['installation_id']))
    except (ValueError, TypeError, KeyError) as exc:
        raise RevisionCommitRefused('REVISION_COMMIT_MARKER_CHANGED') from exc
    _require(instant.utcoffset() == timedelta(0) and identifier == value['installation_id']
             and str(row[0]) == instant.date().isoformat(),
             'REVISION_COMMIT_MARKER_CHANGED')
    _require(value['system_identifier'] == conn.execute(
        'SELECT system_identifier::text FROM pg_control_system()').fetchone()[0], 'REVISION_COMMIT_DATABASE')
    _require(named == len(extension_triggers) and function, 'REVISION_COMMIT_PARTIAL')
    old = conn.execute('SELECT c.relname,t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid '
        'WHERE t.tgname=ANY(%s)', (sorted(name for _, name in REPLACED),)).fetchall()
    _require(not old, 'REVISION_COMMIT_OLD_TRIGGER_PRESENT')
    require_extension(conn, __name__)
    return True


def original_catalog(conn, actual, expected):
    """Recognize only this exact, authenticated replacement of the base catalog."""
    privileges = conn.execute("SELECT has_table_privilege("
        "to_regclass('public.sentinel_processed_sessions'),'SELECT'),"
        "has_function_privilege('pg_catalog.pg_control_system()','EXECUTE')").fetchone()
    if all(privileges):
        present = require_schema(conn, allow_absent=True)
    else:
        # Structural readers have never required access to financial marker rows
        # or cluster identity. Exact catalog proof grants no financial authority.
        from sentinel.operational_catalog import require_extension
        present = conn.execute('SELECT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname=ANY(%s)) '
            'OR to_regprocedure(%s) IS NOT NULL',
            (sorted(name for _, name in extension_triggers), FUNCTION+'()')).fetchone()[0]
        if present:
            require_extension(conn, __name__)
    if not present:
        return actual
    result = dict(actual)
    result['triggers'] = sorted([*actual['triggers'],
        *(row for row in expected['triggers'] if tuple(row[:2]) in REPLACED)])
    return result


def install(conn):
    if require_schema(conn, allow_absent=True):
        return
    from sentinel.operational_catalog import canonical
    from sentinel.operational_ddl_handoff import transfer
    # Authenticate the complete predecessor, including all original triggers.
    base.require_schema(conn)
    with transfer(conn, expected_advance=1, label='revision commit migration', refusal=RevisionCommitRefused):
        for statement in DDL:
            conn.execute(statement)
        at, system = conn.execute('SELECT clock_timestamp(),system_identifier::text FROM pg_control_system()').fetchone()
        at = at.astimezone(timezone.utc)
        value = dict(schema=SCHEMA, authority_effect='NONE', contract_sha256=_contract(),
                     installation_id=str(uuid.uuid4()), at=at.isoformat(), system_identifier=str(system))
        conn.execute('INSERT INTO sentinel_processed_sessions(cursor_name,session,state) VALUES (%s,%s,%s::jsonb)',
            (CURSOR, at.date(), canonical(dict(installation=value, hmac_sha256=_signature(value))).decode('ascii')))
        require_schema(conn)
        base.require_schema(conn)
