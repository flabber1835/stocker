"""CI-only module partitions with exact discovery and branch evidence checks."""

from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


class Partition:
    def __init__(self, index):
        self.index = index
        self.collected = []
        self.finished = []

    def pytest_collection_modifyitems(self, items):
        self.collected = [item.nodeid for item in items]
        paths = sorted({item.path for item in items})
        owned = set(paths[self.index::2])
        items[:] = [item for item in items if item.path in owned]

    def pytest_runtest_logfinish(self, nodeid):
        self.finished.append(nodeid)


def _worker(folder, index, selection):
    import pytest

    part = Partition(index)
    # Provisioning drills need short PostgreSQL socket paths even for long user names.
    status = pytest.main(["-q", "-p", "no:cacheprovider", "--durations=25",
                          "--basetemp", str(folder / "p"), *selection], plugins=[part])
    if status:
        raise SystemExit(status)
    (folder / "tests.json").write_text(json.dumps([part.collected, part.finished]), encoding="utf-8")


def _verify(reports):
    (left, first), (right, second) = reports
    if (not first or not second or len(set(left)) != len(left)
            or Counter(left) != Counter(right) or Counter(left) != Counter(first + second)):
        raise ValueError("Incomplete or overlapping coverage runs")
    print(f"Verified {len(left)} tests exactly once across both coverage workers")


def _combine(folders, destination):
    from coverage import CoverageData

    if destination.exists():
        raise FileExistsError(destination)
    merged = CoverageData(basename=str(destination))
    for folder in folders:
        data = CoverageData(basename=str(folder / ".coverage"))
        data.read()
        if not data.has_arcs() or not any(data.arcs(name) for name in data.measured_files()):
            raise ValueError("Missing measured branches")
        merged.update(data)
    merged.write()


def run(selection):
    with TemporaryDirectory(dir="/tmp", prefix="tc-") as tmp:
        folders = [Path(tmp) / str(i) for i in range(2)]
        with ExitStack() as stack:
            children = []
            for index, folder in enumerate(folders):
                folder.mkdir(mode=0o700)
                env = dict(os.environ, COVERAGE_FILE=str(folder / ".coverage"), TMPDIR=str(folder),
                           OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", OMP_NUM_THREADS="1")
                command = [sys.executable, "-B", "-m", "coverage", "run", "--branch",
                           "--source=stocker_batch,deploy,aegis_backup,aegis_ira,tools.aegis_preserve_epoch",
                           "-m", "tools.offline_coverage",
                           "--worker", str(folder), str(index), *selection]
                children.append(stack.enter_context(subprocess.Popen(command, env=env)))
            results = [child.wait() for child in children]
            if any(results):
                raise SystemExit(f"Coverage workers failed with exit codes {results}")
        _verify([json.loads((folder / "tests.json").read_bytes()) for folder in folders])
        _combine(folders, Path(".coverage"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        _worker(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4:])
    else:
        run(sys.argv[1:])
