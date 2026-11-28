"""Exact reversal of reviewed opening changes for historical architecture checks."""
import hashlib
import json
from pathlib import Path


def predecessor(module, raw):
    # Reconstruct the verified pre-opening source for the older architecture
    # checks, including their original guard-removal tests.
    raw = _before_unified_reservations(module, raw)
    fixture = Path(__file__).with_name("parallel-opening-predecessor.json")
    data = fixture.read_bytes()
    assert hashlib.sha256(data).hexdigest() == "28e03fff24c66a6500faa51b4fbec2e9106738f4d1662725c9161e6b20b9e48f"
    inventory = json.loads(data)
    assert inventory["predecessor"] == "43c9691fc4a8ae5c414c590a8f374f56c108abf8"
    record = inventory["modules"].get(module)
    if record is None:
        return raw
    assert hashlib.sha256(raw).hexdigest() == record["after"], "unreviewed opening source"
    lines = raw.splitlines(keepends=True)
    for start, stop, old in reversed(record["edits"]):
        lines[start:stop] = [old.encode("utf-8")]
    before = b"".join(lines)
    assert hashlib.sha256(before).hexdigest() == record["before"], "opening predecessor differs"
    return before


def _before_unified_reservations(module, raw):
    """Review the current funding delta without changing the older golden source."""
    fixture = Path(__file__).with_name('unified-buy-reservations-predecessor.json').read_bytes()
    assert hashlib.sha256(fixture).hexdigest() == '3035c0c8af7bfe3fc35eada8d6b9bc923cc7f6f431bb06676aca3292cd2f403d'
    inventory = json.loads(fixture)
    assert inventory['predecessor'] == '4e4c82b8caf4acb531c9c3777b1c1998201175ed'
    record = inventory['modules'].get(module)
    if record is None:
        return raw
    assert hashlib.sha256(raw).hexdigest() == record['after'], 'unreviewed opening source: reservation delta'
    lines = raw.splitlines(keepends=True)
    for start, stop, old in reversed(record['edits']):
        lines[start:stop] = [old.encode('utf-8')]
    before = b''.join(lines)
    assert hashlib.sha256(before).hexdigest() == record['before'], 'reservation predecessor differs'
    return before
