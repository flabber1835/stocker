"""Reproduce Max and its invested PAPER journal in a disposable, fenced environment."""

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import gzip
import os
from pathlib import Path
import re
import shutil
from tempfile import mkdtemp

from aegis_backup import capture, database, envelope, journal
from deploy import aegis_cold_journal as cold, aegis_daily as daily, aegis_paper_source as pins
from deploy import testudo_host, testudo_ops as ops, testudo_service as service
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.planning import closing_calendar


def _metadata(folder):
    meta = capture.read_json(folder / "backup.json")
    require(meta.keys() == {"format", "observed", "close", "lineage", "market", "stops", "mandate"}
            and meta["format"] == capture.FORMAT)
    stops = meta["stops"]
    require(stops.keys() == {"incident", "manual", "attention"}
            and all(type(v) is bool for v in stops.values())
            and stops["incident"] == (folder / "records/max-incident.json").is_file())
    for name, (_, pin) in capture.BOUNDARY.items():
        require(log.digest(log.read(folder / name)) == pin)
    return meta


def _market(folder, meta, receipts, close):
    row = service._Pin.model_validate(meta["market"])
    saved, _ = ops._read(folder, row.pin)
    service._check(saved, row)
    index = ops.evidence(folder, saved)
    require(saved.captured and saved.due >= close and close in receipts
            and all(index.get(f"daily/{day}.json") == digest for day, digest in receipts.items()
                    if daily.FIRST < day <= close))
    return saved.due > close or max(receipts) > close


def _match(folder, replay):
    for name in ("identity.json", "status.json"):
        require(log.read(folder / name) == log.read(replay / name))
    for name in ("history", "context"):
        expected = {p.name for p in (replay / name).iterdir()}
        require({p.name for p in (folder / name).iterdir()} == expected)
        for path in expected:
            require(log.read(folder / name / path) == log.read(replay / name / path))
    for name in ("previous.gz", "pending.gz", "latest.gz"):
        if name == "previous.gz" and not os.path.lexists(replay / name):
            require(not os.path.lexists(folder / name))
            continue
        saved = log.read(folder / name)
        regenerated = log.read(replay / name)
        require(saved[:64] == regenerated[:64]
                and gzip.decompress(saved[64:]) == gzip.decompress(regenerated[64:]))


def _stale(stamp, reading, opening):
    """Freshness at capture time, including the interval before the next close."""
    require(stamp.utcoffset() == timedelta(0) and stamp <= datetime.now(timezone.utc))
    expected = testudo_host._due(stamp)
    calendar = closing_calendar(expected)
    following = calendar.next_session(expected).date()
    latest = following if stamp >= calendar.session_open(following).to_pydatetime() else expected
    return reading.session != expected or opening != str(latest)


def _verify(root, folder, compare):
    meta = _metadata(folder)
    binding = journal.mandate(folder, meta["mandate"])
    due = date.fromisoformat(meta["close"])
    replay = root / "replay"
    with database.restored(folder / "database", capture.BIN, scratch=root) as (shadow, paper):
        receipts = daily.testudo_ingest.sessions(shadow)
        newer = _market(folder / "market", meta, receipts, due)
        tip, _ = cold.build(replay, shadow, folder / "snapshot.zip", log.read(folder / "seed.json.gz"),
                            log.read(folder / "initial-actions.json"), folder / "context", due, forensic=newer)
        _match(folder, replay)
        require(meta["lineage"] == tip.lineage)
        account = journal.verify(paper, folder, binding, tip.reading)
        stale = _stale(datetime.fromisoformat(meta["observed"]), tip.reading, account["opening"])
        held = any(meta["stops"].values())
        if compare:
            from aegis_backup import observer

            require(not (held or stale or newer) and account["opening"] == str(due))
            row = capture.read_json(replay / "history" / f"{due}.json")
            close = pins._assemble(tip, daily._observation(shadow, due, receipts[due]), binding.bill, row["previous"])
            observer.check(paper, binding, close, meta["mandate"])
    require(log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n")
    return dict(status="verified", close=str(due), lineage=tip.lineage, shadow=meta["market"]["close"], **account,
                observed=meta["observed"], trading_enabled=False, held=held, stale=stale, newer_evidence=newer,
                comparison="matched" if compare else "offline")


@contextmanager
def _scratch(parent="/var/tmp"):
    root = Path(mkdtemp(prefix="mx-", dir=parent))
    try:
        log.write(root / "HOLD", b"OFFLINE RECOVERY ONLY\n")
        yield root
    finally:
        # Never remove a cluster after an unconfirmed stop.
        if root.exists() and not any(root.glob("pg-*")):
            cold._directory(root)
            shutil.rmtree(root)


def drill(archive: Path, digest: str, key: Path, *, compare=False):
    """Discard plaintext after verification. Never export a writable database."""
    with _scratch() as root:
        envelope.open_into(archive, digest, key, root / "evidence")
        return _verify(root, root / "evidence", compare)


def extract(archive: Path, digest: str, key: Path, lineage: str):
    """Retain only verified material in a new, permanently held recovery tree."""
    require(re.fullmatch("[a-f0-9]{64}", digest) and re.fullmatch("[a-f0-9]{64}", lineage))
    destination = daily.BASE.parent / ("recovered-max-" + digest)
    require(destination.resolve() == destination and not os.path.lexists(destination))
    with _scratch(destination.parent) as root:
        envelope.open_into(archive, digest, key, root / "evidence")
        result = _verify(root, root / "evidence", False)
        require(result["lineage"] == lineage and result["trading_enabled"] is False
                and root.stat().st_dev == destination.parent.stat().st_dev)
        destination.mkdir(mode=0o700)
        cold._directory(destination)
        log.write(destination / "HOLD", b"OFFLINE RECOVERY ONLY\n")
        root.rename(destination / "payload")
        log.write(destination / "verified.json", log.encode(dict(result, sha256=digest)))
        capture.switch._sync(destination.parent)
    return dict(result, status="retained")
