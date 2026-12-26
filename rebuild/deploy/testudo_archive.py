"""Build a sealed Testudo export under the caller's exclusive writer lock."""

from base64 import b64encode
from contextlib import contextmanager
from datetime import date, datetime, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import TypeAdapter

from deploy import rc1_capacity, rc1_files as files, shadow_host, testudo_ops as ops
from deploy.rc1_files import require
from stocker_batch import rc1_actions, rc1_daily, testudo_collection, testudo_daily
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json


def _local(dsn):
    options = conninfo_to_dict(dsn)
    require({"host", "dbname"} <= options.keys() <= {"host", "dbname", "user", "port"}
            and options["dbname"] and options["host"].startswith("/") and "," not in options["host"]
            and not any(os.getenv(k) for k in ("PGSERVICE", "PGHOSTADDR", "PGPASSWORD")))
    return make_conninfo(**options, passfile=os.devnull, connect_timeout=5)


@contextmanager
def _file(path):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as output:
        yield output
        output.flush()
        os.fsync(output.fileno())


def _dump(binary, db, dsn, path, *scope):
    size = ("SELECT pg_database_size(current_database())" if path.name == "research.dump" else
            "SELECT pg_total_relation_size('stocker_rebuild.figi_inventory')"
            " + pg_total_relation_size('stocker_rebuild.figi_answers')")
    rc1_capacity.check(path.parent, db.execute(size).fetchone()[0])
    snapshot, = db.execute("SELECT pg_export_snapshot()").fetchone()
    with _file(path) as output:
        result = subprocess.run(
            [binary, "--format=custom", "--no-password", "--no-owner", "--no-acl", "--no-comments",
             "--no-security-labels", "-B", "--strict-names", "--snapshot", snapshot,
             "--dbname", dsn, *scope], env={"LC_ALL": "C"}, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.DEVNULL, timeout=300, check=False)
        require(result.returncode == 0)
    with path.open("rb") as stream:
        require(stream.read(5) == b"PGDMP")


def _index(captures):
    shadow_host.private(captures, files.DIRECTORY)
    result = {}
    for path in captures.iterdir():
        if path.name in {"daily", "reviews"}:
            shadow_host.private(path, files.DIRECTORY)
            for item in path.iterdir():
                require(path.name == "daily")
                evidence = files.fingerprint(item)
                require(evidence.size <= 1024)
                receipt = rc1_daily.Receipt.model_validate_json(item.read_bytes())
                require(item.name == f"{receipt.session}.json" and receipt.encode() == item.read_bytes())
                result[f"daily/{item.name}"] = evidence
        elif path.name in {".actions.lock", ".capture.lock", ".repair-cursor"}:
            require(not path.is_symlink() and path.is_file())
        else:
            require(files.BATCH.fullmatch(path.name))
            result[path.name] = files.fingerprint(path)
    return result


def _bundle(path, captures, index, *, daily):
    with _file(path) as output, gzip.GzipFile(fileobj=output, mode="wb", mtime=0, compresslevel=1) as stream:
        stream.write(b"{")
        delimiter = b""
        for name, fingerprint in sorted(index.items()):
            if name.startswith("daily/") != daily:
                continue
            data = (captures / name).read_bytes()
            require(sha256(data).hexdigest() == fingerprint.sha256)
            if not daily:
                require(data[32:34] == b"\x1f\x8b")
                with gzip.GzipFile(fileobj=BytesIO(data[32:])) as source:
                    while source.read(1024 * 1024):
                        pass
            stream.write(delimiter + json.dumps(name).encode() + b':"' + b64encode(data) + b'"')
            delimiter = b","
        stream.write(b"}")


def _journal(stage, binary, dsn, checkpoint, close, identity):
    with psycopg.connect(dsn) as db:
        db.read_only = True
        with db.transaction():
            tip = testudo_daily.resume(db, origin=identity)
            require(tip.state.signals.session == close and json.loads(checkpoint, object_pairs_hook=unique_keys)
                    == dict(identity=identity, tip=tip.key, close=str(close)))
            rows = db.execute("""
                SELECT relname FROM pg_class WHERE relnamespace='testudo_research'::regnamespace
                  AND relkind <> 'i'
                UNION ALL SELECT '' FROM pg_proc WHERE pronamespace='testudo_research'::regnamespace
            """)
            require({"closes"} <= {name for name, in rows} <= {"closes", "daily_inputs"})
            _dump(binary, db, dsn, stage / "research.dump", "--schema=testudo_research")


def _inputs(close, history, links, boundary, index):
    require(history.startswith(b'{"catalog":') and b'"series":' in history and b'"spy":' in history)
    TypeAdapter(dict[UUID, testudo_collection.Link]).validate_json(links)
    saved = json.loads(boundary, object_pairs_hook=unique_keys)
    require(isinstance(saved, dict) and saved.get("session") == str(close))
    if "receipt" in saved:
        proof = index.get(f"daily/{close}.json")
        require(saved.keys() == {"session", "receipt"} and proof and proof.sha256 == saved["receipt"])
    else:
        require(saved.keys() == {"session", "groups"})
        rc1_actions.check_families(saved["groups"])


def export(folder: Path, *, due: date, close: date, identity: str, checkpoint: bytes,
           history: bytes, links: bytes, boundary: bytes, journal_dsn: str, collector_dsn: str,
           pg_dump: Path, captures: Path) -> str:
    """Validate the daily tip and due receipt. Inputs are already qualified, data-only JSON."""
    shadow_host.private(folder.parent, files.DIRECTORY)
    require(not os.path.lexists(folder) and not folder.is_relative_to(captures)
            and pg_dump.is_absolute() and pg_dump.name == "pg_dump" and pg_dump.is_file())
    journal, collector = _local(journal_dsn), _local(collector_dsn)
    require(conninfo_to_dict(journal)["dbname"] != conninfo_to_dict(collector)["dbname"])
    index = _index(captures)
    _inputs(close, history, links, boundary, index)
    captured = f"daily/{due}.json" in index
    size = sum(v.size for v in index.values()) * 2 + sum(map(len, (history, links, boundary, checkpoint)))
    inventory = canonical_json({k: v.sha256 for k, v in index.items()})
    size += len(inventory)
    rc1_capacity.check(folder.parent, size, 13)
    with TemporaryDirectory(dir=folder.parent) as scratch:
        stage = Path(scratch) / "sealed"
        stage.mkdir(mode=0o700)
        _journal(stage, pg_dump, journal, checkpoint, close, identity)
        with psycopg.connect(collector) as db:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            if captured:
                rc1_daily.verified_receipt(db, captures, due, now=datetime.now(timezone.utc))
            _dump(pg_dump, db, collector, stage / "collector.dump", "--table=stocker_rebuild.figi_inventory",
                  "--table=stocker_rebuild.figi_answers")
        rc1_capacity.check(stage, size, 11)
        for name, payload in ((ops.INDEX, inventory), ("checkpoint.json", checkpoint), ("history.json.gz", history),
                              ("links.json", links), ("boundary.json.gz", boundary)):
            require(payload.startswith(b"{") and payload.rstrip().endswith(b"}"))
            with _file(stage / name) as output:
                if name.endswith(".gz"):
                    with gzip.GzipFile(fileobj=output, mode="wb", mtime=0, compresslevel=1) as stream:
                        stream.write(payload)
                else:
                    output.write(payload)
        _bundle(stage / "receipts.json.gz", captures, index, daily=True)
        _bundle(stage / "market.json.gz", captures, index, daily=False)
        require(_index(captures) == index)
        manifest = canonical_json(dict(format="testudo-backup/1", identity=identity, due=str(due), close=str(close),
                                       captured=captured, files={p.name: files.fingerprint(p).sha256
                                                                 for p in stage.iterdir()}))
        with _file(stage / "manifest.json") as output:
            output.write(manifest)
        pin = sha256(manifest).hexdigest()
        ops._read(stage, pin)
        files.sync(stage)
        require(not os.path.lexists(folder))
        stage.rename(folder)
        files.sync(folder.parent)
    return pin
