"""A local display uses the facts authenticated for its own collection."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sentinel import binding, local_paper
from sentinel.execution import issuer_refresh
from sentinel.panel import model, sources


def test_operator_observes_binding_once_and_rechecks_on_next_collection(monkeypatch):
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    current = binding.AccountBinding('release', 'alpaca', 'PA123', 1)
    reads = []
    source_at = now - timedelta(minutes=5)
    expiry = now + timedelta(seconds=1)
    digest = 'sha256:' + 'b' * 64
    for key, value in {
        local_paper.MODE_ENV: local_paper.MODE, local_paper.ACCOUNT_ENV: 'PA123',
        local_paper.BACKUP_POLICY_ENV: local_paper.BACKUP_POLICY,
        'ALPACA_BASE_URL': 'https://paper-api.alpaca.markets',
        'SENTINEL_GIT_COMMIT': 'a' * 40, 'SENTINEL_IMAGE_SOURCE_REVISION': 'a' * 40,
        'SENTINEL_RUNTIME_IMAGE_DIGEST': digest, 'SENTINEL_TEST_IMAGE_DIGEST': digest,
    }.items():
        monkeypatch.setenv(key, value)

    def load_owner(_):
        reads.append('binding')
        return current

    def diagnostic(_conn, *, binding, now):
        assert binding == current.identity
        return dict(valid=now < expiry, coverage='private', quarantined=0, source_observed_at=source_at,
                    last_success_at=source_at, next_attempt_at=expiry, reason='fixture', expires_at=expiry)

    def read(conn, fn, timeout_ms, *, default=None):
        reads.append(fn.__name__)
        if fn.__name__ == 'issuer_fact':
            return fn(conn), None
        return default, None

    monkeypatch.setattr(binding, 'require', load_owner)
    monkeypatch.setattr(issuer_refresh, 'diagnostic', diagnostic)
    frame = SimpleNamespace(connection=object(), read=read)

    def collect(at):
        rows, errors = sources._operator_evidence_rows('private', now=at, frame=frame)
        return {item.key: item for item in rows}, errors

    for instant, expected in ((now, model.OK), (expiry, model.FAIL)):
        reads.clear()
        rows, errors = collect(instant)
        assert not errors
        assert rows['issuer_reference'].as_of == source_at
        assert rows['issuer_reference'].valid_until == expiry
        assert rows['issuer_reference'].status == expected
        assert rows['runtime_identity'].status == model.OK
        assert reads.count('binding') == 1
        assert '_backup_evidence_snapshot' in reads
        assert not {'_bound_account_id', '_authority_lifecycle', '_runtime_verdict'}.intersection(reads)

    monkeypatch.setenv('SENTINEL_IMAGE_SOURCE_REVISION', 'c' * 40)
    rows, errors = collect(now)
    assert rows['runtime_identity'].status == model.UNKNOWN and errors
    monkeypatch.setenv('SENTINEL_IMAGE_SOURCE_REVISION', 'a' * 40)
    current = binding.AccountBinding('replacement', 'alpaca', 'PA456', 2)
    rows, errors = collect(now)
    assert rows['runtime_identity'].status == model.UNKNOWN and errors


def test_fee_display_authenticates_once_and_checks_ledger(monkeypatch):
    from decimal import Decimal

    from sentinel.execution import broker_cash, omitted_fee_reconciliation as fees

    class Connection:
        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, *_):
            pass

        def fetchall(self):
            return []

    reads = []

    def retained(conn, **scope):
        reads.append(scope)
        return {}

    conn = Connection()
    monkeypatch.setenv('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
    monkeypatch.setattr(fees, 'retained', retained)
    assert sources._inferred_fee_overview(conn, account_id='PA123') is None
    assert reads == [dict(broker='alpaca', account_id='PA123')]
    proof = SimpleNamespace(amount=Decimal('-0.01'))

    def with_fee(conn, **scope):
        reads.append(scope)
        return {'missing-fee': proof}

    reads.clear()
    monkeypatch.setattr(fees, 'retained', with_fee)
    with pytest.raises(broker_cash.BrokerCashAuthorityRefused, match='missing its exact cash row'):
        sources._inferred_fee_overview(conn, account_id='PA123')
    assert reads == [dict(broker='alpaca', account_id='PA123')]
