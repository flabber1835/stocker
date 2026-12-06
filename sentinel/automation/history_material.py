"""Bounded event material; every hit is witnessed in the current SQL snapshot."""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import sys
from threading import Lock
import time

try:
    import psycopg
except ModuleNotFoundError:  # The legacy psycopg 2 driver still uses full reads.
    psycopg = None

SECONDS = 60
MAX_EVENTS = 1024
MAX_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 32
_lock = Lock()
_entries = OrderedDict()
_SOURCES = {
    'control': ('sentinel_automation_events', 'seq,generation,action,detail', 'generation,seq'),
    'cycle': ('sentinel_automation_cycle_events',
              'seq,from_state,to_state,control_generation,fence_token,detail', 'seq'),
}


@dataclass(frozen=True)
class Entry:
    identity: str
    value: object
    start: float
    wall: float
    size: int

    def current(self):
        return (0 <= time.monotonic() - self.start < SECONDS
                and 0 <= time.time() - self.wall < SECONDS)


def read(conn, kind, *, cycle_id=None, project=None):
    """Return (supported, material). Never reuse mutable validation decisions.

    The payload branch executes only on a miss. Both the native witness
    and miss payload use one statement snapshot, including at READ COMMITTED.
    An assigned writer transaction gets a full payload and cannot seed reuse.
    """
    if psycopg is None or not isinstance(conn, psycopg.Connection):
        return False, None
    table, columns, order = _SOURCES[kind]
    if (kind == 'cycle') != (cycle_id is not None):
        raise ValueError('event material scope invalid')
    slot = (os.getpid(), kind, cycle_id, project)
    with _lock:
        prior = _entries.get(slot)
    if prior is not None and not prior.current():
        prior = None
    started, wall = time.monotonic(), time.time()
    where = ' WHERE cycle_id=%(cycle)s' if kind == 'cycle' else ''
    payload_where = 'cycle_id=%(cycle)s AND ' if kind == 'cycle' else ''
    first_order = 'generation' if kind == 'control' else 'seq'
    # Identifiers and expressions come only from the closed source list above.
    query = f"""
        WITH versions AS MATERIALIZED (
          SELECT seq,tableoid::text AS relation,xmin::text AS version,ctid::text AS location
          FROM public.{table}{where} ORDER BY seq LIMIT %(limit)s
        ), witness AS MATERIALIZED (
          SELECT CASE WHEN r.relkind='r' AND NOT r.relrowsecurity AND NOT r.relhasrules
             AND current_schemas(true)=ARRAY['pg_catalog','public']::name[]
             AND current_setting('session_replication_role')='origin'
             AND pg_current_xact_id_if_assigned() IS NULL AND NOT pg_is_in_recovery()
             AND has_function_privilege('pg_catalog.pg_control_system()','EXECUTE')
             AND (SELECT count(*) FROM versions)<=%(maximum)s
          THEN jsonb_build_array(
            (SELECT system_identifier::text FROM pg_control_system()),
            inet_server_addr(),inet_server_port(),d.oid,current_database(),
            pg_postmaster_start_time(),current_user,session_user,
            floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
            r.oid,r.xmin::text,r.ctid::text,pg_relation_filenode(r.oid),
            (SELECT jsonb_agg(jsonb_build_array(a.attnum,a.xmin::text,a.ctid::text)
                 ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid=r.oid),
            (SELECT jsonb_agg(jsonb_build_array(seq,relation,version,location) ORDER BY seq)
                 FROM versions)) END AS identity
          FROM pg_class r JOIN pg_database d ON d.datname=current_database()
          WHERE r.oid='public.{table}'::regclass
        )
        SELECT identity,NULL::jsonb AS payload,0 AS header,NULL::bigint AS ordering,NULL::bigint AS sequence
          FROM witness
        UNION ALL
        SELECT NULL,jsonb_build_array({columns}),1,{first_order},seq
          FROM public.{table} payload_events CROSS JOIN witness
          WHERE {payload_where}identity IS NOT NULL AND identity IS DISTINCT FROM %(prior)s::jsonb
        ORDER BY header,ordering,sequence
        """
    result = conn.execute(query, dict(cycle=cycle_id, limit=MAX_EVENTS + 1,
        maximum=MAX_EVENTS, prior=prior.identity if prior is not None else None)).fetchall()
    if not result:
        raise ValueError('event material relation unavailable')
    identity = result[0][0]
    rows = [row[1] for row in result[1:]]
    if identity is None or (not rows and prior is not None and not prior.current()):
        rows = conn.execute(f'SELECT {columns} FROM {table}{where} ORDER BY {order}',
                            dict(cycle=cycle_id) if kind == 'cycle' else None).fetchall()
        return True, project(rows) if project is not None else rows
    if prior is not None and identity == json.loads(prior.identity):
        return True, deepcopy(prior.value)
    value = project(rows) if project is not None else [tuple(item) for item in rows]
    # JSON size bounds retained memory, including large detail objects. The
    # decoded representation has a fixed event count bound as well.
    # Refuse retention before serializing/copying an oversized decoded graph.
    # In particular, never aggregate an unbounded history into one JSONB value
    # in PostgreSQL just to decide whether it fits a private Python memo.
    pending, size = [identity, rows], 0
    while pending and size <= MAX_BYTES:
        item = pending.pop()
        size += sys.getsizeof(item)
        if size > MAX_BYTES:
            return True, value
        if isinstance(item, (list, tuple)):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
    if size > MAX_BYTES:
        return True, value
    encoded = json.dumps([identity, rows], separators=(',', ':'))
    candidate = Entry(json.dumps(identity, separators=(',', ':')), deepcopy(value),
                      started, wall, max(size, len(encoded.encode())))
    if identity is not None and candidate.size <= MAX_BYTES and candidate.current():
        with _lock:
            _entries[slot] = candidate
            _entries.move_to_end(slot)
            while (len(_entries) > MAX_ENTRIES
                   or sum(entry.size for entry in _entries.values()) > MAX_BYTES):
                _entries.popitem(last=False)
    return True, value
