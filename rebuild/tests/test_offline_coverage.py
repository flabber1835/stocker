import json
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from tools import offline_coverage as jobs


def test_both_workers_discover_every_module_and_finish_each_case_once():
    cases = ["c::3", "a::1", "b::2", "a::4"]
    reports = []
    for worker in range(2):
        split = jobs.Partition(worker)
        items = [SimpleNamespace(path=x[0], nodeid=x) for x in cases]
        split.pytest_collection_modifyitems(items)
        for item in items:
            split.pytest_runtest_logfinish(item.nodeid)
        assert split.finished == ([cases[1], cases[3]] if worker == 0 else [cases[0], cases[2]])
        reports.append((split.collected, split.finished))
    jobs._verify(reports)


@pytest.mark.parametrize("discovery,finished", [
    (["b"], ["b"]), (["a", "b"], []), (["a", "b"], ["a"]),
    (["a", "b"], ["a", "b"]), (["a", "b"], ["b", "b"]),
])
def test_mismatch_missing_duplicate_or_overlapping_results_block_coverage(discovery, finished):
    with pytest.raises(ValueError):
        jobs._verify([(["a", "b"], ["a"]), (discovery, finished)])


def test_expected_heavy_modules_split_and_new_cases_remain_included(monkeypatch):
    items = [SimpleNamespace(path=path) for path in ("a.py", "b.py", "c.py", "d.py", "new.py")]
    monkeypatch.setattr(jobs, "WEIGHT", {"c": 100, "a": 150})
    assert jobs._assign(items) == [{"a.py"}, {"b.py", "c.py", "d.py", "new.py"}]
    assert jobs._assign(items) == jobs._assign(list(reversed(items)))


def test_plain_evidence_requires_all_worker_cases(tmp_path):
    folders = [tmp_path / str(i) for i in range(2)]
    target = tmp_path / "joint.xml"
    for i, folder in enumerate(folders):
        folder.mkdir()
        (folder / "tests.json").write_text(json.dumps([["a", "b"], ["ab"[i]]]))
        (folder / "results.xml").write_text(
            f'<testsuites><testsuite><testcase name="test_{i}"/></testsuite></testsuites>')
    jobs._junit(folders, target)
    assert [x.get("name") for x in ElementTree.parse(target).iter("testcase")] == ["test_0", "test_1"]
    (folders[1] / "results.xml").write_text("<testsuites/>")
    with pytest.raises(ValueError, match="Incomplete"):
        jobs._junit(folders, tmp_path / "partial.xml")


def test_private_short_postgres_paths(tmp_path, monkeypatch):
    def check(args, plugins):
        assert args[args.index("--basetemp") + 1] == str(tmp_path / "p")
        return 0

    monkeypatch.setattr(pytest, "main", check)
    jobs._worker(tmp_path, 0, [])


def test_failed_worker_blocks_combination_even_when_the_other_passes(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    popen = MagicMock()
    popen.return_value.__enter__.return_value.wait.side_effect = [1, 0]
    monkeypatch.setattr(jobs.subprocess, "Popen", popen)
    monkeypatch.setattr(jobs, "TemporaryDirectory", lambda **kwargs: nullcontext(tmp_path))
    with pytest.raises(SystemExit, match="1, 0"):
        jobs.run([])
    for call in popen.call_args_list:
        assert ("--source=stocker_batch,deploy,aegis_backup,aegis_ira,aegis_roth,aegis_corona,"
                "aegis_ops,aegis_funding,aegis_timing,aegis_capture,aegis_sender,tools.aegis_preserve_epoch") in call.args[0]
    first, second = (call.kwargs["env"] for call in popen.call_args_list)
    assert first["COVERAGE_FILE"] != second["COVERAGE_FILE"]
    assert first["TMPDIR"] != second["TMPDIR"]
