"""Recover a pinned shadow generation to blank offline databases and a fresh directory."""

from base64 import b64decode
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import psycopg
from psycopg.conninfo import conninfo_to_dict

from deploy import rc1_files as files, shadow_host, testudo_archive as archive, testudo_ops as ops
from deploy.rc1_files import require
from stocker_batch import execution, postgres, rc1_collect, sentinel_checkpoints, simulator, testudo_roll


def _blank(dsn):
    with psycopg.connect(dsn) as db:
        db.read_only = True
        require(160000 <= db.info.server_version < 170000 and db.info.dbname not in {"template0", "template1", "postgres"})
        require(db.execute("SHOW listen_addresses").fetchone() == ("",))
        require(db.execute("""
            SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema')
                AND nspname !~ '^pg_'
            UNION ALL SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
            UNION ALL SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
            LIMIT 1
        """).fetchone() is None)


def _load(binary, dsn, path):
    result = subprocess.run([binary, "--single-transaction", "--exit-on-error", "--no-password",
                             "--no-owner", "--no-acl", "--dbname", dsn, path],
                            env={"LC_ALL": "C"}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=300, check=False)
    require(result.returncode == 0)


def _decode(stream, target, digest):
    """Read one canonical base64 string with bounded buffering and a pinned digest."""
    tail = b""
    result = sha256()
    with archive._file(target) as output:
        while True:
            chunk = stream.peek(8192)
            require(chunk)
            part, quote, _ = chunk.partition(b'"')
            data = tail + stream.read(len(part))
            end = len(data) if quote else len(data) - len(data) % 4
            decoded = b64decode(data[:end], validate=True)
            output.write(decoded)
            result.update(decoded)
            if quote:
                require(stream.read(1) == b'"' and result.hexdigest() == digest)
                return
            tail = data[end:]


def _unpack(folder, manifest, captures):
    index = ops.evidence(folder, manifest)
    for path in (captures, captures / "daily", captures / "reviews"):
        path.mkdir(mode=0o700)
    for daily, filename in ((True, "receipts.json.gz"), (False, "market.json.gz")):
        with gzip.open(folder / filename, "rb") as stream:
            require(stream.read(1) == b"{")
            delimiter = b""
            for name, digest in sorted(index.items()):
                if name.startswith("daily/") == daily:
                    header = delimiter + json.dumps(name).encode() + b':"'
                    require(stream.read(len(header)) == header)
                    _decode(stream, captures / name, digest)
                    delimiter = b","
            require(stream.read(2) == b"}")
    for path in (captures / "daily", captures / "reviews", captures):
        files.sync(path)
    return archive._index(captures)


def _research(folder, journal, recovery, close, index):
    with psycopg.connect(journal) as db:
        db.read_only = True
        require(archive.evidence_pin(db, index) == recovery.evidence_sha256)
        saved = testudo_roll.read(db, origin=recovery.origin, candidate=recovery.candidate)
        require(db.execute("SELECT session FROM testudo_research.closes WHERE key=%s",
                           (recovery.origin,)).fetchone() == (recovery.seed,))
    require(saved.tip.state.signals.session == close and saved.checkpoint == (folder / "checkpoint.json").read_bytes()
            and saved.links == (folder / "links.json").read_bytes())
    for filename, data in (("history.json.gz", saved.history), ("boundary.json.gz", saved.boundary)):
        with gzip.open(folder / filename, "rb") as stream:
            require(stream.read(len(data) + 1) == data)


def restore(folder: Path, dest: Path, *, pin: str, journal_dsn: str, collector_dsn: str, pg_restore: Path):
    """Both databases must be newly created and discarded after any error."""
    shadow_host.private(dest.parent, files.DIRECTORY)
    require(not os.path.lexists(dest) and not dest.is_relative_to(folder) and not any(
        key.startswith("PG") for key in os.environ))
    require(pg_restore.is_absolute() and pg_restore.name == "pg_restore" and pg_restore.is_file())
    manifest, verified = ops._read(folder, pin)
    require(manifest.files.keys() == ops._REQUIRED | ops._MARKET | {"boundary.json.gz", "recovery.json"})
    recovery = archive.Recovery.model_validate_json((folder / "recovery.json").read_bytes())
    require(recovery.origin == manifest.identity and recovery.seed <= manifest.close
            and recovery.revision == (Path(__file__).resolve().parents[2] / "REVISION").read_text().strip())
    journal, collector = archive._local(journal_dsn), archive._local(collector_dsn)
    require(conninfo_to_dict(journal)["dbname"] != conninfo_to_dict(collector)["dbname"])
    _blank(journal)
    _blank(collector)
    ops.capacity(dest.parent, 2 * sum(f.size for f in verified.values()))
    with TemporaryDirectory(dir=dest.parent) as scratch:
        stage = Path(scratch) / "offline"
        stage.mkdir(mode=0o700)
        captures = stage / "captures"
        index = _unpack(folder, manifest, captures)
        require(manifest.captured == (f"daily/{manifest.due}.json" in index))
        _load(pg_restore, journal, folder / "research.dump")
        _research(folder, journal, recovery, manifest.close, index)
        with psycopg.connect(collector) as db:
            for module in (postgres, execution, simulator, sentinel_checkpoints, rc1_collect):
                module.initialize(db)
            sentinel_checkpoints.lock_offline(db)
        _load(pg_restore, collector, folder / "collector.dump")
        with psycopg.connect(collector) as db:
            db.read_only = True
            archive.catalogs(db, captures, index, manifest.due, restore=True)
        work = stage / "work"
        work.mkdir(mode=0o700)
        (work / "vault").mkdir(mode=0o700)
        with archive._file(work / "identity.json") as output:
            output.write(postgres.canonical_json(recovery.identity()))
        files.sync(work)
        files.sync(stage)
        require(ops._read(folder, pin)[1] == verified and not os.path.lexists(dest))
        stage.rename(dest)
        files.sync(dest.parent)
    return recovery
