"""The Roth image boundary accepts only a closed, pinned Shared generation."""

import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

from aegis_backup import roth_image as roth


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _frame(payload):
    index = roth._canonical([["shared.json", len(payload), _digest(payload)]])
    return roth.HEADER + payload + index + len(index).to_bytes(8)


@pytest.fixture
def stage(tmp_path, monkeypatch):
    folder = tmp_path.resolve() / "staging"
    shared = folder / "inputs/shared"
    shared.mkdir(parents=True)
    kit = b"qualified software"
    (folder / "kit.tar.gz").write_bytes(kit)
    monkeypatch.setattr(roth.image, "KIT", _digest(kit))
    close = "2026-12-30"
    lineage = "b" * 64
    epoch = _digest(b"epoch")
    day = _digest(b"day")
    manifest = dict(format="aegis-shared/1", close=close, lineage=lineage, epoch=epoch, strategy={"target": 0.55},
                    market={"days": [{"session": close, "sha256": day}], "tables": {}})
    frame = _frame(roth._canonical(manifest))
    digest = _digest(frame)
    pins = dict(shared_sha256=digest, lineage=lineage, close=close)
    (folder / "inputs/pins.json").write_bytes(roth._canonical(pins))
    receipt = dict(status="verified", books=63, voters=60, recovery_hold=True, trading_enabled=False,
                   target=0.55, **pins)
    for name, raw in {"aegis-archive.role": b"aegis-archive/1 shared\n", digest + ".aegis": frame,
                      digest + ".verified.json": roth._canonical(receipt), epoch + ".aegis": b"epoch",
                      day + ".aegis": b"day", close + ".sha256": (day + "\n").encode()}.items():
        (shared / name).write_bytes(raw)
    return folder


def _output(stage):
    result = BytesIO()
    with tarfile.open(fileobj=result, mode="w") as archive:
        roth.payload(stage, archive)
    result.seek(0)
    return result


@pytest.mark.parametrize("count", [64, 65, 64.0, True])
def test_image_allows_a_warming_roster_but_not_unbounded_counts(stage, count):
    import json
    shared = stage / "inputs/shared"
    receipt, = shared.glob("*.verified.json")
    row = json.loads(receipt.read_bytes())
    receipt.write_bytes(roth._canonical(dict(row, books=count)))
    if type(count) is int and count == 64:
        _output(stage)
    else:
        with pytest.raises(ValueError):
            _output(stage)


def test_contains_only_pinned_software_root_pins_and_shared(stage):
    with tarfile.open(fileobj=_output(stage)) as archive:
        root = roth.ROOT
        shared = stage / "inputs/shared"
        files = {root, roth.MARKER, *(root + "/" + suffix for suffix in (
            "start.sh", "roth_guest.py", "kit.tar.gz", "inputs", "inputs/shared", "inputs/pins.json")),
            *(root + "/inputs/shared/" + p.name for p in shared.iterdir())}
        assert len(archive.getnames()) == len(files)
        assert set(archive.getnames()) == files
        assert archive.extractfile(roth.MARKER).read() == (stage / "inputs/pins.json").read_bytes()
        assert archive.extractfile(root + "/inputs/pins.json").read() == archive.extractfile(roth.MARKER).read()
        for entry in archive:
            assert entry.uid == entry.gid == 0
            assert entry.mode == (0o644 if entry.name == roth.MARKER else 0o700 if entry.isdir() else 0o600)
        assert b"\r" not in archive.extractfile(root + "/start.sh").read()
        assert archive.extractfile(root + "/roth_guest.py").read() == Path(roth.__file__).with_name("roth_guest.py").read_bytes()


@pytest.mark.parametrize("name", ["paper.env", "inputs/private", "inputs/full.aegis", "inputs/shared/extra",
                                  "inputs/shared/" + "a" * 64 + ".aegis"])
def test_rejects_account_or_unreferenced_file(stage, name):
    (stage / name).write_bytes(b"extra")
    with pytest.raises(ValueError):
        _output(stage)


@pytest.mark.parametrize("name", ["kit.tar.gz", "inputs/shared/aegis-archive.role", "inputs/shared/2026-12-30.sha256",
                                  "inputs/shared/" + _digest(b"day") + ".aegis",
                                  "inputs/shared/" + _digest(b"epoch") + ".aegis", "manifest", "receipt"])
def test_rejects_modified_inputs(stage, name):
    path = stage / name
    if name in ("manifest", "receipt"):
        key = json.loads((stage / "inputs/pins.json").read_bytes())["shared_sha256"]
        path = stage / "inputs/shared" / (key + (".aegis" if name == "manifest" else ".verified.json"))
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        _output(stage)


def test_rejects_untrusted_paths_and_repeated_pins(stage):
    pins = stage / "inputs/pins.json"
    original = pins.read_bytes()
    for data in [b'{"lineage":"' + b"c" * 64 + b'",' + original[1:],
                 b'{"account_sha256":"x",' + original[1:], original.replace(b"2026-12-30", b"2026-12-31")]:
        pins.write_bytes(data)
        with pytest.raises(ValueError):
            _output(stage)
    pins.write_bytes(original)
    os.link(pins, stage.parent / "alias")
    with pytest.raises(ValueError):
        _output(stage)


def test_manifest_rejects_unknown_file_and_unsafe_day():
    pins = {"close": "2026-12-30", "lineage": "a" * 64}
    data = dict(format="aegis-shared/1", epoch="d" * 64, strategy={}, market={"days": [], "tables": {}}, **pins)
    frame = _frame(roth._canonical(data))
    assert roth._manifest(frame, pins) == data
    for bad in (frame.replace(b"shared.json", b"ledger.json"), frame + b"unbound",
                _frame(roth._canonical(dict(data, account="x")))):
        with pytest.raises(ValueError):
            roth._manifest(bad, pins)


def test_builder_verifies_the_distribution_and_refuses_replacement(stage, monkeypatch):
    root = stage.parent
    source = root / "base.tar"
    with tarfile.open(source, mode="w") as archive:
        for name in ("etc/wsl-distribution.conf", "etc/wsl.conf", "usr/bin/env"):
            roth.image._add(archive, name, b"test")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=40 << 30))
    with pytest.raises(ValueError):
        roth.build(source, stage, root / "invalid.tar")
    monkeypatch.setattr(roth.image, "UBUNTU", _digest(source.read_bytes()))
    target = root / "guest.tar"
    assert roth.build(source, stage, target) == _digest(target.read_bytes())
    with tarfile.open(target) as archive:
        assert "etc/wsl-distribution.conf" not in archive.getnames()
        assert archive.extractfile("etc/wsl.conf").read() == roth.image.CONFIG
    with pytest.raises(FileExistsError):
        roth.build(source, stage, target)


@pytest.mark.skipif(sys.platform != "linux", reason="Ubuntu guest entry point")
def test_bootstrap_has_no_unreviewed_mode():
    script = Path(roth.__file__).with_name("roth_start.sh")
    subprocess.run(["/bin/bash", "-n", script], check=True)
    for args in ([], ["retry"], ["initialize", "verify"]):
        result = subprocess.run(["/bin/bash", script, *args], capture_output=True)
        assert result.returncode != 0 and not result.stdout
