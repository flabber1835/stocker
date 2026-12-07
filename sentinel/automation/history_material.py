"""Bounded event material; every hit is witnessed in the current SQL snapshot."""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import sys
from threading import Lock
import time
from typing import NamedTuple
import zlib

try:
    import psycopg
except ModuleNotFoundError:  # The legacy psycopg 2 driver still uses full reads.
    psycopg = None

SECONDS = 60
MAX_EVENTS = 1024
MAX_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 32
MAX_DECODE_BYTES = 4 * 1024 * 1024
_lock = Lock()
_entries = OrderedDict()
_SOURCES = {
    'control': ('sentinel_automation_events', 'seq,generation,action,detail', 'generation,seq'),
    'cycle': ('sentinel_automation_cycle_events',
              'seq,from_state,to_state,control_generation,fence_token,detail', 'seq'),
}


class PackedRows(NamedTuple):
    data: bytes
    raw_size: int
    count: int


def _pack(rows):
    """Bound retained bytes without retaining the much larger decoded graph."""
    compressor = zlib.compressobj(level=1)
    data = bytearray()
    total = 0
    encoder = json.JSONEncoder(allow_nan=False, sort_keys=True, separators=(',', ':'))
    def append(chunk):
        nonlocal total
        if len(chunk) > MAX_DECODE_BYTES-total:
            return False
        encoded = chunk.encode('ascii')  # JSONEncoder's default ensure_ascii.
        total += len(encoded)
        data.extend(compressor.compress(encoded))
        return len(data) <= MAX_BYTES
    if len(rows) > MAX_EVENTS or not append('['):
        return None
    for index, row in enumerate(rows):
        if index and not append(','):
            return None
        begin = total
        for chunk in encoder.iterencode(row):
            if total-begin+len(chunk) > MAX_BYTES or not append(chunk):
                return None  # A single oversized event retains the full-read path.
    if not append(']'):
        return None
    data.extend(compressor.flush())
    if len(data) > MAX_BYTES:
        return None
    return PackedRows(bytes(data), total, len(rows))


def _unpack(value):
    if (not 0 <= value.raw_size <= MAX_DECODE_BYTES
            or not 0 <= value.count <= MAX_EVENTS or len(value.data) > MAX_BYTES):
        raise ValueError('event material encoding exceeds bounds')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(value.data, MAX_DECODE_BYTES+1)
    if (len(raw) != value.raw_size or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError('event material encoding is incomplete or oversized')
    rows = json.loads(raw)
    if (not isinstance(rows, list) or len(rows) != value.count
            or any(not isinstance(row, list) or len(row) != 6 for row in rows)):
        raise ValueError('event material encoding has changed shape')
    return [tuple(row) for row in rows]


def _retain(slot, candidate):
    if candidate.size <= MAX_BYTES and candidate.current():
        with _lock:
            _entries[slot] = candidate
            _entries.move_to_end(slot)
            while (len(_entries) > MAX_ENTRIES
                   or sum(entry.size for entry in _entries.values()) > MAX_BYTES):
                _entries.popitem(last=False)


@dataclass(frozen=True)
class Entry:
    identity: str
    value: object
    start: float
    wall: float
    size: int

    def current(self):
        return (self.start <= time.monotonic() < self.start + SECONDS
                and self.wall <= time.time() < self.wall + SECONDS)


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
          FROM witness CROSS JOIN LATERAL (
            SELECT {columns} FROM public.{table} payload_events
            WHERE {payload_where}identity IS NOT NULL AND identity IS DISTINCT FROM %(prior)s::jsonb
            OFFSET 0
          ) payload_events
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
        if isinstance(prior.value, PackedRows):
            try:
                return True, _unpack(prior.value)
            except (ValueError, TypeError, RecursionError, zlib.error):
                with _lock:
                    if _entries.get(slot) is prior:
                        _entries.pop(slot)
                # Optional cache damage cannot supply event/financial evidence.
                return True, conn.execute(f'SELECT {columns} FROM {table}{where} ORDER BY {order}',
                                         dict(cycle=cycle_id)).fetchall()
        return True, deepcopy(prior.value)
    value = project(rows) if project is not None else [tuple(item) for item in rows]
    if kind == 'cycle' and project is None:
        packed = _pack(rows)
        if packed is not None:
            encoded_identity = json.dumps(identity, separators=(',', ':'))
            size = sum(map(sys.getsizeof, (packed, packed.data, packed.raw_size,
                                          packed.count, encoded_identity, started, wall)))
            candidate = Entry(encoded_identity, packed, started, wall, size)
            _retain(slot, candidate)
        return True, value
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
    if identity is not None:
        _retain(slot, candidate)
    return True, value
