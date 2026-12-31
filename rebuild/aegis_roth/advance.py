"""Advance a private scratch copy of one verified Shared generation by one native close."""

from datetime import date
import json
from pathlib import Path

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import capture, database, envelope, recovery
from deploy import aegis_cold_journal as cold, aegis_context, testudo_host
from stocker_batch import aegis_journal as log, rc1_issuer_reference, testudo_evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json


def _selection(shared, pins, due):
    require(pins.keys() == {"shared_sha256", "lineage", "close"} and type(due) is date)
    close = date.fromisoformat(pins["close"])
    require(str(close) == pins["close"] and closing_calendar(close).next_session(close).date() == due
            and due <= testudo_host._due(aegis_context._clock()))
    digest, lineage = pins["shared_sha256"], pins["lineage"]
    frames, days = commit.references(shared, digest, lineage)
    names = {store.ROLE, commit.path(shared, digest).name}
    names.update(f"{day}.sha256" for day in days)
    names.update(f"{pin}.aegis" for pin in frames)
    require({item.name for item in shared.iterdir()} == names)
    return close


def _issuer_continuity(contexts, context):
    """The offline guest has no collector. Check the latest prior reference independently."""
    def reference(raw):
        saved = json.loads(raw, object_pairs_hook=unique_keys).get("equity", {}).get("reference")
        if saved is not None:
            return rc1_issuer_reference.restore(saved["snapshot"], saved["digest"])
        return None

    current = reference(context)
    if current is None:
        return
    for path in sorted(contexts.iterdir(), reverse=True):
        prior = reference(log.read(path))
        if prior is None:
            continue
        if prior.digest == current.digest:
            return
        anchors = dict(current.anchors)
        reserved = set(prior.reserved)
        if prior.disclosure:
            reserved.add(prior.disclosure.split("/")[-3].zfill(10))
        require(current.observed > prior.observed and reserved <= set(current.reserved)
                and all(key in anchors and anchors[key] in (old, None) for key, old in prior.anchors))
        return


def _candidate(root, shared, old, row, context, tools):
    """Import the checked prefix and the new observation into a disposable PG16 shadow."""
    folder = root / "inputs"
    store.open_into(shared, old["epoch"], folder)
    contexts = folder / "context"
    contexts.mkdir(mode=0o700)
    due = row[0]
    name = database.DATABASES["shadow"]
    with database._cluster(root, tools) as (socket, owner):
        with database._connect(socket, name, owner, readonly=False) as db, db.transaction():
            require(db.execute("SHOW data_directory").fetchone() == (str(socket / "data"),))
            testudo_evidence.initialize(db)
            archive_days.import_days(shared, old["market"], contexts, db, date.fromisoformat(old["close"]))
            _issuer_continuity(contexts, context)
            db.execute("""
                INSERT INTO testudo_evidence.days (session, receipt_sha256, digest, observation)
                VALUES (%s, %s, %s, %s)
            """, row)
            log.write(contexts / f"{due}.json", context)
            db.execute(f"GRANT USAGE ON SCHEMA testudo_evidence TO {database.READER}")
            db.execute(f"GRANT SELECT ON testudo_evidence.days TO {database.READER}")
        with database._connect(socket, name, database.READER) as reader:
            tip, _ = cold.build(root / "replay", reader, folder / "snapshot.zip",
                                log.read(folder / "seed.json.gz"), log.read(folder / "initial-actions.json"),
                                contexts, due)
            meta = dict(close=str(due), lineage=tip.lineage)
            digest = archive._publish(root, folder, shared, meta, reader)
    return tip, digest


def _continuity(old, new, due, frame_pin):
    expected = [*old["market"]["days"], dict(session=str(due), sha256=frame_pin)]
    history = dict(old["strategy"]["history"])
    require(str(due) not in history)
    history[str(due)] = new["lineage"]
    require(new["close"] == str(due) and new["epoch"] == old["epoch"]
            and new["market"]["days"] == expected and new["strategy"]["history"] == history)


def advance(shared: Path, pins: dict, frame: Path, due: date) -> dict:
    """The caller exclusively owns both scratch inputs. Only the final receipt commits a generation."""
    archive._separate(shared, frame)
    store.role(shared, "shared")
    envelope._private(frame)
    close = _selection(shared, pins, due)
    row, context = archive_days._read(frame, due)
    require(json.loads(context, object_pairs_hook=unique_keys)["schema"] == "aegis-context/5")
    frame_pin = envelope.frame_digest(frame)
    digest, lineage = pins["shared_sha256"], pins["lineage"]
    tools = archive._tools(None)
    archive._reserve(sum(p.lstat().st_size for folder in (frame, shared) for p in folder.iterdir()), shared)
    prior = archive.restore(shared, digest, lineage)
    require(prior["close"] == str(close))
    with recovery._scratch() as root:
        old = commit.manifest(root, shared, digest, lineage)
        tip, key = _candidate(root, shared, old, row, context, tools)
        candidate = archive._market_result(root, tip, key)
        with recovery._scratch() as detached:
            replay = archive._rebuild(detached, shared, key, tip.lineage, tools, store.size(shared, key), shared)
            result = archive._market_result(detached, replay, key)
            require(canonical_json(candidate) == canonical_json(result))
            new = capture.read_json(detached / "manifest/shared.json")
            _continuity(old, new, due, frame_pin)
    store._record(commit.path(shared, key), canonical_json(result))
    return result
