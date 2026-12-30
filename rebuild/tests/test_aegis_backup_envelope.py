"""Offline qualification of unencrypted, digest-pinned backups."""

from hashlib import sha256
import os
from types import SimpleNamespace

import pytest

from aegis_backup import envelope as env

CONTENT = b"synthetic sensitive bytes" * 50000


@pytest.fixture
def vault(tmp_path):
    tmp_path.chmod(0o700)
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    (folder / "empty").mkdir(mode=0o700)
    (folder / "history").mkdir(mode=0o700)
    entry = folder / "history/2026-12-29.json"
    for path, data in ((folder / "zero", b""), (entry, CONTENT)):
        path.write_bytes(data)
        path.chmod(0o600)
    return SimpleNamespace(folder=folder, entry=entry, output=tmp_path / "archive.aegis",
                           target=tmp_path / "restored")


def _seal(v):
    return env.seal(v.folder, v.output)


def _open(v, digest):
    env.open_into(v.output, digest, v.target)


def test_unencrypted_round_trip_and_immutable_outputs(vault):
    v = vault
    digest = _seal(v)
    data = v.output.read_bytes()
    assert digest == sha256(data).hexdigest()
    assert data.startswith(b"AEGIS-BACKUP/1\n" + CONTENT) and v.entry.name.encode() in data
    assert v.output.stat().st_mode == 0o100600
    _open(v, digest)
    for path in v.folder.rglob("*"):
        copy = v.target / path.relative_to(v.folder)
        assert copy.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)
        if path.is_file():
            assert copy.read_bytes() == path.read_bytes()
    with pytest.raises(FileExistsError):
        _seal(v)
    with pytest.raises(FileExistsError):
        _open(v, digest)
    assert v.output.read_bytes() == data and (v.target / "zero").read_bytes() == b""


@pytest.mark.parametrize("fault", ["tampered", "short", "digest", "link", "public_file", "oversize"])
def test_reject_before_restore(vault, monkeypatch, fault):
    v = vault
    digest = _seal(v)
    if fault in ("tampered", "short"):
        raw = bytearray(v.output.read_bytes())
        raw[len(raw) // 2] ^= 1
        v.output.write_bytes(raw if fault == "tampered" else raw[:-41])
        digest = sha256(v.output.read_bytes()).hexdigest()
    if fault == "digest":
        digest = "0" * 64
    if fault == "link":
        os.link(v.output, v.output.with_suffix(".alias"))
    if fault == "public_file":
        v.output.chmod(0o644)
    if fault == "oversize":
        monkeypatch.setattr(env, "_LIMIT", 64)
    if fault in ("digest", "link", "oversize", "public_file"):
        monkeypatch.setattr(env, "_unpack", lambda *_: pytest.fail("unverified input"))
    with pytest.raises(ValueError):
        _open(v, digest)
    assert not v.target.exists()


@pytest.mark.parametrize("fault", ["fifo", "link", "symlink", "dirlink", "public", "public_dir",
                                    "public_destination", "suffix", "file_limit",
                                    "payload", "index", "name", "output_inside"])
def test_bad_input_never_publishes(vault, monkeypatch, fault):
    v = vault
    if fault == "fifo":
        os.mkfifo(v.folder / "pipe", mode=0o600)
    if fault == "link":
        os.link(v.entry, v.folder / "another")
    if fault == "symlink":
        (v.folder / "alias").symlink_to(v.entry)
    if fault == "dirlink":
        (v.folder / "redirect").symlink_to(v.folder)
    if fault == "public":
        v.entry.chmod(0o640)
    if fault == "public_dir":
        v.entry.parent.chmod(0o750)
    if fault == "public_destination":
        v.output.parent.chmod(0o750)
    if fault == "suffix":
        v.output = v.output.with_suffix(".gpg")
    if fault == "file_limit":
        monkeypatch.setattr(env, "_COUNT", 2)
    if fault == "payload":
        monkeypatch.setattr(env, "_PAYLOAD", len(CONTENT))
        (v.folder / "zero").write_bytes(b"x")
    if fault == "index":
        monkeypatch.setattr(env, "_INDEX", 10)
    if fault == "name":
        v.entry.rename(v.folder / "unexpected\\name")
    if fault == "output_inside":
        v.output = v.folder / "archive.aegis"
    with pytest.raises(ValueError):
        _seal(v)
    assert not os.path.lexists(v.output)


@pytest.mark.parametrize("fault", ["duplicate", "unsorted", "absolute", "parent", "missing_dir", "dot", "empty",
                                    "digest", "size", "extra", "length", "too_many", "prefix"])
def test_malformed_digest_matched_tree_is_discarded(vault, monkeypatch, fault):
    v = vault
    marker = v.target.parent / "escape"
    digest = sha256(b"a").hexdigest()
    rows = [["a", 1, digest], ["b", 1, digest]]
    rows[1][0] = {"duplicate": "a", "unsorted": "Z", "absolute": str(marker), "parent": "z/../escape",
                  "missing_dir": "z/missing", "dot": "z/./x", "empty": "z//x"}.get(fault, "b")
    if fault in ("parent", "dot", "empty"):
        rows.insert(1, ["z", None, None])
    if fault == "digest":
        rows[1][2] = "a" * 64
    if fault == "size":
        rows[1][1] = True
    if fault == "too_many":
        monkeypatch.setattr(env, "_COUNT", 1)
    index = env._encode(rows)
    size = len(index) if fault != "length" else 2**64 - 1
    header = env._HEADER if fault != "prefix" else b"x" * len(env._HEADER)
    frame = header + (b"aaa" if fault == "extra" else b"aa") + index + size.to_bytes(8)

    v.output.write_bytes(frame)
    v.output.chmod(0o600)
    with pytest.raises((OSError, ValueError)):
        _open(v, sha256(frame).hexdigest())
    assert not v.target.exists() and not marker.exists()


def test_source_changed_during_pack_is_rejected(vault, monkeypatch):
    snapshot = env._snapshot

    def mutate(path, info, output):
        result = snapshot(path, info, output)
        if path == vault.entry:
            path.rename(path.with_name("changed"))
        return result

    monkeypatch.setattr(env, "_snapshot", mutate)
    with pytest.raises(ValueError):
        _seal(vault)
    assert not vault.output.exists()


def test_staging_error_never_publishes_partial_output(vault, monkeypatch):
    def denied(*_args, **_kwargs):
        raise OSError("synthetic failure")

    monkeypatch.setattr(env.os, "link", denied)
    with pytest.raises(OSError, match="synthetic failure"):
        _seal(vault)
    assert set(vault.folder.parent.iterdir()) == {vault.folder}
