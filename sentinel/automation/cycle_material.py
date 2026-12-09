"""Bounded diagnostic bytes, selected only by a fresh single-statement witness."""
from collections import OrderedDict
from dataclasses import dataclass
import json
import math
import os
import re
import sys
from threading import Lock
import time
import zlib

import psycopg
from psycopg import pq, rows
from psycopg.types.json import JsonbLoader

MAX_BYTES = 2 * 1024 * 1024
MAX_RAW_BYTES = 4 * 1024 * 1024
MAX_GRAPH_BYTES = 8 * 1024 * 1024
MAX_NODES = 100_000
MAX_DEPTH = 32
MAX_ENTRIES = 32
SECONDS = 60
_lock = Lock()
_entries = OrderedDict()
_LOCKING_QUERY = re.compile(r'\bFOR\s+(?:UPDATE|NO\s+KEY\s+UPDATE|SHARE|KEY\s+SHARE)\b', re.I)


@dataclass(frozen=True)
class Entry:
    identity: str
    data: bytes
    raw_size: int
    start: float
    wall: float
    size: int

    def current(self):
        return (self.start <= time.monotonic() < self.start + SECONDS
                and self.wall <= time.time() < self.wall + SECONDS)


def _pack(value):
    if type(value) is not dict:
        return None
    pending, count, size = [(value, 0)], 0, 0
    while pending:
        item, depth = pending.pop()
        count += 1
        size += sys.getsizeof(item)
        if count > MAX_NODES or depth > MAX_DEPTH or size > MAX_GRAPH_BYTES:
            return None
        kind = type(item)
        if kind is dict:
            if any(type(key) is not str for key in item):
                return None
            children = [*item.keys(), *item.values()]
        elif kind is list:
            children = item
        elif kind in (str, int, bool, type(None)) or kind is float and math.isfinite(item):
            continue
        else:
            return None
        if count + len(pending) + len(children) > MAX_NODES:
            return None
        pending.extend((child, depth + 1) for child in children)
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(encoded) > MAX_RAW_BYTES:
        return None
    data = zlib.compress(encoded.encode('ascii'), level=1)
    return (data, len(encoded)) if len(data) <= MAX_BYTES else None


def _unpack(entry):
    if not 0 <= entry.raw_size <= MAX_RAW_BYTES or len(entry.data) > MAX_BYTES:
        raise ValueError('cycle diagnostic material exceeds bounds')
    decoder = zlib.decompressobj()
    raw = decoder.decompress(entry.data, MAX_RAW_BYTES + 1)
    if (len(raw) != entry.raw_size or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError('cycle diagnostic material is incomplete')
    value = json.loads(raw)
    if type(value) is not dict:
        raise ValueError('cycle diagnostic material changed shape')
    return value


def _retain(slot, entry):
    if entry.size > MAX_BYTES or not entry.current():
        return
    with _lock:
        _entries[slot] = entry
        _entries.move_to_end(slot)
        while len(_entries) > MAX_ENTRIES or sum(item.size for item in _entries.values()) > MAX_BYTES:
            _entries.popitem(last=False)


def _supported(conn, query):
    return (isinstance(conn, psycopg.Connection)
            and conn.cursor_factory is psycopg.Cursor and conn.row_factory is rows.tuple_row
            and conn.info.parameter_status('is_superuser') == 'on'
            and conn.adapters.get_loader(3802, pq.Format.TEXT) is JsonbLoader
            and getattr(JsonbLoader, '_loads', None) is json.loads
            and not _LOCKING_QUERY.search(query))


def _complete(conn, query, params, *, one=False):
    with conn.cursor() as cursor:
        if params:
            cursor.execute(query, params)
        else:
            cursor.execute(query)
        if one:
            row = cursor.fetchone()
            return [] if row is None else [row]
        return cursor.fetchall()


def read(conn, query, params=(), *, one=False):
    """Preserve a store cycle query; only matching diagnostic bytes may be omitted."""
    if not _supported(conn, query):
        return _complete(conn, query, params, one=one)
    selected, suffix = query.split(' FROM sentinel_automation_cycles', 1)
    names = [name.removeprefix('c.') for name in selected.removeprefix('SELECT ').split(',')]
    if 'diagnostic' not in names or names[0] != 'cycle_id':
        raise ValueError('unsupported cycle material selection')
    alias = 'c' if suffix.startswith(' c ') else 'sentinel_automation_cycles'
    if alias == 'c':
        suffix = suffix[2:]
    with _lock:
        prior = {slot[1]: item for slot, item in _entries.items()
                 if slot[0] == os.getpid() and item.current()}
    try:
        candidates = json.dumps({key: json.loads(item.identity) for key, item in prior.items()},
                                separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        with _lock:
            for key in prior:
                _entries.pop((os.getpid(), key), None)
        return _complete(conn, query, params, one=one)
    identity = (f'CASE WHEN _cycle_native.identity IS NOT NULL THEN '
                f'jsonb_build_array(_cycle_native.identity,{alias}.tableoid::text,'
                f'pg_relation_filenode({alias}.tableoid),{alias}.xmin::text,{alias}.ctid::text) END')
    reuse = f'({identity} IS NOT NULL AND _cycle_candidates.value->{alias}.cycle_id=({identity}))'
    columns = ','.join(f'CASE WHEN {reuse} THEN NULL::jsonb ELSE {alias}.diagnostic END'
                       if name == 'diagnostic' else f'{alias}.{name}' for name in names)
    native = f"""
        WITH _cycle_candidates AS MATERIALIZED (SELECT %s::jsonb AS value),
        _cycle_native AS MATERIALIZED (
          SELECT (SELECT CASE WHEN r.relkind='r' AND NOT r.relrowsecurity AND NOT r.relhasrules
               AND NOT EXISTS (SELECT FROM pg_inherits WHERE inhparent=r.oid OR inhrelid=r.oid)
               AND current_schemas(true)=ARRAY['pg_catalog','public']::name[]
               AND current_setting('session_replication_role')='origin'
               AND pg_current_xact_id_if_assigned() IS NULL AND NOT pg_is_in_recovery()
               AND has_function_privilege('pg_catalog.pg_control_system()','EXECUTE')
            THEN jsonb_build_array(
              (SELECT system_identifier::text FROM pg_control_system()),
              inet_server_addr(),inet_server_port(),d.oid,current_database(),pg_postmaster_start_time(),
              current_user,session_user,current_setting('search_path'),
              floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
              r.oid,r.xmin::text,r.ctid::text,pg_relation_filenode(r.oid),
              (SELECT jsonb_agg(jsonb_build_array(a.attnum,a.xmin::text,a.ctid::text,
                         t.oid,t.xmin::text,t.ctid::text) ORDER BY a.attnum)
               FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid WHERE a.attrelid=r.oid)) END
            FROM pg_class r JOIN pg_database d ON d.datname=current_database()
            WHERE r.oid=to_regclass('public.sentinel_automation_cycles')) AS identity
        )
        SELECT {columns},{identity},{reuse}
        FROM sentinel_automation_cycles {'c' if alias == 'c' else ''}
        CROSS JOIN _cycle_native CROSS JOIN _cycle_candidates {suffix}
        """
    started, wall = time.monotonic(), time.time()
    records = _complete(conn, native, (candidates, *params))
    output = []
    diagnostic_index = names.index('diagnostic')
    for record in records:
        value, witness, reused = list(record[:-2]), record[-2], record[-1]
        key = str(value[0])
        if reused:
            item = prior.get(key)
            try:
                if item is None or not item.current() or json.loads(item.identity) != witness:
                    raise ValueError('cycle diagnostic candidate expired or changed')
                value[diagnostic_index] = _unpack(item)
            except (ValueError, TypeError, RecursionError, zlib.error):
                with _lock:
                    _entries.pop((os.getpid(), key), None)
                # Repeat the whole selection; do not mix separate statement snapshots.
                return _complete(conn, query, params, one=one)
        elif witness is not None:
            packed = _pack(value[diagnostic_index])
            if packed is not None:
                data, raw_size = packed
                encoded_identity = json.dumps(witness, separators=(',', ':'))
                size = sum(map(sys.getsizeof, (data, encoded_identity, key, raw_size, started, wall))) + 192
                _retain((os.getpid(), key), Entry(encoded_identity, data, raw_size, started, wall, size))
        output.append(tuple(value))
    return output
