"""Scratch review tests use only disposable private directories."""

import fcntl
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import rc1_backup, recovery, staged_work as jobs


@pytest.fixture
def stage(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    name = ".pending-abcd1234"
    folder = state / "backups"
    folder.mkdir(mode=0o700)
    work = folder / name
    work.mkdir(mode=0o700)
    assert not jobs.register(state, work, "backup")
    policy = state / "scratch-review"
    policy.write_bytes(b"review-v1\n")
    policy.chmod(0o600)
    assert jobs.register(state, work, "backup")
    database = work / "database"
    database.mkdir(mode=0o700)
    export = database / min(jobs.EXPORTS)
    export.write_bytes(jobs.MAGIC + b"test")
    export.chmod(0o600)
    monkeypatch.setattr(jobs, "time", Mock(time=Mock(return_value=export.stat().st_ctime + 90000)))
    monkeypatch.setattr(recovery.shadow_host, "inspect", lambda *_: ({}, "test"))
    return state, work, export


def command(state, work, *args):
    return recovery.main(["review-stage", "test", str(state), "test", work.name, *args])


def test_preview_then_explicit_cleanup(stage, capsys):
    state, work, export = stage
    assert command(state, work) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["files"] == 1 and preview["bytes"] == export.stat().st_size
    assert not preview["removed"]
    digest = preview["sha256"]
    with rc1_backup._exclusive(state):
        assert command(state, work, "--remove-confirmed", digest) == 1
    with export.open("rb") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        assert command(state, work, "--remove-confirmed", digest) == 1
    assert export.exists()
    assert command(state, work, "--remove-confirmed", digest) == 0
    assert not work.exists() and work.parent.exists()


@pytest.mark.parametrize("case", ["new", "extra", "mode", "hardlink", "symlink", "manifest", "cluster",
                                  "export", "confirm", "pin", "tag", "drill", "mount", "renamed"])
def test_uncertain_and_unrelated_material_is_preserved(stage, case, monkeypatch):
    state, work, export = stage
    token = jobs.review(work.parent, work.name, None)["sha256"]
    if case == "new":
        jobs.time.time.return_value = export.stat().st_ctime + 86399
    elif case == "extra":
        (export.parent / "other.bin").write_bytes(b"other")
    elif case == "mode":
        export.chmod(0o644)
    elif case == "hardlink":
        (state / "other").hardlink_to(export)
    elif case == "symlink":
        other = export.rename(state / "other")
        export.symlink_to(other)
    elif case == "manifest":
        (work / "manifest.json").touch()
    elif case == "cluster":
        (work / "data").mkdir()
        (work / "data/postmaster.pid").touch()
    elif case == "export":
        export.write_bytes(jobs.MAGIC + b"new size")
    elif case == "confirm":
        token = "0" * 64
    elif case == "pin":
        (state / "scratch-review").unlink()
    elif case == "tag":
        os.removexattr(work, jobs.TAG)
    elif case == "drill":
        os.setxattr(work, jobs.TAG, jobs._identity(state, work, "drill"))
    elif case == "mount":
        monkeypatch.setattr(jobs, "_mount", Mock(side_effect=["root", "root", "mount"]))
    else:
        work = work.rename(work.parent / ".pending-00000000")
        export = work / "database" / export.name
    assert command(state, work, "--remove-confirmed", token) == 1
    assert export.exists()


def test_registers_new_staging_and_drill_only(stage, monkeypatch):
    state, work, export = stage
    def prepare(pg, root, rev, due, staging, dsn):
        assert os.getxattr(staging, jobs.TAG) == jobs._identity(state, staging, "backup")
        raise InterruptedError

    def restore(pg, source, rev, expected, dest):
        assert os.getxattr(dest.parent, jobs.TAG) == jobs._identity(state, dest.parent, "drill")
        raise InterruptedError

    monkeypatch.setattr(rc1_backup, "_prepare", prepare)
    monkeypatch.setattr(rc1_backup, "_restore", restore)
    with pytest.raises(InterruptedError):
        rc1_backup.backup(Path("/unused"), state, "", None)
    with pytest.raises(InterruptedError):
        rc1_backup._drill(Path("/unused"), work, "", "", state.parent)
    assert export.exists()
