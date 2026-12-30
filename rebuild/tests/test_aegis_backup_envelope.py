"""Offline backup qualification with synthetic data and a disposable passphrase."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from aegis_backup import envelope as env

SECRET = b"0123456789abcdef" * 4 + b"\n"
CONTENT = b"synthetic sensitive bytes" * 50000


@pytest.fixture
def vault(tmp_path):
    tmp_path.chmod(0o700)
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    (folder / "empty").mkdir(mode=0o700)
    (folder / "history").mkdir(mode=0o700)
    entry = folder / "history/2026-12-29.json"
    key = tmp_path / "recovery.key"
    for path, data in ((key, SECRET), (folder / "zero", b""), (entry, CONTENT)):
        path.write_bytes(data)
        path.chmod(0o600)
    return SimpleNamespace(folder=folder, entry=entry, output=tmp_path / "archive.gpg",
                           key=key, target=tmp_path / "restored")


def _seal(v):
    return env.seal(v.folder, v.output, v.key)


def _open(v, digest):
    env.open_into(v.output, digest, v.key, v.target)


def test_gpg_round_trip_and_immutable_outputs(vault, monkeypatch):
    calls = []
    real = subprocess.run

    def inspect(argv, **kwargs):
        assert argv[0] == "/usr/bin/gpg" and kwargs["input"] == SECRET
        assert {"--no-autostart", "--no-keyring", "--no-symkey-cache", "--no-options"} <= set(argv)
        assert str(vault.key) not in argv and SECRET.strip().decode() not in repr(argv)
        assert set(kwargs["env"]) == {"HOME", "PATH", "LANG"}
        home = Path(kwargs["env"]["HOME"])
        assert home.stat().st_mode & 0o777 == 0o700
        result = real(argv, **kwargs)
        assert {p.name for p in home.iterdir()} == {"plain", "cipher"}
        calls.append(home)
        return result

    monkeypatch.setattr(env.subprocess, "run", inspect)
    v = vault
    digest = _seal(v)
    data = v.output.read_bytes()
    assert digest == sha256(data).hexdigest()
    assert CONTENT[:64] not in data and SECRET.strip() not in data and v.entry.name.encode() not in data
    _open(v, digest)
    for path in v.folder.rglob("*"):
        copy = v.target / path.relative_to(v.folder)
        assert copy.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)
        if path.is_file():
            assert copy.read_bytes() == path.read_bytes()
    assert len(calls) == 2 and all(not p.exists() for p in calls)
    with pytest.raises(FileExistsError):
        _seal(v)
    with pytest.raises(FileExistsError):
        _open(v, digest)
    assert v.output.read_bytes() == data and (v.target / "zero").read_bytes() == b""


@pytest.mark.parametrize("fault", ["wrong_key", "tampered", "short", "digest", "link", "key_mode", "oversize"])
def test_reject_before_restore(vault, monkeypatch, fault):
    v = vault
    digest = _seal(v)
    if fault == "wrong_key":
        v.key.write_bytes(b"1" * 64 + b"\n")
    if fault in ("tampered", "short"):
        raw = bytearray(v.output.read_bytes())
        raw[len(raw) // 2] ^= 1
        v.output.write_bytes(raw if fault == "tampered" else raw[:-41])
        digest = sha256(v.output.read_bytes()).hexdigest()
    if fault == "digest":
        digest = "0" * 64
    if fault == "link":
        os.link(v.output, v.output.with_suffix(".alias"))
    if fault == "key_mode":
        v.key.chmod(0o644)
    if fault == "oversize":
        monkeypatch.setattr(env, "_CIPHER", 64)
    if fault in ("digest", "link", "oversize", "key_mode"):
        monkeypatch.setattr(env.subprocess, "run", lambda *_a, **_k: pytest.fail("unexpected decryption"))
    with pytest.raises(ValueError):
        _open(v, digest)
    assert not v.target.exists()


@pytest.mark.parametrize("fault", ["fifo", "link", "symlink", "dirlink", "public", "public_dir",
                                    "key_inside", "key_link", "key_size", "key_format", "file_limit",
                                    "payload", "index", "name", "output_inside"])
def test_bad_source_never_reaches_encryption(vault, monkeypatch, fault):
    v = vault
    if fault == "fifo":
        os.mkfifo(v.folder / "pipe", mode=0o600)
    if fault == "link":
        os.link(v.entry, v.folder / "another")
    if fault == "symlink":
        (v.folder / "alias").symlink_to(v.key)
    if fault == "dirlink":
        (v.folder / "redirect").symlink_to(v.folder)
    if fault == "public":
        v.entry.chmod(0o640)
    if fault == "public_dir":
        v.entry.parent.chmod(0o750)
    if fault == "key_inside":
        v.key = v.key.rename(v.folder / "key")
    if fault == "key_link":
        os.link(v.key, v.output.with_suffix(".key"))
    if fault == "key_size":
        v.key.write_bytes(SECRET + b"a")
    if fault == "key_format":
        v.key.write_bytes(SECRET[:-1] + b" ")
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
        v.output = v.folder / "archive"
    monkeypatch.setattr(env.subprocess, "run", lambda *_a, **_k: pytest.fail("unexpected encryption"))
    with pytest.raises(ValueError):
        _seal(v)
    assert not os.path.lexists(v.output)


@pytest.mark.parametrize("fault", ["error", "incomplete", "algorithm"])
@pytest.mark.parametrize("decrypt", [False, True])
def test_gpg_completion_required(vault, monkeypatch, fault, decrypt):
    v = vault
    statuses = ["NEED_PASSPHRASE_SYM 9 3 8"]
    if decrypt:
        statuses += ["BEGIN_DECRYPTION", "DECRYPTION_INFO 0 9 2", "DECRYPTION_OKAY", "END_DECRYPTION"]
    else:
        statuses += ["BEGIN_ENCRYPTION 0 9 2", "END_ENCRYPTION"]
    if fault == "incomplete":
        statuses.pop()
    if fault == "algorithm":
        statuses = [s.replace("0 9 2", "2 9 0") for s in statuses]

    def simulate(argv, **kw):
        out = Path(argv[argv.index("--output") + 1])
        env._pack(v.folder, out)
        return SimpleNamespace(returncode=int(fault == "error"),
                               stdout=b"".join(b"[GNUPG:] " + line.encode() + b"\n" for line in statuses))

    monkeypatch.setattr(env.subprocess, "run", simulate)
    if decrypt:
        v.output.write_bytes(b"synthetic")
    with pytest.raises(ValueError):
        _open(v, sha256(b"synthetic").hexdigest()) if decrypt else _seal(v)
    assert not v.target.exists() and v.output.exists() is decrypt


@pytest.mark.parametrize("fault", ["duplicate", "unsorted", "absolute", "parent", "missing_dir", "dot", "empty",
                                    "digest", "size", "extra", "length", "too_many", "prefix"])
def test_malformed_authenticated_tree_is_discarded(vault, monkeypatch, fault):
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

    def fake(home, source, target, key, *, decrypt):
        with env._create(target) as writer:
            writer.write(frame)

    monkeypatch.setattr(env, "_crypt", fake)
    v.output.write_bytes(b"synthetic")
    with pytest.raises((OSError, ValueError)):
        _open(v, sha256(b"synthetic").hexdigest())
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
    assert set(vault.folder.parent.iterdir()) == {vault.folder, vault.key}
