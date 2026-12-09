"""Small authenticated issuer input projections; never trading permission."""
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
import hashlib
import json
import os
from threading import Lock
import time

import psycopg
from psycopg import pq, rows
from psycopg.types.json import JsonbLoader

SECONDS = 60
FULL_VALIDATION_SECONDS = 600
MAX_ENTRIES = 4
MAX_IDENTITY_BYTES = 16 * 1024
MAX_PROJECTION_BYTES = 4096
_entries = OrderedDict()
_lock = Lock()


@dataclass(frozen=True)
class Entry:
    identity: str
    projection: tuple
    sha256: str
    start: float
    wall: float
    origin: float
    origin_wall: float
    contents: tuple | None

    def within_full_validation(self):
        return (self.origin <= self.start <= time.monotonic() < self.origin + FULL_VALIDATION_SECONDS
                and self.origin_wall <= self.wall <= time.time() < self.origin_wall + FULL_VALIDATION_SECONDS)

    def current(self):
        return (self.within_full_validation() and time.monotonic() < self.start + SECONDS
                and time.time() < self.wall + SECONDS)


def _witness(conn, current_key, anchors_key, source_prefix):
    if not (isinstance(conn, psycopg.Connection)
            and conn.cursor_factory is psycopg.Cursor and conn.row_factory is rows.tuple_row
            and conn.info.parameter_status('is_superuser') == 'on'
            and conn.adapters.get_loader(3802, pq.Format.TEXT) is JsonbLoader
            and getattr(JsonbLoader, '_loads', None) is json.loads):
        return None
    row = conn.execute("""
        WITH selected AS MATERIALIZED (
          SELECT cursor_name,tableoid::text AS relation,
                 pg_relation_filenode(tableoid) AS storage,xmin::text AS version,ctid::text AS location
          FROM public.sentinel_processed_sessions
          WHERE cursor_name IN (%s,%s) OR cursor_name=%s || (
            SELECT state #>> '{body,source_sha256}' FROM public.sentinel_processed_sessions
            WHERE cursor_name=%s)
        )
        SELECT jsonb_build_array(s.system_identifier::text,inet_server_addr(),inet_server_port(),
          d.oid,current_database(),pg_postmaster_start_time(),current_user,session_user,
          current_setting('search_path'),current_setting('TimeZone'),current_setting('DateStyle'),
          floor(pg_snapshot_xmax(pg_current_snapshot())::text::numeric/4294967296),
          r.oid,r.xmin::text,r.ctid::text,pg_relation_filenode(r.oid),
          (SELECT jsonb_agg(jsonb_build_array(a.attnum,a.xmin::text,a.ctid::text,
                    t.oid,t.xmin::text,t.ctid::text) ORDER BY a.attnum)
             FROM pg_attribute a JOIN pg_type t ON t.oid=a.atttypid WHERE a.attrelid=r.oid),
          (SELECT jsonb_agg(to_jsonb(v) ORDER BY cursor_name,version,location) FROM selected v))
        FROM pg_control_system() s
        JOIN pg_database d ON d.datname=current_database()
        JOIN pg_class r ON r.oid=to_regclass('public.sentinel_processed_sessions')
        WHERE current_setting('transaction_isolation')='repeatable read'
          AND current_setting('transaction_read_only')='on'
          AND pg_current_xact_id_if_assigned() IS NULL AND NOT pg_is_in_recovery()
          AND current_setting('session_replication_role')='origin'
          AND current_schemas(true)=ARRAY['pg_catalog','public']::name[] AND pg_my_temp_schema()=0
          AND r.relkind='r' AND NOT r.relrowsecurity AND NOT r.relhasrules
          AND NOT EXISTS (SELECT FROM pg_inherits WHERE inhparent=r.oid OR inhrelid=r.oid)
          AND (SELECT count(*) FROM selected)=3
        """, (current_key, anchors_key, source_prefix, current_key)).fetchone()
    if row is None:
        return None
    identity = json.dumps(row[0], sort_keys=True, separators=(',', ':'), allow_nan=False)
    return identity if len(identity) <= MAX_IDENTITY_BYTES else None


def _bounded(projection):
    if type(projection) is not dict or len(projection) > 16:
        return None
    if any(type(k) is not str or type(v) not in (str, int, datetime, type(None))
           for k, v in projection.items()):
        return None
    if len(json.dumps(projection, default=str, ensure_ascii=True)) > MAX_PROJECTION_BYTES:
        return None
    return tuple(sorted(projection.items()))


def _contents(conn, current_key, anchors_key, source_prefix):
    # Use server-side bytes so repeated display checks never transfer the full
    # reference. Include its envelope and every row field stored in state.
    try:
        with conn.transaction():
            result = conn.execute("""
                SELECT cursor_name, encode(sha256(convert_to(state::text,'UTF8')), 'hex')
                FROM public.sentinel_processed_sessions
                WHERE cursor_name IN (%s,%s) OR cursor_name=%s || (
                    SELECT state #>> '{body,source_sha256}' FROM public.sentinel_processed_sessions
                    WHERE cursor_name=%s)
                ORDER BY cursor_name
                """, (current_key, anchors_key, source_prefix, current_key)).fetchall()
    except psycopg.Error:
        return None
    return tuple(result) if len(result) == 3 else None


def measure(conn, *, current_key, anchors_key, source_prefix, takeover_epoch, load):
    """Authenticate fully on miss; reuse only in the same freshly witnessed input state."""
    started, wall = time.monotonic(), time.time()
    identity = _witness(conn, current_key, anchors_key, source_prefix)
    if identity is None:
        return load()
    slot = (os.getpid(), current_key, takeover_epoch)
    with _lock:
        prior = _entries.get(slot)
    try:
        if type(prior) is Entry and prior.identity == identity and prior.within_full_validation():
            value = dict(prior.projection)
            if _bounded(value) == prior.projection and _seal(value) == prior.sha256:
                if prior.current():
                    return value
                if prior.contents is not None and _contents(conn, current_key, anchors_key, source_prefix) == prior.contents:
                    renewed = replace(prior, start=started, wall=wall)
                    if renewed.current():
                        with _lock:
                            if _entries.get(slot) is prior:
                                _entries[slot] = renewed
                        return value
    except (ValueError, TypeError, OverflowError):
        pass  # Damaged optional material always returns to complete validation.
    projection = load()
    packed = _bounded(projection)
    if packed is None:
        return projection
    contents = _contents(conn, current_key, anchors_key, source_prefix)
    entry = Entry(identity, packed, _seal(projection), started, wall, started, wall, contents)
    if entry.current() and _witness(conn, current_key, anchors_key, source_prefix) == identity:
        with _lock:
            _entries[slot] = entry
            _entries.move_to_end(slot)
            while len(_entries) > MAX_ENTRIES:
                _entries.popitem(last=False)
    return projection


def _seal(projection):
    raw = json.dumps(projection, default=str, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('ascii')).hexdigest()
