"""Exercise capture identity, offline validation and disclosure boundaries."""

import json
from types import SimpleNamespace

import pytest

from research.paired_cold_start import __main__ as cli, acquisition as a
from stocker_batch.planning import PlanningRefused


def _capture(tmp_path):
    root = tmp_path / "inputs"
    root.mkdir(mode=0o700)
    (root / "start.gz").write_bytes(b"new listing")
    a._request(root, True)
    return root


def test_never_write_decisions_inside_the_study_inputs(tmp_path):
    root = _capture(tmp_path)
    output = root / "results.sqlite"
    with pytest.raises(ValueError, match="outside sealed inputs"):
        cli.main(["record", "rebuild", str(root), "a" * 64, str(output)])
    assert not output.exists()
    digest = a.cold._receipt(root, online=True)
    with pytest.raises(ValueError, match="outside sealed inputs"):
        cli.main(["compare", "left", "right", digest, str(root / "report.json")])
    assert a.cold._receipt(root) == digest


@pytest.mark.parametrize("conflict", ["request.json", "formation.json", "start.gz", "paired.json"])
def test_do_not_mix_cold_starts(tmp_path, conflict):
    root = _capture(tmp_path)
    (root / conflict).write_bytes(b"different")
    with pytest.raises(PlanningRefused):
        a._request(root, True)
    assert (root / conflict).read_bytes() == b"different"


def test_reject_a_sealed_directory_and_any_change_to_the_receipt(tmp_path):
    root = _capture(tmp_path)
    digest = a.cold._receipt(root, online=True)
    with pytest.raises(PlanningRefused):
        a.collect(root, object(), object())
    (root / "unrecognized").write_bytes(b"new")
    with pytest.raises(PlanningRefused):
        a.offline(root, digest)


def test_changed_directory_never_seals(tmp_path, monkeypatch):
    root = _capture(tmp_path)
    monkeypatch.setattr(a.inputs, "directory", lambda *args, **kwargs: ["a"])
    monkeypatch.setattr(a.inputs, "active", lambda *args: ["b"])
    monkeypatch.setattr(a.inputs, "classify", lambda *args: {})
    monkeypatch.setattr(a, "_panel", lambda *args, **kwargs: (SimpleNamespace(stocks={}), {}))
    with pytest.raises(ValueError, match="Directory changed"):
        a.collect(root, object(), object())
    assert not (root / a.cold.SEAL).exists()


@pytest.mark.parametrize("result", ["matched", "different", "incomplete"])
def test_report_keeps_native_status_separate_and_does_not_print_daily_details(
        tmp_path, monkeypatch, capsys, result):
    rows = [dict(private="marker")]
    monkeypatch.setattr(cli.results, "compare", lambda *args: dict(status="matched", daily=rows))

    def audit(pairs):
        assert pairs == rows
        if result == "incomplete":
            raise ValueError("No consistent observations")
        changes = [] if result == "matched" else [dict(session="2026-10-16", private="marker")]
        return dict(sessions=1, changes=changes)

    monkeypatch.setattr(cli.control, "compare_controller", audit)
    out = tmp_path / "report.json"
    argv = ["compare", "left", "right", "a" * 64, str(out)]
    assert cli.main(argv) == (2 if result == "incomplete" else 0)
    output = capsys.readouterr().out
    assert "marker" not in output and "changes" not in output and "daily" not in output
    assert json.loads(output)["native_status"] == "matched"
    assert json.loads(output)["controller"]["status"] == result
    assert json.loads(out.read_text())["daily"] == rows
    with pytest.raises(FileExistsError):
        cli.main(argv)
