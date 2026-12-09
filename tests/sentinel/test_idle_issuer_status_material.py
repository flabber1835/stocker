"""Fresh native input witnesses may reuse metadata, never time-dependent permission."""
from dataclasses import replace
from datetime import datetime, timedelta
import json

import pytest

from sentinel.execution import issuer_refresh as worker
from sentinel.panel import issuer_status_material as material
from tests.sentinel.test_issuer_refresh import conn, pg, setup, Opener  # noqa: F401
from tests.sentinel.test_issuer_admission import BINDING, NOW


@pytest.fixture
def prepared(conn, monkeypatch):
    original = setup(conn, monkeypatch)
    worker.collect(conn, email='operator@example.test', now=NOW, opener=Opener())
    material._entries.clear()
    yield original
    material._entries.clear()


def reading(conn, *, readonly=True):
    conn.rollback()
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ' + (' READ ONLY' if readonly else ''))


def track(monkeypatch):
    original = worker._load
    calls = []
    def load(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(worker, '_load', load)
    return calls


def test_unchanged_native_projection_skips_full_validation_but_rechecks_time(conn, prepared, monkeypatch):
    calls = track(monkeypatch)
    reading(conn)
    first = worker.diagnostic(conn, binding=BINDING, now=NOW)
    assert first['valid']
    first['reason'] = 'CALLER_MUTATION'
    for _ in range(3):
        reading(conn)
        result = worker.diagnostic(conn, binding=BINDING, now=NOW+timedelta(seconds=1))
        assert result['valid'] and result['reason'] != 'CALLER_MUTATION'
    assert not worker.diagnostic(conn, binding=BINDING, now=NOW+timedelta(days=31))['valid']
    with pytest.raises(ValueError, match='future'):
        worker.diagnostic(conn, binding=BINDING, now=NOW-timedelta(seconds=1))
    assert len(calls) == 1, 'unchanged diagnostic revalidated the complete reference'
    worker.eligibility(conn, binding=BINDING, original=prepared, now=NOW)
    assert len(calls) == 2, 'trading eligibility reused display-only material'


@pytest.mark.parametrize('changed', ['current', 'anchors', 'source', 'delete', 'rewrite', 'column'])
def test_fresh_native_changes_never_reuse_old_projection(conn, prepared, monkeypatch, changed):
    calls = track(monkeypatch)
    reading(conn)
    assert worker.diagnostic(conn, binding=BINDING, now=NOW)['valid']
    conn.rollback()
    if changed in {'current', 'anchors', 'source'}:
        key = (worker._key(changed, BINDING) if changed != 'source' else
               worker.admission.SOURCE_PREFIX + conn.execute(
                   "SELECT state #>> '{body,source_sha256}' FROM sentinel_processed_sessions WHERE cursor_name=%s",
                   (worker._key('current', BINDING),)).fetchone()[0])
        conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{sha256}',to_jsonb(%s::text)) "
                     'WHERE cursor_name=%s', ('f'*64, key))
    elif changed == 'delete':
        conn.execute('DELETE FROM sentinel_processed_sessions WHERE cursor_name=%s',
                     (worker._key('anchors', BINDING),))
    elif changed == 'rewrite':
        conn.execute('ALTER TABLE sentinel_processed_sessions SET (fillfactor=90)')
        conn.execute('CLUSTER sentinel_processed_sessions USING sentinel_processed_sessions_pkey')
    else:
        conn.execute('ALTER TABLE sentinel_processed_sessions ADD COLUMN private_probe text')
    conn.commit()
    reading(conn)
    if changed in {'current', 'anchors', 'source', 'delete'}:
        with pytest.raises(ValueError):
            worker.diagnostic(conn, binding=BINDING, now=NOW)
    else:
        assert worker.diagnostic(conn, binding=BINDING, now=NOW)['valid']
    assert len(calls) == 2, 'native input change bypassed complete authentication'


@pytest.mark.parametrize('context', ['writeable', 'read-committed', 'assigned', 'temp', 'role'])
def test_unsupported_context_keeps_complete_validation(conn, prepared, monkeypatch, context):
    calls = track(monkeypatch)
    reading(conn, readonly=False)
    if context == 'read-committed':
        conn.rollback()
        conn.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY')
    elif context == 'assigned':
        conn.execute('SELECT pg_current_xact_id()')
    elif context == 'temp':
        conn.execute('CREATE TEMP TABLE private_probe(n int)')
    elif context == 'role':
        conn.execute('CREATE ROLE private_issuer_reader')
        conn.execute('GRANT USAGE ON SCHEMA public TO private_issuer_reader')
        conn.execute('GRANT SELECT ON sentinel_processed_sessions TO private_issuer_reader')
        conn.execute('SET ROLE private_issuer_reader')
    for _ in range(2):
        assert worker.diagnostic(conn, binding=BINDING, now=NOW)['valid']
    assert len(calls) == 2, 'unsupported context retained issuer status material'


@pytest.mark.parametrize('clock_change', ['hard-expiry', 'wall-reversal', 'mono-reversal'])
def test_original_clocks_are_not_renewed_by_hits(conn, prepared, monkeypatch, clock_change):
    calls = track(monkeypatch)
    clocks = [1000., 2000.]
    monkeypatch.setattr(material.time, 'monotonic', lambda: clocks[0])
    monkeypatch.setattr(material.time, 'time', lambda: clocks[1])
    reading(conn)
    worker.diagnostic(conn, binding=BINDING, now=NOW)
    clocks[:] = [1059., 2059.]
    worker.diagnostic(conn, binding=BINDING, now=NOW)
    assert len(calls) == 1
    clocks[:] = {'hard-expiry': [1600., 2600.], 'wall-reversal': [1059., 1999.],
                 'mono-reversal': [999., 2059.]}[clock_change]
    worker.diagnostic(conn, binding=BINDING, now=NOW)
    assert len(calls) == 2, 'expired or reversed original clocks supplied material'

def test_content_recheck_avoids_decode_without_moving_full_validation_deadline(conn, prepared, monkeypatch):
    calls = track(monkeypatch)
    clocks = [1000., 2000.]
    monkeypatch.setattr(material.time, 'monotonic', lambda: clocks[0])
    monkeypatch.setattr(material.time, 'time', lambda: clocks[1])
    checks = []
    original = material._contents
    def contents(*args):
        checks.append(clocks[0])
        return original(*args)
    monkeypatch.setattr(material, '_contents', contents)
    for offset in (0, 59, 60, 61, 599, 600):
        clocks[:] = [1000.+offset, 2000.+offset]
        reading(conn)
        assert worker.diagnostic(conn, binding=BINDING, now=NOW)['valid']
        assert len(calls) == (2 if offset == 600 else 1)
    assert checks == [1000., 1060., 1599., 1600.]


@pytest.mark.parametrize('kind', ['current', 'anchors', 'source'])
def test_expired_material_checks_actual_bytes_in_all_three_records(conn, prepared, monkeypatch, kind):
    from unittest.mock import patch
    calls = track(monkeypatch)
    reading(conn)
    worker.diagnostic(conn, binding=BINDING, now=NOW)
    entry = next(iter(material._entries.values()))
    key = worker._key(kind, BINDING) if kind != 'source' else next(
        key for key, _ in entry.contents if key not in {worker._key(k,BINDING) for k in ('current','anchors')})
    conn.rollback()
    conn.execute("UPDATE sentinel_processed_sessions SET state=jsonb_set(state,'{sha256}',to_jsonb(%s::text)) "
                 'WHERE cursor_name=%s', ('f'*64, key))
    conn.commit()
    reading(conn)
    # Hold the faster native witness constant to exercise the independent byte check.
    monkeypatch.setattr(material, '_witness', lambda *args: entry.identity)
    with patch.object(material.time,'monotonic',return_value=entry.start+60), \
            patch.object(material.time,'time',return_value=entry.wall+60):
        with pytest.raises(ValueError):
            worker.diagnostic(conn, binding=BINDING, now=NOW)
    assert len(calls) == 2


def test_takeover_rechecks_stored_owner_even_with_same_record_keys(conn, prepared, monkeypatch):
    calls = track(monkeypatch)
    reading(conn)
    worker.diagnostic(conn, binding=BINDING, now=NOW)
    owner = worker.admission._binding(BINDING).model_copy(update={'takeover_epoch': BINDING.takeover_epoch+1})
    with pytest.raises(ValueError, match='binding changed'):
        worker.diagnostic(conn, binding=owner, now=NOW)
    assert len(calls) == 2


def test_damaged_projection_is_not_returned(conn, prepared, monkeypatch):
    calls = track(monkeypatch)
    reading(conn)
    expected = worker.diagnostic(conn, binding=BINDING, now=NOW)
    slot, entry = next(iter(material._entries.items()))
    material._entries[slot] = replace(entry, projection=tuple(
        (k, 'DAMAGED' if k == 'reason' else v) for k, v in entry.projection))
    assert worker.diagnostic(conn, binding=BINDING, now=NOW) == expected
    assert len(calls) == 2


def test_server_restart_and_database_scope_are_native_witness_inputs(conn, prepared):
    reading(conn)
    keys = dict(current_key=worker._key('current', BINDING), anchors_key=worker._key('anchors', BINDING),
                source_prefix=worker.admission.SOURCE_PREFIX)
    witness = material._witness(conn, **keys)
    assert witness is not None
    # Server/database/user and catalog coordinates must all be represented by
    # actual database values, not an application URL or retained logical digest.
    facts = conn.execute('SELECT system_identifier::text,current_database(),current_user,'
                         'pg_postmaster_start_time() FROM pg_control_system()').fetchone()
    native = json.loads(witness)
    assert (native[0], native[4], native[6]) == facts[:3]
    assert datetime.fromisoformat(native[5]) == facts[3]


def test_restricted_readonly_role_uses_full_load_without_privileged_witness(conn, prepared, monkeypatch):
    calls = track(monkeypatch)
    conn.execute('CREATE ROLE private_readonly_issuer')
    conn.execute('GRANT USAGE ON SCHEMA public TO private_readonly_issuer')
    conn.execute('GRANT SELECT ON sentinel_processed_sessions TO private_readonly_issuer')
    conn.commit()
    conn.execute('SET ROLE private_readonly_issuer')
    conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    for _ in range(2):
        assert worker.diagnostic(conn, binding=BINDING, now=NOW)['valid']
    assert len(calls) == 2


def test_projection_retention_has_a_small_independent_entry_bound(monkeypatch):
    material._entries.clear()
    monkeypatch.setattr(material, '_witness', lambda *args: 'private-native-fixture')
    monkeypatch.setattr(material, '_contents', lambda *args: None)
    try:
        for index in range(5):
            assert material.measure(None, current_key=str(index), anchors_key='a', source_prefix='s', takeover_epoch=1,
                                    load=lambda: {'reason':'VALIDATED'}) == {'reason':'VALIDATED'}
        assert len(material._entries) == 4, 'issuer display material exceeded four slots'
        material.measure(None, current_key='oversized', anchors_key='a', source_prefix='s', takeover_epoch=1,
                         load=lambda: {'reason':'x'*5000})
        assert len(material._entries) == 4
    finally:
        material._entries.clear()
