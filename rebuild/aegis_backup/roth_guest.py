"""Cold shared-market replay and offline boot verification for the unbound Roth guest."""

from datetime import date
import json
import os
from pathlib import Path
import pwd
import resource
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive, archive_commit as commit, archive_lock, archive_replay
from aegis_backup import archive_store as store, capture, envelope, portable
from deploy import aegis_daily as daily, rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json
from stocker_batch.planning import closing_calendar


PINS = Path("/etc/aegis-roth54.json")
SEAL = Path("/etc/aegis-roth54.sha256")
RELEASE = "release-0a1c5525d"
LOCK = ".aegis-max-backup"
RETAINED = "roth-market"
CHECKSUM = ".roth-market.sha256"


def _environment():
    home = daily.BASE.parent
    kit = daily.BASE / RELEASE
    require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
            and os.getuid() == os.geteuid() == 1002 and os.getgid() == os.getegid() == 1003
            and pwd.getpwuid(1002).pw_name == "stocker-testudo"
            and Path.home() == home and Path(sys.executable) == daily.RUNTIME
            and Path(__file__).resolve(strict=True) == Path(__file__) == kit / "rebuild/aegis_backup/roth_guest.py")
    require(os.environ["HOME"] == str(home) and os.environ["PATH"] == "/usr/bin:/bin"
            and os.environ.keys() <= {"HOME", "PATH", "LANG", "LC_ALL", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"})
    devices = Path("/proc/net/dev").read_text().splitlines()[2:]
    require([line.split(":")[0].strip() for line in devices] == ["lo"]
            and not any(os.path.lexists(path) for path in
                        ("/mnt/c/Windows", "/run/systemd/system", "/proc/sys/fs/binfmt_misc/WSLInterop")))
    return home


def _anchor(path, expected):
    info = envelope._regular(path, 4096, private=False)
    require(info.st_uid == info.st_gid == 0 and info.st_mode == 0o100644)
    with envelope._read(path, info) as stream:
        require(stream.read(4097) == expected)


def _only(folder, names):
    envelope._private(folder)
    require({item.name for item in folder.iterdir()} == names)


def _layout(home, retained):
    names = {"inputs", "testudo", "kit.tar.gz", LOCK}
    _only(home, names | ({RETAINED, CHECKSUM} if retained else set()))
    _only(home / "testudo", {RELEASE})
    _only(home / LOCK, set())
    _only(home / "inputs", {"pins.json", "shared"})


def _pins(path):
    envelope._regular(path, 4096)
    raw = log.read(path)
    _anchor(PINS, raw)
    pins = json.loads(raw.decode("ascii"), object_pairs_hook=unique_keys)
    require(pins.keys() == {"shared_sha256", "lineage", "close"}
            and str(date.fromisoformat(pins["close"])) == pins["close"])
    store.pin(pins["shared_sha256"])
    store.pin(pins["lineage"])
    return pins


def _book_count(day):
    """Post-close retention includes helpers with fewer than 60 marks."""
    calendar = closing_calendar(day)
    require(calendar.is_session(day))
    marks = calendar.sessions_window(day, -log.aegis_max.MATURITY)
    # The first of these 60 sessions already has 60 marks. It supplies
    # the previous month for the remaining 59 possible warm launches.
    require(len(marks) == log.aegis_max.MATURITY)
    warming = sum(a.month != b.month for a, b in zip(marks, marks[1:]))
    return 1 + log.aegis_max.SEATS + warming


def _shared(folder, pins):
    """Reject a generation with extra files, even a second otherwise valid shared receipt."""
    digest, lineage = pins["shared_sha256"], pins["lineage"]
    store.role(folder, "shared")
    receipt = commit.select(folder, digest, lineage)
    require(receipt["close"] == pins["close"] and receipt["books"] == _book_count(date.fromisoformat(pins["close"]))
            and receipt["voters"] == log.aegis_max.SEATS
            and type(receipt["books"]) is type(receipt["voters"]) is int
            and type(receipt["target"]) in (int, float) and 0 <= receipt["target"] <= 1)
    frames, days = commit.references(folder, digest, lineage)
    names = {store.ROLE, commit.path(folder, digest).name}
    names.update(f"{day}.sha256" for day in days)
    names.update(f"{frame}.aegis" for frame in frames)
    _only(folder, names)
    for frame in frames:
        path = folder / f"{frame}.aegis"
        require(envelope._snapshot(path, envelope._regular(path, envelope._LIMIT), None) == frame)
    return dict(receipt, status="retained")


def _proof(root, receipt):
    """Bind retained data to the original market frame and the verified strategy proof."""
    _only(root, {"HOLD", "verified.json", "epoch", "manifest", "replay"})
    archive._held(root)
    require(log.read(root / "verified.json") == canonical_json(receipt))
    manifest = root / "manifest"
    _only(manifest, {"shared.json"})
    require(envelope.frame_digest(manifest) == receipt["shared_sha256"])
    record = capture.read_json(manifest / "shared.json")
    require(record["close"] == receipt["close"] and record["lineage"] == receipt["lineage"]
            and envelope.frame_digest(root / "epoch") == record["epoch"])
    replay = root / "replay"
    require(not log.read(replay / ".writer.lock"))
    proof = archive_replay.proofs(replay)
    require(canonical_json(proof) == canonical_json(record["strategy"])
            and proof["target"] == receipt["target"] and proof["history"][receipt["close"]] == receipt["lineage"])


def _cycle(home, step, progress):
    require(step in ("initialize", "verify"))
    root = home / RETAINED
    checksum = home / CHECKSUM
    shared = home / "inputs/shared"
    progress["stage"] = "pins"
    _layout(home, step == "verify")
    pins = _pins(home / "inputs/pins.json")
    progress["stage"] = "shared"
    receipt = _shared(shared, pins)
    if step == "initialize":
        progress["stage"] = "restore"
        require(not os.path.lexists(SEAL))
        result = archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=root)
        require(canonical_json(result) == canonical_json(receipt))
        require(canonical_json(_shared(shared, pins)) == canonical_json(receipt))
    progress["stage"] = "retained"
    digest = (envelope.frame_digest(root) + "\n").encode("ascii")
    if step == "verify":
        # Check the independently stored byte digest before decoding any retained checkpoint.
        _anchor(SEAL, digest)
        store._match(checksum, digest)
    _proof(root, receipt)
    progress["stage"] = "verify"
    require(_pins(home / "inputs/pins.json") == pins)
    if step == "initialize":
        with envelope._create(checksum) as output:
            output.write(digest)
            output.flush()
            os.fsync(output.fileno())
        rc1_files.sync(home)
    _layout(home, True)
    store._match(checksum, digest)
    archive._held(root)
    return dict(status="verified", step=step, books=receipt["books"], voters=receipt["voters"],
                recovery_hold=True, trading_enabled=False, account_bound=False, **pins)


def run(step, progress):
    require(step in ("initialize", "verify"))
    progress["stage"] = "identity"
    home = _environment()
    # The first exclusive lock directory also records an attempted initialization.
    # Never repair a missing lock or retry a partially initialized guest at boot.
    if step == "initialize":
        require(not os.path.lexists(home / LOCK))
    else:
        _only(home / LOCK, set())
    with archive_lock.exclusive():
        return _cycle(home, step, progress)


def main(args):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.addaudithook(portable._offline)
    progress = dict(stage="input")
    try:
        step, = args
        result = run(step, progress)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(status="blocked", **progress), separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
