from pathlib import Path
import re
import shutil

import pytest

from deploy import release_digest


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "bundle"
    (root / "runtime/pg16/bin").mkdir(parents=True)
    (root / ".venv/bin").mkdir(parents=True)
    (root / "rebuild").mkdir()
    (root / "REVISION").write_text("b" * 40)
    (root / "rebuild/code.py").write_text("print(1)")
    (root / ".venv/library.py").write_text("original")
    for name in ("runtime/python", "runtime/pg16/bin/postgres", "runtime/pg16/bin/pg_ctl",
                 "runtime/pg16/bin/pg_controldata", "runtime/pg16/bin/psql", "runtime/pg16/bin/initdb"):
        (root / name).write_bytes(b"binary")
        (root / name).chmod(0o700)
    (root / ".venv/bin/python").symlink_to("../../runtime/python")
    return root


@pytest.mark.parametrize("tool", ["pg_ctl", "pg_controldata", "initdb", "psql"])
def test_incomplete_runtime_cannot_be_recorded(release, tool):
    (release / "runtime/pg16/bin" / tool).unlink()
    assert release_digest.main(["record", str(release), "b" * 40]) == 1


@pytest.mark.parametrize("part", ["interpreter", "database", "dependency", "source", "mode", "extra", "outside",
                                  "missing", "revision", "linked"])
def test_measured_copy_and_drift(release, tmp_path, capsys, part):
    revision = "b" * 40
    assert release_digest.main(["record", str(release), revision]) == 0
    digest = capsys.readouterr().out.strip()
    assert re.fullmatch("[0-9a-f]{64}", digest)
    copy = shutil.copytree(release, tmp_path / "copy", symlinks=True)
    verify = ["verify", str(copy), revision]
    assert release_digest.main(verify) == 1
    assert release_digest.main(verify + ["0" * 64]) == 1
    assert release_digest.main(verify + [digest]) == 0
    capsys.readouterr()
    paths = dict(interpreter="runtime/python", database="runtime/pg16/bin/postgres", dependency=".venv/library.py",
                 source="rebuild/code.py", extra=".venv/new", revision="REVISION")
    if part == "outside":
        (copy / ".venv/link").symlink_to(release / "runtime/python")
    elif part == "mode":
        (copy / "runtime/python").chmod(0o600)
    elif part == "missing":
        (copy / "rebuild/code.py").unlink()
    elif part == "linked":
        (copy / "rebuild/alias.py").symlink_to("code.py")
    else:
        (copy / paths[part]).write_text("private")
    assert release_digest.main(verify + [digest]) == 1
    assert capsys.readouterr().out == "Release verification failed\n"


def test_reviewed_wheels_have_one_digest_each():
    root = Path(__file__).resolve().parents[1]
    for name in ("requirements.txt", "coverage-requirements.txt"):
        pins = [s for s in (root / name).read_text().splitlines() if s and not s.startswith("#")]
        assert pins and all(re.fullmatch(r"[\w.\[\]-]+==[\w.]+ --hash=sha256:[0-9a-f]{64}", p) for p in pins)
