"""Build an offline, single-use WSL import from the owner-private verified stage."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import sys
import tarfile

UBUNTU = "48d56724b5c8e60f24893e83e73bbb58c60b3ca22fba3da977075420acd54104"
KIT = "225f554e3fae4a085926d32d1300cacc45cf927cf3983865c86ee4e68310a5ce"
CONFIG = b"""[boot]
systemd=false
[automount]
enabled=false
mountFsTab=false
[interop]
enabled=false
appendWindowsPath=false
"""
ROOT = "opt/aegis52"


def check(ok):
    if not ok:
        raise ValueError("Invalid rehearsal input")


def digest(stream):
    stream.seek(0)
    value = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return value


def _add(archive, name, data, mode=0o600):
    item = tarfile.TarInfo(name)
    item.mode = mode
    if data is None:
        item.type = tarfile.DIRTYPE
        archive.addfile(item)
    else:
        item.size = len(data)
        archive.addfile(item, BytesIO(data))


def base(image, output):
    """Read an authenticated Ubuntu tar as data. Never unpack it on Windows."""
    check(digest(image) == UBUNTU)
    removed = set()
    with tarfile.open(fileobj=image, mode="r|*") as source:
        for entry in source:
            name = entry.name.removeprefix("./")
            if name in ("etc/wsl-distribution.conf", "etc/wsl.conf"):
                check(entry.isfile() and name not in removed)
                removed.add(name)
                continue
            check(name != ROOT and not name.startswith(ROOT + "/"))
            output.addfile(entry, source.extractfile(entry) if entry.isfile() else None)
    check(len(removed) == 2)
    _add(output, "etc/wsl.conf", CONFIG, 0o644)


def _read(path, maximum, expected=None):
    check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1
          and 0 < path.stat().st_size <= maximum)
    data = path.read_bytes()
    check(len(data) <= maximum and (expected is None or hashlib.sha256(data).hexdigest() == expected))
    return data


def payload(inputs, plan, output):
    scripts = Path(__file__).resolve().parent
    _add(output, ROOT, None, 0o700)
    _add(output, ROOT + "/start.sh", _read(scripts / "rehearsal_start.sh", 65536).replace(b"\r\n", b"\n"))
    _add(output, ROOT + "/worker.py", _read(scripts / "archive_rehearsal.py", 65536))
    _add(output, ROOT + "/kit.tar.gz", _read(inputs / "kit.tar.gz", 128 << 20, KIT))
    pins = _read(inputs / "pins.json", 4096)
    expected = json.loads(pins)
    check(expected.keys() == {"shared_sha256", "account_sha256", "source_sha256", "lineage", "close", "opening"}
          and all(plan[k] == v for k, v in expected.items() if k != "opening")
          and plan["status"] == "verified" and plan["trading_enabled"] is plan["attention"] is False)
    prefix = ROOT + "/inputs/"
    for name in ("", "shared", "private"):
        _add(output, (prefix + name).rstrip("/"), None, 0o700)
    _add(output, prefix + "pins.json", pins)
    _add(output, prefix + "full.aegis", _read(inputs / "full.aegis", 512 << 20, expected["source_sha256"]))
    files = set()
    for entry in plan["files"]:
        name = entry["name"]
        check(re.fullmatch(r"(?:[a-f0-9]{64}\.(?:aegis|verified\.json)|aegis-archive\.role|\d{4}-\d\d-\d\d\.sha256)", name))
        area = {"Shared": "shared", "Accounts/PAPER": "private"}[entry["area"]]
        path = f"{area}/{name}"
        check(path not in files)
        files.add(path)
        data = _read(inputs / path, 512 << 20, entry["sha256"])
        check(len(data) == entry["bytes"])
        _add(output, prefix + path, data)
    check({str(p.relative_to(inputs).as_posix()) for d in ("shared", "private") for p in (inputs / d).iterdir()} == files)


def build(ubuntu, work, target):
    check(work.resolve(strict=True) == work and target.parent == work and not target.exists()
          and shutil.disk_usage(work).free >= 34 << 30)
    plan = json.loads(_read(work / "plan.json", 8 << 20))
    with ubuntu.open("rb") as image, target.open("xb") as raw, tarfile.open(fileobj=raw, mode="w") as output:
        base(image, output)
        payload(work / "inputs", plan, output)
    with target.open("rb") as result:
        return digest(result)


if __name__ == "__main__":
    print(build(*(Path(arg) for arg in sys.argv[1:])))
