"""Exact reversal of reviewed opening changes for historical architecture checks."""
import hashlib
import json
from pathlib import Path


def predecessor(module, raw):
    # Reconstruct the verified pre-opening source for the older architecture
    # checks, including their original guard-removal tests.
    raw = deferred_valuation_predecessor(module, raw)
    raw = parked_valuation_predecessor(module, raw)
    raw = idle_read_catalog_predecessor(module, raw)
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


_PARKED_VALUATION_SOURCE = {
    'operational_schema.py': (
        '85a485f37cfa30e5e256b85329d1cfd9e46259a744b220e2608db4f1a6cec9c6',
        'ac6e1bb2ae362fc4a312338edfedfb1e58489fe3a5a89988eb2b3123d9ea1bac',
    ),
    'operational_catalog.py': (
        '349e9119c3c3dc4eb45583726043c367fcb68aa0ea4ea2027443466f1422cd2a',
        'd2253323ea0965cfb9066244038fa10ff589f716bd61cca6e6e77398cc81143f',
    ),
    'operational-catalog-v1.json': (
        '99af452be05610f585fed6797ed264c61d6a11237b20e50e6be7126e9dfd5dd3',
        'efda3017d7023cec1734725e58c38480fc1d2576c5b9744ed8337d3dba5f1255',
    ),
}


def deferred_valuation_predecessor(module, raw):
    """Recover the exact deployed immediate-trigger source from its successor."""
    raw = _before_reviewed_changes(module, raw, 'cycle-generation-predecessor.json',
        'ddf3d8c3e25a89f71639a43587758360a662c3a6a195ecef85a81b912b6c0bea',
        '3c50031d6800c407974786c1740147ce9d055314')
    if module == 'operational-catalog-v1.json':
        assert hashlib.sha256(raw).hexdigest() == (
            '79a7f71711b16b5c03e5128d24eb9be4babc0bce32fde767b24b0320564119c1'
        ), 'unreviewed opening source: deferred valuation catalog'
        value = json.loads(raw)
        del value['components']['sentinel.panel.parked_valuation/deferred']
        before = (json.dumps(value, sort_keys=True, separators=(',', ':'))+'\n').encode('ascii')
        assert hashlib.sha256(before).hexdigest() == _PARKED_VALUATION_SOURCE[module][0]
        return before
    return _before_reviewed_changes(module, raw, 'deferred-valuation-predecessor.json',
        '3fa1fbbe6e96755c57820eecf793ae476bff5ad27feb5b051f630c57e44d1e4c',
        '3eb0452900805ad2857f158dbe74ff10f09cf421')


def parked_valuation_predecessor(module, raw):
    """Recover only the exact schema and catalog before the valuation migration."""
    if module not in _PARKED_VALUATION_SOURCE:
        return raw
    successor, predecessor = _PARKED_VALUATION_SOURCE[module]
    assert hashlib.sha256(raw).hexdigest() == successor, 'unreviewed opening source: parked valuation'
    if module == 'operational_schema.py':
        raw = raw.replace(b",\n                          'sentinel.panel.parked_valuation')", b')', 1)
    elif module == 'operational_catalog.py':
        catalog_successor, catalog_predecessor = _PARKED_VALUATION_SOURCE['operational-catalog-v1.json']
        raw = raw.replace(catalog_successor.encode('ascii'), catalog_predecessor.encode('ascii'), 1)
        raw = raw.replace(b'        from sentinel.panel import parked_valuation\n'
                          b'        actual = parked_valuation.original_catalog(conn, actual, expected)\n', b'', 1)
    else:
        catalog = json.loads(raw)
        del catalog['components']['sentinel.panel.parked_valuation']
        raw = (json.dumps(catalog, sort_keys=True, separators=(',', ':'))+'\n').encode('ascii')
    assert hashlib.sha256(raw).hexdigest() == predecessor, 'parked valuation predecessor differs'
    return raw


def idle_read_catalog_predecessor(module, raw):
    """Undo only the reviewed wrapper; all historical catalog pins stay fixed."""
    if (module != 'operational_catalog.py' or hashlib.sha256(raw).hexdigest()
            != 'd2253323ea0965cfb9066244038fa10ff589f716bd61cca6e6e77398cc81143f'):
        return raw
    public = b'def require_extension(conn, module_name, *, allow_absent=False):\n'
    private = b'def _require_extension(conn, module_name, *, allow_absent=False):\n'
    assert raw.count(public) == raw.count(private) == 1
    start, end = raw.index(public), raw.index(private)
    before = raw[:start] + raw[end:].replace(private, public, 1)
    assert hashlib.sha256(before).hexdigest() == (
        '1e02dd79168fca719d2df73e4ebea2efe702d923095160e0c41d9dcbde85ede4')
    return before


def idle_read_physical_predecessor(path, raw):
    """Reverse the exact idle adapter witness before older witness overlays."""
    if (path == 'sentinel/physical_read_source_basis.py' and hashlib.sha256(raw).hexdigest()
            == '1333f3d0dff110d22167e10c64737f57d4be1a3f97c0dedfa71d67a4047d91b6'):
        new = b'PORTAL_RESERVATION_SHA256'
        declaration, = (line for line in raw.splitlines(keepends=True) if line.startswith(new+b' = '))
        raw = raw.replace(declaration, b'', 1)
        raw = raw.replace(b'observed in {PORTAL_STORE_SUCCESSOR_SHA256, PORTAL_RESERVATION_SHA256}',
                          b'observed == PORTAL_STORE_SUCCESSOR_SHA256', 1)
        raw = raw.replace(b'actual in {\n                    PORTAL_STORE_SUCCESSOR_SHA256, PORTAL_RESERVATION_SHA256}',
                          b'actual == PORTAL_STORE_SUCCESSOR_SHA256', 1)
        pin, = (line for line in raw.splitlines(keepends=True) if line.startswith(b'PROFILE_SHA256 = '))
        raw = raw.replace(pin,
            b"PROFILE_SHA256 = '1bd1d8e9077777426cbadb5e69940c08ff0c753b12d28b9ab92b751d57bf632c'\n", 1)
        assert hashlib.sha256(raw).hexdigest() == (
            '841d1a633461de8ace9af35396c07365e3f4ced14469afa70496707182d6912c')
    if (path != 'sentinel/physical_read_source_basis.py' or hashlib.sha256(raw).hexdigest()
            != '841d1a633461de8ace9af35396c07365e3f4ced14469afa70496707182d6912c'):
        return raw
    for name in (b'PORTAL_STORE_SUCCESSOR_SHA256', b'PORTAL_STORE_MODULE',
                 b'PORTAL_STORE_BASELINE_SHA256'):
        lines = [line for line in raw.splitlines(keepends=True) if line.startswith(name+b' = ')]
        assert len(lines) == 1
        raw = raw.replace(lines[0], b'', 1)
    pins = [line for line in raw.splitlines(keepends=True) if line.startswith(b'PROFILE_SHA256 = ')]
    assert len(pins) == 1
    raw = raw.replace(pins[0],
        b"PROFILE_SHA256 = '48b1b6ab41f43715104ad1da280c6f97ffc478070773f658c8a91fb822df7568'\n", 1)
    start, end = raw.index(b'def _read_matches('), raw.index(b'def contribution(')
    raw = raw[:start]+raw[end:]
    changes = (
        (b'if module not in BASELINES and module not in (ALPACA_PAGE_COMPILER, PORTAL_STORE_MODULE):',
         b'if module not in BASELINES and module != ALPACA_PAGE_COMPILER:'),
        (b'    if module == PORTAL_STORE_MODULE:\n'
         b'        return (PORTAL_STORE_BASELINE_SHA256\n'
         b'                if value is not None and actual == PORTAL_STORE_SUCCESSOR_SHA256 else actual)\n', b''),
        (b'all(_read_matches(root, name, digest)', b'all(_sha((root/name).read_bytes()) == digest'),
    )
    for current, previous in changes:
        assert raw.count(current) == 1
        raw = raw.replace(current, previous, 1)
    assert hashlib.sha256(raw).hexdigest() == (
        'ab6e899b5f9ddb5ba24b73a0057bec3ae1adb2256fffef1b9a48ec82df61f27a')
    return raw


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
