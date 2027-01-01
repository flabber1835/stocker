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
    rows[-2] = (kit.JOURNAL, 0o664, (ROOT / kit.JOURNAL).read_bytes())
    note = ("Aegis Max Roth offline recovery candidate 5.50\n"
            f"Base SHA256 {kit.image.KIT}\nJournal, reviewed policy and rate rule from {kit.SOURCE}\n")
    expected = _tar(rows + [
        (kit.POLICY, 0o644, (ROOT / kit.POLICY).read_bytes()), ("rebuild/aegis_capture", 0o755, None),
        (kit.RULE, 0o644, (ROOT / kit.RULE).read_bytes()), ("ROTH-RECOVERY.txt", 0o644, note.encode("ascii"))])
    monkeypatch.setattr(kit, "TAR_SHA256", sha256(expected).hexdigest())
    return base, tmp_path / "candidate.tar.gz", expected


def test_independent_candidate_inventory(candidate, tmp_path):
    base, target, expected = candidate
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


@pytest.mark.parametrize("fault", ["base", "journal", "policy", "rule", "release", "storage"])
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
        name = dict(journal=kit.JOURNAL, policy=kit.POLICY, rule=kit.RULE)[fault]
        monkeypatch.setitem(kit.PINS, name, "0" * 64)
    with pytest.raises(ValueError):
        kit.build(base, target)
    assert target.exists() == (fault == "storage")


@pytest.mark.parametrize("fault", ["absent", "duplicate", "collision", "link"])
def test_malformed_kit_is_rejected_before_tar_digest(tmp_path, monkeypatch, fault):
    journal = (kit.JOURNAL, 0o664, b"prior")
    rows = {"absent": [], "duplicate": [journal, journal], "collision": [journal, (kit.RULE, 0o600, b"old")],
            "link": [(kit.JOURNAL, 0o777, "other")]}[fault]
    base = _base(tmp_path, monkeypatch, rows)
    with tarfile.open(fileobj=BytesIO(), mode="w") as out, pytest.raises(ValueError):
        kit._compose(base.read_bytes(), out, kit._sources())


def test_packaged_rule_loads_without_checkout(candidate, tmp_path):
    base, target, _ = candidate
    kit.build(base, target)
    stage = tmp_path / "standalone"
    # Stand in for unchanged shared dependencies from the original runtime.
    # The three reviewed files must come from the emitted archive alone.
    for package in ("stocker_batch", "deploy"):
        src = ROOT / "rebuild" / package
        (stage / package).mkdir(parents=True)
        for pattern in ("*.py", "*.json"):
            for path in src.glob(pattern):
                if path.relative_to(ROOT).as_posix() not in kit.PINS:
                    (stage / package / path.name).write_bytes(path.read_bytes())
    (stage / "aegis_capture").mkdir()
    with tarfile.open(target, "r:gz") as archive:
        for name in kit.PINS:
            with (stage / Path(name).relative_to("rebuild")).open("xb") as out:
                out.write(archive.extractfile(name).read())
    script = """
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from stocker_batch import aegis_journal, aegis_reviewed
assert aegis_reviewed.CLOSES == () and aegis_journal.aegis_reviewed is aegis_reviewed
rule = aegis_reviewed._rule()
assert rule.__module__ == 'aegis_capture.rate_rule'
for module in (aegis_reviewed, aegis_journal, sys.modules[rule.__module__]):
    assert Path(module.__file__).resolve().is_relative_to(Path.cwd())
"""
    command = [sys.executable, "-IB", "-c", script]
    subprocess.run(command, cwd=stage, check=True, timeout=60)
    (stage / "aegis_capture/rate_rule.py").rename(stage / "missing")
    failed = subprocess.run(command, cwd=stage, capture_output=True, timeout=60)
    assert failed.returncode != 0 and b"aegis_capture.rate_rule" in failed.stderr
