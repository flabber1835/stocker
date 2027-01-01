"""Exercise the fixed host command without access to a Dell or any private data."""
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from pathlib import Path
from types import SimpleNamespace as NS
from zipfile import ZipFile

import pytest

from tools import roth_lab as runner


FLAGS = "R565|23|00100000011000000001000000000000"


def _archive(path, name="rebuild/aegis_capture/lab.py"):
    with ZipFile(path, "x") as z:
        z.writestr(name, b"# dummy")
    return path, sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", ["rebuild/aegis_capture/../../other.py", "/root/a.py", "keys.json",
                                  "rebuild/aegis_backup/settings.json", "rebuild/deploy/not_code.pyc"])
def test_code_archive_has_only_selected_sources(tmp_path, name):
    archive, pin = _archive(tmp_path / "stub.zip", name)
    with pytest.raises(ValueError):
        runner.sources(archive, pin, tmp_path / "src")
    assert not (tmp_path / "src").exists()


def test_code_digest_is_mandatory(tmp_path):
    archive, _ = _archive(tmp_path / "stub.zip")
    with pytest.raises(ValueError):
        runner.sources(archive, "0" * 64, tmp_path / "src")


@pytest.fixture
def simulate(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "os", NS(getuid=lambda: 1002, geteuid=lambda: 1002, getgid=lambda: 1003,
                                         getegid=lambda: 1003, umask=lambda _: None))
    monkeypatch.setattr(runner, "sys", NS(flags=NS(isolated=1, dont_write_bytecode=1),
                                         stderr=TextIOWrapper(BytesIO()), stdout=TextIOWrapper(BytesIO())))
    monkeypatch.setattr(runner, "shutil", NS(disk_usage=lambda _: NS(free=32 << 30)))
    monkeypatch.setattr(runner, "EXPORT", tmp_path / "market")
    runner.EXPORT.mkdir()
    return (*_archive(tmp_path / "code.zip"), "a" * 64, FLAGS)


def test_preflight_failure_does_not_mount_export(simulate, monkeypatch):
    calls = []

    def failed(argv, **kw):
        calls.append(argv)
        return NS(returncode=1, stdout=b"P566.ISOLATED\n")

    monkeypatch.setattr(runner.subprocess, "run", failed)
    with pytest.raises(ValueError):
        runner.run(*simulate)
    assert len(calls) == 1 and str(runner.EXPORT) not in calls[0]


@pytest.mark.parametrize("mode", ["matching", "different", "partial", "extra", "malformed"])
def test_isolation_and_exact_postflight(simulate, monkeypatch, mode):
    calls = []

    def complete(argv, **kw):
        calls.append(argv)
        assert "--unshare-all" in argv and "--clearenv" in argv and "--cap-drop" in argv
        assert argv.count("--bind") == 1 and argv[argv.index("--bind") + 2] == "/var/tmp"
        assert kw["stdin"] == runner.subprocess.DEVNULL and kw["close_fds"]
        assert kw["env"] == {"PATH": "/usr/bin:/bin"}
        i = argv.index("/market")
        assert argv[i-2] == "--ro-bind" and "/mnt/c" not in argv
        if len(calls) == 1:
            assert Path(argv[i-1]).name == "empty"
            return NS(returncode=0, stdout=b"P566.ISOLATED\n")
        assert argv[i-1] == str(runner.EXPORT)
        out = FLAGS.encode()
        err = b"P566.10\nP566.12\nP566.13\nP566.14\nP566.15\n"
        if mode == "different":
            out = out[:-1] + b"1"
        elif mode == "partial":
            err = err[:8]
        elif mode == "extra":
            err += b"untrusted"
        return NS(returncode=0, stdout=out, stderr=err)

    monkeypatch.setattr(runner.subprocess, "run", complete)
    if mode == "matching":
        assert runner.run(*simulate) == 0
        assert runner.sys.stdout.buffer.getvalue() == FLAGS.encode() + b"\n"
    else:
        args = (*simulate[:-1], FLAGS.replace("23", "22")) if mode == "malformed" else simulate
        with pytest.raises(ValueError):
            runner.run(*args)
        assert runner.sys.stdout.buffer.getvalue() == b""
    assert len(calls) == (0 if mode == "malformed" else 2)
