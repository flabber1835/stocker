"""Bounded content proofs, never publication, clock or execution authority."""
from collections import OrderedDict
import json
from threading import Lock

from sentinel.feed.rolling_contract import canonical_json

MAX_BYTES = 2 * 1024 * 1024
MAX_ENTRIES = 512
_entries = OrderedDict()
_bytes = 0
_lock = Lock()


def snapshot():
    # Values are immutable strings. An in-flight read keeps its exact proofs
    # even if another reader evicts them before PostgreSQL returns.
    with _lock:
        return dict(_entries)


def remember(wire_sha, canonical_sha, payload):
    """Only call after validating the complete payload's canonical digest."""
    global _bytes
    compact = canonical_json({key: payload[key] for key in ('basis', 'through', 'added')})
    size = len(compact) + len(wire_sha) + len(canonical_sha)
    if size > MAX_BYTES:
        return
    with _lock:
        old = _entries.pop(wire_sha, None)
        if old is not None:
            _bytes -= len(old[1]) + len(wire_sha) + len(old[0])
        _entries[wire_sha] = (canonical_sha, compact)
        _bytes += size
        while len(_entries) > MAX_ENTRIES or _bytes > MAX_BYTES:
            key, value = _entries.popitem(last=False)
            _bytes -= len(key) + len(value[0]) + len(value[1])


def restore(proof):
    canonical_sha, compact = proof
    return canonical_sha, json.loads(compact)
