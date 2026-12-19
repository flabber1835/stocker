"""Best-effort systemd ExecStopPost measurements. No environment or account data."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


RESULTS = {"success", "exit-code", "timeout", "signal", "core-dump", "watchdog",
           "resources", "protocol", "oom-kill", "start-limit-hit", "exec-condition"}


def _group(unit):
    for row in Path("/proc/self/cgroup").read_text().splitlines():
        if row.startswith("0::/"):
            path = Path(row[4:])
            if path.name == ".control":
                path = path.parent
            if path.name == unit and ".." not in path.parts and not path.is_absolute():
                return Path("/sys/fs/cgroup") / path
    raise ValueError("No matching service cgroup")


def _elapsed(unit):
    now = time.monotonic_ns() // 1000
    started = int(subprocess.check_output(
        ["/usr/bin/systemctl", "--user", "show", "--value", "-p", "InactiveExitTimestampMonotonic", unit],
        env={"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", "PATH": "/usr/bin:/bin"},
        timeout=2, stderr=subprocess.DEVNULL))
    if 0 < started <= now:
        return (now - started) // 1000


def _io(path):
    rows = [dict(item.split("=") for item in line.split()[1:]) for line in path.read_text().splitlines()]
    return sum(int(r["rbytes"]) for r in rows), sum(int(r["wbytes"]) for r in rows)


def _read(call, default=None):
    try:
        return call()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return default


def sample(unit, result):
    if not re.fullmatch(r"stocker-rc1-[a-z-]+\.service", unit):
        raise ValueError("Unknown service")
    row = dict(event="rc1-usage", unit=unit, result=result if result in RESULTS else None,
               cpu_usec=None, memory_peak_bytes=None, read_bytes=None, written_bytes=None)
    group = _read(lambda: _group(unit))
    if group:
        def cpu():
            counters = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
            return int(counters["usage_usec"])

        row["cpu_usec"] = _read(cpu)
        row["memory_peak_bytes"] = _read(lambda: int((group / "memory.peak").read_text()))
        row["read_bytes"], row["written_bytes"] = _read(lambda: _io(group / "io.stat"), (None, None))
    row["elapsed_ms"] = _read(lambda: _elapsed(unit))
    return row


if __name__ == "__main__":
    print(json.dumps(sample(*sys.argv[1:]), sort_keys=True))
