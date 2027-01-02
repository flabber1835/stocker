"""CI-only module partitions with exact discovery and branch evidence checks."""

from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


# Cost hints from the longest calls reported by the two jobs on PR 1224.
# Unit weights for the rest. Every module is assigned even without a hint.
WEIGHT = {
    "test_cash_buyer_origin": 36,
    "test_event_cold": 181,
    "test_rc1_backup_recovery": 84,
    "test_rc1_cash_continuity": 118,
    "test_rc1_cold_start": 57,
    "test_rc1_family_scope": 78,
    "test_rc1_first_review": 39,
    "test_rc1_formation": 41,
    "test_rc1_formation_types": 112,
    "test_rc1_handover": 84,
    "test_rc1_late_distribution": 40,
    "test_rc1_migration_preview": 185,
    "test_rc1_migration_release": 188,
    "test_rc1_seed_backup": 55,
    "test_rc1_unused_handover": 69,
    "test_testudo": 36,
}


def _assign(items):
    counts = Counter(item.path for item in items)
    costs = {path: max(n, WEIGHT.get(Path(path).stem, 0)) for path, n in counts.items()}
    groups, totals = [set(), set()], [0, 0]
    for path in sorted(counts, key=lambda key: (-costs[key], key)):
        index = int(totals[0] > totals[1])
        totals[index] += costs[path]
        groups[index].add(path)
    return groups


class Partition:
    def __init__(self, index):
        self.index = index
        self.collected = []
        self.finished = []

    def pytest_collection_modifyitems(self, items):
        self.collected = [item.nodeid for item in items]
        owned = _assign(items)[self.index]
        items[:] = [item for item in items if item.path in owned]

    def pytest_runtest_logfinish(self, nodeid):
        self.finished.append(nodeid)


def _worker(folder, index, selection, *, planning=False):
    import pytest

    part = Partition(index)
    # Provisioning drills need short PostgreSQL socket paths even for long user names.
    report = ["--junitxml", str(folder / "results.xml")] if planning else []
    status = pytest.main([*report, "--rootdir=.", "-q", "-p", "no:cacheprovider", "--durations=25",
                          "--basetemp", str(folder / "p"), *selection], plugins=[part])
    if status:
        raise SystemExit(status)
    (folder / "tests.json").write_text(json.dumps([part.collected, part.finished]), encoding="utf-8")


def _verify(reports):
    (left, first), (right, second) = reports
    if (not first or not second or len(set(left)) != len(left)
            or Counter(left) != Counter(right) or Counter(left) != Counter(first + second)):
        raise ValueError("Incomplete or overlapping coverage runs")
    print(f"Verified {len(left)} tests exactly once across both workers")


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


def _junit(folders, target):
    suites = ElementTree.Element("testsuites")
    for folder in folders:
        rows = ElementTree.parse(folder / "results.xml").getroot()
        tests = list(rows.iter("testcase"))
        finished = json.loads((folder / "tests.json").read_bytes())[1]
        if rows.tag != "testsuites" or not tests or len(tests) != len(finished):
            raise ValueError("Incomplete JUnit evidence")
        suites.extend(rows)
    with target.open("xb") as out:
        ElementTree.ElementTree(suites).write(out, encoding="utf-8", xml_declaration=True)


def run(selection, *, report=None):
    with TemporaryDirectory(dir="/tmp", prefix="tc-") as tmp:
        folders = [Path(tmp) / str(i) for i in range(2)]
        with ExitStack() as stack:
            children = []
            for index, folder in enumerate(folders):
                folder.mkdir(mode=0o700)
                env = dict(os.environ, COVERAGE_FILE=str(folder / ".coverage"), TMPDIR=str(folder),
                           OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", OMP_NUM_THREADS="1")
                command = [sys.executable, "-B"]
                if report is None:
                    command.extend(["-m", "coverage", "run", "--branch",
                                    "--source=stocker_batch,deploy,aegis_backup,aegis_ira,aegis_roth,aegis_corona,"
                                    "aegis_ops,aegis_funding,aegis_timing,aegis_capture,aegis_sender,tools.aegis_preserve_epoch"])
                command.extend(["-m", "tools.offline_coverage", "--worker" if report is None else "--plain",
                                str(folder), str(index), *selection])
                children.append(stack.enter_context(subprocess.Popen(command, env=env)))
            results = [child.wait() for child in children]
            if any(results):
                raise SystemExit(f"Coverage workers failed with exit codes {results}")
        _verify([json.loads((folder / "tests.json").read_bytes()) for folder in folders])
        if report is None:
            _combine(folders, Path(".coverage"))
        else:
            _junit(folders, report)


if __name__ == "__main__":
    if sys.argv[1:2] in (["--worker"], ["--plain"]):
        _worker(Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4:], planning=sys.argv[1] == "--plain")
    elif sys.argv[1:2] == ["--planning"]:
        run(sys.argv[3:], report=Path(sys.argv[2]))
    else:
        run(sys.argv[1:])
