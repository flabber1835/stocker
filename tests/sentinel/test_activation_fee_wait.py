"""The fenced display observation uses real PostgreSQL identity and receipt clocks."""
from datetime import date, datetime, timedelta, timezone
import json

import psycopg
import pytest

from sentinel import activation_fee_wait as fee_wait, receipt_authentication
from tests.support.postgres import _EphemeralPostgres


SESSION = date(2026, 11, 16)
NOW = datetime(2026, 11, 17, 4, 3, 14, tzinfo=timezone.utc)
DEADLINE = datetime(2026, 11, 17, 9, 37, 29, tzinfo=timezone.utc)
CERTIFICATE = 'c' * 64


@pytest.fixture(scope='module')
def postgres():
    server = _EphemeralPostgres()
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def connection(postgres, monkeypatch):
    monkeypatch.setenv(receipt_authentication.KEY_ENV, 'activation-fee-receipt-test-key-only')
    monkeypatch.setenv('ALPACA_BASE_URL', 'https://paper-api.alpaca.markets')
    monkeypatch.setenv('SENTINEL_REVIEWED_DEPLOYMENT_MODE', 'dual')
    monkeypatch.setenv('SENTINEL_GIT_COMMIT', '1' * 40)
    monkeypatch.setenv('SENTINEL_RUNTIME_IMAGE_DIGEST', 'sha256:' + '2' * 64)
    monkeypatch.setenv('SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256', '3' * 64)
    monkeypatch.setenv('SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256', '4' * 64)
    monkeypatch.setenv('SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256', '5' * 64)
    monkeypatch.setenv('SENTINEL_VALIDATED_SHADOW_CONFIG_SHA256', '6' * 64)
    monkeypatch.setenv('SENTINEL_LOCAL_PAPER_MODE', 'OWNER_AUTHORIZED_FUNCTION_FIRST_V1')
    monkeypatch.setenv('SENTINEL_LOCAL_PAPER_BACKUP_POLICY', 'REQUIRED_V1')
    monkeypatch.setenv('SENTINEL_LOCAL_PAPER_ACCOUNT_ID', 'PAFIXTURE')
    with psycopg.connect(postgres.sync_dsn) as conn:
        conn.execute('CREATE TEMP TABLE sentinel_automation_control '
                     '(id int, enabled boolean, kill_switch_engaged boolean, generation bigint)')
        conn.execute('CREATE TEMP TABLE sentinel_execution_authority_state '
                     '(id int, active_certificate_sha256 text)')
        conn.execute('CREATE TEMP TABLE sentinel_account_binding (id int, deployment_id text, '
                     'broker text, broker_account_id text, takeover_epoch bigint, ownership_state text)')
        conn.execute('CREATE TEMP TABLE sentinel_corpus_publications (version bigint, window_end date)')
        conn.execute('INSERT INTO sentinel_automation_control VALUES (1,false,true,9)')
        conn.execute('INSERT INTO sentinel_execution_authority_state VALUES (1,%s)', (CERTIFICATE,))
        conn.execute("INSERT INTO sentinel_account_binding VALUES (1,'fixture','alpaca','PAFIXTURE',4,'SENTINEL_OWNED')")
        conn.execute('INSERT INTO sentinel_corpus_publications VALUES (83,%s)', (SESSION,))
        yield conn


def publish(connection, tmp_path, **overrides):
    options = dict(decision_session=SESSION, deadline=DEADLINE, certificate_sha256=CERTIFICATE,
                   now=NOW, state_dir=tmp_path)
    if overrides.get('scheduler_owned') is True:
        options['scheduler_owner'] = (9, 'fixture-worker', 7)
    return fee_wait.publish_owned(connection, **(options | overrides))


def test_fenced_fee_wait_round_trip_and_exact_expiry(connection, tmp_path):
    wait = publish(connection, tmp_path, deadline='2026-11-17T09:37:29Z')
    assert wait == fee_wait.ActivationFeeWait(SESSION, NOW, DEADLINE, NOW + timedelta(seconds=360), CERTIFICATE, 9)
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) == wait
    assert fee_wait.read_owned(connection, now=wait.valid_until, state_dir=tmp_path) is None
    assert fee_wait.read_owned(connection, now=NOW - timedelta(microseconds=1), state_dir=tmp_path) is None
    cutoff = NOW + timedelta(seconds=30)
    assert publish(connection, tmp_path, deadline=cutoff).valid_until == cutoff
    assert fee_wait.read_owned(connection, now=cutoff, state_dir=tmp_path) is None


@pytest.mark.parametrize('change', [
    'UPDATE sentinel_automation_control SET enabled=true',
    'UPDATE sentinel_automation_control SET kill_switch_engaged=false',
    'UPDATE sentinel_automation_control SET generation=generation+1',
    "UPDATE sentinel_execution_authority_state SET active_certificate_sha256=repeat('0',64)",
    'UPDATE sentinel_account_binding SET takeover_epoch=takeover_epoch+1',
    'UPDATE sentinel_corpus_publications SET window_end=window_end',
    'INSERT INTO sentinel_corpus_publications VALUES (84, DATE \'2026-11-16\')',
])
def test_durable_identity_changes_withdraw_receipt(connection, tmp_path, change):
    assert publish(connection, tmp_path) is not None
    connection.execute(change)
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None


@pytest.mark.parametrize('key,new_value', [
    ('SENTINEL_REVIEWED_DEPLOYMENT_MODE', 'shadow'),
    ('SENTINEL_REVIEWED_DEPLOYMENT_MODE', 'paper'),
    ('SENTINEL_LOCAL_PAPER_MODE', ''),
    ('SENTINEL_LOCAL_PAPER_BACKUP_POLICY', ''),
    ('SENTINEL_GIT_COMMIT', '7' * 40),
    ('SENTINEL_RUNTIME_IMAGE_DIGEST', 'sha256:' + '7' * 64),
    ('SENTINEL_REVIEWED_VALIDATION_BUNDLE_SHA256', '7' * 64),
    ('SENTINEL_VALIDATED_SOURCE_IDENTITY_SHA256', '7' * 64),
    ('SENTINEL_VALIDATED_DATA_PUBLICATION_SHA256', '7' * 64),
    ('ALPACA_BASE_URL', 'https://api.alpaca.markets'),
])
def test_reviewed_runtime_changes_withdraw_receipt(connection, tmp_path, monkeypatch, key, new_value):
    assert publish(connection, tmp_path) is not None
    monkeypatch.setenv(key, new_value)
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None


def test_tampered_and_unbounded_receipts_never_display(connection, tmp_path):
    assert publish(connection, tmp_path) is not None
    target = tmp_path / fee_wait.FILENAME
    envelope = json.loads(target.read_bytes())
    envelope['value']['deadline'] = '2026-11-17T09:35:00+00:00'
    target.write_text(json.dumps(envelope, sort_keys=True, separators=(',', ':')), encoding='ascii')
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None
    target.write_bytes(b' ' * (fee_wait.MAX_BYTES + 1))
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None


def test_invalid_publication_never_creates_or_replaces_marker(connection, tmp_path):
    target = tmp_path / fee_wait.FILENAME
    assert publish(connection, tmp_path, deadline='2026-11-17T14:30:01Z') is None
    assert publish(connection, tmp_path, deadline='2026-11-17T09:37:29') is None
    assert publish(connection, tmp_path, certificate_sha256='7' * 64) is None
    assert not target.exists()
    assert publish(connection, tmp_path) is not None
    before = target.read_bytes()
    assert publish(connection, tmp_path, decision_session='2026-11-13') is None
    assert target.read_bytes() == before


def test_only_current_owner_can_clear_receipt(connection, tmp_path):
    assert publish(connection, tmp_path) is not None
    fee_wait.clear_owned(connection, decision_session=SESSION, certificate_sha256='7' * 64, state_dir=tmp_path)
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is not None
    fee_wait.clear_owned(connection, decision_session=SESSION, certificate_sha256=CERTIFICATE, state_dir=tmp_path)
    assert not (tmp_path / fee_wait.FILENAME).exists()


@pytest.mark.parametrize("reason", ["ACTIVITY_STREAM_INTERRUPTED", "CASH_AMOUNT_PENDING"])
def test_general_pending_reason_is_signed_and_keeps_original_fence_and_expiry(connection, tmp_path, reason):
    wait = publish(connection, tmp_path, reason=reason)
    assert wait.reason == reason and wait.deadline == DEADLINE
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) == wait
    target = tmp_path / fee_wait.FILENAME
    envelope = json.loads(target.read_bytes())
    envelope["value"]["reason"] = "CASH_AMOUNT_PENDING" if reason != "CASH_AMOUNT_PENDING" else "ACTIVITY_STREAM_INTERRUPTED"
    target.write_bytes(fee_wait._canonical(envelope))
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None


@pytest.mark.parametrize("reason", ["UNKNOWN", None, [], {}])
def test_authenticated_unknown_reason_is_not_a_wait(connection, tmp_path, reason):
    publish(connection, tmp_path, reason="CASH_AMOUNT_PENDING")
    target = tmp_path / fee_wait.FILENAME
    envelope = json.loads(target.read_bytes())
    envelope["value"]["reason"] = reason
    envelope["signature"] = fee_wait._sign(envelope["value"])
    target.write_bytes(fee_wait._canonical(envelope))
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path) is None


def scheduler_control(connection):
    connection.execute('ALTER TABLE sentinel_automation_control ADD COLUMN certificate_sha256 text, '
        'ADD COLUMN deployment_id text, ADD COLUMN broker text, ADD COLUMN broker_account_id text, '
        'ADD COLUMN takeover_epoch bigint')
    connection.execute("UPDATE sentinel_automation_control SET enabled=true, kill_switch_engaged=false, "
        "certificate_sha256=%s, deployment_id='fixture', broker='alpaca', "
        "broker_account_id='PAFIXTURE', takeover_epoch=4", (CERTIFICATE,))
    connection.execute('CREATE TEMP TABLE sentinel_automation_lease '
        '(id int, holder_id text, fence_token bigint, control_generation bigint, expires_at timestamptz)')
    connection.execute("INSERT INTO sentinel_automation_lease VALUES (1,'fixture-worker',7,9,clock_timestamp()+interval '1 hour')")


def test_running_scheduler_wait_requires_its_exact_distinct_owner(connection, tmp_path):
    scheduler_control(connection)
    wait = publish(connection, tmp_path, reason='CASH_AMOUNT_PENDING', scheduler_owned=True)
    assert wait is not None and wait.scheduler_owned and wait.valid_until == NOW+timedelta(seconds=360)
    assert fee_wait.read_owned(connection, now=NOW, scheduler_state_dir=tmp_path) == wait
    assert publish(connection, tmp_path, reason='CASH_AMOUNT_PENDING') is None
    envelope = json.loads((tmp_path/fee_wait.FILENAME).read_bytes())
    assert envelope['value']['schema'] == fee_wait.SCHEDULER_SCHEMA
    assert envelope['value']['owner'] == 'SCHEDULER'
    fee_wait.clear_owned(connection, decision_session=SESSION, certificate_sha256=CERTIFICATE, scheduler_state_dir=tmp_path)
    assert not (tmp_path/fee_wait.FILENAME).exists()


@pytest.mark.parametrize('change', [
    'UPDATE sentinel_automation_control SET enabled=false',
    'UPDATE sentinel_automation_control SET kill_switch_engaged=true',
    'UPDATE sentinel_automation_control SET generation=generation+1',
    "UPDATE sentinel_automation_control SET certificate_sha256=repeat('0',64)",
    "UPDATE sentinel_automation_control SET deployment_id='foreign'",
    "UPDATE sentinel_automation_control SET broker_account_id='PAFOREIGN'",
    "UPDATE sentinel_automation_control SET broker='alpaca-live'",
    'UPDATE sentinel_automation_control SET takeover_epoch=takeover_epoch+1',
    'UPDATE sentinel_automation_lease SET fence_token=fence_token+1',
    "UPDATE sentinel_automation_lease SET holder_id='replacement-worker'",
    'UPDATE sentinel_automation_lease SET expires_at=clock_timestamp()',
])
def test_running_wait_is_withdrawn_on_changed_control_or_account(connection, tmp_path, change):
    scheduler_control(connection)
    wait = publish(connection, tmp_path, reason='CASH_AMOUNT_PENDING', scheduler_owned=True)
    assert wait is not None
    assert fee_wait.read_owned(connection, now=NOW, scheduler_state_dir=tmp_path) == wait
    connection.execute(change)
    assert fee_wait.read_owned(connection, now=NOW, scheduler_state_dir=tmp_path) is None


@pytest.mark.parametrize('reason,owned', [('FEE_POSTING_PENDING', True),
    ('ACTIVITY_STREAM_INTERRUPTED', True), ('CASH_AMOUNT_PENDING', 1)])
def test_scheduler_shape_cannot_reclassify_other_pending_conditions(connection, tmp_path, reason, owned):
    scheduler_control(connection)
    assert publish(connection, tmp_path, reason=reason, scheduler_owned=owned) is None


@pytest.mark.parametrize('owner', [(8, 'fixture-worker', 7), (9, 'old-worker', 7),
    (9, 'fixture-worker', 6), None, (True, 'fixture-worker', 7), (9, 'fixture-worker', True)])
def test_stale_callback_cannot_publish_for_a_new_owner(connection, tmp_path, owner):
    scheduler_control(connection)
    assert publish(connection, tmp_path, reason='CASH_AMOUNT_PENDING',
        scheduler_owned=True, scheduler_owner=owner) is None


def test_removed_original_callback_owner_guard_is_detected(connection, tmp_path, monkeypatch):
    import inspect
    source = inspect.getsource(fee_wait._subject)
    mutant = source.replace('if scheduler_owner is not None and owner != scheduler_owner:', 'if False:')
    assert source != mutant
    namespace = {}
    exec(compile(mutant, '<removed-cash-owner-guard>', 'exec'), fee_wait.__dict__, namespace)
    monkeypatch.setattr(fee_wait, '_subject', namespace['_subject'])
    with pytest.raises(AssertionError):
        test_stale_callback_cannot_publish_for_a_new_owner(connection, tmp_path, (9, 'old-worker', 7))


def test_scheduler_default_path_leaves_legacy_state_untouched(connection, tmp_path, monkeypatch):
    legacy, scheduler = tmp_path/'legacy', tmp_path/'scheduler'
    legacy.mkdir(); scheduler.mkdir()
    monkeypatch.setenv('SENTINEL_STATE_DIR', str(legacy))
    monkeypatch.setenv('SENTINEL_CASH_WAIT_STATE_DIR', str(scheduler))
    scheduler_control(connection)
    legacy.chmod(0o555)
    try:
        wait = fee_wait.publish_owned(connection, decision_session=SESSION, deadline=DEADLINE,
            certificate_sha256=CERTIFICATE, now=NOW, reason='CASH_AMOUNT_PENDING',
            scheduler_owned=True, scheduler_owner=(9,'fixture-worker',7))
        assert wait is not None, 'dedicated writer could not publish'
        assert (scheduler/fee_wait.FILENAME).exists(), 'dedicated writer used the wrong namespace'
        assert not (legacy/fee_wait.FILENAME).exists()
        assert fee_wait.read_owned(connection, now=NOW) == wait
        fee_wait.clear_owned(connection, decision_session=SESSION, certificate_sha256=CERTIFICATE)
        assert not (scheduler/fee_wait.FILENAME).exists()
    finally:
        legacy.chmod(0o700)


def test_legacy_writer_path_falsifier(connection, tmp_path, monkeypatch):
    original = fee_wait._target
    monkeypatch.setattr(fee_wait, '_target',
        lambda state_dir, **_kw: original(state_dir, scheduler_owned=False))
    with pytest.raises(AssertionError, match='dedicated writer'):
        test_scheduler_default_path_leaves_legacy_state_untouched(connection, tmp_path, monkeypatch)


def test_scheduler_record_in_legacy_namespace_is_not_consumed(connection, tmp_path):
    scheduler_control(connection)
    assert publish(connection, tmp_path, reason='CASH_AMOUNT_PENDING', scheduler_owned=True) is not None
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path,
        scheduler_state_dir=tmp_path/'separate') is None


def test_removed_namespace_binding_is_detected(connection, tmp_path, monkeypatch):
    import inspect
    source = inspect.getsource(fee_wait.read_owned)
    mutant = source.replace('wait.scheduler_owned is scheduler_owned and ', '').replace(
        'scheduler_owned=scheduler_owned)', 'scheduler_owned=wait.scheduler_owned)')
    assert mutant != source
    namespace = {}
    exec(compile(mutant, '<removed-wait-namespace-binding>', 'exec'), fee_wait.__dict__, namespace)
    monkeypatch.setattr(fee_wait, 'read_owned', namespace['read_owned'])
    with pytest.raises(AssertionError):
        test_scheduler_record_in_legacy_namespace_is_not_consumed(connection, tmp_path)


def test_aliased_namespaces_are_refused(connection, tmp_path):
    assert publish(connection, tmp_path) is not None
    assert fee_wait.read_owned(connection, now=NOW, state_dir=tmp_path,
        scheduler_state_dir=tmp_path) is None


def test_removed_namespace_separation_is_detected(connection, tmp_path, monkeypatch):
    import inspect
    source = inspect.getsource(fee_wait._targets)
    mutant = source.replace('if scheduler == fenced:', 'if False:')
    assert mutant != source
    namespace = {}
    exec(compile(mutant, '<removed-wait-namespace-separation>', 'exec'), fee_wait.__dict__, namespace)
    monkeypatch.setattr(fee_wait, '_targets', namespace['_targets'])
    with pytest.raises(AssertionError):
        test_aliased_namespaces_are_refused(connection, tmp_path)
