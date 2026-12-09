"""Attribute routine valuation invalidation at the canonical account write."""
from __future__ import annotations

from sentinel.panel import operational_schema as base

TABLE = 'sentinel_paper_valuation_revision'
ACCOUNT = 'sentinel_broker_account_evidence'
ACCOUNT_TRIGGER = 'op_read_broker_account_evidence'
APPLY = 'sentinel_operational_account_valuation_bump'
GUARD = 'sentinel_paper_valuation_revision_guard'
TRUNCATE_GUARD = GUARD + '_truncate'
DEFERRED_CATALOG = 'sentinel.panel.parked_valuation/deferred'

_ACCOUNT_BODY = """
DECLARE
    previous public.sentinel_broker_account_evidence%ROWTYPE;
    continuous boolean;
BEGIN
    -- A transaction publishes account evidence and its invalidation together.
    -- The deferred trigger acquires the lock at publication, not at insertion.
    PERFORM 1 FROM public.sentinel_operational_read_revisions WHERE scope='PAPER' FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'operational PAPER revision is missing'; END IF;
    SELECT * INTO previous FROM public.sentinel_broker_account_evidence
        WHERE seq<>NEW.seq
        ORDER BY observed_at DESC,seq DESC LIMIT 1;
    continuous := FOUND AND current_setting('transaction_isolation')='read committed'
        AND (NEW.observed_at,NEW.seq)>(previous.observed_at,previous.seq)
        AND NEW.observed_at-previous.observed_at<=interval '10 minutes'
        AND (NEW.observed_at AT TIME ZONE 'America/New_York')::date
            =(previous.observed_at AT TIME ZONE 'America/New_York')::date;
    IF continuous AND (to_jsonb(NEW)-'seq'-'observed_at')
        IS NOT DISTINCT FROM (to_jsonb(previous)-'seq'-'observed_at') THEN
        RETURN NULL;
    END IF;
    UPDATE public.sentinel_operational_read_revisions SET revision=revision+1 WHERE scope='PAPER';
    IF continuous AND NEW.seq>previous.seq AND NEW.observed_at<=clock_timestamp()
        AND previous.equity>0 AND previous.equity<'Infinity'::numeric
        AND NEW.equity>0 AND NEW.equity<'Infinity'::numeric
        AND (to_jsonb(NEW)-'seq'-'observed_at'-'equity')
            IS NOT DISTINCT FROM (to_jsonb(previous)-'seq'-'observed_at'-'equity') THEN
        UPDATE public.sentinel_paper_valuation_revision SET revision=revision+1 WHERE id=1;
        IF NOT FOUND THEN RAISE EXCEPTION 'PAPER valuation revision is missing'; END IF;
    END IF;
    RETURN NULL;
END
"""

_GUARD_BODY = """
BEGIN
    IF TG_OP<>'UPDATE' OR pg_trigger_depth()<>2 OR NEW.id<>OLD.id
       OR NEW.incarnation<>OLD.incarnation OR NEW.revision<>OLD.revision+1 THEN
        RAISE EXCEPTION 'PAPER valuation revision can only advance from its account trigger';
    END IF;
    RETURN NEW;
END
"""

extension_tables = frozenset({TABLE})
extension_functions = frozenset({APPLY, GUARD})
extension_triggers = frozenset({(TABLE, GUARD), (TABLE, TRUNCATE_GUARD),
    (ACCOUNT, ACCOUNT_TRIGGER)})
extension_constraint_pairs = frozenset({(ACCOUNT, ACCOUNT_TRIGGER)})
_FUNCTION = f'FUNCTION {APPLY}() RETURNS trigger LANGUAGE plpgsql AS $valuation${_ACCOUNT_BODY}$valuation$'
_DEFERRED_TRIGGER = (f'CREATE CONSTRAINT TRIGGER {ACCOUNT_TRIGGER} AFTER INSERT ON {ACCOUNT} '
    f'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {APPLY}()')
DDL = (
    f'CREATE TABLE {TABLE} (id integer PRIMARY KEY CHECK (id=1), '
    'incarnation uuid NOT NULL, revision bigint NOT NULL CHECK (revision>=0))',
    f'INSERT INTO {TABLE} VALUES (1,gen_random_uuid(),0)',
    f'CREATE FUNCTION {GUARD}() RETURNS trigger LANGUAGE plpgsql AS $valuation${_GUARD_BODY}$valuation$',
    'CREATE '+_FUNCTION,
    f'CREATE TRIGGER {GUARD} BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} '
    f'FOR EACH ROW EXECUTE FUNCTION {GUARD}()',
    f'CREATE TRIGGER {TRUNCATE_GUARD} BEFORE TRUNCATE ON {TABLE} '
    f'FOR EACH STATEMENT EXECUTE FUNCTION {GUARD}()',
    f'DROP TRIGGER {ACCOUNT_TRIGGER} ON {ACCOUNT}',
    _DEFERRED_TRIGGER,
)
UPGRADE_DDL = (
    'CREATE OR REPLACE '+_FUNCTION,
    f'DROP TRIGGER {ACCOUNT_TRIGGER} ON {ACCOUNT}',
    _DEFERRED_TRIGGER,
)


def _require_catalog(conn, *, allow_absent):
    from sentinel.operational_catalog import require_extension

    if allow_absent:
        present = conn.execute("""
            SELECT to_regclass(%s) IS NOT NULL
                OR EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
                           AND proname=ANY(%s::name[]))
                OR EXISTS (SELECT FROM pg_trigger WHERE tgname=ANY(%s::name[]))
            """, ('public.'+TABLE, sorted(extension_functions), [GUARD, TRUNCATE_GUARD])).fetchone()[0]
        if not present:
            return False
    return require_extension(conn, __name__)


def require_schema(conn, *, allow_absent=False):
    if not _require_catalog(conn, allow_absent=allow_absent):
        return False
    if current(conn) is None:
        raise base.OperationalReadSchemaRefused('PAPER valuation revision is missing')
    return True


def require_installed(conn, *, allow_absent=False):
    """Require the current trigger while accepting the exact predecessor for reads."""
    if require_schema(conn, allow_absent=allow_absent):
        deferred = conn.execute("""
            SELECT tgdeferrable AND tginitdeferred FROM pg_trigger
            WHERE tgrelid=%s::regclass AND tgname=%s
            """, ('public.'+ACCOUNT, ACCOUNT_TRIGGER)).fetchone()
        if deferred == (True,):
            return True
    if allow_absent:
        return False
    raise base.OperationalReadSchemaRefused('deferred PAPER valuation trigger is not installed')


def current(conn):
    return conn.execute(f'SELECT incarnation,revision,tableoid,xmin::text,ctid::text '
                        f'FROM public.{TABLE} WHERE id=1').fetchone()


def original_catalog(conn, actual, expected):
    """Project back to the authenticated predecessor only for this exact replacement."""
    if not _require_catalog(conn, allow_absent=True):
        return actual
    pair = (ACCOUNT, ACCOUNT_TRIGGER)
    return dict(actual, triggers=sorted(
        [row for row in actual['triggers'] if tuple(row[:2]) != pair]
        + [row for row in expected['triggers'] if tuple(row[:2]) == pair]))


def install(conn):
    if require_installed(conn, allow_absent=True):
        return
    from sentinel.operational_ddl_handoff import transfer

    base.require_schema(conn)
    upgrade = require_schema(conn, allow_absent=True)
    with transfer(conn, expected_advance=1 if upgrade else 3, label='PAPER valuation migration',
                  refusal=base.OperationalReadSchemaRefused):
        for statement in UPGRADE_DDL if upgrade else DDL:
            conn.execute(statement)
        require_installed(conn)
        base.require_schema(conn)
