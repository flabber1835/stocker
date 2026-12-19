import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from deploy import job_usage as usage


UNIT = "stocker-rc1-shadow.service"


def test_service_uses_its_own_cgroup(monkeypatch):
    parent = "user.slice/user@123.service/app.slice/" + UNIT
    monkeypatch.setattr(Path, "read_text", lambda _: "0::/" + parent + "/.control\n")
    assert usage._group(UNIT) == Path("/sys/fs/cgroup") / parent
    with pytest.raises(ValueError):
        usage._group("stocker-rc1-backup.service")


def test_limits_the_manager_read_and_excludes_environment(monkeypatch, tmp_path):
    (tmp_path / "io.stat").write_text("8:0 rbytes=17 wbytes=19 rios=2\n8:1 wbytes=7 rbytes=1\n")
    (tmp_path / "cpu.stat").write_text("usage_usec 65\nsystem_usec 31\n")
    (tmp_path / "memory.peak").write_text("70\n")
    monkeypatch.setattr(usage, "_group", lambda _: tmp_path)
    monkeypatch.setenv("PRIVATE_KEY_TEST", "sensitive detail")
    manager = Mock(return_value=b"1000000\n")
    monkeypatch.setattr(usage.subprocess, "check_output", manager)
    monkeypatch.setattr(usage.time, "monotonic_ns", lambda: 3_000_000_000)
    assert usage.sample(UNIT, "timeout") == dict(event="rc1-usage", unit=UNIT, result="timeout", cpu_usec=65,
                                                 memory_peak_bytes=70, read_bytes=18, written_bytes=26, elapsed_ms=2000)
    assert manager.call_args.kwargs["timeout"] == 2
    assert "PRIVATE_KEY_TEST" not in manager.call_args.kwargs["env"]
    manager.side_effect = subprocess.TimeoutExpired("sensitive detail", 2)
    (tmp_path / "io.stat").write_text("8:0 invalid")
    result = usage.sample(UNIT, "sensitive detail")
    assert result["cpu_usec"] == 65 and result["read_bytes"] is result["elapsed_ms"] is None
    assert "sensitive" not in json.dumps(result)
    with pytest.raises(ValueError):
        usage.sample("/other", "success")


def test_unavailable_measurements_are_distinct_from_zero(monkeypatch):
    monkeypatch.setattr(usage, "_group", Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(usage.subprocess, "check_output", Mock(return_value=b"0\n"))
    row = usage.sample(UNIT, "success")
    assert all(row[key] is None for key in ("elapsed_ms", "cpu_usec", "memory_peak_bytes", "read_bytes", "written_bytes"))


def test_metrics_cannot_fail_service():
    units = Path(__file__).parents[1] / "deploy/rc1-shadow"
    for job in ("inventory", "capture", "shadow", "repair", "replay", "backup", "watch", "opening", "opening-watch"):
        text = (units / f"stocker-rc1-{job}.service").read_text()
        assert "CPUAccounting" not in text
        assert all(f"{kind}Accounting=yes" in text.splitlines() for kind in ("Memory", "IO"))
        command, = [s for s in text.splitlines() if s.startswith("ExecStopPost=")]
        assert command.startswith("ExecStopPost=-/usr/bin/env -i ")
        assert command.endswith("job_usage.py %n $" + "{SERVICE_RESULT}")
