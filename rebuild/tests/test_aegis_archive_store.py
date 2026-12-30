"""Interrupted initialization and immutable frame publication on Linux."""

from datetime import date
import os

import pytest

from aegis_backup import archive_store as store, envelope
from stocker_batch import aegis_journal as log


@pytest.fixture
def shared(tmp_path):
    root = tmp_path / "shared"
    root.mkdir(mode=0o700)
    return root


@pytest.mark.parametrize("kind", ["shared", "private"])
def test_retry_interrupted_role_is_bound_to_original_kind(shared, monkeypatch, kind):
    def interrupt(pending, target):
        assert target == shared / store.ROLE and pending.name in store.PENDING
        raise OSError("interrupted before rename")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_publish", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            store.role(shared, kind, initialize=True)
    assert store.has_role(shared) and not (shared / store.ROLE).exists()
    with pytest.raises(ValueError):
        store.outside(shared / "nested")
    with pytest.raises(ValueError):
        store.role(shared, "private" if kind == "shared" else "shared", initialize=True)
    store.role(shared, kind, initialize=True)
    assert {p.name for p in shared.iterdir()} == {store.ROLE}
    assert log.read(shared / store.ROLE) == f"aegis-archive/1 {kind}\n".encode()


@pytest.mark.parametrize("prefix", [b"", b"aegis-archive/1 sha"])
def test_retry_incomplete_role_write(shared, prefix):
    log.write(shared / f"{store.ROLE}.shared.pending", prefix)
    with store.writer(shared):
        store.role(shared, "shared")
    assert log.read(shared / store.ROLE) == b"aegis-archive/1 shared\n"


@pytest.mark.parametrize("fault", ["unknown", "temporary", "extra", "contents", "permissions", "link", "symlink"])
def test_never_adopt_an_unmarked_store(shared, tmp_path, fault):
    pending = shared / f"{store.ROLE}.shared.pending"
    if fault == "temporary":
        (shared / "tmp-interrupted").mkdir(mode=0o700)
    elif fault in ("unknown", "extra"):
        log.write(shared / "unrelated", b"unrelated")
        if fault == "extra":
            log.write(pending, b"")
    elif fault == "symlink":
        log.write(tmp_path / "other", b"")
        pending.symlink_to(tmp_path / "other")
    else:
        log.write(pending, b"unknown" if fault == "contents" else b"")
        if fault == "link":
            os.link(pending, tmp_path / "alias")
        elif fault == "permissions":
            pending.chmod(0o644)
    before = {p: p.lstat().st_ctime_ns for p in shared.iterdir()}
    with pytest.raises(ValueError), store.writer(shared):
        pytest.fail("adopted an unrecognized store")
    assert {p: p.lstat().st_ctime_ns for p in shared.iterdir()} == before


def test_reuse_checks_bytes_without_resealing(shared, tmp_path, monkeypatch):
    folder = tmp_path / "source"
    folder.mkdir(mode=0o700)
    (folder / "records").mkdir(mode=0o700)
    log.write(folder / "records/empty", b"")
    data = b"a" * ((1 << 20) + 10)
    log.write(folder / "large", data)
    index = log.encode([["large", len(data), log.digest(data)], ["records", None, None],
                        ["records/empty", 0, log.digest(b"")]])
    expected = b"AEGIS-BACKUP/1\n" + data + index + len(index).to_bytes(8)
    with store.writer(shared):
        digest = store.put(shared, folder)
        frame = shared / f"{digest}.aegis"
        assert log.read(frame) == expected
        assert log.digest(expected) == digest == envelope.frame_digest(folder)
        monkeypatch.setattr(envelope, "seal", lambda *args: pytest.fail("resealed an existing object"))
        assert store.put(shared, folder) == digest
        with frame.open("r+b") as stream:
            stream.write(b"x")
        with pytest.raises(ValueError):
            store.put(shared, folder)
        assert log.read(frame).startswith(b"x")


def test_source_changed_after_digest_never_publishes(shared, tmp_path, monkeypatch):
    folder = tmp_path / "source"
    folder.mkdir(mode=0o700)
    log.write(folder / "day.json", b"first")
    seal = envelope.seal

    def change(folder, pending):
        (folder / "day.json").write_bytes(b"second")
        return seal(folder, pending)

    monkeypatch.setattr(envelope, "seal", change)
    with store.writer(shared):
        with pytest.raises(ValueError):
            store.put(shared, folder, day=date(2026, 12, 24))
        assert {p.name for p in shared.iterdir()} == {store.ROLE}
