"""A short idle observation binds exact native authority and publication rows."""
from datetime import datetime, timedelta, timezone
from textwrap import dedent
import inspect

import pytest
from psycopg.pq import TransactionStatus

from sentinel import operational_schema
from sentinel.automation import idle_authority_material as material, store
from sentinel.feed import publication
from tests.sentinel.test_automation_runtime import idle_attestation
from tests.sentinel.test_automation_service import binding, config
from tests.sentinel.test_operational_catalog_integration import cluster, conn


def test_native_header_proves_same_context_and_refuses_revocation(conn):
    operational_schema.install_quiescent(conn)
    first = publication.publish(conn, window_start='2026-08-07', window_end='2026-08-11',
                                evidence={'frontier': '2026-08-11', 'test': True})
    expected = binding(config()).model_copy(update={'broker': 'alpaca'})
    digest = expected.certificate_sha256
    conn.execute("""INSERT INTO sentinel_signed_execution_certificates
        (certificate_sha256,certificate_id,key_id,envelope_bytes,envelope,claims,
         issuer_generation,not_before,expires_at)
        VALUES(%s,'private-native-row','offline-key',%s,'{}','{}',1,
               clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day')
        """, (digest, b'not authority: native header fixture'))
    conn.execute("""INSERT INTO sentinel_execution_authority_state
        (id,generation,highest_issuer_generation,active_certificate_sha256)
        VALUES(1,1,1,%s) ON CONFLICT(id) DO UPDATE SET
        generation=excluded.generation,highest_issuer_generation=excluded.highest_issuer_generation,
        active_certificate_sha256=excluded.active_certificate_sha256""", (digest,))
    conn.execute("""INSERT INTO sentinel_execution_certificate_lifecycle
        (certificate_sha256,status,activated_at) VALUES (%s,'ACTIVE',clock_timestamp())""", (digest,))
    conn.commit()
    store.activate(conn, binding=expected, actor='fixture', reason='native witness')
    store.release_kill(conn, expected_binding=expected, actor='fixture', reason='native witness')
    permit = store.acquire_lease(conn, holder_id='private-idle', lease_seconds=60)
    conn.rollback()

    def sample():
        return material.read(conn, permit, certificate_sha256=digest)

    original = sample()
    assert original is not None
    witness = material.Material((original.observed_at, ()), original, False)
    assert witness.matches(sample())
    assert conn.info.transaction_status == TransactionStatus.IDLE

    conn.execute('SELECT 1')
    assert witness.matches(sample())
    assert conn.info.transaction_status == TransactionStatus.INTRANS
    conn.rollback()

    # Mutating an older event in place changes neither row count nor the
    # current singleton. The combined proof must still see the native edit.
    conn.execute("UPDATE sentinel_automation_events SET reason='changed older evidence' "
                 "WHERE seq=(SELECT min(seq) FROM sentinel_automation_events)")
    conn.commit()
    changed_history = sample()
    assert changed_history is not None and not witness.matches(changed_history)

    publication.publish(conn, window_start='2026-08-07', window_end='2026-08-12',
                        evidence={'frontier': '2026-08-12', 'previous': first.version})
    next_publication = sample()
    assert next_publication is not None and next_publication.identity != changed_history.identity

    conn.execute('CREATE TABLE private_idle_authority_ddl (value int)')
    conn.commit()
    after_ddl = sample()
    assert after_ddl is not None and after_ddl.identity != next_publication.identity

    for table, values in [
        ('sentinel_execution_certificate_revocations', (digest,)),
        ('sentinel_execution_key_revocations', ('offline-key',)),
    ]:
        # Each source is exercised separately so one cannot mask the other.
        column = 'certificate_sha256' if 'certificate' in table else 'key_id'
        conn.execute(f"INSERT INTO {table} ({column},reason) VALUES (%s,'fixture')", values)
        conn.commit()
        assert sample() is None
        conn.execute(f"DELETE FROM {table} WHERE {column}=%s", values)
        conn.commit()

    conn.execute('UPDATE sentinel_automation_lease SET fence_token=fence_token+1')
    conn.commit()
    assert sample() is None


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['publication', 'database_clock', 'expiry', 'interleaved'])
async def test_native_idle_poll_retains_existing_signed_proof_deadline(
        idle_attestation, monkeypatch, change):
    item = idle_attestation
    runtime = item.runtime
    start = item.state['now']
    header_reads = []
    control_reads = []
    original_control = store.load_control

    def read_control(connection):
        control_reads.append(connection)
        return original_control(connection)

    def read(_conn, _permit, *, certificate_sha256):
        assert certificate_sha256 == item.state['control'].binding.certificate_sha256
        header_reads.append(item.state['now'])
        revision = item.state['publication']
        if (change == 'interleaved' and len(header_reads) == 2):
            item.state['publication'] = revision = 2
        observed_at = item.state.get('db_now', item.state['now'])
        return material.Header(observed_at, start-timedelta(days=1), start+timedelta(seconds=8),
                               ('private-native-publication', revision),
                               lease_expires_at=_permit.expires_at)

    monkeypatch.setattr(material, 'read', read)
    monkeypatch.setattr(store, 'load_control', read_control)
    await runtime.control_wake(item.conn)
    item.state['now'] = start + timedelta(seconds=3)
    await runtime.control_wake(item.conn)
    if change == 'interleaved':
        assert len(item.full) == 2
        assert runtime._idle_attestation_material is None
        return
    retained = runtime._idle_attestation_material
    assert retained is not None
    assert retained.attestation[0] == start
    canonical_count = len(item.lifecycle)
    canonical_control_count = len(control_reads)
    item.state['now'] = start + timedelta(seconds=6)
    await runtime.control_wake(item.conn)
    assert len(header_reads) == 3
    assert len(item.lifecycle) == canonical_count and len(item.verdicts) == 1
    assert len(control_reads) == canonical_control_count, 'warm hook replayed control history'
    assert runtime._idle_attestation_material.attestation is retained.attestation

    item.state['now'] = start + timedelta(seconds=7)
    if change == 'publication':
        item.state['publication'] = 2
    elif change == 'database_clock':
        item.state['db_now'] = start + timedelta(seconds=4)
    else:
        item.state['now'] = start + timedelta(seconds=8)
        item.state['revoked'] = True  # Canonical lifecycle refuses the expired fixture.
    await runtime.control_wake(item.conn)
    assert runtime._idle_attestation_material is None
    if change == 'expiry':
        assert item.verdicts[-1]['verdict'] == 'FAIL'
    else:
        assert len(item.full) == 2


@pytest.mark.asyncio
async def test_native_identity_has_a_behavioral_falsifier(idle_attestation, monkeypatch):
    source = dedent(inspect.getsource(material.Material.matches))
    guard = 'header.identity == self.header.identity'
    assert source.count(guard) == 1
    definitions = dict(vars(material))
    exec(source.replace(guard, 'True'), definitions)
    monkeypatch.setattr(material.Material, 'matches', definitions['matches'])
    with pytest.raises(AssertionError):
        await test_native_idle_poll_retains_existing_signed_proof_deadline(
            idle_attestation, monkeypatch, 'publication')


def test_expiry_exception_remains_bound_to_its_observed_certificate():
    now = datetime.now(timezone.utc)
    at_expiry = material.Header(now, now-timedelta(minutes=1), now, ('certificate-one',))
    use = material.Material((now, ()), at_expiry, True)
    assert use.matches(at_expiry)
    assert not material.Material((now, ()), at_expiry, False).matches(at_expiry)
    foreign = material.Header(now, at_expiry.not_before, now, ('certificate-two',))
    assert not use.matches(foreign)
