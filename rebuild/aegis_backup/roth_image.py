"""Assemble the isolated Roth guest from one pinned, market-only generation."""

from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import rehearsal_image as image

ROOT = "opt/aegis54"
MARKER = "etc/aegis-roth54.json"
HEADER = b"AEGIS-BACKUP/1\n"


def _require(ok):
    if not ok:
        raise ValueError("Unverified Roth image input")


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _exact(folder, names):
    _require(folder.resolve(strict=True) == folder and folder.is_dir()
             and {item.name for item in folder.iterdir()} == set(names))


def _pin(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value))
    return value


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _manifest(frame, pins):
    """The outer frame must contain exactly the single pinned shared.json."""
    length = int.from_bytes(frame[-8:])
    _require(frame.startswith(HEADER) and 0 < length <= 256)
    raw = frame[len(HEADER):-8 - length]
    _require(frame[-8 - length:-8] == _canonical([["shared.json", len(raw), hashlib.sha256(raw).hexdigest()]]))
    data = json.loads(raw, object_pairs_hook=_unique)
    _require(_canonical(data) == raw and data.keys() == {"format", "close", "epoch", "lineage", "market", "strategy"}
             and data["format"] == "aegis-shared/1" and data["close"] == pins["close"]
             and data["lineage"] == pins["lineage"] and data["market"].keys() == {"days", "tables"})
    return data


def _inventory(shared, pins):
    digest = pins["shared_sha256"]
    data = _manifest(image._read(shared / (digest + ".aegis"), 33 << 20, digest), pins)
    # The image builder is stdlib-only. The isolated guest verifies the exact
    # roster against its pinned XNYS calendar and the restored book identities.
    raw = image._read(shared / (digest + ".verified.json"), 4096)
    count = json.loads(raw, object_pairs_hook=_unique)["books"]
    _require(type(count) is int and count in (63, 64))
    receipt = dict(status="verified", trading_enabled=False, recovery_hold=True, books=count, voters=60,
                   target=data["strategy"]["target"], **pins)
    _require(type(receipt["target"]) in (int, float) and 0 <= receipt["target"] <= 1)
    records = {"aegis-archive.role": b"aegis-archive/1 shared\n", digest + ".verified.json": _canonical(receipt)}
    frames = {digest, _pin(data["epoch"])}
    for row in data["market"]["days"]:
        _require(row.keys() == {"session", "sha256"})
        day = row["session"]
        name = day + ".sha256"
        _require(str(date.fromisoformat(day)) == day and day <= pins["close"] and name not in records)
        frames.add(_pin(row["sha256"]))
        records[name] = (row["sha256"] + "\n").encode("ascii")
    _exact(shared, set(records) | {pin + ".aegis" for pin in frames})
    for name, expected in sorted(records.items()):
        _require(image._read(shared / name, len(expected)) == expected)
        yield name, expected
    for pin in sorted(frames):
        name = pin + ".aegis"
        yield name, image._read(shared / name, 512 << 20, pin)


def payload(stage, output):
    _exact(stage, {"kit.tar.gz", "inputs"})
    inputs = stage / "inputs"
    _exact(inputs, {"pins.json", "shared"})
    raw = image._read(inputs / "pins.json", 4096)
    pins = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
    _require(pins.keys() == {"shared_sha256", "lineage", "close"}
             and str(date.fromisoformat(pins["close"])) == pins["close"])
    _pin(pins["shared_sha256"])
    _pin(pins["lineage"])
    _require(all(item.name.removeprefix("./") not in (ROOT, MARKER, "etc/aegis-roth54.sha256")
                 and not item.name.removeprefix("./").startswith(ROOT + "/") for item in output.members))
    scripts = Path(__file__).resolve().parent
    image._add(output, MARKER, raw, 0o644)
    for folder in ("", "/inputs", "/inputs/shared"):
        image._add(output, ROOT + folder, None, 0o700)
    image._add(output, ROOT + "/inputs/pins.json", raw)
    image._add(output, ROOT + "/start.sh", image._read(scripts / "roth_start.sh", 65536).replace(b"\r\n", b"\n"))
    image._add(output, ROOT + "/roth_guest.py", image._read(scripts / "roth_guest.py", 65536))
    image._add(output, ROOT + "/kit.tar.gz", image._read(stage / "kit.tar.gz", 128 << 20, image.KIT))
    for name, frame in _inventory(inputs / "shared", pins):
        image._add(output, ROOT + "/inputs/shared/" + name, frame)


def build(ubuntu, stage, target):
    _require(ubuntu.resolve(strict=True) == ubuntu and ubuntu.is_file() and ubuntu.stat().st_nlink == 1
             and target.parent.resolve(strict=True) == target.parent and not target.is_relative_to(stage)
             and shutil.disk_usage(target.parent).free >= 34 << 30)
    with ubuntu.open("rb") as source, target.open("xb") as out, tarfile.open(fileobj=out, mode="w") as result:
        image.base(source, result)
        payload(stage, result)
    with target.open("rb") as stream:
        return image.digest(stream)


if __name__ == "__main__":
    os.umask(0o077)
    print(build(*(Path(arg).absolute() for arg in sys.argv[1:])))
