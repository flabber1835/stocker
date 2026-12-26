"""Build a sealed Testudo export under the caller's exclusive writer lock."""

from base64 import b64encode
from contextlib import contextmanager
from datetime import date, datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import Field, TypeAdapter

from deploy import rc1_files as files, shadow_host, testudo_ops as ops
from deploy.rc1_files import require
from stocker_batch import rc1_actions, rc1_daily, testudo_collection, testudo_daily, testudo_evidence, testudo_roll
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import Contract, Session
from stocker_batch.postgres import canonical_json


class Recovery(Contract):
    origin: files.Digest
    candidate: files.Digest
    seed: Session
    revision: str = Field(pattern="^[0-9a-f]{40}$")
    source: Literal["research-reconstruction"]
    evidence_sha256: dict[str, files.Digest] | None = None

    def identity(self):
        return self.model_dump(mode="json", include={"origin", "candidate", "seed"})


def _recovery(work):
    identity = work / "identity.json"
    require(identity.lstat().st_size <= 16384)
    files.fingerprint(identity)
    pins = json.loads(identity.read_bytes(), object_pairs_hook=unique_keys)
    require(pins.keys() == {"origin", "candidate", "seed"})
    revision = (Path(__file__).resolve().parents[2] / "REVISION").read_text().strip()
    return Recovery(**pins, revision=revision, source="research-reconstruction")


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
    ops.capacity(path.parent, db.execute(size).fetchone()[0])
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
                data = item.read_bytes()
                receipt = rc1_daily.Receipt.model_validate_json(data)
                require(item.name == f"{receipt.session}.json" and receipt.encode() == data
                        and sha256(data).hexdigest() == evidence.sha256)
                result[f"daily/{item.name}"] = evidence
        elif path.name in {".actions.lock", ".capture.lock", ".repair-cursor"}:
            require(not path.is_symlink() and path.is_file())
        else:
            require(files.BATCH.fullmatch(path.name))
            result[path.name] = files.fingerprint(path)
    return result


def catalogs(db, captures, index, due, *, restore=False):
    """Bind every archived receipt to the dated catalog in this collector snapshot."""
    now = datetime.now(timezone.utc)
    for name, expected in index.items():
        if not name.startswith("daily/"):
            continue
        day = date.fromisoformat(Path(name).stem)
        if restore or day == due:
            _, digest = rc1_daily.verified_receipt(db, captures, day, now=now)
            require(digest.hex() == expected.sha256)
        else:
            data = rc1_daily._receipt_bytes(captures, day)
            require(sha256(data).hexdigest() == expected.sha256)
            receipt = rc1_daily._header(db, captures, day, data, None, now)
            require(rc1_daily._inventory(db, day)[1] == receipt.catalog_sha256)


class _Encoded:
    """Hash and encode compressed input as the gzip verifier consumes it."""

    def __init__(self, source, output):
        self.source, self.output = source, output
        self.digest, self.tail = sha256(), b""

    def read(self, size):
        data = self.source.read(size)
        self.digest.update(data)
        chunk = self.tail + data
        end = len(chunk) - len(chunk) % 3
        self.output.write(b64encode(chunk[:end]))
        self.tail = chunk[end:]
        return data


def _bundle(path, captures, index, *, daily):
    with _file(path) as output, gzip.GzipFile(fileobj=output, mode="wb", mtime=0, compresslevel=1) as stream:
        stream.write(b"{")
        delimiter = b""
        for name, fingerprint in sorted(index.items()):
            if name.startswith("daily/") != daily:
                continue
            stream.write(delimiter + json.dumps(name).encode() + b':"')
            with os.fdopen(os.open(captures / name, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                encoded = _Encoded(source, stream)
                if daily:
                    require(len(encoded.read(1025)) <= 1024)
                else:
                    require(len(encoded.read(32)) == 32 and source.peek(2)[:2] == b"\x1f\x8b")
                    with gzip.GzipFile(fileobj=encoded, mode="rb") as verified:
                        while verified.read(1024 * 1024):
                            pass
                require(encoded.digest.hexdigest() == fingerprint.sha256)
                stream.write(b64encode(encoded.tail) + b'"')
            delimiter = b","
        stream.write(b"}")


def _evidence_schema(db):
    require(db.execute("""
        SELECT relname,relkind,relispartition,relrowsecurity,relhasrules
        FROM pg_class WHERE relnamespace='testudo_evidence'::regnamespace
        AND relkind <> 'i'
    """).fetchall() == [("days", "r", False, False, False)])
    require(db.execute("""
        SELECT contype,conkey FROM pg_constraint WHERE conrelid='testudo_evidence.days'::regclass
        ORDER BY contype
    """).fetchall() == [("p", [1]), ("u", [2])])
    require(db.execute("""
        SELECT attname,atttypid::regtype::text,attnotnull,atthasdef FROM pg_attribute
        WHERE attrelid='testudo_evidence.days'::regclass AND attnum>0 ORDER BY attnum
    """).fetchall() == [
        ("session", "date", True, False), ("receipt_sha256", "text", True, False),
        ("digest", "text", True, False), ("observation", "bytea", True, False)])
    require(db.execute("""
        SELECT proname,l.lanname,pronargs,prorettype::regtype::text,prosecdef,proconfig,btrim(prosrc)
        FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
        WHERE pronamespace='testudo_evidence'::regnamespace
    """).fetchall() == [("immutable", "plpgsql", 0, "trigger", False, None,
                         "BEGIN RAISE EXCEPTION 'Immutable Testudo observation'; END")])
    # BEFORE, DELETE, UPDATE and TRUNCATE, once per statement.
    require(db.execute("""
        SELECT tgname,tgenabled,tgtype,tgfoid='testudo_evidence.immutable()'::regprocedure,
               tgqual IS NULL FROM pg_trigger WHERE tgrelid='testudo_evidence.days'::regclass
    """).fetchall() == [("immutable", "O", 2 | 8 | 16 | 32, True, True)])


def evidence_pin(db, index, previous=None):
    """Reuse only a prior sealed row with the same metadata and packed bytes."""
    if not db.execute("SELECT to_regnamespace('testudo_evidence') IS NOT NULL").fetchone()[0]:
        require(previous is None)
        return None
    _evidence_schema(db)
    result = {}
    for day, receipt, digest, packed in db.execute("""
            SELECT session,receipt_sha256,digest,sha256(observation) FROM testudo_evidence.days
            ORDER BY session"""):
        stamp = str(day)
        capture = index.get(f"daily/{stamp}.json")
        require(stamp not in result and (capture is None or capture.sha256 == receipt))
        pin = sha256(canonical_json(["testudo-observation/1", stamp, receipt, digest, packed.hex()])).hexdigest()
        if previous is not None and stamp in previous:
            require(previous[stamp] == pin)
        else:
            checked = testudo_evidence.read(db, day, expected=digest)
            require(checked.receipt_sha256 == receipt)
        result[stamp] = pin
    require(previous is None or previous.keys() <= result.keys())
    return result


def _journal(stage, binary, dsn, checkpoint, close, identity, recovery, history, links, boundary,
             index, previous):
    # Acquire the journal's read-committed writer lock before taking a stable
    # snapshot. Independent market observations can continue to arrive.
    with psycopg.connect(dsn) as guard, psycopg.connect(dsn) as db:
        guard.read_only = db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with guard.transaction(), db.transaction():
            tip = testudo_daily.resume(guard, origin=identity)
            require(db.execute("SELECT key FROM testudo_research.closes ORDER BY session DESC LIMIT 1")
                    .fetchone() == (tip.key,))
            require(tip.state.signals.session == close and json.loads(checkpoint, object_pairs_hook=unique_keys)
                    == dict(identity=identity, tip=tip.key, close=str(close)))
            rows = db.execute("""
                SELECT relname FROM pg_class WHERE relnamespace='testudo_research'::regnamespace
                  AND relkind <> 'i'
                UNION ALL SELECT '' FROM pg_proc WHERE pronamespace='testudo_research'::regnamespace
            """)
            require({"closes"} <= {name for name, in rows} <= {"closes", "daily_inputs"})
            evidence = evidence_pin(db, index, previous)
            scope = ["--schema=testudo_research"]
            if evidence is not None:
                require(recovery is not None)
                scope.append("--schema=testudo_evidence")
                recovery = recovery.model_copy(update={"evidence_sha256": evidence})
            if recovery:
                require(recovery.origin == identity and db.execute(
                    "SELECT session FROM testudo_research.closes WHERE key=%s", (identity,)
                ).fetchone() == (recovery.seed,))
                saved = testudo_roll.Saved(tip, history, links, boundary, identity)
                require(saved.checkpoint == checkpoint)
                testudo_roll.verify_export(db, recovery.candidate, saved)
                with _file(stage / "recovery.json") as out:
                    out.write(canonical_json(recovery.model_dump(mode="json", exclude_none=True)))
            _dump(binary, db, dsn, stage / "research.dump", *scope)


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


def _previous(previous, recovery):
    if previous is None:
        return None
    folder, pin = previous
    manifest, _ = ops._metadata(folder, pin)
    if "recovery.json" not in manifest.files:
        return None
    path = folder / "recovery.json"
    require(files.fingerprint(path).sha256 == manifest.files[path.name])
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == manifest.files[path.name])
    older = Recovery.model_validate_json(raw)
    require(recovery and older.identity() == recovery.identity() and manifest.identity == older.origin)
    return older.evidence_sha256


def export(folder: Path, *, due: date, close: date, identity: str, checkpoint: bytes,
           history: bytes, links: bytes, boundary: bytes, journal_dsn: str, collector_dsn: str,
           pg_dump: Path, captures: Path, work: Path | None = None, previous: tuple[Path, str] | None = None) -> str:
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
    ops.capacity(folder.parent, size, 13)
    with TemporaryDirectory(dir=folder.parent) as scratch:
        stage = Path(scratch) / "sealed"
        stage.mkdir(mode=0o700)
        recovery = _recovery(work) if work is not None else None
        _journal(stage, pg_dump, journal, checkpoint, close, identity, recovery, history, links, boundary,
                 index, _previous(previous, recovery))
        with psycopg.connect(collector) as db:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            catalogs(db, captures, index, due)
            _dump(pg_dump, db, collector, stage / "collector.dump", "--table=stocker_rebuild.figi_inventory",
                  "--table=stocker_rebuild.figi_answers")
        ops.capacity(stage, size, 11)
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
