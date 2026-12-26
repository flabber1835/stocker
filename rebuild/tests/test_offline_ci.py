"""Exercise CI evidence checks without requiring host tools or a coverage install."""

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tools import offline_ci


@pytest.mark.parametrize("missing", [None, "pg_ctl", "systemd-analyze", "/usr/bin/logger"])
def test_preflight_requires_local_tools(monkeypatch, missing):
    calls = []

    def run(command, **options):
        name = str(command[0])
        if name == missing:
            raise FileNotFoundError(name)
        calls.append(name)
        return f"{name} (PostgreSQL) 16.16"

    monkeypatch.setattr(offline_ci.subprocess, "check_output", run)
    monkeypatch.setattr(offline_ci.subprocess, "run", run)
    if missing:
        with pytest.raises(FileNotFoundError):
            offline_ci.preflight(Path("."))
    else:
        offline_ci.preflight(Path("."))
        assert set(calls) == {"initdb", "pg_ctl", "pg_controldata", "postgres", "psql", "pg_dump", "pg_restore", "systemd-analyze",
                             "/usr/bin/logger"}


def test_wrong_postgres_major_is_rejected(monkeypatch):
    monkeypatch.setattr(offline_ci.subprocess, "check_output", lambda *a, **kw: "initdb (PostgreSQL) 17.1")
    with pytest.raises(ValueError, match="PostgreSQL 16"):
        offline_ci.preflight(Path("."))


@pytest.mark.parametrize("fault", [None, "missing", "skipped", "failure", "error", "duplicate"])
def test_required_deployment_evidence(tmp_path, fault):
    root = ElementTree.Element("testsuite")
    required = "tests.test_rc1_paper_retention::test_daily_backup_protects_interrupted_paper_history"
    assert required in offline_ci.REQUIRED and len(offline_ci.REQUIRED) == 17
    assert "tests.test_testudo_restore::test_blank_host_continuation" in offline_ci.REQUIRED
    assert "tests.test_testudo_archive::test_local_dump_and_logical_restore" in offline_ci.REQUIRED
    assert "tests.test_rc1_automated_resize::test_automated_defense_waits_for_first_sale" in offline_ci.REQUIRED
    for key in offline_ci.REQUIRED:
        module, name = key.split("::")
        case = ElementTree.SubElement(root, "testcase", classname=module, name=name)
        if key == required and fault:
            if fault == "missing":
                root.remove(case)
            elif fault == "duplicate":
                root.append(case)
            else:
                ElementTree.SubElement(case, fault)
    report = tmp_path / "results.xml"
    ElementTree.ElementTree(root).write(report)
    if fault:
        with pytest.raises(ValueError, match="test_daily_backup"):
            offline_ci.verify(report)
    else:
        offline_ci.verify(report)


def test_separate_branch_and_line_counts(tmp_path, capsys):
    totals = dict(covered_branches=1, num_branches=4, covered_lines=7, num_statements=8)
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps(dict(meta=dict(branch_coverage=True), totals=totals)))
    offline_ci.coverage(report)
    output = capsys.readouterr().out
    assert "Branches 1 / 4 (25.00%)" in output and "Lines 7 / 8 (87.50%)" in output
    report.write_text(json.dumps(dict(meta=dict(branch_coverage=False), totals=totals)))
    with pytest.raises(ValueError, match="Missing branch"):
        offline_ci.coverage(report)
