"""One market-only reproduction in a disposable, network-isolated Linux process."""

from datetime import date
from io import BytesIO
import json
import os
from pathlib import Path
import re
import resource
import sys
from tempfile import TemporaryFile

from aegis_backup import archive, archive_days, envelope, portable, recovery, roth_guest
from aegis_roth import guest
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys

from . import replay, spin


MARKET = Path("/market")
DAY = date(2026, 12, 31)
REPORT = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"


def _pin(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value) and value != "0" * 64)
    return value


def _members(folder, names):
    require(folder.resolve(strict=True) == folder and folder.is_dir()
            and {p.name for p in folder.iterdir()} == names)


def _copy(path, limit, digest, target, *, size=None):
    info = envelope._regular(path, limit, private=False)
    require(info.st_size > 0 and (size is None or info.st_size == size))
    require(envelope._snapshot(path, info, target) == _pin(digest))


def _json(raw):
    data = json.loads(raw.decode("ascii"), object_pairs_hook=unique_keys)
    require(type(data) is dict and json.dumps(data, allow_nan=False, separators=(",", ":")).encode() == raw)
    return data


def _metadata(path, limit, digest):
    with BytesIO() as stream:
        _copy(path, limit, digest, stream)
        return _json(stream.getvalue())


def _seed(source, current, shared):
    require(current.keys() == {"source", "previous", "result", "objects"}
            and current["source"] == "seed" and current["previous"] is None)
    result = current["result"]
    pins = dict(close="2026-12-30", lineage=_pin(result["lineage"]), shared_sha256=_pin(result["shared_sha256"]))
    require(result["close"] == pins["close"] and result["next"] == str(DAY)
            and type(result["deadline"]) is int and type(result["books"]) is type(result["voters"]) is int
            and result["books"] == 63 and result["voters"] == 60 and result["recovery_hold"] is True
            and result["trading_enabled"] is False and type(result["target"]) in (int, float))
    items = current["objects"]
    require(type(items) is list and 0 < len(items) <= 5000)
    names, total = set(), 0
    for item in items:
        name, size, digest = item["name"], item["size"], _pin(item["sha"])
        require(item.keys() == {"name", "sha", "size"} and guest.OBJECT.fullmatch(name) and name not in names
                and type(size) is int and 0 < size <= guest.LIMIT
                and (not name.endswith(".aegis") or name == digest + ".aegis")
                and (not name.endswith(".json") or name == pins["shared_sha256"] + ".verified.json"))
        total += size
        names.add(name)
    require(total <= (2 << 30) - (64 << 20))
    _members(source, names)
    shared.mkdir(mode=0o700)
    for item in items:
        with envelope._create(shared / item["name"]) as out:
            _copy(source / item["name"], guest.LIMIT, item["sha"], out, size=item["size"])
    selected = roth_guest._shared(shared, pins)
    require(result == guest.describe(dict(selected, status="verified")))
    return pins


def _day(stream, folder, digest):
    def number(width):
        return int.from_bytes(guest.exact(stream, width))

    length = number(4)
    require(length <= 4096)
    header = _json(guest.exact(stream, length))
    require(header == dict(digest=digest, captured=str(DAY), report=REPORT) and number(4) == 3)
    folder.mkdir(mode=0o700)
    for name, limit in (("context.json", 16 << 20), ("day.json", 1024), ("observation.gz", 256 << 20)):
        require(guest.exact(stream, number(1)) == name.encode())
        length = number(4)
        require(0 < length <= limit)
        with envelope._create(folder / name) as target:
            envelope._copy(stream, target, length)
    require(not stream.read(1) and envelope.frame_digest(folder) == digest)
    row, context = archive_days._read(folder, DAY)
    terms = json.loads(context, object_pairs_hook=unique_keys)
    require(terms["schema"] == "aegis-context/5" and terms["session"] == str(DAY)
            and terms["observation"] == _pin(row[2]) and terms["receipt"] == _pin(row[1]))


def verify(source, manifest_pin, root):
    """Use only captured bytes. Never use source names to construct an unchecked path."""
    envelope._private(root)
    archive._held(root)
    _members(root, {"HOLD"})
    _members(source, {"lab.json", "current.json", "review.json", "review.bin", "shared"})
    manifest = _metadata(source / "lab.json", 1024, manifest_pin)
    require(list(manifest) == ["version", "current", "receipt", "wire"]
            and type(manifest["version"]) is int and manifest["version"] == 1)
    current = _metadata(source / "current.json", 1 << 20, manifest["current"])
    receipt = _metadata(source / "review.json", 4095, manifest["receipt"])
    pins = _seed(source / "shared", current, root / "shared")
    digest = _pin(receipt["digest"])
    require(re.fullmatch("[0-9a-f]{32}", receipt["claim"]) and list(receipt["selected"]) == list(pins))
    expected = dict(sha256=_pin(manifest["wire"]), claim=receipt["claim"], report=REPORT, held=True,
                    trading=False, admitted=False, selected=pins, captured=str(DAY), digest=digest)
    require(list(receipt) == list(expected) and receipt == expected and receipt["held"] is True
            and receipt["trading"] is False and receipt["admitted"] is False)
    # Authenticate the complete bounded wire before parsing its first length.
    with TemporaryFile(dir=root) as stream:
        _copy(source / "review.bin", guest.LIMIT, manifest["wire"], stream)
        stream.seek(0)
        _day(stream, root / "day", digest)
    return pins, digest, current["result"]


def diagnose(source, manifest_pin, expected, progress):
    """Fixed progress numbers, never filenames, exception text, logs or mismatched flags."""
    stage = 11
    try:
        match = re.fullmatch(rb"R565\|2([1-9])\|([01]{32})", expected)
        require(match and match[2][:9].index(b"1") + 1 == int(match[1]))
        _pin(manifest_pin)
        with recovery._scratch() as root:
            stage = 12
            progress(stage)
            pins, digest, result = verify(source, manifest_pin, root)
            shared = root / "shared"
            stage = 13
            progress(stage)
            restored = archive.restore(shared, pins["shared_sha256"], pins["lineage"])
            require(guest.describe(restored) == result)
            stage = 14
            progress(stage)
            report = replay.identity_inventory(shared, pins, root / "day", root, digest, expected=spin.HELD)
            require(type(report) is bytes and report == expected)
            stage = 15
            progress(stage)
            archive._held(root)
        require(not os.path.lexists(root))
        return report
    except (Exception, KeyboardInterrupt):
        return f"C566.{stage}".encode("ascii")


def _isolation():
    require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
            and os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid())
    devices = Path("/proc/net/dev").read_text().splitlines()[2:]
    mounts = [line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    require([row.split(":")[0].strip() for row in devices] == ["lo"]
            and not os.path.lexists("/proc/sys/fs/binfmt_misc/WSLInterop")
            and str(MARKET) in mounts and os.statvfs(MARKET).f_flag & os.ST_RDONLY
            and not any(re.match(r"/mnt/[a-z](?:/|$)|/market/", point) for point in mounts))


def main(argv):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.addaudithook(portable._offline)
    with os.fdopen(os.dup(1), "wb") as out, os.fdopen(os.dup(2), "wb") as err, open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)

        def progress(stage):
            err.write(f"P566.{stage}\n".encode("ascii"))
            err.flush()

        try:
            progress(10)
            _isolation()
            pin, expected = argv
            report = diagnose(MARKET, pin, expected.encode("ascii"), progress)
        except (Exception, KeyboardInterrupt):
            report = b"C566.10"
        out.write(report)
        return 0 if report.startswith(b"R565|") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
