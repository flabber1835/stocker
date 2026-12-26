"""Private Testudo exports with disposable databases and offline market fixtures."""

from base64 import b64decode
from datetime import timedelta
import gzip
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import MagicMock

import psycopg
import pytest

from deploy import testudo_archive as archive
from stocker_batch import testudo_daily, testudo_roll
from stocker_batch.planning import PlanningRefused
from test_rc1_daily import DAY, START, daily, job, journal, provided
from test_testudo_collection import history
from test_testudo_daily import frames, initialize
from test_testudo_roll import start
from testudo_socket import disposable_databases


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    for key in ("PGHOSTADDR", "PGSERVICE", "PGPASSWORD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(archive.ops, "capacity", lambda *args: None)
    tmp_path.chmod(0o700)
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    (captures / "reviews").mkdir(mode=0o700)
    binary = tmp_path / "pg_dump"
    binary.touch()
    return dict(folder=tmp_path / "export", due=DAY, close=DAY, identity="a" * 64,
                checkpoint=b"{}", links=b"{}", history=b'{"catalog":null,"series":{},"spy":{}}',
                boundary=json.dumps(dict(session=str(DAY), groups={})).encode(), pg_dump=binary,
                journal_dsn="host=/private dbname=shadow", collector_dsn="host=/private dbname=planning",
                captures=captures)


@pytest.fixture
def offline(inputs, monkeypatch):
    def dump(path):
        with archive._file(path) as stream:
            stream.write(b"PGDMP")

    monkeypatch.setattr(archive.psycopg, "connect", MagicMock())
    monkeypatch.setattr(archive, "_journal", lambda stage, *args: dump(stage / "research.dump"))
    monkeypatch.setattr(archive, "_dump", lambda binary, db, dsn, path, *args: dump(path))
    return inputs


def unpack(path):
    return {k: b64decode(v, validate=True) for k, v in json.loads(gzip.decompress(path.read_bytes())).items()}


def release(monkeypatch, work, seed):
    monkeypatch.setattr(archive, "__file__", str(work / "rebuild/deploy/testudo_archive.py"))
    (work / "REVISION").write_text("9" * 40)
    with archive._file(work / "identity.json") as out:
        out.write(json.dumps(seed).encode())


def test_recovery_metadata_is_strictly_scoped(tmp_path, monkeypatch):
    seed = dict(origin="a" * 64, candidate="b" * 64, seed="2026-12-16")
    release(monkeypatch, tmp_path, seed)
    record = archive._recovery(tmp_path)
    assert record.identity() == seed and record.revision == "9" * 40
    for invalid in (seed | dict(extra="private"), seed | dict(candidate="bad")):
        (tmp_path / "identity.json").write_text(json.dumps(invalid))
        with pytest.raises(ValueError):
            archive._recovery(tmp_path)


@pytest.mark.skipif(not os.getenv("TESTUDO_PG_BIN"), reason="requires a local PostgreSQL 16 toolchain")
def test_export_rejects_mismatched_recovery_identity(inputs, journal, start, disposable_databases, monkeypatch):
    init, prior, *_ = start
    shadow = disposable_databases()
    with psycopg.connect(shadow) as db:
        keys = init(db)
        saved = testudo_roll.read(db, **keys)
    day = prior.signals.session
    folder = inputs["folder"]
    seed = keys | dict(seed=str(day))
    release(monkeypatch, folder.parent, seed)
    inputs.update(journal_dsn=shadow, collector_dsn=journal, pg_dump=Path(os.environ["TESTUDO_PG_BIN"]) / "pg_dump",
                  close=day, due=day, identity=keys["origin"], work=folder.parent, checkpoint=saved.checkpoint,
                  boundary=saved.boundary, links=saved.links, history=saved.history)
    path = folder.parent / "identity.json"
    for changed in (dict(candidate="1" * 64), dict(seed="2016-01-04")):
        path.write_text(json.dumps(seed | changed))
        with pytest.raises(ValueError):
            archive.export(**inputs)
        assert not folder.exists()
    path.write_text(json.dumps(seed))
    pin = archive.export(**inputs)
    assert "recovery.json" in archive.ops._read(folder, pin)[0].files
    assert archive.Recovery.model_validate_json((folder / "recovery.json").read_bytes()).identity() == seed


def test_missed_capture_keeps_earlier_batches_private(offline):
    batch = offline["captures"] / ("b" * 64 + ".gz")
    with archive._file(batch) as stream:
        stream.write(bytes(32) + gzip.compress(b"{}"))
    (offline["captures"] / ".actions.lock").touch()
    pin = archive.export(**offline)
    folder = offline["folder"]
    saved, _ = archive.ops._read(folder, pin)
    assert not saved.captured and not unpack(folder / "receipts.json.gz")
    assert unpack(folder / "market.json.gz") == {batch.name: batch.read_bytes()}
    assert archive.ops.evidence(folder, saved) == {batch.name: archive.files.fingerprint(batch).sha256}
    assert gzip.decompress((folder / "history.json.gz").read_bytes()) == offline["history"]
    with pytest.raises(ValueError):
        archive.export(**offline)


def test_streamed_batches_preserve_gzip_members_and_base64_boundaries(offline):
    batch = offline["captures"] / ("c" * 64 + ".gz")
    data = bytes(32) + gzip.compress(os.urandom(180_003)) + gzip.compress(b"final")
    with archive._file(batch) as stream:
        stream.write(data)
    archive.export(**offline)
    assert unpack(offline["folder"] / "market.json.gz") == {batch.name: data}
    index = archive._index(offline["captures"])
    batch.write_bytes(bytes(32) + gzip.compress(b"changed"))
    with pytest.raises(ValueError):
        archive._bundle(offline["folder"].parent / "other.gz", offline["captures"], index, daily=False)


@pytest.mark.parametrize("fault", ["local", "secret", "alias", "same", "extra", "review", "receipt", "dump",
                                   "empty", "boundary", "private", "gzip"])
def test_refuse_foreign_input_or_partial_publication(offline, monkeypatch, fault):
    captures = offline["captures"]
    if fault == "local":
        offline["collector_dsn"] = "host=127.0.0.1 dbname=planning"
    elif fault == "secret":
        offline["collector_dsn"] += " password=unwanted"
    elif fault == "alias":
        (captures / ("a" * 64 + ".gz")).symlink_to(offline["pg_dump"])
    elif fault == "same":
        offline["collector_dsn"] = offline["journal_dsn"]
    elif fault == "extra":
        (captures / "private.env").write_bytes(b"secret")
    elif fault == "review":
        (captures / "reviews" / "2026-12-16.json").write_bytes(b"{}")
    elif fault == "receipt":
        (captures / "daily").mkdir(mode=0o700)
        with archive._file(captures / "daily" / f"{DAY}.json") as stream:
            stream.write(b"{}")
    elif fault == "empty":
        offline["collector_dsn"] = "host=/private dbname=''"
    elif fault == "boundary":
        offline["boundary"] = json.dumps(dict(session=str(DAY), receipt="0"*64)).encode()
    elif fault == "private":
        offline["links"] = b'{"password":"secret"}'
    elif fault == "gzip":
        with archive._file(captures / ("a"*64 + ".gz")) as stream:
            stream.write(bytes(32) + b"\x1f\x8b")
    else:
        monkeypatch.setattr(archive, "_dump", MagicMock(side_effect=ValueError))
    with pytest.raises((ValueError, EOFError)):
        archive.export(**offline)
    assert not offline["folder"].exists()


@pytest.mark.skipif(not os.getenv("TESTUDO_PG_BIN"), reason="requires local socket and matching PG binaries")
def test_local_dump_and_logical_restore(inputs, journal, provided, frames, disposable_databases):
    binaries = Path(os.environ["TESTUDO_PG_BIN"])
    shadow = disposable_databases()
    with psycopg.connect(shadow) as db:
        tip = initialize(db, frames[0])
    close = tip.state.signals.session
    checkpoint = json.dumps(dict(identity=tip.key, tip=tip.key, close=str(close))).encode()
    captures = inputs["captures"]
    job.rc1_universe.observe(journal, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        daily.capture_day(db, captures, DAY, START, clock=lambda: START)
    inputs.update(journal_dsn=shadow, collector_dsn=journal, pg_dump=binaries / "pg_dump",
                  close=close, identity=tip.key, checkpoint=checkpoint,
                  boundary=json.dumps(dict(session=str(close), groups={})).encode())
    with pytest.raises(ValueError):
        archive.export(**(inputs | {"checkpoint": b"{}"}))
    pin = archive.export(**inputs)
    folder = inputs["folder"]
    saved, _ = archive.ops._read(folder, pin)
    assert saved.captured and saved.close == close
    research, collector = disposable_databases(), disposable_databases()
    with psycopg.connect(collector) as db:
        db.execute("CREATE SCHEMA stocker_rebuild")
    for dsn, name in ((research, "research.dump"), (collector, "collector.dump")):
        subprocess.run([binaries / "pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                        "--dbname", dsn, folder / name], check=True, timeout=60)
    with psycopg.connect(research) as db:
        assert testudo_daily.resume(db, origin=tip.key) == tip
    fresh = folder.parent / "fresh"
    (fresh / "daily").mkdir(parents=True)
    for name in ("receipts.json.gz", "market.json.gz"):
        for key, data in unpack(folder / name).items():
            assert data == (captures / key).read_bytes()
            (fresh / key).write_bytes(data)
    with psycopg.connect(collector) as db:
        assert db.execute("SELECT to_regclass('stocker_rebuild.rc1_publication')").fetchone() == (None,)
        daily.verified_receipt(db, fresh, DAY)
    with psycopg.connect(journal, autocommit=True) as db:
        db.execute("UPDATE stocker_rebuild.figi_answers SET decision='{\"status\":\"unresolved\"}'"
                   " WHERE decision->>'status'='excluded'")
        for missing in (False, True):
            if missing:
                db.execute("DELETE FROM stocker_rebuild.figi_answers")
            newer = folder.parent / "new"
            with pytest.raises((ValueError, PlanningRefused)):
                archive.export(**(inputs | {"due": DAY + timedelta(days=1), "folder": newer}))
            assert not newer.exists()
