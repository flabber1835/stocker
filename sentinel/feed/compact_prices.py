"""Immutable framed price storage for large operational Alpaca source months."""
import base64
import binascii
from datetime import date
import hashlib
import json
import zlib

from sentinel.feed.rolling_contract import canonical_json, digest
from sentinel.feed.tickers_authority import _Fingerprint

SCHEMA = 'sentinel.acquisition-part/3'
MIN_ROWS = 4096
FRAME_BYTES = 256 * 1024
MAX_REFERENCE = 16 * 1024 * 1024
MAX_ROWS = 1_000_000


def pack(prices, auxiliary, component):
    """Return an authenticated document or use row-backed storage for larger units."""
    frames = []
    raw = bytearray()
    size = 0
    previous = None
    _, lo, hi = component.split('.')
    observed = _Fingerprint()
    for row in prices:
        key = (row['date'], row['ticker'])
        line = canonical_json(row).encode('ascii')
        if (len(line) + 1 > FRAME_BYTES or not lo <= key[0] <= hi
                or (previous is not None and key <= previous)):
            return None
        previous = key
        if len(raw) + len(line) + 1 > FRAME_BYTES:
            frame = base64.b64encode(zlib.compress(raw, 1)).decode('ascii')
            frames.append(frame)
            size += len(frame)
            if size > MAX_REFERENCE:
                return None
            raw.clear()
        raw.extend(line)
        raw.append(10)
        observed.add(line)
    if raw:
        frames.append(base64.b64encode(zlib.compress(raw, 1)).decode('ascii'))
    encoded = canonical_json({'auxiliary': auxiliary, 'frames': frames})
    if len(encoded) <= MAX_REFERENCE:
        return encoded, observed.digest()
    return None


def document(part_id, manifest, encoded):
    from sentinel.feed.acquisition_parts import PartCorrupt
    if (not isinstance(manifest, dict) or manifest.get('schema') != SCHEMA
            or digest(manifest) != part_id or not isinstance(encoded, str)
            or len(encoded) > MAX_REFERENCE or not encoded.isascii()
            or hashlib.sha256(encoded.encode('ascii')).hexdigest() != manifest.get('reference_sha256')):
        raise PartCorrupt('compact price reference checksum mismatch: ' + part_id)
    try:
        data = json.loads(encoded)
        if (not isinstance(data, dict) or set(data) != {'frames', 'auxiliary'}
                or not isinstance(data['frames'], list)
                or not isinstance(manifest['rows'], int) or not 0 < manifest['rows'] <= MAX_ROWS
                or not 0 < len(data['frames']) <= manifest['rows']):
            raise ValueError('invalid price frame directory')
        return data
    except (KeyError, ValueError, TypeError) as exc:
        raise PartCorrupt('invalid compact price document: ' + part_id) from exc


def rows(part_id, manifest, data):
    from sentinel.feed.acquisition_parts import PartCorrupt
    observed = _Fingerprint()
    previous = None
    try:
        _, lo, hi = manifest['component'].split('.')
        for frame in data['frames']:
            if not isinstance(frame, str) or len(frame) > 2 * FRAME_BYTES:
                raise ValueError('invalid price frame size')
            decoder = zlib.decompressobj()
            raw = decoder.decompress(base64.b64decode(frame, validate=True), FRAME_BYTES + 1)
            if (len(raw) > FRAME_BYTES or not decoder.eof or decoder.unused_data
                    or decoder.unconsumed_tail or not raw.endswith(b'\n')):
                raise ValueError('invalid compressed price frame')
            for line in raw.splitlines():
                value = json.loads(line)
                day, ticker = value['date'], value['ticker']
                key = (day, ticker)
                if (not isinstance(ticker, str) or not lo <= day <= hi
                        or (previous is not None and key <= previous)
                        or observed.rows >= manifest['rows']):
                    raise ValueError('duplicate or invalid price key')
                previous = key
                observed.add(line)
                yield part_id, date.fromisoformat(day), ticker, line.decode('ascii')
        if observed.rows != manifest['rows'] or observed.digest() != manifest['content_sha256']:
            raise ValueError('price content commitment mismatch')
    except (KeyError, TypeError, ValueError, zlib.error, binascii.Error) as exc:
        raise PartCorrupt('invalid compact price content: ' + part_id) from exc


def copy_expected_keys(conn, job_id, selected, retained):
    """Read immutable provider parts independently of candidate bar production."""
    from sentinel.feed.acquisition_parts import PartCorrupt

    bindings = conn.execute(
        "SELECT b.part_id,b.component FROM sentinel_acquisition_bindings b "
        "JOIN sentinel_acquisition_parts a USING(part_id) WHERE b.job_id=%s "
        "AND b.component LIKE 'SEP.%%' AND a.manifest->>'schema'=%s ORDER BY b.component",
        (job_id, SCHEMA)).fetchall()
    for part_id, component in bindings:
        part = conn.execute("SELECT manifest,canonical_reference FROM sentinel_acquisition_parts "
                            "WHERE part_id=%s", (part_id,)).fetchone()
        if part is None or part[0].get('component') != component:
            raise PartCorrupt('missing or mismatched expected-key source: ' + part_id)
        manifest, encoded = part
        data = document(part_id, manifest, encoded)
        with conn.cursor() as cur, cur.copy("COPY alpaca_expected_keys(session,security_id) FROM STDIN") as copy:
            for _, session, ticker, _ in rows(part_id, manifest, data):
                if ticker in retained and session.isoformat() >= retained[ticker]:
                    copy.write_row((session, selected[ticker]['asset_id']))

