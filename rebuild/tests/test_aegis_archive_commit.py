"""Commit boundaries, interrupted publication, host concurrency and offline CLI status."""

from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_commit as commit, archive_lock, archive_store as store, portable, run
from stocker_batch import aegis_journal as log
from stocker_batch.postgres import canonical_json
from test_aegis_archive import PIN, generation, stores, shared, case, launch
from test_aegis_backup_database import TOOLS, _sample


def _recover(g, market, *extra):
    return ["recover", str(g.market), market, g.tip.lineage, str(g.private), PIN, g.args[1], *extra]


def test_transfer_validates_date_and_frame_before_completion(generation, tmp_path, monkeypatch):
    g = generation
    day = g.tip.reading.session

    def export(folder, *args):
        payload = tmp_path / "observation"
        payload.mkdir(mode=0o700)
        log.write(payload / "data", b"opaque day")
        digest = store.put(folder, payload, day=day)
        return dict(days=[dict(session=str(day), sha256=digest)], tables={})

    monkeypatch.setattr(archive.archive_days, "export_days", export)
    result = archive.split(*g.args)
    digest = result["shared_sha256"]
    output = tmp_path / "transfer"
    archive.transfer(g.market, digest, g.tip.lineage, output)
    pin = (output / f"{day}.sha256").read_text().strip()
    store.check_day(g.market, day, pin)
    assert not commit.inventory(output)["attention"]
    (g.market / f"{pin}.aegis").write_bytes(b"changed")
    assert commit.inventory(g.market)["invalid"] == 1
    with pytest.raises(ValueError):
        archive.transfer(g.market, digest, g.tip.lineage, tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
    (output / f"{day}.sha256").write_bytes(b"lost pin")
    assert commit.inventory(output)["invalid"] == 1


def test_inventory_and_competing_publication(stores):
    pending, target = stores
    assert commit.inventory(pending)["incomplete"] == 1
    log.write(target / "prior", b"original")
    with pytest.raises(FileExistsError):
        store._publish(pending, target, exclusive=True)
    store._publish(pending, target)
    assert pending.is_dir() and log.read(target / "prior") == b"original"


def test_reject_alias_and_public_lock(tmp_path, monkeypatch):
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    monkeypatch.setenv("HOME", str(alias))
    with pytest.raises(ValueError), archive_lock.exclusive():
        pytest.fail("indirect home")
    monkeypatch.setenv("HOME", str(tmp_path))
    lock = tmp_path / ".aegis-max-backup"
    lock.mkdir(mode=0o700)
    lock.chmod(0o755)
    with pytest.raises(ValueError), archive_lock.exclusive():
        pytest.fail("non-private lock")


def test_market_metadata_retains_boundary_while_account_is_incomplete(tmp_path, monkeypatch):
    folder = tmp_path
    seed = b"approved"
    log.write(folder / "seed", seed)
    meta = dict(format=archive.capture.FORMAT, observed="2026-12-29", close="2026-12-29", lineage=PIN, market={})
    log.write(folder / "backup.json", canonical_json(meta))
    monkeypatch.setattr(archive.capture, "BOUNDARY", {"seed": (None, log.digest(seed))})
    assert archive.recovery.market_metadata(folder) == meta
    with pytest.raises(ValueError):
        archive.recovery._metadata(folder)
    meta.update(stops=dict(incident=True, manual=False, attention=False), mandate=PIN)
    (folder / "backup.json").write_bytes(canonical_json(meta))
    with pytest.raises(ValueError):
        archive.recovery._metadata(folder)
    (folder / "records").mkdir(mode=0o700)
    log.write(folder / "records/max-incident.json", b"")
    assert archive.recovery._metadata(folder) == meta
    (folder / "seed").write_bytes(b"changed")
    with pytest.raises(ValueError):
        archive.recovery.market_metadata(folder)


def test_market_alone_never_opens_paper(generation, monkeypatch):
    g = generation
    monkeypatch.setattr(archive.recovery.journal, "mandate", lambda *a: pytest.fail("read account"))
    result = portable.execute(["market", *map(str, g.args[:-1])])
    assert g.reads == ["shadow"] and not list(g.private.iterdir())
    assert "held_at_capture" not in result and "account_sha256" not in result
    assert result == archive.restore(g.market, result["shared_sha256"], g.tip.lineage)


@pytest.mark.parametrize("fault", ["mandate", "unresolved", "private-replay", "comparison", "commit"])
def test_market_survives_blocked_account_without_uncommitted_restore(generation, monkeypatch, fault, tmp_path):
    g = generation

    def refuse(*args, **kwargs):
        raise ValueError("sensitive account evidence")

    progress = {}
    with monkeypatch.context() as patch:
        if fault == "mandate":
            patch.setattr(archive.recovery.journal, "mandate", refuse)
        elif fault == "unresolved":
            patch.setattr(archive.recovery, "verified_account", refuse)
        elif fault == "private-replay":
            patch.setattr(archive.archive_account, "verify_account", refuse)
        elif fault == "comparison":
            patch.setattr(archive.archive_account, "verify_account", lambda *a, **kw: dict(g.expected, positions=1))
        else:
            patch.setattr(store, "receipt", refuse)
        with pytest.raises(ValueError):
            portable.execute(["split", *map(str, g.args)], progress)
    assert progress["market_verified"] and "sensitive" not in str(progress)
    market = progress["shared_sha256"]
    assert archive.restore(g.market, market, g.tip.lineage)["trading_enabled"] is False
    assert not list(g.private.glob("*.verified.json"))
    destination = tmp_path / "failed"
    with pytest.raises((FileNotFoundError, ValueError)):
        portable.execute(_recover(g, market, "--retain", str(destination)))
    assert not destination.exists()
    orphan = fault in ("private-replay", "comparison", "commit")
    assert commit.inventory(*g.args[-2:])["unreferenced"] == int(orphan)
    receipt = archive.split(*g.args)
    assert receipt["shared_sha256"] == market and portable.execute(_recover(g, market)) == receipt


@pytest.mark.parametrize("field", ["close", "source_sha256", "shared_sha256", "account_sha256",
                                   "lineage", "held_at_capture", "positions", "missing", "market"])
def test_qualified_receipt_must_match_recomputed_result(generation, field, tmp_path):
    g = generation
    receipt = archive.split(*g.args)
    market = receipt["shared_sha256"]
    path = commit.path(g.private, g.args[1])
    if field == "market":
        commit.path(g.market, market).unlink()
    elif field == "missing":
        path.unlink()
    else:
        receipt[field] = {"close": "2026-12-24", "held_at_capture": False, "positions": 99}.get(field, "0" * 64)
        path.write_bytes(canonical_json(receipt))
    target = tmp_path / "held"
    with pytest.raises((ValueError, FileNotFoundError)):
        portable.execute(_recover(g, market, "--retain", str(target)))
    assert not target.exists()


def test_failed_market_commit_and_retry(generation, monkeypatch):
    g = generation
    with monkeypatch.context() as patch:
        patch.setattr(store, "_record", lambda *a: (_ for _ in ()).throw(OSError("interrupted")))
        with pytest.raises(OSError):
            archive.split(*g.args)
    objects = {p: p.stat().st_ino for p in g.market.glob("*.aegis")}
    assert len(objects) == 2 and g.reads == ["shadow"]
    assert commit.inventory(g.market)["unreferenced"] == 2
    for obj in objects:
        with pytest.raises(FileNotFoundError):
            archive.restore(g.market, obj.stem, g.tip.lineage)
    archive.split(*g.args)
    assert all(p.stat().st_ino == inode for p, inode in objects.items())
    assert not commit.inventory(g.market, g.private)["attention"]


def test_transfer_inventory_excludes_unrelated_content(generation, tmp_path):
    g = generation
    market = archive.split(*g.args)["shared_sha256"]
    log.write(g.market / "stray", b"unrelated")
    log.write(g.market / f"{PIN}.aegis", b"not referenced")
    log.write(g.market / "2021-01-01.sha256", b"unreferenced")
    (g.market / "tmp-unfinished").mkdir()
    before = set(g.market.iterdir())
    report = portable.execute(["inventory", str(g.market), str(g.private)])
    assert set(g.market.iterdir()) == before
    assert report["attention"] and report["committed"] == 2 and not report["invalid"]
    assert report["unreferenced"] == report["unexpected"] == report["incomplete"] == report["unreferenced_days"] == 1
    output = tmp_path / "portable"
    result = archive.transfer(g.market, market, g.tip.lineage, output)
    assert not commit.inventory(output)["attention"]
    assert archive.restore(output, market, g.tip.lineage) == result
    assert len(list(output.iterdir())) == 4 and not (output / f"{PIN}.aegis").exists()
    with pytest.raises(ValueError):
        archive.transfer(g.market, market, g.tip.lineage, output)
    (g.market / f"{market}.aegis").write_bytes(b"bad")
    assert commit.inventory(g.market)["invalid"]


def test_real_detached_shadow_survives_missing_paper(monkeypatch):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = root / "original"
        pg = archive.database
        with _sample(root, monkeypatch) as (settings, _):
            pg.capture(folder, settings, TOOLS)
        (folder / "paper.dump").unlink()
        with pg.detached(folder, TOOLS, root) as reader:
            with reader("shadow") as db:
                assert db.execute("SELECT count(*) FROM testudo_evidence.days").fetchone() == (1,)
                assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
            with pytest.raises(ValueError):
                reader("paper")
        assert not any(root.glob("pg-*"))


def test_exclusion_with_existing_full_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(run, "LOCK_DIR", tmp_path / ".aegis-max-backup")
    with archive_lock.exclusive(), pytest.raises(BlockingIOError), run._exclusive():
        pytest.fail("overlap")
    with run._exclusive(), pytest.raises(BlockingIOError), archive_lock.exclusive():
        pytest.fail("overlap")


@pytest.mark.parametrize("held,stale", [(False, False), (False, True), (True, False), (True, True)])
def test_cli_capture_flags_and_redacted_failure(generation, monkeypatch, capsys, held, stale):
    g = generation
    g.expected.update(held=held, stale=stale)
    monkeypatch.setattr(portable, "os", NS(umask=lambda n: None, getuid=lambda: 123, geteuid=lambda: 123, environ={}))
    monkeypatch.setattr(portable, "sys", NS(flags=NS(isolated=True, dont_write_bytecode=True), addaudithook=lambda f: None))
    monkeypatch.setattr(portable, "resource", NS(RLIMIT_CORE=0, setrlimit=lambda *a: None))
    monkeypatch.setattr(archive_lock, "exclusive", nullcontext)
    code = portable.main(["split", *map(str, g.args)])
    receipt = json.loads(capsys.readouterr().out)
    assert code == (2 if held or stale else 0)
    assert receipt["stale_at_capture"] is stale and receipt["held_at_capture"] is held
    assert receipt["recovery_hold"] and not receipt["trading_enabled"]
    assert portable.main(_recover(g, receipt["shared_sha256"])) == code
    assert json.loads(capsys.readouterr().out) == receipt
    assert portable.main(["warm", str(g.market), "invalid", "private secret"]) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "failed", "phase": "warm", "trading_enabled": False}
    assert portable.main(["private argument"]) == 1
    captured = capsys.readouterr()
    assert not captured.err and json.loads(captured.out) == dict(status="failed", phase="arguments", trading_enabled=False)
