"""A tiny authenticated base exercises the real release pins and the full readback."""

from hashlib import sha256
from io import BytesIO
import gzip
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile

import pytest

from aegis_backup import roth_runtime as kit


ROOT = Path(__file__).resolve().parents[2]
SPIN_558 = ROOT / "rebuild/aegis_backup/pinned/558/spin.py.source"


def _tar(items, *, old=False):
    blob = BytesIO()
    with tarfile.open(fileobj=blob, mode="w", format=tarfile.GNU_FORMAT) as out:
        for name, mode, data in items:
            member = tarfile.TarInfo(name)
            member.mode = mode
            if old:
                member.mtime, member.uid, member.gid = 8999, 20, 30
            if data is None:
                member.type = tarfile.DIRTYPE
            elif isinstance(data, str):
                member.type, member.linkname = tarfile.SYMTYPE, data
            else:
                member.size = len(data)
            out.addfile(member, BytesIO(data) if member.isfile() else None)
    return blob.getvalue()


def _base(tmp_path, monkeypatch, rows):
    base = tmp_path / "kit.tar.gz"
    original = gzip.compress(_tar(rows, old=True), mtime=0)
    base.write_bytes(original)
    monkeypatch.setattr(kit.image, "KIT", sha256(original).hexdigest())
    return base


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    rows = [("REVISION", 0o644, b"original\n"), ("runtime", 0o755, None),
            ("runtime/python3", 0o755, b"interpreter"), ("runtime/python", 0o777, "python3"),
            (kit.JOURNAL, 0o664, b"prior journal"), ("rebuild/requirements.txt", 0o644, b"locked")]
    base = _base(tmp_path, monkeypatch, rows)
    rows[-2] = (kit.JOURNAL, 0o664, (ROOT / kit.JOURNAL_SOURCE).read_bytes())
    note = ("Aegis Max Roth offline recovery candidate 5.58\n"
            f"Base SHA256 {kit.image.KIT}\nJournal, reviewed policy, rate and spin rules from {kit.SOURCE}\n")
    expected = _tar(rows + [
        (kit.POLICY, 0o644, (ROOT / kit.POLICY).read_bytes()), ("rebuild/aegis_capture", 0o755, None),
        (kit.RULE, 0o644, (ROOT / kit.RULE).read_bytes()), (kit.SPIN, 0o644, SPIN_558.read_bytes()),
        ("ROTH-RECOVERY.txt", 0o644, note.encode("ascii"))])
    monkeypatch.setattr(kit, "TAR_SHA256", sha256(expected).hexdigest())
    return base, tmp_path / "candidate.tar.gz", expected


def test_independent_candidate_inventory(candidate, tmp_path):
    base, target, expected = candidate
    assert set(kit.PINS) == {kit.JOURNAL, kit.POLICY, kit.RULE, "rebuild/aegis_capture/spin.py"}
    before = base.read_bytes()
    first = kit.build(base, target)
    raw = target.read_bytes()
    assert base.read_bytes() == before and gzip.decompress(raw) == expected
    assert first == dict(source=kit.SOURCE, base=sha256(before).hexdigest(), tar_sha256=sha256(expected).hexdigest(),
                         sha256=sha256(raw).hexdigest(), bytes=len(raw), trading_enabled=False)
    if os.name == "posix":
        assert not stat.S_IMODE(target.stat().st_mode) & 0o077
    second = tmp_path / "other.tar.gz"
    assert kit.build(base, second) == first and second.read_bytes() == raw
    for existing in base, target:
        with pytest.raises(ValueError):
            kit.build(base, existing)
    assert base.read_bytes() == before and target.read_bytes() == raw


def test_frozen_spin_is_required_and_authenticated(candidate, tmp_path, monkeypatch):
    base, target, _ = candidate
    source = tmp_path / "spin.py.source"
    monkeypatch.setattr(kit, "SPIN_SOURCE", str(source))
    with pytest.raises(FileNotFoundError):
        kit.build(base, target)
    source.write_bytes(SPIN_558.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        kit._sources()
    assert not target.exists()


@pytest.mark.parametrize("fault", ["base", "journal", "policy", "rule", "spin", "release", "storage"])
def test_untrusted_kit_cannot_qualify(candidate, monkeypatch, fault):
    base, target, _ = candidate
    if fault == "base":
        # A valid gzip member with the same content still fails the base pin.
        base.write_bytes(base.read_bytes() + gzip.compress(b""))
    elif fault == "release":
        monkeypatch.setattr(kit, "TAR_SHA256", "f" * 64)
    elif fault == "storage":
        read = kit.image._read

        def damage(path, *args):
            if path == target:
                path.write_bytes(b"damaged")
            return read(path, *args)

        monkeypatch.setattr(kit.image, "_read", damage)
    else:
        name = dict(journal=kit.JOURNAL, policy=kit.POLICY, rule=kit.RULE, spin=kit.SPIN)[fault]
        monkeypatch.setitem(kit.PINS, name, "0" * 64)
    with pytest.raises(ValueError):
        kit.build(base, target)
    assert target.exists() == (fault == "storage")


@pytest.mark.parametrize("fault", ["absent", "duplicate", "collision", "spin_collision", "link"])
def test_malformed_kit_is_rejected_before_tar_digest(tmp_path, monkeypatch, fault):
    journal = (kit.JOURNAL, 0o664, b"prior")
    rows = {"absent": [], "duplicate": [journal, journal], "collision": [journal, (kit.RULE, 0o600, b"old")],
            "spin_collision": [journal, (kit.SPIN, 0o644, b"old")],
            "link": [(kit.JOURNAL, 0o777, "other")]}[fault]
    base = _base(tmp_path, monkeypatch, rows)
    with tarfile.open(fileobj=BytesIO(), mode="w") as out, pytest.raises(ValueError):
        kit._compose(base.read_bytes(), out, kit._sources())


def test_packaged_rule_loads_without_checkout(candidate, tmp_path):
    base, target, _ = candidate
    kit.build(base, target)
    stage = tmp_path / "standalone"
    # Stand in for the original batch package and its import-time cash policy.
    # The four reviewed files must come from the emitted archive alone.
    src = ROOT / "rebuild/stocker_batch"
    (stage / "stocker_batch").mkdir(parents=True)
    for path in (*src.glob("*.py"), src / "aegis_history.json"):
        if path.relative_to(ROOT).as_posix() not in kit.PINS:
            (stage / "stocker_batch" / path.name).write_bytes(path.read_bytes())
    (stage / "aegis_capture").mkdir()
    with tarfile.open(target, "r:gz") as archive:
        for name in kit.PINS:
            with (stage / Path(name).relative_to("rebuild")).open("xb") as out:
                out.write(archive.extractfile(name).read())
    script = """
from datetime import date
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from stocker_batch import aegis_journal, aegis_reviewed
assert aegis_reviewed.CLOSES == () and aegis_journal.aegis_reviewed is aegis_reviewed
day = date(2026, 12, 31)
assert aegis_reviewed.lookup(day) is None
rule = aegis_reviewed._rule()
assert rule.__module__ == 'aegis_capture.rate_rule'
record = aegis_reviewed.SpinClose(day=day, match='R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000',
                                  previous='1'*64, receipt='2'*64, observation='3'*64,
                                  supplement='4'*64, reviews='5'*64, lineage='6'*64)
aegis_reviewed.CLOSES = (record,)
assert aegis_reviewed.lookup(day) == record
assert aegis_reviewed._spin_rule().__module__ == 'aegis_capture.spin'
assert {name for name in sys.modules if name.startswith('aegis_capture.')} == {
    'aegis_capture.rate_rule', 'aegis_capture.spin'}
for module in (aegis_reviewed, aegis_journal, sys.modules[rule.__module__], sys.modules['aegis_capture.spin']):
    assert Path(module.__file__).resolve().is_relative_to(Path.cwd())
"""
    command = [sys.executable, "-IB", "-c", script]
    subprocess.run(command, cwd=stage, check=True, timeout=60)
    for name in (kit.RULE, kit.SPIN):
        member = stage / Path(name).relative_to("rebuild")
        missing = member.rename(tmp_path / "missing")
        try:
            failed = subprocess.run(command, cwd=stage, capture_output=True, timeout=60)
            error = f"ModuleNotFoundError: No module named 'aegis_capture.{member.stem}'"
            assert failed.returncode != 0 and error.encode() in failed.stderr
        finally:
            missing.rename(member)
