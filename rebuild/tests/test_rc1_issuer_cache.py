"""Local owner-only cache and scheduling tests. Provider and host are stand-ins."""

from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from deploy import shadow_host as host
from stocker_batch import rc1_issuer_cache as cache, rc1_issuer_reference as ref, rc1_schedule
from stocker_batch.planning import PlanningRefused
from test_rc1_issuer_reference import ADR, COMMON, DIRECTORY, EMAIL, URL, Client, asset, payload, reviewed_file, unresolved

NOW = datetime(2026, 10, 28, 17, tzinfo=timezone.utc)


@pytest.fixture
def source(monkeypatch, tmp_path):
    fake = Client()
    fake.now = NOW
    tmp_path.chmod(0o700)
    reviewed_file(tmp_path)
    monkeypatch.setattr(ref, "build_opener", lambda *args: fake)
    monkeypatch.setattr(ref, "_now", lambda: fake.now)
    return fake


def test_private_read_and_single_daily_refresh(source, tmp_path):
    assert cache.maintain(tmp_path, EMAIL, initialize=True) == "refreshed"
    saved = cache.read(tmp_path)
    assert saved.resolve(asset("PBR.A"), ADR, NOW) == "SEC_CIK:0001119639"
    path = tmp_path / cache.NAME
    original = path.read_bytes()
    assert EMAIL.encode() not in original and path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError):
        cache.maintain(tmp_path, EMAIL, initialize=True)
    source.now += timedelta(hours=2)
    assert cache.maintain(tmp_path, EMAIL) == "current"
    assert cache.read(tmp_path).digest == saved.digest and path.read_bytes() == original
    assert source.reads == [ref.DIRECTORY, URL]
    source.now += timedelta(days=30)
    with pytest.raises(PlanningRefused):
        cache.read(tmp_path)
    source.responses[ref.DIRECTORY] = payload([[9, "Changed", "AA", "NYSE"], DIRECTORY[3]])
    assert cache.maintain(tmp_path, EMAIL) == "refreshed"
    current = cache.read(tmp_path)
    unresolved(current, asset("AA"))
    assert current.resolve(asset("AA.A"), COMMON, source.now) == "SEC_CIK:0000000002"


def test_interruption_retains_the_last_expiry_and_bounds_retries(source, tmp_path):
    cache.maintain(tmp_path, EMAIL, initialize=True)
    original = cache.read(tmp_path)
    source.now += timedelta(days=1)
    old = source.responses[ref.DIRECTORY]
    source.responses[ref.DIRECTORY] = OSError(EMAIL)
    with pytest.raises(PlanningRefused):
        cache.maintain(tmp_path, EMAIL)
    assert cache.read(tmp_path).digest == original.digest
    source.responses[ref.DIRECTORY] = old
    source.now += timedelta(minutes=59)
    assert cache.maintain(tmp_path, EMAIL) == "deferred"
    assert len(source.reads) == 3
    source.now += timedelta(minutes=1)
    assert cache.maintain(tmp_path, EMAIL) == "refreshed"
    assert cache.read(tmp_path).observed == source.now


@pytest.mark.parametrize("issue", ["missing", "linked", "symlink", "state_link", "public", "public_dir",
                                   "corrupt", "empty", "duplicate", "changed_retry", "future", "oversize"])
def test_no_auto_rebootstrap_no_resolution_without_valid_snapshot(tmp_path, source, issue, monkeypatch):
    cache.maintain(tmp_path, EMAIL, initialize=True)
    source.now += timedelta(days=1)
    path = tmp_path / cache.NAME
    if issue == "missing":
        path.unlink()
    elif issue == "linked":
        (tmp_path / "link").hardlink_to(path)
    elif issue == "symlink":
        other = path.rename(tmp_path / "copy")
        path.symlink_to(other)
    elif issue == "state_link":
        link = tmp_path / "redirect"
        link.symlink_to(tmp_path, target_is_directory=True)
        tmp_path = link
    elif issue == "public":
        path.chmod(0o644)
    elif issue == "public_dir":
        tmp_path.chmod(0o755)
    elif issue == "corrupt":
        path.write_bytes(path.read_bytes().replace(b"PBR", b"XYZ"))
    elif issue == "empty":
        path.write_bytes(b"")
    elif issue == "duplicate":
        path.write_bytes(b'{"sha256":"none",' + path.read_bytes()[1:])
    elif issue == "changed_retry":
        path.write_text(path.read_text().replace(NOW.isoformat(), source.now.isoformat()))
    elif issue == "future":
        source.now = NOW - timedelta(hours=1)
    elif issue == "oversize":
        monkeypatch.setattr(cache, "MAX_BYTES", 16)
    with pytest.raises(PlanningRefused) as failure:
        cache.read(tmp_path)
    assert failure.value.reason == "RC1_ISSUER_REFERENCE_INVALID"
    with pytest.raises((OSError, ValueError)):
        cache.maintain(tmp_path, EMAIL)
    assert len(source.reads) == 2


def test_concurrent_refresh_cannot_replace_or_retry(tmp_path, source):
    import fcntl

    cache.maintain(tmp_path, EMAIL, initialize=True)
    source.now += timedelta(days=1)
    lock = os.open(tmp_path, os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            cache.maintain(tmp_path, EMAIL)
        assert cache.read(tmp_path).observed == NOW
    finally:
        os.close(lock)
    assert len(source.reads) == 2


def test_atomic_publish_failure_keeps_the_old_file(tmp_path, source, monkeypatch):
    cache.maintain(tmp_path, EMAIL, initialize=True)
    source.now += timedelta(days=1)
    original = (tmp_path / cache.NAME).read_bytes()
    with monkeypatch.context() as patcher:
        patcher.setattr(os, "replace", Mock(side_effect=OSError()))
        with pytest.raises(OSError):
            cache.maintain(tmp_path, EMAIL)
    assert {p.name for p in tmp_path.iterdir()} == {cache.NAME, "issuer-reviews.json"}
    assert (tmp_path / cache.NAME).read_bytes() == original


def issuer_env(state):
    path = state / "issuer.env"
    path.write_text(f"SENTINEL_SEC_CONTACT_EMAIL={EMAIL}\n")
    path.chmod(0o600)
    return path


def invoke(state, command):
    mode = os.umask(0o077)
    try:
        with patch.dict(os.environ, {"UNRELATED": "hidden"}), patch.object(sys, "path", sys.path.copy()), \
                patch.object(sys, "argv", ["host", command, "revision", str(state), "pin"]):
            return host.main()
    finally:
        os.umask(mode)


def test_standalone_bootstrap_uses_the_separate_private_contact(tmp_path, source, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    contact = issuer_env(tmp_path)
    (tmp_path / "market.env").write_text("BROKEN")
    assert invoke(tmp_path, "issuer-init") == 0
    assert invoke(tmp_path, "issuer-refresh") == 0
    assert [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()] == ["refreshed", "current"]
    assert cache.read(tmp_path).observed == NOW
    source.now += timedelta(days=1)
    contact.write_text(contact.read_text() + "EXTRA=hidden\n")
    with pytest.raises(ValueError):
        invoke(tmp_path, "issuer-refresh")
    assert len(source.reads) == 2


def test_no_provider_around_the_open(tmp_path, source):
    source.now = NOW.replace(hour=13, minute=30)
    with pytest.raises(ValueError):
        cache.maintain(tmp_path, EMAIL, initialize=True)
    assert not source.reads


def test_disclosure_failure_alerts_while_refreshing_non_adr_evidence(tmp_path, source, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    issuer_env(tmp_path)
    disclosure = source.responses[URL]
    source.responses[URL] = TimeoutError()
    assert invoke(tmp_path, "issuer-init") == 1
    assert json.loads(capsys.readouterr().out) == {"job": "rc1-issuer", "status": "partial"}
    warning = tmp_path / "issuer-warning"
    assert warning.read_bytes() == b"" and warning.stat().st_mode & 0o777 == 0o600
    saved = cache.read(tmp_path)
    assert saved.resolve(asset("AA"), COMMON, source.now) == "SEC_CIK:0000000001"
    unresolved(saved, asset("PBR.A"), ADR)
    source.responses[URL] = disclosure
    assert invoke(tmp_path, "issuer-refresh") == 1
    assert len(source.reads) == 2 and warning.exists()
    source.now += timedelta(hours=1)
    assert invoke(tmp_path, "issuer-refresh") == 0
    assert not warning.exists()
    assert cache.read(tmp_path).resolve(asset("PBR.A"), ADR, source.now) == "SEC_CIK:0001119639"


def test_failed_refresh_keeps_warning_across_deferred_retry(tmp_path, source, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    issuer_env(tmp_path)
    assert invoke(tmp_path, "issuer-init") == 0
    directory = source.responses[ref.DIRECTORY]
    source.responses[ref.DIRECTORY] = OSError(EMAIL)
    source.now += timedelta(days=1)
    with pytest.raises(PlanningRefused):
        invoke(tmp_path, "issuer-refresh")
    warning = tmp_path / "issuer-warning"
    assert warning.read_bytes() == b""
    source.responses[ref.DIRECTORY] = directory
    assert invoke(tmp_path, "issuer-refresh") == 0 and warning.exists()
    output = capsys.readouterr()
    assert "deferred" in output.out and "needs review" in output.err and EMAIL not in output.out + output.err
    source.now += timedelta(hours=1)
    assert invoke(tmp_path, "issuer-refresh") == 0 and not warning.exists()
    warning.touch(mode=0o600)
    assert invoke(tmp_path, "issuer-refresh") == 0 and not warning.exists()
    assert "current" in capsys.readouterr().out


@pytest.mark.parametrize("damage", ["nonempty", "linked"])
def test_complete_refresh_never_removes_an_unrelated_file(tmp_path, source, monkeypatch, damage):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    issuer_env(tmp_path)
    warning = tmp_path / "issuer-warning"
    warning.touch(mode=0o600)
    if damage == "linked":
        (tmp_path / "other").hardlink_to(warning)
    else:
        warning.write_text("other data")
    with pytest.raises(ValueError):
        invoke(tmp_path, "issuer-init")
    assert warning.exists() and cache.read(tmp_path).observed == NOW


def test_refresh_runs_only_after_inventory_without_its_credentials(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({"PRIVATE": "not-for-child"}, "pin"))
    monkeypatch.setattr(host, "datetime", SimpleNamespace(now=lambda zone: NOW.astimezone(zone)))
    process = Mock(side_effect=subprocess.TimeoutExpired(EMAIL, 15))
    monkeypatch.setattr(host.subprocess, "run", process)
    job = Mock(return_value=0)
    monkeypatch.setattr(rc1_schedule, "run_job", job)
    assert invoke(tmp_path, "inventory") == 0
    process.assert_not_called()
    issuer_env(tmp_path)
    job.return_value = 1
    assert invoke(tmp_path, "inventory") == 1
    job.return_value = 0
    assert invoke(tmp_path, "run") == 0
    process.assert_not_called()
    assert invoke(tmp_path, "inventory") == 0
    process.assert_called_once()
    call = process.call_args
    assert call.args[0][-4:] == ["issuer-refresh", "revision", str(tmp_path), "pin"]
    assert call.kwargs["env"] == {} and call.kwargs["timeout"] == 15 and call.kwargs["capture_output"]
    assert capsys.readouterr().err == "RC1 issuer reference needs review.\n"
    warning = tmp_path / "issuer-warning"
    assert warning.read_bytes() == b""
    assert invoke(tmp_path, "capture") == 0 and warning.exists()
    monkeypatch.setattr(host, "datetime", SimpleNamespace(now=lambda zone: NOW.replace(hour=13).astimezone(zone)))
    assert invoke(tmp_path, "inventory") == 0 and warning.exists()
    process.assert_called_once()


def test_inventory_keeps_success_on_child_error_and_unsafe_warning_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    monkeypatch.setattr(host, "datetime", SimpleNamespace(now=lambda zone: NOW.astimezone(zone)))
    monkeypatch.setattr(rc1_schedule, "run_job", Mock(return_value=0))
    monkeypatch.setattr(host.subprocess, "run", Mock(side_effect=subprocess.CalledProcessError(1, EMAIL)))
    contact = issuer_env(tmp_path)
    warning = tmp_path / "issuer-warning"
    assert invoke(tmp_path, "inventory") == 0 and warning.read_bytes() == b""
    warning.unlink()
    warning.symlink_to(contact)
    assert invoke(tmp_path, "inventory") == 0 and warning.is_symlink()
    assert contact.read_text() == f"SENTINEL_SEC_CONTACT_EMAIL={EMAIL}\n"
    output = capsys.readouterr()
    assert "warning unavailable" in output.err and EMAIL not in output.out + output.err
