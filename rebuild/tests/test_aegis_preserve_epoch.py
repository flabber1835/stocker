"""Relocated historical sources are pinned, complete and inert."""

import json
import os
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from tools import aegis_preserve_epoch as tool


@pytest.fixture
def sources(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setattr(tool.shutil, "disk_usage", lambda path: SimpleNamespace(free=11 << 30))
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

    def damaged(source, target, size):
        copy(source, target, size)
        if source == sources.data:
            target.write_bytes(b"xxxx")

    monkeypatch.setattr(tool, "_copy", damaged)
    with pytest.raises(ValueError, match="source mismatch"):
        tool.preserve(*sources.args)
    assert not (sources.target / tool.RECEIPT).exists()
    with pytest.raises(ValueError, match="new output"):
        tool.preserve(*sources.args)


@pytest.mark.parametrize("marker", ["shared", "private", "shared.pending", "private.pending", "HOLD", "verified.json"])
@pytest.mark.parametrize("nested", [False, True])
def test_refuse_archive_and_recovery_ancestors(sources, marker, nested):
    v5, research, parent = sources.args
    parent.mkdir(mode=0o700)
    folder = parent
    if nested:
        folder = parent / "first" / "second"
        folder.mkdir(parents=True, mode=0o700)
    if marker in ("shared", "private"):
        (parent / "aegis-archive.role").write_text(f"aegis-archive/1 {marker}\n")
    elif marker.endswith(".pending"):
        (parent / f"aegis-archive.role.{marker}").touch()
    else:
        (parent / marker).touch()
    target = folder / "copy"
    with pytest.raises(ValueError, match="archive or recovery"):
        tool.preserve(v5, research, target)
    assert not target.exists()


def test_refuse_active_tree(sources, monkeypatch):
    if os.name != "nt":
        from deploy import aegis_daily
        assert tool.ACTIVE == aegis_daily.BASE
    v5, research, parent = sources.args
    monkeypatch.setattr(tool, "ACTIVE", parent)
    folder = parent / "research"
    folder.mkdir(parents=True, mode=0o700)
    with pytest.raises(ValueError, match="active installation"):
        tool.preserve(v5, research, folder / "copy")
    assert not list(folder.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges")
def test_refuse_linked_parent_or_dangling_role(sources):
    v5, research, folder = sources.args
    folder.mkdir(mode=0o700)
    alias = folder.with_name("alias")
    alias.symlink_to(folder)
    with pytest.raises(ValueError, match="linked paths"):
        tool.preserve(v5, research, alias / "copy")
    assert not list(folder.iterdir())
    (folder / "aegis-archive.role").symlink_to(folder / "missing")
    with pytest.raises(ValueError, match="archive or recovery"):
        tool.preserve(v5, research, folder / "copy")
    assert not (folder / "copy").exists()


def test_recheck_before_creation(sources, monkeypatch):
    def usage(path):
        (sources.target.parent / "HOLD").touch()
        return SimpleNamespace(free=11 << 30)

    monkeypatch.setattr(tool.shutil, "disk_usage", usage)
    with pytest.raises(ValueError, match="archive or recovery"):
        tool.preserve(*sources.args)
    assert not sources.target.exists()


def test_exact_capacity_and_margin_before_first_write(sources, monkeypatch):
    payload = sources.code.stat().st_size + sources.data.stat().st_size
    snapshot = sources.snapshot.stat().st_size
    receipt = dict(format="aegis-epoch-preservation/1", snapshot=tool.epoch.FROZEN, revision=tool.epoch.REVISION,
                   sources=2, source_bytes=payload, snapshot_bytes=snapshot)
    free = (10 << 30) + payload + snapshot + len(tool.epoch.encode(receipt)) - 1
    monkeypatch.setattr(tool.shutil, "disk_usage", lambda path: SimpleNamespace(
        free=free if path == sources.target.parent else 11 << 30))
    with pytest.raises(ValueError, match="insufficient"):
        tool.preserve(*sources.args)
    assert not sources.target.exists()
    free += 1
    assert tool.preserve(*sources.args) == receipt


def test_growing_source_leaves_incomplete_evidence(sources, monkeypatch):
    copy = tool._copy

    def grow(path, target, size):
        if path == sources.data:
            path.write_bytes(path.read_bytes() + b"more")
        copy(path, target, size)

    monkeypatch.setattr(tool, "_copy", grow)
    with pytest.raises(ValueError, match="source changed"):
        tool.preserve(*sources.args)
    assert (sources.target / tool.SNAPSHOT).exists()
    assert not (sources.target / tool.RECEIPT).exists()
    with pytest.raises(ValueError, match="new output"):
        tool.preserve(*sources.args)


@pytest.fixture
def commands(sources, tmp_path, monkeypatch):
    monkeypatch.setattr(tool.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(tool, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=True, dont_write_bytecode=True)))
    v5, research, target = map(str, sources.args)
    copy = ["preserve", "--v5", v5, "--research", research, "--output", target]
    return copy, ["verify", "--archive", target]


def _failed(argv, phase, capsys):
    assert tool.main(argv) == 1
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == dict(status="failed", trading_enabled=False, phase=phase)


def test_commands_share_the_offline_lock(sources, commands, capsys):
    copy, verify = commands
    with tool.archive_lock.exclusive():
        _failed(copy, "lock", capsys)
        assert not sources.target.exists()
    assert tool.main(copy) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt == tool.verify(sources.target)
    with tool.archive_lock.exclusive():
        _failed(verify, "lock", capsys)
    assert tool.main(verify) == 0
    assert json.loads(capsys.readouterr().out) == receipt


def test_cli_failures_keep_paths_private_and_interrupted_evidence_unsealed(sources, commands, capsys, monkeypatch):
    copy, verify = commands

    def interrupt(*args):
        raise KeyboardInterrupt(str(sources.data))

    _failed(["private/path"], "arguments", capsys)
    monkeypatch.setattr(tool, "_copy", interrupt)
    _failed(copy, "preserve", capsys)
    assert sources.target.is_dir() and not (sources.target / tool.RECEIPT).exists()
    _failed(verify, "verify", capsys)
    tool.sys.flags.isolated = False
    _failed(copy, "environment", capsys)
