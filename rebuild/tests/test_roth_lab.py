"""Disposable market-only export fixtures. No privileged job or service files."""

from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_backup import archive, archive_commit, archive_days, envelope, recovery
from aegis_capture import lab
from aegis_roth import guest
from stocker_batch import aegis_journal as log, aegis_reviewed
from stocker_batch.postgres import canonical_json
from test_aegis_roth_guest import guest_home
from test_roth_advance import _frame
import test_roth_spin as spin_case
import test_roth_spin_restore as cold


EXPECTED = spin_case.INVENTORY


def test_lab_rejects_nonisolated_or_writable_inputs(monkeypatch):
    runtime = NS(flags=NS(isolated=1, dont_write_bytecode=1))
    environment = NS(getuid=lambda: 1000, geteuid=lambda: 1000, getgid=lambda: 1001, getegid=lambda: 1001,
                     ST_RDONLY=1, statvfs=lambda _: NS(f_flag=1), path=NS(lexists=lambda _: False))
    files = {"/proc/net/dev": "header\nheader\n lo: 0\n", "/proc/self/mountinfo": "1 2 3 / /market ro\n"}
    monkeypatch.setattr(lab, "sys", runtime)
    monkeypatch.setattr(lab, "os", environment)
    monkeypatch.setattr(lab, "Path", lambda name: NS(read_text=lambda: files[name]))
    lab._isolation()
    for filename, extra in (("/proc/net/dev", "eth0: 0\n"), ("/proc/self/mountinfo", "2 3 4 / /mnt/c ro\n"),
                            ("/proc/self/mountinfo", "2 3 4 / /market/shared rw\n")):
        with monkeypatch.context() as patch:
            patch.setitem(files, filename, files[filename] + extra)
            with pytest.raises(ValueError):
                lab._isolation()
    for obj, field, value in ((environment, "statvfs", lambda _: NS(f_flag=0)), (environment, "getuid", lambda: 0),
                              (environment.path, "lexists", lambda _: True), (runtime.flags, "isolated", 0)):
        with monkeypatch.context() as patch:
            patch.setattr(obj, field, value)
            with pytest.raises(ValueError):
                lab._isolation()


def test_cli_discards_diagnostic_output_and_activates_offline_hook():
    # File descriptor redirection and the audit hook are deliberately process-wide.
    code = """
import os, sys
sys.path.insert(0, sys.argv[1])
from aegis_capture import lab
def isolation():
    os.write(1, b'private output')
    os.write(2, b'private error')
    sys.audit('socket.connect')
    raise SystemExit(99)
lab._isolation = isolation
raise SystemExit(lab.main([]))
"""
    child = subprocess.run([sys.executable, "-IB", "-c", code, str(Path(lab.__file__).resolve().parents[1])],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=45, check=False)
    assert (child.returncode, child.stdout, child.stderr) == (1, b"C566.10", b"P566.10\n")


def _compact(row):
    return json.dumps(row, separators=(",", ":")).encode("ascii")


def _decode(path):
    return json.loads(path.read_bytes())


def _seal(source):
    body = _compact(dict(version=1, current=log.digest((source / "current.json").read_bytes()),
                         receipt=log.digest((source / "review.json").read_bytes()),
                         wire=log.digest((source / "review.bin").read_bytes())))
    (source / "lab.json").write_bytes(body)
    return log.digest(body)


def _export(source, shared, pins, frame):
    source.mkdir()
    shutil.copytree(shared, source / "shared")
    receipt = archive_commit.select(shared, pins["shared_sha256"], pins["lineage"])
    objects = [dict(name=p.name, size=p.stat().st_size, sha=log.digest(p.read_bytes()))
               for p in sorted(shared.iterdir())]
    current = dict(result=guest.describe(receipt), objects=objects, source="seed", previous=None)
    (source / "current.json").write_bytes(_compact(current))
    result = dict(digest=envelope.frame_digest(frame), captured=str(lab.DAY), report=lab.REPORT)
    stream = BytesIO()
    guest.send(stream, result, frame, guest.DAY)
    wire = stream.getvalue()
    (source / "review.bin").write_bytes(wire)
    selected = dict(close=pins["close"], lineage=pins["lineage"], shared_sha256=pins["shared_sha256"])
    saved = dict(sha256=log.digest(wire), claim="d"*32, report=lab.REPORT, held=True, trading=False,
                 admitted=False, selected=selected, captured=str(lab.DAY), digest=result["digest"])
    (source / "review.json").write_bytes(_compact(saved))
    return _seal(source)


def _context(meta):
    return canonical_json(dict(schema="aegis-context/5", session=str(lab.DAY), observation=meta["digest"],
                               receipt=meta["receipt_sha256"]))


@pytest.fixture
def export(tmp_path, guest_home, monkeypatch):
    frame = _frame(tmp_path / "frame", lab.DAY)
    (frame / "context.json").write_bytes(_context(_decode(frame / "day.json")))
    source = tmp_path / "export"
    pin = _export(source, guest_home.shared, guest_home.pins, frame)
    monkeypatch.setattr(archive_days, "_check", lambda *args: None)
    return source, pin, guest_home


def test_verifier_builds_exact_private_inputs_only(export):
    source, pin, original = export
    with recovery._scratch() as work:
        pins, digest, result = lab.verify(source, pin, work)
        assert pins == original.pins and result == guest.describe(original.receipt)
        assert digest == envelope.frame_digest(work / "day")
        assert {p.name for p in work.iterdir()} == {"HOLD", "shared", "day"}
        for name in "day", "shared":
            envelope._private(work / name)
            for path in (work / name).iterdir():
                envelope._regular(path, guest.LIMIT)
                if name == "shared":
                    assert path.read_bytes() == (source / "shared" / path.name).read_bytes()
                    assert not path.samefile(source / "shared" / path.name)
    assert not work.exists()


@pytest.mark.parametrize("fault", [
    "pin", "hash", "version", "order", "account", "spare", "link", "hardlink", "object", "oversize", "path",
    "repeated", "target", "enabled", "wrong-date", "shape", "mixed", "held", "boolean", "report",
    "tail", "label", "cut", "header", "native", "frame", "supplement",
])
def test_mixed_or_nonmarket_export_never_reaches_restore(export, monkeypatch, fault):
    source, pin, _ = export
    files = source / "shared"
    obj = next(files.glob("*.aegis"))
    current, receipt = map(_decode, (source / "current.json", source / "review.json"))
    wire = (source / "review.bin").read_bytes()
    if fault == "pin":
        pin = "c" * 64
    elif fault == "hash":
        (source / "review.bin").write_bytes(wire + b"x")
    elif fault == "account":
        (source / "account.json").write_bytes(b"{}")
    elif fault == "spare":
        (files / ("f"*64 + ".aegis")).write_bytes(b"unexpected")
    elif fault == "link":
        obj.unlink()
        obj.symlink_to(export[2].shared / obj.name)
    elif fault == "hardlink":
        os.link(obj, source.parent / "alias")
    elif fault == "object":
        obj.write_bytes(b"x" * obj.stat().st_size)
    elif fault in ("version", "order"):
        manifest = _decode(source / "lab.json")
        if fault == "order":
            manifest = dict(reversed(list(manifest.items())))
        else:
            manifest["version"] = True
        (source / "lab.json").write_bytes(_compact(manifest))
        pin = log.digest(_compact(manifest))
    else:
        if fault == "oversize":
            current["objects"][0]["size"] = guest.LIMIT + 1
        elif fault == "path":
            current["objects"][0]["name"] = "../review.bin"
        elif fault == "repeated":
            current["objects"].append(current["objects"][0])
        elif fault == "target":
            current["result"]["target"] = 0.5
        elif fault == "enabled":
            current["result"]["trading_enabled"] = True
        elif fault == "wrong-date":
            current["result"]["next"] = "2027-01-04"
        elif fault == "shape":
            receipt["extra"] = False
        elif fault == "mixed":
            receipt["selected"]["lineage"] = "e" * 64
        elif fault == "held":
            receipt["held"] = False
        elif fault == "boolean":
            receipt["trading"] = 0
        elif fault == "report":
            receipt["report"] = "Q533.CLEAR.OK"
        else:
            if fault == "supplement":
                frame = source.parent / "frame"
                (frame / "context.json").write_bytes(b'{"schema":"aegis-context/5"}')
                receipt["digest"] = envelope.frame_digest(frame)
                out = BytesIO()
                guest.send(out, dict(digest=receipt["digest"], captured=str(lab.DAY), report=lab.REPORT), frame, guest.DAY)
                wire = out.getvalue()
            else:
                wire = {"tail": wire+b"x", "label": wire.replace(b"day.json", b"bad.json"),
                        "cut": wire[:-1], "header": wire.replace(b"Q533", b"Q534"),
                        "native": wire[:-1]+bytes([wire[-1] ^ 1]), "frame": b"\xff"*4+wire[4:]}[fault]
            receipt["sha256"] = log.digest(wire)
            (source / "review.bin").write_bytes(wire)
        (source / "current.json").write_bytes(_compact(current))
        (source / "review.json").write_bytes(_compact(receipt))
        pin = _seal(source)
    monkeypatch.setattr(archive, "restore", lambda *a, **k: pytest.fail("premature restore"))
    assert lab.diagnose(source, pin, EXPECTED, lambda _: None) == b"C566.12"


@pytest.mark.parametrize("fault,stage", [
    ("mismatch", 14), ("restore", 13), ("exception", 14), ("cleanup", 15),
    ("missing", 11), ("bad-number", 11), ("wrong-size", 11),
])
def test_no_proof_or_trace_survives_failed_restore_or_comparison(export, monkeypatch, capsys, fault, stage):
    source, pin, original = export
    outcomes, stages = [], []

    def restore(shared, key, lineage):
        assert shared != original.shared and key == original.pins["shared_sha256"] and lineage == original.pins["lineage"]
        outcomes.append(shared.parent)
        return dict(original.receipt, voters=59) if fault == "restore" else original.receipt

    def inventory(shared, pins, frame, work, digest, *, expected):
        assert expected == spin_case.HELD and pins == original.pins and work == outcomes[0]
        if fault == "exception":
            raise ValueError("private exception")
        if fault == "cleanup":
            (work / "HOLD").write_bytes(b"x")
        return EXPECTED

    monkeypatch.setattr(archive, "restore", restore)
    monkeypatch.setattr(lab.replay, "identity_inventory", inventory)
    request = {"missing": b"R565|21|"+b"0"*32, "bad-number": EXPECTED.replace(b"27", b"28"),
               "wrong-size": EXPECTED+b"\n", "mismatch": EXPECTED[:-1]+b"1"}.get(fault, EXPECTED)
    assert lab.diagnose(source, pin, request, stages.append) == f"C566.{stage}".encode()
    assert stages == list(range(12, stage+1)) and not any(p.exists() for p in outcomes)
    assert capsys.readouterr() == ("", "")


def test_lab_reproduces_identity_refusal_after_detached_seed_restore(tmp_path, monkeypatch):
    if not (cold.recovery.TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    tmp_path.chmod(0o700)
    real = cold.sample._obs

    def observe(day, *args, **kwargs):
        record = real(day, *args, **kwargs)
        if day == lab.DAY:
            composite = record.catalog.entries[UUID(spin_case.KEY)].decision.composite
            spin_case._listing(record, "FLEXV", composite=composite)
        return record

    monkeypatch.setattr(cold.sample, "_obs", observe)
    _, shared, pins, frames = cold._inputs(tmp_path, monkeypatch, duplicate=True)
    frame = frames[lab.DAY]
    # The SQL fixture substitutes synthetic observations and supplements.
    # Bind its December 31 supplement to the same fields as the host wire.
    context = _context(_decode(frame / "day.json"))
    (frame / "context.json").write_bytes(context)
    checked = archive_days._check

    def synthetic(day, receipt, digest, packed, supplement):
        if day == lab.DAY:
            assert supplement == context
            supplement = cold.recovery.CONTEXT
        checked(day, receipt, digest, packed, supplement)

    monkeypatch.setattr(archive_days, "_check", synthetic)
    source = tmp_path / "export"
    pin = _export(source, shared, pins, frame)
    before = {p: log.digest(p.read_bytes()) for p in source.rglob("*") if p.is_file()}
    stages = []
    assert lab.diagnose(source, pin, EXPECTED, stages.append) == EXPECTED
    assert stages == [12, 13, 14, 15] and aegis_reviewed.CLOSES == ()
    assert before == {p: log.digest(p.read_bytes()) for p in source.rglob("*") if p.is_file()}
