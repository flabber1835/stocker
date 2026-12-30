"""Compare two detached, permanently held recoveries on the service-owned Linux host."""

from datetime import date
import json
import os
from pathlib import Path
import pwd
import resource
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive, archive_account, archive_lock, archive_replay, archive_store
from aegis_backup import capture, database, envelope, portable, recovery
from deploy import aegis_daily as daily, rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json


def _environment():
    home = daily.BASE.parent
    kit = daily.BASE / "release-0a1c5525d"
    require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
            and len(sys.argv) == 1 and Path(sys.executable) == daily.RUNTIME
            and Path(__file__).resolve(strict=True) == Path(__file__) == kit / "rebuild/aegis_backup/archive_rehearsal.py"
            and os.getuid() == os.geteuid() == 1002 and pwd.getpwuid(1002).pw_name == "stocker-testudo"
            and Path.home() == home and daily.BASE.resolve(strict=True) == daily.BASE
            and list(daily.BASE.iterdir()) == [kit])
    require(os.environ["HOME"] == str(home) and os.environ["PATH"] == "/usr/bin:/bin"
            and os.environ.keys() <= {"HOME", "PATH", "LANG", "LC_ALL", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"})
    links = Path("/proc/net/dev").read_text().splitlines()[2:]
    require([line.split(":")[0].strip() for line in links] == ["lo"])
    return home


def _inputs(folder):
    envelope._private(folder)
    require({p.name for p in folder.iterdir()} == {"pins.json", "full.aegis", "shared", "private"})
    path = folder / "pins.json"
    envelope._regular(path, 4096)
    pins = json.loads(log.read(path).decode("ascii"), object_pairs_hook=unique_keys)
    hashes = {"source_sha256", "shared_sha256", "account_sha256", "lineage"}
    require(pins.keys() == hashes | {"close", "opening"})
    for key in hashes:
        archive_store.pin(pins[key])
    for key in ("close", "opening"):
        require(str(date.fromisoformat(pins[key])) == pins[key])
    return pins


def _receipts(full, split, pins):
    for root in (full, full / "payload", split):
        envelope._private(root)
        archive._held(root)
    original = capture.read_json(full / "verified.json")
    result = capture.read_json(split / "verified.json")
    require(original["status"] == "verified" and result["status"] == "retained"
            and original["sha256"] == pins["source_sha256"] and result["recovery_hold"] is True
            and all(result[k] == v for k, v in pins.items()))
    common = ("close", "opening", "lineage", "observed", "shadow", "approvals", "orders", "positions")
    require(canonical_json({k: original[k] for k in common}) == canonical_json({k: result[k] for k in common}))
    for row in (original, result):
        require(row["comparison"] == "offline" and row["trading_enabled"] is False and row["newer_evidence"] is False)
    require(original["held"] is original["stale"] is False and result["attention"] is False
            and result["held_at_capture"] is result["stale_at_capture"] is False)
    return result


def _account(evidence, account, pins):
    manifest = capture.read_json(account / "account.json")
    proof = capture.read_json(evidence / "database" / database.HEADER)["paper"]
    require(manifest["source_sha256"] == pins["source_sha256"] and manifest["shared_sha256"] == pins["shared_sha256"]
            and canonical_json(manifest["backup"]) == canonical_json(capture.read_json(evidence / "backup.json"))
            and canonical_json(manifest["paper"]) == canonical_json(proof))
    require(log.read(evidence / "mandate.json") == log.read(account / "mandate.json")
            and archive_account._evidence(evidence) == manifest["evidence"] == archive_account._evidence(account))
    for folder in (evidence / "database", account):
        require(rc1_files.fingerprint(folder / "paper.dump").sha256 == proof["sha256"])


def compare(full: Path, split: Path, pins: dict) -> dict:
    """Compare the two freshly verified trees. Counts alone cannot establish parity."""
    result = _receipts(full, split, pins)
    original = full / "payload"
    _account(original / "evidence", split / "account", pins)
    market = capture.read_json(split / "manifest/shared.json")
    proofs = archive_replay.proofs(original / "replay")
    require(canonical_json(proofs) == canonical_json(market["strategy"])
            == canonical_json(archive_replay.proofs(split / "replay")))
    close = pins["close"]
    day = capture.read_json(original / "replay/history" / f"{close}.json")
    require(market["close"] == close and market["lineage"] == proofs["history"][close] == pins["lineage"]
            and result["target"] == proofs["target"] and result["books"] == len(day["positions"])
            and result["voters"] == day["decision"]["voters"])
    return dict(status="verified", recovery_hold=True, trading_enabled=False,
                **{k: result[k] for k in ("books", "voters", "positions", "target", "close", "opening")})


def rehearse(home: Path, progress: dict) -> dict:
    require(home == daily.BASE.parent)
    envelope._private(home)
    inputs = home / "inputs"
    pins = _inputs(inputs)
    source, lineage = pins["source_sha256"], pins["lineage"]
    full, split = home / ("recovered-max-" + source), home / ("recovered-split-" + source)
    require(not os.path.lexists(full) and not os.path.lexists(split))
    frame = inputs / "full.aegis"
    archive._reserve(envelope._regular(frame, envelope._LIMIT).st_size, home)
    progress.update(phase="full")
    first = recovery.extract(frame, source, lineage)
    require(first["status"] == "retained" and first["close"] == pins["close"] and first["opening"] == pins["opening"])
    progress.update(phase="split")
    second = archive.restore(inputs / "shared", pins["shared_sha256"], lineage, private=inputs / "private",
                             account=pins["account_sha256"], source=source, retain=split)
    progress.update(phase="parity")
    require(canonical_json(second) == log.read(split / "verified.json")
            and canonical_json(dict(first, status="verified", sha256=source))
            == canonical_json(capture.read_json(full / "verified.json")))
    return compare(full, split, pins)


def main():
    progress = dict(phase="environment")
    try:
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        home = _environment()
        sys.addaudithook(portable._offline)
        progress.update(phase="inputs")
        with archive_lock.exclusive():
            result = rehearse(home, progress)
    except (Exception, KeyboardInterrupt):
        print(json.dumps(dict(status="failed", trading_enabled=False, **progress), separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
