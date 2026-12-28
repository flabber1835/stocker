"""Check Windows orchestration with no process, account, network or filesystem changes."""

from pathlib import PureWindowsPath
import subprocess
import sys
from unittest.mock import Mock

import pytest

from tools import aegis_cold_start as cold


ROOT = PureWindowsPath("C:/Project home/rebuild")
OUTPUT = PureWindowsPath("D:/New run/one")
PIN = "ab" * 32
AUTHORITY = "/home/stocker-testudo/authorization/mandate.json"


def commands(action="qualify", pin=PIN, authority=None):
    return cold._commands(ROOT, action, "v5", "outputs", "repository", OUTPUT, pin, authority)


def test_default_qualifies_without_implicit_publication():
    args = cold._parse(["--v5", "old", "--research", "reviewed", "--repo", "repo",
                        "--output", "new", "--pin", PIN])
    assert args.action == "qualify" and args.authority is None


@pytest.mark.parametrize("action", ["qualify", "replace", "initialize"])
def test_only_one_exact_host_action_after_two_offline_steps(monkeypatch, action):
    authority = AUTHORITY if action == "initialize" else None
    output, call = Mock(), Mock()
    monkeypatch.setattr(cold.subprocess, "run", call)
    monkeypatch.setenv("STOCKER_PAPER_DSN", "unavailable")
    monkeypatch.setenv("WSLENV", "STOCKER_PAPER_DSN")
    monkeypatch.setenv("APCA_API_KEY_ID", "unavailable")
    cold._run(output, commands(action, authority=authority))
    output.mkdir.assert_called_once_with(mode=0o700, exist_ok=False)
    epoch, releases, host = [attempt.args[0] for attempt in call.call_args_list]
    assert epoch == [sys.executable, "-IB", str(ROOT / "tools/aegis_cold_epoch.py"),
                     "--v5", "v5", "--research", "outputs", "--repo", "repository",
                     "--output", str(OUTPUT / "epoch")]
    assert releases == [sys.executable, "-IB", str(ROOT / "tools/aegis_cold_release.py"),
                        "--repo", "repository", "--output", str(OUTPUT / "releases")]
    expected = ["wsl.exe", "-d", "Ubuntu", "-u", "stocker-testudo", "--exec", "/usr/bin/env", "-i",
                "HOME=/home/stocker-testudo", "PATH=/usr/bin:/bin", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1",
                "/home/stocker-testudo/testudo/release-0a1c5525d/.venv/bin/python", "-IB",
                "/mnt/c/Project home/rebuild/deploy/aegis_cold_host.py", action,
                "--epoch", "/mnt/d/New run/one/epoch", "--releases", "/mnt/d/New run/one/releases", "--pin", PIN]
    if authority:
        expected.extend(["--authority", authority])
    assert host == expected
    for attempt in call.call_args_list:
        assert attempt.kwargs["check"] is True and attempt.kwargs["shell"] is False
        assert attempt.kwargs["stdin"] == subprocess.DEVNULL
        assert not {"WSLENV", "STOCKER_PAPER_DSN", "APCA_API_KEY_ID"}.intersection(attempt.kwargs["env"])


@pytest.mark.parametrize("stage", [0, 1, 2, 3])
def test_no_resume_or_automatic_retry_after_any_failure(monkeypatch, stage):
    output, call = Mock(), Mock()
    monkeypatch.setattr(cold.subprocess, "run", call)
    if stage:
        call.side_effect = [None] * (stage - 1) + [subprocess.CalledProcessError(1, "unavailable")]
    else:
        output.mkdir.side_effect = FileExistsError
    with pytest.raises((FileExistsError, subprocess.CalledProcessError)):
        cold._run(output, commands("replace"))
    assert call.call_count == stage


@pytest.mark.parametrize("action,authority", [
    ("initialize", None), ("replace", AUTHORITY), ("qualify", AUTHORITY), ("open", None),
    ("initialize", "D:/path"), ("initialize", "/home/a/../b"), ("initialize", "//network/server"),
    ("initialize", "relative"), ("initialize", "/"), ("initialize", "/private\\bad"),
])
def test_publication_requires_explicit_mode_and_valid_authority(action, authority):
    with pytest.raises(ValueError):
        commands(action, authority=authority)


@pytest.mark.parametrize("pin", ["", "a" * 63, "A" * 64, "g" * 64, PIN + "\n"])
def test_invalid_authority_pin(pin):
    with pytest.raises(ValueError):
        commands(pin=pin)


@pytest.mark.parametrize("path", ["C:relative", "local", "//server/share/data", "C:/a/../b", "D:/bad\npath"])
def test_only_local_absolute_windows_paths(path):
    with pytest.raises(ValueError):
        cold._mounted(path)
