"""Exact reversal of reviewed opening changes for historical architecture checks."""
import hashlib
import json
from pathlib import Path


def predecessor(module, raw):
    # Reconstruct the verified pre-opening source for the older architecture
    # checks, including their original guard-removal tests.
    raw = cash_scheduler_predecessor(module, raw)
    raw = _before_reviewed_changes(module, raw, 'alpaca-evidence-predecessor.json',
        'cc21a4ae1f4adcfbbd5196e001e0ae95cd93741775613fca7795e180b9601279',
        '61d7b1776949ac86fa89dd49308e27a0dc870ad2')
    raw = six_area_predecessor(module, raw)
    raw = _before_reviewed_changes(module, raw, 'close-observation-predecessor.json',
        '66b74774d1cfd1c5a9ef34d795bf1c4c44d2dfba37c5cd0dee9e84e67c89a952',
        'ce075e38845c15c9233798bb3977dea996ebad37')
    raw = _before_reviewed_changes(module, raw, 'nov30-paper-authority-predecessor.json',
        '9e3b8ab9d06a0ea63a7177ed7a801d88df79fc92b7132893bbf1c28e79601af7',
        '491a885af0042609c04504727f37ec35be1c2a19')
    raw = _before_reviewed_changes(module, raw, 'unified-buy-reservations-predecessor.json',
        '3035c0c8af7bfe3fc35eada8d6b9bc923cc7f6f431bb06676aca3292cd2f403d',
        '4e4c82b8caf4acb531c9c3777b1c1998201175ed')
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


def cash_scheduler_predecessor(module, raw):
    """Keep the shadow-before-cash falsifier at its exact reviewed source."""
    raw = _before_reviewed_changes(module, raw, 'omitted-fee-predecessor.json',
        'ee08fb5ec6b511dbc4db75667b9a26d811600d07a494334bad0e2dc4ed0f6f26',
        'c4f815c2ca0d4f11412b41cc84082412a323ecd6')
    return _before_reviewed_changes(module, raw, 'cash-scheduler-predecessor.json',
        '074b6713dc99948a969589a7f814be22138aff00b60199f29a76084b7564a245',
        '846f7b85b36ced98f5cf93c61ac91c07615fa7e0')


def six_area_predecessor(module, raw):
    """Recover only the exact independently fetched pre-repair main bytes."""
    from tests.support.retained_source import integrated_predecessor
    raw = integrated_predecessor(module, raw)
    return _before_reviewed_changes(module, raw, 'six-area-operational-predecessor.json',
        '93c4533c03cfa40d5b1c5b14eee5e75b2195c3f1258055745c6a6d488d6d7d3d',
        '53780fbdb64dc6ef0907d9739784105c4d2fa57b')


def _before_reviewed_changes(module, raw, filename, fixture_sha256, revision):
    fixture = Path(__file__).with_name(filename).read_bytes()
    assert hashlib.sha256(fixture).hexdigest() == fixture_sha256
    inventory = json.loads(fixture)
    assert inventory['predecessor'] == revision
    record = inventory['modules'].get(module)
    if record is None:
        return raw
    assert hashlib.sha256(raw).hexdigest() == record['after'], 'unreviewed opening source: ' + filename
    lines = raw.splitlines(keepends=True)
    for start, stop, old in reversed(record['edits']):
        lines[start:stop] = [old.encode('utf-8')]
    before = b''.join(lines)
    assert hashlib.sha256(before).hexdigest() == record['before'], 'opening predecessor differs'
    return before
