"""Testudo local recovery operates on sealed files without a broker."""

from datetime import date
import errno
from hashlib import sha256
import json
from shutil import copytree
from types import SimpleNamespace

import pytest

from deploy import testudo_ops as ops


DAYS = tuple(date(2024, 6, n) for n in (3, 4, 5, 6, 7, 10, 11, 12))


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "capacity", lambda *args: None)
    tmp_path.chmod(0o700)
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    return folder


def put(path, data):
    path.write_bytes(data)
    path.chmod(0o600)
    return sha256(data).hexdigest()


def export(vault, day, *, captured=True, close=None, identity="a" * 64, extras=(), inventory=None):
    source = vault.parent / str(day)
    source.mkdir(mode=0o700, exist_ok=True)
    names = ops._REQUIRED | (ops._MARKET if captured else set()) | set(extras)
    index = {n: put(source / n, (n + str(day)).encode()) for n in sorted(names)}
    if ops.INDEX in names:
        index[ops.INDEX] = put(source / ops.INDEX, json.dumps(inventory or {}).encode())
    doc = dict(format="testudo-backup/1", due=str(day), close=str(close or day),
               captured=captured, identity=identity, files=index)
    return source, put(source / "manifest.json", json.dumps(doc).encode())


def test_prior_batch_must_survive_every_rotation(vault):
    name = "b"*64 + ".gz"
    first, pin = export(vault, DAYS[0], inventory={name: "a"*64})
    ops.backup(first, vault, pin=pin)
    for bad in ({}, {name: "b"*64}):
        src, digest = export(vault, DAYS[1], inventory=bad)
        with pytest.raises(ValueError):
            ops.backup(src, vault, pin=digest)
    assert ops.verify(vault, due=DAYS[0], pin=pin).captured


def test_daily_reuse_rotation_and_independent_restore(vault):
    unrelated = vault / "personal.txt"
    put(unrelated, b"preserve")
    for d in DAYS:
        src, pin = export(vault, d)
        assert ops.backup(src, vault, pin=pin) == pin
    assert len(list(vault.glob("testudo-*"))) == 7 and not list(vault.glob(f"testudo-{DAYS[0]}-*"))
    assert unrelated.read_bytes() == b"preserve" and (vault.parent / str(DAYS[0])).is_dir()
    saved = ops._generation(vault, d, pin)
    before = saved.stat().st_ino
    ops.backup(src, vault, pin=pin)
    assert saved.stat().st_ino == before and not ops.health(vault, due=d, pin=pin)
    dest = vault.parent / "scratch"
    assert ops.main(["restore", str(vault), str(d), pin, str(dest)]) == 0
    assert {f.name: f.read_bytes() for f in src.iterdir()} == {f.name: f.read_bytes() for f in dest.iterdir()}
    for invalid in (dest, vault / "overwrite"):
        with pytest.raises(ValueError):
            ops.verify(vault, due=d, pin=pin, restore=invalid)
    assert ops.health(vault, due=d, pin="0" * 64) == ("TESTUDO_BACKUP_INVALID",)


def test_failed_capture_still_backs_up_and_alerts_then_can_catch_up(vault, capsys):
    d = DAYS[1]
    src, old = export(vault, d, captured=False, close=DAYS[0])
    assert ops.main(["backup", str(src), str(vault), old]) == 0
    capsys.readouterr()
    assert ops.main(["check", str(vault), str(d), old]) == 1
    alert = capsys.readouterr().out
    assert json.loads(alert)["alerts"] == ["TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE"]
    assert old not in alert and str(src) not in alert
    src, new = export(vault, d, close=DAYS[0])
    ops.backup(src, vault, pin=new)
    assert ops.health(vault, due=d, pin=new) == ("TESTUDO_CLOSE_STALE",)
    src, final = export(vault, d)
    ops.backup(src, vault, pin=final)
    assert not ops.health(vault, due=d, pin=final)
    assert list(vault.iterdir()) == [ops._generation(vault, d, final)]


def test_missed_capture_retains_last_collection_and_retries_interrupted_rotation(vault):
    first, missed, next_day = DAYS[:3]
    source, pin = export(vault, first)
    ops.backup(source, vault, pin=pin)
    stale, old = export(vault, missed, captured=False, close=first, extras=ops._MARKET)
    ops.backup(stale, vault, pin=old)
    assert ops.health(vault, due=missed, pin=old) == ("TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE")
    earlier = ops._generation(vault, missed, old)
    saved = copytree(earlier, vault.parent / "saved")
    current, improved = export(vault, missed)
    ops.backup(current, vault, pin=improved)
    copytree(saved, earlier)  # Interrupted between publishing and retiring.
    tomorrow, new = export(vault, next_day)
    with pytest.raises(ValueError):
        ops.backup(tomorrow, vault, pin=new)
    ops.backup(current, vault, pin=improved)
    assert not earlier.exists()
    remnant = vault / (".retired-" + earlier.name)
    remnant.mkdir(mode=0o700)
    with pytest.raises(ValueError):
        ops.backup(tomorrow, vault, pin=new)
    assert remnant.exists()


@pytest.mark.parametrize("damage", ["data", "links", "permissions", "identity", "clock", "conflict", "coverage"])
def test_damaged_or_foreign_history_never_rotates(vault, damage):
    for day in DAYS[:-1]:
        src, pin = export(vault, day, extras=("boundary.json.gz",))
        ops.backup(src, vault, pin=pin)
    last = ops._generation(vault, day, pin)
    path = last / "research.dump"
    if damage == "data":
        put(path, b"changed")
    if damage == "links":
        (vault.parent / "other").hardlink_to(path)
    if damage == "permissions":
        path.chmod(0o644)
    d = {"clock": DAYS[2], "conflict": day}.get(damage, DAYS[-1])
    extra = () if damage == "coverage" else ("boundary.json.gz",)
    src, fresh = export(vault, d, extras=extra, identity="b" * 64 if damage == "identity" else "a" * 64)
    if damage == "conflict":
        fresh = put(src / "manifest.json", (src / "manifest.json").read_bytes() + b" ")
    before = set(vault.iterdir())
    with pytest.raises(ValueError):
        ops.backup(src, vault, pin=fresh)
    assert set(vault.iterdir()) == before and path.exists()


def test_false_seal_path_alias_and_confidential_files_cannot_enter(vault, capsys):
    src, pin = export(vault, DAYS[0])
    link = vault.parent / "alias"
    link.symlink_to(src, target_is_directory=True)
    with pytest.raises(ValueError):
        ops.backup(link, vault, pin=pin)
    with pytest.raises(ValueError):
        ops.backup(src, vault, pin="f" * 64)
    src, pin = export(vault, DAYS[1], extras=("private.env",))
    assert ops.main(["backup", str(src), str(vault), pin]) == 1
    assert "private.env" not in capsys.readouterr().out
    doc = json.loads((src / "manifest.json").read_bytes())
    del doc["files"]["private.env"]
    pin = put(src / "manifest.json", json.dumps(doc).encode())
    with pytest.raises(ValueError):
        ops.backup(src, vault, pin=pin)
    assert not list(vault.iterdir())


def test_bad_restore_drill_and_storage_warning(vault, monkeypatch):
    src, pin = export(vault, DAYS[0])
    ops.backup(src, vault, pin=pin)
    prior = set(vault.iterdir())
    newer, next_pin = export(vault, DAYS[1])
    original = ops.files.copy_file

    def incomplete(source, target, fingerprint):
        original(source, target, fingerprint)
        if target.parent.name == "drill" and target.name == "research.dump":
            put(target, b"bad")

    monkeypatch.setattr(ops.files, "copy_file", incomplete)
    with pytest.raises(ValueError):
        ops.backup(newer, vault, pin=next_pin)
    assert set(vault.iterdir()) == prior

    def low(*args):
        raise OSError(errno.ENOSPC, "private")

    monkeypatch.setattr(ops, "capacity", low)
    assert ops.health(vault, due=DAYS[0], pin=pin) == ("TESTUDO_STORAGE_LOW",)
    with pytest.raises(OSError):
        ops.backup(newer, vault, pin=next_pin)
    assert set(vault.iterdir()) == prior


def test_dell_backs_guest_storage_with_verified_windows_space(tmp_path, monkeypatch):
    storage = ops.rc1_capacity
    monkeypatch.setattr(storage.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(free=100 * storage.WARNING))
    monkeypatch.setattr(ops.os, "uname", lambda: SimpleNamespace(release="6.6.87.2-microsoft-standard-WSL2"))
    with pytest.raises(FileNotFoundError):
        ops.capacity(tmp_path, 0)
    put(tmp_path / storage.PIN, b"d\n")
    with pytest.raises(ValueError, match="mismatch"):
        ops.capacity(tmp_path, 0)
    put(tmp_path / storage.PIN, b"c\n")
    monkeypatch.setattr(storage, "_mounted", lambda drive, lines: drive == "c")
    monkeypatch.setattr(storage.shutil, "disk_usage", lambda p: SimpleNamespace(
        free=100 * storage.WARNING if p == tmp_path else storage.WARNING - 1))
    with pytest.raises(OSError) as failure:
        ops.capacity(tmp_path, 0)
    assert failure.value.errno == errno.ENOSPC
    (tmp_path / storage.PIN).unlink()
    monkeypatch.setattr(ops.os, "uname", lambda: SimpleNamespace(release="6.9-linux"))
    assert ops.capacity(tmp_path, 0)[1] is None
