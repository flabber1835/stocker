"""Install the cycle-event generation access path during operational migration."""
from sentinel import operational_catalog

TABLE = 'sentinel_automation_cycle_events'
INDEX = 'sentinel_cycle_events_generation_cycle_idx'
extension_tables = frozenset()
extension_functions = frozenset()
extension_triggers = frozenset()
extension_index_pairs = frozenset({(TABLE, INDEX)})
DDL = (f'CREATE INDEX {INDEX} ON public.{TABLE} (control_generation, cycle_id)',)


def require_schema(conn, *, allow_absent=False):
    if allow_absent and conn.execute('SELECT to_regclass(%s)', ('public.'+INDEX,)).fetchone()[0] is None:
        return False
    return operational_catalog.require_extension(conn, __name__)


def install(conn):
    if require_schema(conn, allow_absent=True):
        return
    from sentinel.operational_ddl_handoff import transfer

    with transfer(conn, expected_advance=1, label='cycle generation index',
                  refusal=operational_catalog.OperationalCatalogRefused):
        conn.execute(DDL[0])
        require_schema(conn)
