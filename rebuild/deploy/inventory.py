"""Read-only host observations. Does not require Stocker or its configuration."""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _memory():
    if sys.platform == "win32":
        import ctypes

        # MEMORYSTATUSEX is two DWORDs followed by seven DWORDLONGs.
        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total", ctypes.c_uint64), ("rest", ctypes.c_uint64 * 6)]

        info = Memory(length=ctypes.sizeof(Memory))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            return info.total
    else:
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (OSError, ValueError):
            pass
    return None


def _observe(*command: str, allowed: set[str]) -> str | None:
    # Never echo process output, paths or environment values in the report.
    try:
        result = subprocess.run(command, capture_output=True, timeout=4, check=True)
        value = result.stdout.decode("ascii", errors="replace").strip()
        return value if value in allowed else None
    except (OSError, subprocess.SubprocessError):
        return None


def inventory(volume: Path) -> dict:
    try:
        free = shutil.disk_usage(volume).free if volume.is_dir() else None
    except OSError:
        free = None
    try:
        ZoneInfo("America/New_York")
        clock = True
    except ZoneInfoNotFoundError:
        clock = False
    archive = Path.home() / "Stocker-Archive-815"
    try:
        receipts = all((archive / name).is_file() for name in ("manifest.json.gz", "SHA256SUMS.txt"))
    except OSError:
        receipts = None
    result = dict(status="inventory", platform=platform.system(), python=platform.python_version(),
                  logical_cpus=os.cpu_count(), memory_bytes=_memory(), free_bytes=free,
                  exchange_zone_available=clock, archive_receipts_present=receipts,
                  tools={name: bool(shutil.which(name)) for name in ("wsl", "docker", "psql", "systemctl")})
    if sys.platform == "linux":
        result["user_manager"] = _observe(
            "/usr/bin/systemctl", "--user", "is-system-running", allowed={"running"})
        result["clock_synchronized"] = _observe(
            "/usr/bin/timedatectl", "show", "--property=NTPSynchronized", "--value", allowed={"yes", "no"})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("volume", type=Path, nargs="?", default=Path.cwd())
    print(json.dumps(inventory(parser.parse_args().volume), indent=2))
