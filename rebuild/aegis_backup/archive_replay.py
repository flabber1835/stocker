"""Reproduce the detached Max model using only the shared market archive."""

from datetime import date
import gzip
import json
from pathlib import Path

from aegis_backup import archive_days, capture, database
from deploy import aegis_cold_journal as cold, aegis_paper_source as pins
from stocker_batch import aegis_journal as log, aegis_max, testudo_evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json


def _checkpoint(path, lineage, expected):
    data = log.read(path)
    require(data[:64] == lineage.encode())
    digest = log.digest(gzip.decompress(data[64:]))
    require(digest == expected)
    return digest


def proofs(replay: Path) -> dict:
    """Fingerprint a verified cold journal. Never export portfolio or review records."""
    for folder in (replay, replay / "history", replay / "context", replay / "reviews"):
        cold._directory(folder)
    require(not any((replay / "reviews").iterdir()))
    identity = log.read(replay / "identity.json")
    require(identity == log.encode(dict(app=pins._APP, revision=pins._REVISION,
                                        seed=capture.BOUNDARY["seed.json.gz"][1],
                                        actions=capture.BOUNDARY["initial-actions.json"][1])))
    raw = log.read(replay / "status.json")
    status = json.loads(raw, object_pairs_hook=unique_keys)
    require(status.keys() == {"profile", "session", "next_open", "lineage", "voters", "trading_enabled",
                              "target", "days"} and status["profile"] == log.VERSION
            and status["trading_enabled"] is False and status["voters"] == aegis_max.SEATS
            and type(status["target"]) in (int, float) and 0 <= status["target"] <= 1)
    previous = pins._ANCHOR
    history, checkpoints = {}, []
    decision = None
    for path in sorted((replay / "history").iterdir()):
        day = str(date.fromisoformat(path.stem))
        entry = log.read(path)
        row = json.loads(entry, object_pairs_hook=unique_keys)
        require(path.name == f"{day}.json" and row["version"] == log.VERSION and row["session"] == day
                and row["previous"] == previous
                and row["supplement"] == log.digest(log.read(replay / "context" / path.name)))
        previous = history[day] = log.digest(entry)
        checkpoints.append((previous, row["checkpoint"]))
        decision = row["decision"]
    require({p.name for p in (replay / "context").iterdir()} == {f"{day}.json" for day in history}
            and status["days"] == len(history) and status["lineage"] == previous
            and status["session"] == next(reversed(history), str(cold.daily.FIRST)))
    caches = {}
    if decision is not None:
        require(all(decision[key] == status[key] for key in ("session", "next_open", "target", "voters")))
        for name in ("pending.gz", "latest.gz"):
            caches[name] = _checkpoint(replay / name, *checkpoints[-1])
    if len(checkpoints) > 1:
        caches["previous.gz"] = _checkpoint(replay / "previous.gz", *checkpoints[-2])
    names = {".writer.lock", "identity.json", "status.json", "history", "context", "reviews"}
    require({p.name for p in replay.iterdir()} == names | set(caches))
    return dict(profile=log.VERSION, app=pins._APP, revision=pins._REVISION, identity=log.digest(identity),
                status=log.digest(raw), history=history, checkpoints=caches, target=status["target"])


def replay(root: Path, store: Path, epoch: Path, market: dict, due: date, expected: dict,
           lineage: str, binaries: Path) -> log.Verified:
    """Run strict replay and restart checks in a disposable local shadow database."""
    cold._directory(root)
    cold._directory(epoch)
    require(log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n"
            and {p.name for p in epoch.iterdir()} == set(capture.BOUNDARY))
    for name, (_, digest) in capture.BOUNDARY.items():
        require(log.digest(log.read(epoch / name)) == digest)
    contexts = root / "context"
    contexts.mkdir(mode=0o700)
    target = root / "replay"
    name = database.DATABASES["shadow"]
    with database._cluster(root, binaries) as (socket, owner):
        with database._connect(socket, name, owner, readonly=False) as db, db.transaction():
            require(db.execute("SHOW data_directory").fetchone() == (str(socket / "data"),))
            testudo_evidence.initialize(db)
            archive_days.import_days(store, market, contexts, db, due)
            db.execute(f"GRANT USAGE ON SCHEMA testudo_evidence TO {database.READER}")
            db.execute(f"GRANT SELECT ON testudo_evidence.days TO {database.READER}")
        with database._connect(socket, name, database.READER) as reader:
            tip, _ = cold.build(target, reader, epoch / "snapshot.zip", log.read(epoch / "seed.json.gz"),
                                log.read(epoch / "initial-actions.json"), contexts, due)
    require(tip.lineage == lineage and tip.reading.session == due
            and canonical_json(proofs(target)) == canonical_json(expected)
            and log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n")
    return tip
