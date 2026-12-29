"""Code-only cold release packaging with synthetic in-memory Git archives."""

from hashlib import sha256
import io
import tarfile
import zipfile

import pytest

from deploy import release_digest
from tools import aegis_cold_release as release


def _tar(rows, *, link=None):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as source:
        for key, contents in rows:
            item = tarfile.TarInfo(key)
            if key == link:
                item.type = tarfile.SYMTYPE
                item.linkname = "settings.env"
            item.size = len(contents)
            source.addfile(item, io.BytesIO(contents))
    return raw.getvalue()


@pytest.fixture
def sources(tmp_path, monkeypatch):
    daily = dict.fromkeys(release.ROOTS, b"")
    daily["rebuild/deploy/aegis_daily.py"] = b"from deploy import utility\nimport stocker_batch.clock\n"
    daily["rebuild/deploy/utility.py"] = b"from . import hook\n"
    daily["rebuild/deploy/hook.py"] = b"from . import utility\nraise RuntimeError('never import')\n"
    daily["rebuild/stocker_batch/clock.py"] = b"from .timing import now\n"
    daily["rebuild/stocker_batch/timing.py"] = b"def now(): return 1\n"
    daily[release.HISTORY] = b'{"cash_reviews":[]}'
    paper = daily | {"rebuild/deploy/aegis_paper_host.py": b"import sys\n",
                     "rebuild/stocker_batch/aegis_successions.json": b"[]"}
    role = {"daily": daily, "paper": paper}
    for name, members in role.items():
        revision, _ = release.RELEASES[name]
        monkeypatch.setitem(release.RELEASES, name, (revision, release._application(members)))
    files = paper | {"rebuild/deploy/settings.env": b"private", "rebuild/deploy/seed.json.gz": b"state"}
    repo = tmp_path / "source with spaces"

    def archive(command, *, env):
        assert command[:6] == ["git", "--no-replace-objects", "-C", str(repo), "archive", "--format=tar"]
        assert command[6] in {rev for rev, _ in release.RELEASES.values()}
        assert tuple(command[7:]) == release.FOLDERS
        assert env["GIT_NO_LAZY_FETCH"] == "1" and env["GIT_OPTIONAL_LOCKS"] == "0"
        return _tar(files.items())

    monkeypatch.setattr(release.subprocess, "check_output", archive)
    return repo, role, files


def test_exact_code_only_packages_and_private_install_digest(sources, tmp_path):
    repo, role, _ = sources
    output = tmp_path / "releases"
    report = release.build(repo, output)
    assert report == release.build(repo, tmp_path / "repeat")
    assert {p.name for p in output.iterdir()} == {"daily.zip", "paper.zip"}
    for name, expected in role.items():
        revision, pin = release.RELEASES[name]
        raw = (output / f"{name}.zip").read_bytes()
        assert report[name] == dict(revision=revision, app=pin, archive=sha256(raw).hexdigest(), bytes=len(raw))
        root = tmp_path / name
        with zipfile.ZipFile(io.BytesIO(raw)) as pack:
            assert pack.namelist() == sorted(expected.keys() | {"REVISION", "APP_SHA256"})
            assert pack.read("REVISION") == (revision + "\n").encode()
            assert pack.read("APP_SHA256") == (pin + "\n").encode()
            for key, content in expected.items():
                file = root / key
                file.parent.mkdir(parents=True, exist_ok=True)
                file.parent.chmod(0o700)
                file.write_bytes(pack.read(key))
                file.chmod(0o600)
                assert file.read_bytes() == content
        (root / "rebuild").chmod(0o700)
        assert release_digest.application(root) == pin
    with pytest.raises(FileExistsError):
        release.build(repo, output)


@pytest.mark.parametrize("module", ["aegis_daily.py", "aegis_paper_host.py"])
def test_no_publication_if_either_application_differs(sources, tmp_path, module):
    repo, _, files = sources
    files["rebuild/deploy/" + module] += b"# changed\n"
    with pytest.raises(ValueError, match="Unverified"):
        release.build(repo, tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("key", ["rebuild/deploy/../escape.py", "rebuild/deploy/nested/test.py",
                                 "rebuild/deploy/link.py", "rebuild/stocker_batch/duplicate.py"])
def test_only_unique_flat_regular_modules(monkeypatch, tmp_path, key):
    rows = [(key, b"")] * (2 if key.endswith("duplicate.py") else 1)
    archive = _tar(rows, link="rebuild/deploy/link.py")
    monkeypatch.setattr(release.subprocess, "check_output", lambda *args, **kwargs: archive)
    with pytest.raises(ValueError, match="Invalid source"):
        release.build(tmp_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_missing_entry_point_or_non_python_injection():
    with pytest.raises(ValueError, match="Incomplete"):
        release._daily({})
    with pytest.raises(ValueError, match="Python sources"):
        release._application({"rebuild/deploy/seed.json.gz": b"not code"})
