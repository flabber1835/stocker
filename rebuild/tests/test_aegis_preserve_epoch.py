"""Relocated historical sources are pinned, complete and inert."""

import os
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from tools import aegis_preserve_epoch as tool


@pytest.fixture
def sources(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    v5, research, target = tmp_path / "original", tmp_path / "overlays", tmp_path / "preserved"
    data = v5 / "work" / "impact" / "input.npy"
    data.parent.mkdir(parents=True)
    research.mkdir()
    data.write_bytes(b"\x00\xff\r\n")
    code = research / "pipeline.py"
    code.write_bytes(b"raise AssertionError('do not execute')")
    (research / "account.json").write_bytes(b"private")
    files = {name: dict(bytes=path.stat().st_size, sha256=tool.epoch.digest(path), role="research")
             for name, path in (("v5/work/impact/input.npy", data), ("research/pipeline.py", code))}
    snapshot = research / tool.epoch.ARCHIVE
    with ZipFile(snapshot, "w") as package:
        package.writestr("sources.json", tool.epoch.encode(dict(
            files=files, roots={"research": "old/location"}, must_remain_absent=["v5/work/impact/bars.npy"])))
    monkeypatch.setattr(tool.epoch, "FROZEN", tool.epoch.digest(snapshot))
    monkeypatch.setattr(tool.epoch, "adapter", lambda *a: pytest.fail("ran archived material"))
    return SimpleNamespace(args=(v5, research, target), data=data, code=code, target=target, snapshot=snapshot)


def test_standalone_relocation_and_verified_inventory(sources):
    report = tool.preserve(*sources.args)
    root = sources.target
    assert report["snapshot"] == tool.epoch.FROZEN and report["sources"] == 2
    assert report["source_bytes"] == sources.data.stat().st_size + sources.code.stat().st_size
    assert (root / tool.RECEIPT).read_bytes() == tool.epoch.encode(report)
    assert not (root / "research/account.json").exists()
    assert (root / "research/pipeline.py").read_bytes() == sources.code.read_bytes()
    assert (root / "v5/work/impact/input.npy").read_bytes() == sources.data.read_bytes()
    if os.name != "nt":
        assert all(not p.stat().st_mode & 0o077 for p in root.rglob("*"))
    sources.data.write_bytes(b"lost")
    sources.snapshot.unlink()
    assert tool.verify(root) == report
    with pytest.raises(ValueError, match="new output"):
        tool.preserve(*sources.args)
    assert tool.verify(root) == report


@pytest.mark.parametrize("key", ["v5/../market", "v5//market", "research/./a", "other/secret",
                                 "v5/C:/a", "v5/CON", "research/a\\b", "/tmp/file", "v5/stream:ads"])
def test_reject_nonportable_paths(tmp_path, key):
    with pytest.raises(ValueError):
        tool._source(dict.fromkeys(tool.TAGS, tmp_path), key)


@pytest.mark.parametrize("fault", ["source", "snapshot", "override", "linked", "nested", "public"])
def test_preflight_writes_nothing(sources, fault):
    v5, research, root = sources.args
    if fault == "source":
        sources.data.write_bytes(b"xxxx")
    elif fault == "snapshot":
        sources.snapshot.write_bytes(b"not a zip")
    elif fault == "override":
        (sources.data.parent / "bars.npy").touch()
    elif fault == "nested":
        root = v5 / "new"
    elif os.name == "nt":
        pytest.skip("POSIX permissions or symlink creation required")
    elif fault == "public":
        root.parent.chmod(0o755)
    else:
        path = sources.data.with_name("different")
        sources.data.rename(path)
        sources.data.symlink_to(path)
    with pytest.raises(ValueError):
        tool.preserve(v5, research, root)
    assert not root.exists()


@pytest.mark.parametrize("fault", ["changed", "override", "extra", "missing", "marker", "link", "unsealed"])
def test_verify_requires_exact_original_bytes_and_completion(sources, fault):
    root = sources.target
    tool.preserve(*sources.args)
    data = root / "v5/work/impact/input.npy"
    if fault == "changed":
        data.write_bytes(b"xxxx")
    elif fault == "override":
        (data.parent / "bars.npy").touch()
    elif fault == "extra":
        (root / "research/extra").mkdir()
    elif fault == "missing":
        data.unlink()
    elif fault == "marker":
        (root / tool.RECEIPT).write_bytes(b"{}")
    elif fault == "unsealed":
        (root / tool.RECEIPT).unlink()
    else:
        os.link(data, root.parent / "alias")
    with pytest.raises((ValueError, FileNotFoundError)):
        tool.verify(root)


def test_copy_readback_before_completion(sources, monkeypatch):
    copy = tool._copy

    def damaged(source, target):
        copy(source, target)
        if source == sources.data:
            target.write_bytes(b"xxxx")

    monkeypatch.setattr(tool, "_copy", damaged)
    with pytest.raises(ValueError, match="source mismatch"):
        tool.preserve(*sources.args)
    assert not (sources.target / tool.RECEIPT).exists()
    with pytest.raises(ValueError, match="new output"):
        tool.preserve(*sources.args)
