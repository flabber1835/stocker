"""Offline framing, data separation and rejection of untrusted guest inputs."""
from io import BytesIO
import json
from pathlib import Path
import sys

import pytest

from aegis_ira import entry, observer, projection, sizing


def packet(header, files, tail=b""):
    text = json.dumps(header).encode()
    return BytesIO(len(text).to_bytes(2) + text + group(files) + tail)


def group(files):
    return len(files).to_bytes(4) + b"".join(
        len(name).to_bytes(1) + name + len(raw).to_bytes(4) + raw for name, raw in files
    )


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])


def modules(*names):
    return [(name.encode(), Path(entry.__file__).with_name(name).read_bytes()) for name in names]


def test_account_inputs_never_enter_replay_or_scratch(tmp_path, monkeypatch):
    pins = {"close": "2026-12-30"}
    files = modules("projection.py")
    tail = group([(b"aegis-archive.role", b"shared")])
    monkeypatch.setattr(projection, "project", lambda shared, current: (shared, current))
    assert entry.run(tmp_path, "project", packet({"pins": pins}, files, tail)) == (tmp_path / "shared", pins)
    with pytest.raises(ValueError):
        entry.run(tmp_path, "project", packet({"pins": pins, "expected": "00000123"}, files, tail))


def test_fixed_observer_receives_only_memory_input(tmp_path, monkeypatch):
    fake = {"expected": "DUMMY000007", "provider": {"key": "exampleKey", "secret": "OnlyAnExample"}}
    files = modules("observer.py", "sizing.py")
    monkeypatch.setattr(observer, "observe", lambda k, a, m, f: (k, a, m, f))
    model = b'{"target":"0.55"}'
    assert entry.run(tmp_path, "observe", packet(fake, files, len(model).to_bytes(4) + model)) == (
        fake["provider"], fake["expected"], {"target": "0.55"}, sizing.rehearse)
    assert sorted(p.read_bytes() for p in tmp_path.rglob("*.py")) == sorted(v for _, v in files)
    assert len(list(tmp_path.rglob("*"))) == 3


@pytest.mark.parametrize("mode,files,tail", [
    ("other", [], b""), ("project", [(b"projection.py", b"x")], group([(b"../day", b"x")])),
    ("project", [(b"projection.py", b"x")], group([(b"aegis-archive.role", b"x")]) + b"x"),
    ("observe", [(b"sizing.py", b"x")], b""),
    ("observe", [(b"../observer.py", b"x")], b""),
    ("observe", [(b"observer.py", b"x"), (b"sizing.py", b"x")], (524289).to_bytes(4)),
    ("observe", [(b"observer.py", b"x"), (b"sizing.py", b"x")], (2).to_bytes(4) + b"{}x"),
    ("observe", [(b"observer.py", b"x"), (b"sizing.py", b"x")], (5).to_bytes(4) + b"{}"),
])
def test_block_malformed_frame(tmp_path, mode, files, tail):
    header = {"pins": {}} if mode == "project" else {"provider": {}, "expected": "X"}
    with pytest.raises(ValueError):
        entry.run(tmp_path, mode, packet(header, files, tail))


def test_transfer_bound(tmp_path):
    with pytest.raises(ValueError):
        entry.read_set(BytesIO(group([(b"file", b"payload")])), tmp_path / "data", {"file"}.__contains__, 6)


@pytest.mark.parametrize("mode,files", [
    ("session", ("observer.py", "session.py")),
    ("opening", ("observer.py", "sizing.py", "guard.py", "opening.py")),
])
def test_each_held_reader_accepts_only_its_own_code(tmp_path, mode, files, monkeypatch):
    from aegis_ira import opening, session
    monkeypatch.setattr(session, "read_report", lambda *values: ("session", values))
    monkeypatch.setattr(opening, "observe", lambda *values: ("opening", values))
    header = {"provider": {"key": "synthetic"}, "expected": "00000001"}
    model = {"deadline": 10}
    raw = json.dumps(model).encode()
    tail = len(raw).to_bytes(4) + raw
    assert entry.run(tmp_path, mode, packet(header, modules(*files), tail)) == (
        mode, (header["provider"], header["expected"], model))
    for i, names in enumerate([files[:-1], (*files, "projection.py")]):
        child = tmp_path / str(i)
        child.mkdir()
        with pytest.raises(ValueError):
            entry.run(child, mode, packet(header, modules(*names), tail))
