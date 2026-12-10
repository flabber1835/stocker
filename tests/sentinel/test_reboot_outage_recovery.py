from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from sentinel import backup_guard, backup_runtime_authority, operational_evidence
from sentinel.automation import store as automation_store
from sentinel.automation.model import (
    AutomationConfig,
    CallbackDeadlineExceeded,
    CycleRecord,
    CycleState,
    DataIntegrityFailure,
    LeaderPermit,
    NonRetryableCallbackRefused,
    TickAction,
    TransientInfrastructureFailure,
)
from sentinel.automation_resilience import RecoveryAutomationService
from sentinel.automation_recovery import ProductionAutomation


ROOT = Path(os.environ.get("SENTINEL_REPO_ROOT")
            or Path(__file__).resolve().parents[2])


def _write_fake_backup_docker(path: Path) -> None:
    path.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = info ]; then\n"
        "  printf '%s\\n' \"${FAKE_DOCKER_ROOT:-/unreadable-docker-root}\"\n"
        "  exit 0\n"
        "fi\n"
        "case \" $* \" in *' --entrypoint id '*) echo 999; exit 0;; esac\n"
        "mode=\n"
        "parent=\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    MODE=*) mode=\"${arg#MODE=}\";;\n"
        "    *:/probe) parent=\"${arg%:/probe}\";;\n"
        "  esac\n"
        "done\n"
        "if [ -n \"$mode\" ]; then\n"
        "  marker=\"$parent/.sentinel-independent-durable-target-v1\"\n"
        "  expected=sentinel-independent-durable-target-v1\n"
        "  if [ \"$mode\" = initialize ] && [ ! -e \"$marker\" ] && [ ! -L \"$marker\" ]; then\n"
        "    printf '%s\\n' \"$expected\" > \"$marker\" || exit 3\n"
        "    chmod 0444 \"$marker\" || exit 3\n"
        "  fi\n"
        "  if [ -L \"$marker\" ]; then echo INVALID_SYMLINK; exit 3; fi\n"
        "  if [ ! -e \"$marker\" ]; then echo MISSING; exit 4; fi\n"
        "  if [ ! -f \"$marker\" ] || [ ! -r \"$marker\" ]; then echo INVALID_TYPE; exit 3; fi\n"
        "  content=\"$(cat \"$marker\")\" || { echo INVALID_UNREADABLE; exit 3; }\n"
        "  if [ \"$content\" != \"$expected\" ]; then echo INVALID_CONTENT; exit 3; fi\n"
        "  echo VALID\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


async def _noop(_context):
    return None


def _service(**config_overrides):
    config = AutomationConfig(**config_overrides)
    return RecoveryAutomationService(
        config=config,
        holder_id="recovery-test",
        refresh=_noop,
        prepare=_noop,
        recover=_noop,
        execute=_noop,
    )


@pytest.mark.parametrize("source_probe", [
    pytest.param(None, id="without-source-probe"),
    pytest.param({"session": "2026-08-31", "identities": ["111101"]}, id="with-source-probe"),
])
def test_transient_outage_never_exhausts_activation_generation(source_probe):
    service = _service(
        refresh_max_attempts=2,
        retry_base_seconds=1,
        retry_max_seconds=10,
    )
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    cycle = SimpleNamespace(diagnostic={
        "retry_phase": "REFRESH",
        "phase_attempt_count": 1000,
        "first_failure_at": (now - timedelta(days=7)).isoformat(),
        "source_probe": source_probe,
    })
    terminal, diagnostic = service._failure_diagnostic(
        cycle=cycle,
        phase="REFRESH",
        exc=TransientInfrastructureFailure("provider unavailable"),
        now=now,
    )
    assert terminal is False
    assert diagnostic["callback_failure"] == "TRANSIENT_INFRASTRUCTURE"
    assert diagnostic["availability_retry_unbounded"] is True
    assert diagnostic["phase_attempt_count"] == 1001
    if source_probe is None:
        assert "source_probe" not in diagnostic
    else:
        assert diagnostic["source_probe"] == source_probe


def test_native_integrity_blocks_unattended_recovery_while_transport_retries():
    service = _service(recover_max_attempts=2)
    now = datetime(2026, 11, 17, 14, 52, tzinfo=timezone.utc)
    cycle = SimpleNamespace(diagnostic={
        "retry_phase": "RECOVER", "phase_attempt_count": 1000})

    terminal, diagnostic = service._failure_diagnostic(
        cycle=cycle, phase="RECOVER",
        exc=DataIntegrityFailure("unsupported native TRD execution_type"),
        now=now)
    assert terminal is True
    assert diagnostic["callback_failure"] == "DATA_INTEGRITY"
    assert "availability_retry_unbounded" not in diagnostic

    retry, retry_diagnostic = service._failure_diagnostic(
        cycle=cycle, phase="RECOVER",
        exc=TransientInfrastructureFailure("broker read timed out"),
        now=now)
    assert retry is False
    assert retry_diagnostic["availability_retry_unbounded"] is True


def test_long_data_callback_restarts_after_deadline_without_blocking():
    service = _service(refresh_max_attempts=1)
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    cycle = SimpleNamespace(diagnostic={
        "retry_phase": "REFRESH", "phase_attempt_count": 40})
    terminal, diagnostic = service._failure_diagnostic(
        cycle=cycle,
        phase="REFRESH",
        exc=CallbackDeadlineExceeded("bounded refresh runtime reached"),
        now=now,
    )
    assert terminal is False
    assert diagnostic["callback_failure"] == "BOUNDED_CALLBACK_RESTART"
    assert diagnostic["bounded_checkpoint_restart"] is True


def test_execution_callback_deadline_routes_to_read_only_recovery(monkeypatch):
    service = _service(execute_max_attempts=100)
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    cycle = CycleRecord.model_construct(
        cycle_id="cycle-1", state=CycleState.EXECUTING)
    permit = LeaderPermit(
        holder_id="recovery-test",
        fence_token=1,
        control_generation=1,
        acquired_at=now,
        expires_at=now + timedelta(seconds=30),
    )
    captured = {}
    reconciled = CycleRecord.model_construct(
        cycle_id="cycle-1", state=CycleState.RECONCILING)

    def transition(_conn, **kwargs):
        captured.update(kwargs)
        return reconciled

    monkeypatch.setattr(automation_store, "transition_cycle", transition)
    result = service._handle_callback_failure(
        object(), now=now, cycle=cycle, permit=permit,
        phase="EXECUTE",
        exc=CallbackDeadlineExceeded("execution transport boundary timed out"),
    )
    assert result.action is TickAction.RETRY_SCHEDULED
    assert result.cycle is reconciled
    assert captured["to_state"] is CycleState.RECONCILING
    assert captured["next_wake_at"] == now
    assert captured["diagnostic"]["retry_phase"] == "RECOVER"
    assert captured["diagnostic"]["direct_execution_retry_permitted"] is False


def test_unbounded_retry_backoff_saturates_without_huge_integer_growth():
    service = _service(retry_base_seconds=5, retry_max_seconds=900)
    now = datetime(2026, 9, 1, 12, 0, tzinfo=timezone.utc)
    assert service._retry_at(now, 1_000_000) == now + timedelta(seconds=900)


class _Conn:
    def __init__(self):
        self.rollbacks = 0
        self.commits = 0
        self.closed = False

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_temporary_backup_loss_is_typed_transient(monkeypatch):
    runtime = object.__new__(ProductionAutomation)
    conn = _Conn()
    runtime.connect = lambda: conn
    monkeypatch.setattr(
        backup_runtime_authority, "require", lambda *_a, **_k: None)
    monkeypatch.setattr(
        backup_guard, "require_writes_permitted",
        lambda *_a, **_k: (_ for _ in ()).throw(
            backup_guard.BackupUnavailable("mount offline")),
    )
    with pytest.raises(TransientInfrastructureFailure, match="temporarily"):
        runtime._require_backup_for_new_mutation("test mutation")
    assert conn.rollbacks == 1
    assert conn.closed is True


def test_successful_automation_backup_check_publishes_runtime_proof(monkeypatch):
    runtime = object.__new__(ProductionAutomation)
    conn = _Conn()
    runtime.connect = lambda: conn
    proof = {"enabled": True, "base_backup": "base-20260913"}
    recorded = []
    monkeypatch.setattr(
        backup_runtime_authority, "require", lambda *_a, **_k: proof)
    monkeypatch.setattr(
        backup_guard, "require_writes_permitted",
        lambda *_a, **_k: "permitted")
    monkeypatch.setattr(
        operational_evidence, "record_backup_proof",
        lambda connection, **kwargs: recorded.append((connection, kwargs)))

    assert runtime._require_backup_for_new_mutation("test mutation") == \
        "permitted"
    assert recorded == [(conn, {"kind": "RUNTIME_CHAIN", "proof": proof})]
    assert conn.commits == 1
    assert conn.rollbacks == 1
    assert conn.closed is True


def test_backup_integrity_refusal_remains_terminal(monkeypatch):
    runtime = object.__new__(ProductionAutomation)
    conn = _Conn()
    runtime.connect = lambda: conn
    monkeypatch.setattr(
        backup_runtime_authority, "require",
        lambda *_a, **_k: (_ for _ in ()).throw(
            backup_runtime_authority.BackupRuntimeRefused("bad marker")),
    )
    with pytest.raises(NonRetryableCallbackRefused, match="integrity"):
        runtime._require_backup_for_new_mutation("test mutation")


def test_automation_degraded_continuity_is_not_new_external_backup_evidence(monkeypatch):
    import inspect
    import textwrap
    runtime=object.__new__(ProductionAutomation)
    conn=_Conn();runtime.connect=lambda:conn
    calls=[]
    def proof(connection,**kwargs):
        calls.append(kwargs)
        return dict(enabled=True,backup_state='DEGRADED',independent_archive_current=False)
    def false_chain(*args,**kwargs):raise AssertionError('degraded proof must not become RUNTIME_CHAIN')
    monkeypatch.setattr(backup_runtime_authority,'require',proof)
    monkeypatch.setattr(backup_guard,'require_writes_permitted',lambda *args,**kwargs:'permitted')
    monkeypatch.setattr(operational_evidence,'record_backup_proof',false_chain)
    assert runtime._require_backup_for_new_mutation('order')=='permitted'
    assert calls==[dict(operation='order',allow_continuity=True)]
    assert conn.commits==0 and conn.closed
    method=ProductionAutomation._check_backup_for_new_mutation
    source=textwrap.dedent(inspect.getsource(method))
    needle='and proof.get("backup_state") != "DEGRADED"'
    assert source.count(needle)==1
    namespace=dict(method.__globals__)
    exec('from __future__ import annotations\n'+source.replace(needle,''),namespace)
    with pytest.raises(AssertionError,match='degraded proof must not become'):
        namespace[method.__name__](runtime,'order')


def test_wal_restore_horizon_crosses_log_boundary_contiguously():
    result = backup_runtime_authority._expected_wals(
        "0000000100000000000000FE",
        "000000010000000100000001",
        segment_size=16 * 1024 * 1024,
    )
    assert result == (
        "0000000100000000000000FE",
        "0000000100000000000000FF",
        "000000010000000100000000",
        "000000010000000100000001",
    )


def test_wal_restore_horizon_refuses_timeline_gap():
    with pytest.raises(backup_runtime_authority.BackupRuntimeRefused,
                       match="different timelines"):
        backup_runtime_authority._expected_wals(
            "000000010000000000000001",
            "000000020000000000000002",
            segment_size=16 * 1024 * 1024,
        )


def test_backup_marker_guards_archives_without_gating_database_availability():
    import yaml

    archive = (ROOT / "scripts" / "sentinel-archive-wal.sh").read_text(
        encoding="utf-8")
    overlay = (ROOT / "docker-compose.sentinel-backup.yml").read_text(
        encoding="utf-8")
    helper = (ROOT / "scripts" / "sentinel-backup-lib.sh").read_text(
        encoding="utf-8")
    resolver = (ROOT / "scripts" / "sentinel-compose.sh").read_text(
        encoding="utf-8")
    marker = ".sentinel-independent-durable-target-v1"
    assert marker in archive
    assert "independent durable-target marker is missing" in archive
    assert 'SENTINEL_BACKUP_TRANSPORT_DIR' in overlay
    assert 'propagation:' in overlay
    base = (ROOT / "docker-compose.sentinel.yml").read_text(encoding="utf-8")
    expected = {
        'test': ['CMD', '/usr/lib/postgresql/16/bin/pg_isready', '-U', 'sentinel', '-h', '127.0.0.1'],
        'interval': '20s', 'start_interval': '5s', 'start_period': '30s',
        'timeout': '5s', 'retries': 5,
    }
    for source in (base, overlay):
        assert yaml.safe_load(source)['services']['sentinel-postgres']['healthcheck'] == expected
    assert marker not in overlay
    assert "/sentinel-backup/wal" in overlay
    assert "/sentinel-backup/base" in overlay
    assert marker in helper
    assert "Routine validation" in helper
    assert "--initialize-backup" in resolver


def test_attested_cold_boot_fallback_cannot_recreate_marker(tmp_path):
    if os.name == "nt":
        return
    target = tmp_path / "backup-target"
    (target / "wal").mkdir(parents=True)
    (target / "base").mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker = fake_bin / "docker"
    _write_fake_backup_docker(docker)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "SENTINEL_BACKUP_DIR": str(target),
        "SENTINEL_BACKUP_DURABLE_TARGET_ATTESTED": "1",
    }
    initialize = subprocess.run(
        ["bash", "-c",
         ". scripts/sentinel-backup-lib.sh; "
         "sentinel_backup_root --initialize-markers"],
        cwd=ROOT, env=env, capture_output=True, text=True)
    assert initialize.returncode == 0, initialize.stderr
    marker = ".sentinel-independent-durable-target-v1"
    assert (target / "wal" / marker).is_file()
    assert (target / "base" / marker).is_file()

    mounted_target = tmp_path / "mounted-backup-target"
    target.rename(mounted_target)
    (target / "wal").mkdir(parents=True)
    (target / "base").mkdir()

    runtime = subprocess.run(
        ["bash", "-c", ". scripts/sentinel-backup-lib.sh; sentinel_backup_root"],
        cwd=ROOT, env=env, capture_output=True, text=True)
    assert runtime.returncode != 0
    assert "durable-target marker is missing" in runtime.stderr
    assert not (target / "wal" / marker).exists()
    assert not (target / "base" / marker).exists()


def test_unattended_services_enable_runtime_restore_horizon():
    compose = (ROOT / "docker-compose.sentinel-automation.yml").read_text(
        encoding="utf-8")
    assert compose.count("SENTINEL_RUNTIME_BACKUP_AUTHORITY: REQUIRED_V1") >= 2
    assert "SENTINEL_AUTOMATION_ALERT_MAX_ATTEMPTS:-8" in compose


def test_shadow_timeout_is_restartable_not_terminal_latch(monkeypatch):
    text = (ROOT / "sentinel" / "shadow_supervisor.py").read_text(
        encoding="utf-8")
    assert "if code == EXIT_RETRY:" in text
    assert "code in {EXIT_RETRY, 124}" not in text
    from sentinel import shadow_budget
    monkeypatch.delenv('SENTINEL_SHADOW_ADVANCE_DEADLINE_SECONDS', raising=False)
    assert shadow_budget.seconds() == 7200
