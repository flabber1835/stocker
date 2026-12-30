"""Publication, independent warm starts and fail-closed split recovery."""

from contextlib import nullcontext
from datetime import date
import json
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_store as store, envelope, portable
from stocker_batch import aegis_journal as log
from test_aegis_archive_replay import _mock_shadow, case, launch, shared


DAY = date(2026, 12, 29)
PIN = log.digest(b"private fixture")


@pytest.fixture
def stores(tmp_path):
    tmp_path.chmod(0o700)
    roots = tmp_path / "market", tmp_path / "account"
    for root in roots:
        root.mkdir(mode=0o700)
    return roots


def test_exclusive_roles_day_conflicts_and_corrupt_retries(stores, tmp_path):
    market, account = stores
    source = tmp_path / "source"
    source.mkdir(mode=0o700)
    log.write(source / "data", b"market")
    with store.writer(*stores):
        with pytest.raises(BlockingIOError), store.writer(*stores):
            pytest.fail("second publisher")
        digest = store.put(market, source)
        path = market / f"{digest}.aegis"
        before = path.stat()
        store.pin_day(market, DAY, digest)
    with store.writer(*stores):
        assert store.put(market, source) == digest
        assert path.stat().st_ino == before.st_ino and path.stat().st_nlink == 1
        store.pin_day(market, DAY, digest)
        with pytest.raises(ValueError):
            store.pin_day(market, DAY, PIN)
        store.check_day(market, DAY, digest)
    with pytest.raises(ValueError), store.writer(account, market):
        pytest.fail("swapped roles")
    with pytest.raises(ValueError):
        store.open_into(market, "../" + digest, tmp_path / "bad")
    path.write_bytes(b"corruption")
    with pytest.raises(ValueError):
        store.put(market, source)
    assert path.read_bytes() == b"corruption"
    with pytest.raises(ValueError):
        store.open_into(market, digest, tmp_path / "corrupted")
    assert not (tmp_path / "corrupted").exists()


def test_no_private_writes_under_any_shared_archive(stores, tmp_path):
    market, account = stores
    store.role(market, "shared", initialize=True)
    nested = market / "nested"
    nested.mkdir(mode=0o700)
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    with pytest.raises(ValueError):
        store.role(nested, "private", initialize=True)
    with pytest.raises(ValueError):
        archive.restore(other, PIN, PIN, private=account, account=PIN, retain=nested / "recovered")
    assert not list(nested.iterdir())
    with pytest.raises(ValueError):
        archive._separate(market, market / "new")
    alias = tmp_path / "alias"
    alias.symlink_to(market)
    with pytest.raises(ValueError):
        store.role(alias, "shared")
    with pytest.raises(ValueError):
        archive._separate(archive.daily.BASE / "private")


def test_capacity_check_before_publication(stores, tmp_path, monkeypatch):
    source = tmp_path / "sealed.aegis"
    log.write(source, b"backup")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: NS(free=10 << 30))
    with pytest.raises(ValueError):
        archive.split(source, PIN, PIN, *stores)
    assert not any(any(p.iterdir()) for p in stores)


@pytest.fixture
def generation(stores, tmp_path, monkeypatch, shared):
    """Use the real cold model and envelope, substituting only the detached databases."""
    market, private = stores
    source = tmp_path / "source"
    source.mkdir(mode=0o700)
    for name, data in shared.files.items():
        log.write(source / name, data)
    log.write(source / "mandate.json", b"private")
    original = tmp_path / "invested.aegis"
    sha = envelope.seal(source, original)
    expected = dict(status="verified", close=str(shared.tip.reading.session), trading_enabled=False,
                    lineage=shared.tip.lineage, newer_evidence=False, held=True, stale=False, positions=3)

    meta = dict(close=expected["close"], lineage=expected["lineage"], mandate=PIN)
    reads = []

    def reader(kind):
        reads.append(kind)
        return nullcontext(shared.db if kind == "shadow" else "paper")

    def source_market(root, folder, metadata, shadow):
        assert shadow is shared.db and metadata == meta
        shutil.copytree(shared.source, root / "replay")
        return shared.tip, expected["newer_evidence"], PIN

    def source_account(folder, metadata, tip, newer, paper, binding):
        assert paper == "paper" and log.read(folder / "mandate.json") == b"private" and not newer
        return expected.copy()

    def project(target, folder, digest, manifest):
        assert digest == sha and target == private and folder.name == "source"
        if not (target / f"{PIN}.aegis").exists():
            log.write(target / f"{PIN}.aegis", b"private fixture")
        return PIN

    def invested(root, target, digest, manifest, tip, tools, *, source_sha256):
        assert source_sha256 == sha
        assert target == private and digest == PIN and tip.lineage == shared.tip.lineage
        assert not (root / "source").exists()
        return expected.copy()

    def rebuild(root, *args):
        _mock_shadow(root, shared, monkeypatch)
        return real_rebuild(root, *args)

    real_rebuild = archive._rebuild
    monkeypatch.setattr(archive, "_rebuild", rebuild)
    monkeypatch.setattr(archive.capture, "BIN", tmp_path)
    monkeypatch.setattr(archive, "_reserve", lambda *args: None)
    monkeypatch.setattr(archive.recovery, "market_metadata", lambda folder: meta)
    monkeypatch.setattr(archive.recovery, "_metadata", lambda folder, data: data)
    monkeypatch.setattr(archive.recovery, "verified_market", source_market)
    monkeypatch.setattr(archive.recovery, "verified_account", source_account)
    monkeypatch.setattr(archive.recovery.journal, "mandate", lambda *a: None)
    monkeypatch.setattr(archive.database, "detached", lambda *a: nullcontext(reader))
    monkeypatch.setattr(archive.archive_days, "export_days", lambda *a: dict(days=[], tables={}))
    monkeypatch.setattr(archive.archive_account, "export_account", project)
    monkeypatch.setattr(archive.archive_account, "verify_account", invested)
    return NS(market=market, private=private, args=(original, sha, shared.tip.lineage, market, private),
              original=original, expected=expected, tip=shared.tip, reads=reads)


def test_split_then_two_account_free_replays(generation, tmp_path, monkeypatch):
    g = generation
    receipt = portable.execute(["split", *map(str, g.args)])
    assert receipt["account_sha256"] == PIN and receipt["held_at_capture"] is True
    assert receipt["recovery_hold"] and receipt["attention"] and not receipt["stale_at_capture"]
    assert g.reads == ["shadow", "paper"]
    assert json.loads(log.read(g.private / f"{g.args[1]}.verified.json")) == receipt
    assert receipt == archive.split(*g.args)
    assert len(list(g.market.glob("*.aegis"))) == 2
    g.private.rename(tmp_path / "disconnected")
    g.original.unlink()
    monkeypatch.setattr(archive.archive_account, "verify_account", lambda *a: pytest.fail("account read"))
    outcomes = []
    for i in range(2):
        local = tmp_path / f"copy-{i}"
        portable.execute(["export-shared", str(g.market), receipt["shared_sha256"], g.tip.lineage, str(local)])
        target = tmp_path / f"warm-{i}"
        command = ["warm", str(local), receipt["shared_sha256"], g.tip.lineage, "--retain", str(target)]
        output = portable.execute(command)
        assert output["trading_enabled"] is False and output["status"] == "retained"
        assert output["voters"] == 60 and output["target"] == g.tip.reading.target
        assert output == json.loads(log.read(target / "verified.json"))
        assert log.read(target / "HOLD") == archive.HOLD
        assert log.read(target / "replay/.writer.lock") == b""
        assert {p.name for p in target.iterdir()} == {"HOLD", "verified.json", "epoch", "replay", "manifest"}
        assert {p.name for p in (target / "epoch").iterdir()} == set(archive.capture.BOUNDARY)
        assert not any((target / "replay/reviews").iterdir())
        outcomes.append(archive.archive_replay.proofs(target / "replay"))
        with pytest.raises(ValueError):
            portable.execute(command)
    assert outcomes[0] == outcomes[1]
    with pytest.raises(ValueError):
        archive.restore(g.market, receipt["shared_sha256"], PIN)
    with pytest.raises(ValueError):
        archive.restore(g.market, receipt["shared_sha256"], g.tip.lineage, account=PIN)


@pytest.mark.parametrize("fault", ["lineage", "source", "ahead", "active", "mismatch"])
def test_no_receipt_for_incomplete_or_mismatched_snapshot(generation, monkeypatch, fault):
    g = generation
    args = list(g.args)
    if fault == "source":
        args[1] = PIN
    elif fault == "lineage":
        args[2] = PIN
    elif fault == "ahead":
        g.expected["newer_evidence"] = True
    elif fault == "active":
        g.expected["trading_enabled"] = True
    else:
        monkeypatch.setattr(archive.archive_account, "verify_account", lambda *a, **kw: dict(g.expected, positions=4))
    with pytest.raises(ValueError):
        archive.split(*args)
    assert not list(g.private.glob("*.verified.json"))
    assert bool(list(g.market.glob("*.aegis"))) == (fault in ("active", "mismatch"))


def test_incomplete_retention_keeps_hold(generation, tmp_path, monkeypatch):
    g = generation
    result = archive.split(*g.args)
    target = tmp_path / "interrupted"
    monkeypatch.setattr(archive, "file_digest", lambda *a: NS(hexdigest=lambda: PIN))
    with pytest.raises(ValueError):
        archive.restore(g.market, result["shared_sha256"], g.tip.lineage, retain=target)
    assert log.read(target / "HOLD") == archive.HOLD
    assert not (target / "verified.json").exists()


def test_no_implicit_broker_mode_or_network():
    with pytest.raises(ValueError, match="Invalid offline command"):
        portable.execute(["warm", "/market", PIN, PIN, "--account", "/private"])
    with pytest.raises(ValueError):
        portable._offline("socket.connect", ())
    with pytest.raises(ValueError):
        portable._offline("urllib.Request", ())
