"""Replay actual archive framing and portable transfer with a synthetic publisher."""

import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_bridge as bridge, archive_lock, envelope
from test_aegis_publish import PIN, case, generation, host, job, launch, shared, stores


KEY = "2" * 32
NOW = 1800000000


@pytest.fixture
def exchange(tmp_path, monkeypatch):
    root = tmp_path / "transfer"
    inbox, outbox = root / "Inbox", root / "Outbox"
    for path in (root, inbox, outbox, inbox / KEY):
        path.mkdir(mode=0o700)
    req = inbox / "request.json"
    req.write_bytes(bridge._json(dict(id=KEY, started=NOW)))
    x = NS(source=inbox / KEY, output=outbox / KEY, request=req, elapsed=0, attempts=0, steps=[], fault="")
    monkeypatch.setattr(bridge, "ROOT", root)
    monkeypatch.setattr(bridge, "time", NS(time=lambda: NOW, monotonic=lambda: x.elapsed))
    monkeypatch.setenv("HOME", str(tmp_path))
    return x


@pytest.fixture
def publisher(exchange, job, generation, monkeypatch):
    x = exchange
    g = generation
    x.generation = g
    x.drills = 0
    x.verifications = 0

    def seal(path):
        assert path.is_relative_to("/var/tmp")
        with pytest.raises(BlockingIOError), archive_lock.exclusive():
            pytest.fail("competing owner worker")
        shutil.copy(g.original, path)
        return dict(status="sealed", sha256=g.args[1], close=job.day, lineage=g.args[2], held=g.expected["held"])

    def drill(path, digest):
        x.drills += 1
        assert path.is_relative_to("/var/tmp") and digest == g.args[1]
        assert path.read_bytes() == g.original.read_bytes()
        if x.fault == "drill":
            raise ValueError("private drill failure")
        return dict(g.expected, comparison="offline")

    original = archive.archive_account.verify_account

    def verify(root, private, digest, manifest, tip, tools, *, source_sha256):
        if private == g.private:
            return original(root, private, digest, manifest, tip, tools, source_sha256=source_sha256)
        x.verifications += 1
        assert private.is_relative_to("/var/tmp") and digest == PIN and source_sha256 == g.args[1]
        assert (private / f"{PIN}.aegis").read_bytes() == b"private fixture"
        return g.expected.copy()

    def send(name):
        x.steps.append(name)
        (x.source / name).write_text("wrong" if x.fault == "marker" else KEY)

    def tick(seconds):
        x.attempts += 1
        assert x.attempts <= 3
        with pytest.raises(BlockingIOError), archive_lock.exclusive():
            pytest.fail("competing owner worker")
        if x.fault == "timeout":
            x.elapsed = bridge.LIMIT
            return
        if x.fault == "replaced":
            x.request.write_bytes(bridge._json(dict(id="3"*32, started=NOW)))
            return
        if (x.output / "verified.json").exists():
            x.result = json.loads((x.output / "verified.json").read_bytes())
            if x.fault == "changed-output":
                (x.output / "full.aegis").write_bytes(b"changed")
            if x.fault == "extra-output":
                (x.output / "split/Shared/unexpected").touch()
            send("done.ready")
        elif (x.output / "plan.json").exists():
            plan = json.loads((x.output / "plan.json").read_bytes())
            assert plan["source_sha256"] == g.args[1] and plan["account_sha256"] == PIN
            returned = x.source / "split"
            shutil.copytree(x.output / "split", returned)
            item = returned / "Accounts/PAPER" / f"{PIN}.aegis"
            if x.fault == "split":
                item.write_bytes(b"x" * item.stat().st_size)
            if x.fault == "extra":
                (returned / "Shared" / "extra").touch()
            if x.fault == "symlink":
                item.unlink()
                item.symlink_to(x.output / "split/Accounts/PAPER" / item.name)
            if x.fault == "early":
                send("done.ready")
            send("split.ready")
        else:
            sealed = json.loads((x.output / "sealed.json").read_bytes())
            assert sealed["sha256"] == g.args[1]
            data = x.source / "full.aegis"
            shutil.copy(x.output / data.name, data)
            if x.fault == "full":
                data.write_bytes(b"x" * data.stat().st_size)
            if x.fault == "hardlink":
                os.link(data, x.source / "alias")
            send("full.ready")

    monkeypatch.setattr(bridge.run, "_seal", seal)
    monkeypatch.setattr(bridge.recovery, "drill", drill)
    monkeypatch.setattr(archive.archive_account, "verify_account", verify)
    bridge.time.sleep = tick
    return x


@pytest.mark.parametrize("held", [False, True])
def test_end_to_end_with_actual_split_and_readback(publisher, held):
    x = publisher
    x.generation.expected["held"] = held
    assert bridge.execute() == (2 if held else 0)
    assert x.steps == ["full.ready", "split.ready", "done.ready"] and x.verifications == x.drills == 1
    assert x.result["recovery_hold"] and x.result["attention"] is held and not x.result["trading_enabled"]
    assert not x.output.exists() and (x.source / "done.ready").exists()
    # A timer tick between acknowledgement and removal of the request must
    # never perform another seal, even after the response directory is gone.
    with pytest.raises(ValueError):
        bridge.execute()
    assert not x.output.exists()


@pytest.mark.parametrize("fault", ["drill", "newer"])
def test_never_certify_unrecoverable_account(publisher, fault):
    x = publisher
    x.fault = fault
    x.generation.expected["newer_evidence"] = fault == "newer"
    assert bridge.execute() == 2
    assert not (x.output / "verified.json").exists()
    assert x.steps == ["full.ready"]
    if fault == "drill":
        assert (x.output / "drill.json").read_bytes() == b'{"status":"failed"}'
        plan = json.loads((x.output / "plan.json").read_bytes())
        assert plan["status"] == "market" and {p["area"] for p in plan["files"]} == {"Shared"}
        assert not (x.output / "split/Accounts").exists()
    else:
        assert not (x.output / "plan.json").exists()


@pytest.mark.parametrize("fault", ["full", "hardlink", "split", "extra", "symlink", "marker", "early",
                                   "timeout", "replaced", "changed-output", "extra-output"])
def test_never_acknowledge_changed_or_unconfirmed_data(publisher, fault):
    x = publisher
    x.fault = fault
    with pytest.raises(ValueError):
        bridge.execute()
    assert (x.output / "failed.json").read_bytes() == b'{"status":"failed"}'
    assert (x.output / "full.aegis").exists()
    after_verify = fault in {"changed-output", "extra-output"}
    assert x.drills == int(after_verify or fault in {"split", "extra", "symlink", "early"})
    assert x.verifications == int(after_verify or fault == "early")
    assert (x.output / "verified.json").exists() == after_verify
    before = (x.output / "failed.json").stat()
    if fault == "replaced":
        x.request.write_bytes(bridge._json(dict(id=KEY, started=NOW)))
    with pytest.raises((FileExistsError, ValueError)):
        bridge.execute()
    assert (x.output / "failed.json").stat() == before


def test_only_accept_exact_request_shape_and_age(exchange):
    x = exchange
    for value in (dict(id=KEY, started=NOW+1), dict(id=KEY, started=NOW-121), dict(id=KEY, started=float(NOW)),
                  dict(id=KEY, started=NOW, action="compare"), dict(id="../../bad", started=NOW)):
        x.request.write_bytes(bridge._json(value))
        with pytest.raises(ValueError):
            bridge.execute()
    x.request.write_bytes(b'{"id":"bad","id":"' + KEY.encode() + b'","started":1800000000}')
    with pytest.raises(ValueError):
        bridge.execute()
    x.request.write_bytes(bridge._json(dict(started=NOW-120, id=KEY)))
    assert bridge.Exchange().deadline == bridge.LIMIT-120
    assert not x.output.exists()


def test_guard_and_idle_avoid_commands(exchange, monkeypatch):
    x = exchange
    hooks = []
    monkeypatch.setattr(bridge, "sys", NS(flags=NS(isolated=True, dont_write_bytecode=True),
                                          executable=str(bridge.daily.RUNTIME), argv=["script"],
                                          addaudithook=hooks.append))
    monkeypatch.setattr(bridge, "resource", NS(RLIMIT_CORE=0, setrlimit=lambda *args: None))
    monkeypatch.setattr(bridge, "os", NS(umask=lambda *_: None, getuid=lambda: 1002, geteuid=lambda: 1002,
                                       path=os.path, environ={}))
    monkeypatch.setattr(bridge.daily, "BASE", Path.home() / "testudo")
    monkeypatch.setattr(envelope, "STAGE", Path.home() / "stage")
    monkeypatch.setattr(bridge, "execute", lambda: 2)
    assert bridge.main() == 2 and hooks == [bridge.portable._offline]
    bridge.os.environ["PGHOST"] = "bad"
    assert bridge.main() == 1
    bridge.os.environ.clear()
    x.request.unlink()
    assert bridge.main() == 0 and len(hooks) == 1
