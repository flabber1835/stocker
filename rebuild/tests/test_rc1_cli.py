"""Compatibility of the six planning commands at the public parser boundary."""

from datetime import date
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from stocker_batch import __main__ as cli, rc1_collect, rc1_coverage, rc1_project, rc1_rehearsal, rc1_universe


DAY = date(2026, 12, 9)
INTERVALS = Path("dated.json")
DIRECTORY = Path("observations")


@pytest.mark.parametrize("command", ["init-db", "init-paper-db"])
def test_initial_connection_does_not_print_driver_detail(monkeypatch, capsys, command):
    monkeypatch.setattr(os, "environ", dict(STOCKER_PAPER_DSN="synthetic", STOCKER_PLANNING_DSN="synthetic"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", command])
    failure = Mock(side_effect=cli.psycopg.OperationalError("synthetic-private-diagnostic"))
    monkeypatch.setattr(cli.psycopg, "connect", failure)
    assert cli.main() == 1
    failure.assert_called_once()
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {"status": "blocked", "reason": "DATABASE_CONNECTION_FAILED"}


@pytest.mark.parametrize("argv, module, job, args, kwargs, success", [
    (["rc1-history-coverage", str(DAY), "--intervals", str(INTERVALS), "--details"],
     rc1_coverage, "inspect", (DAY, INTERVALS), {"details": True}, ("inspected",)),
    (["rc1-history-coverage", str(DAY)], rc1_coverage, "inspect", (DAY, None), {"details": False}, ("inspected",)),
    (["refresh-rc1-universe", str(DAY)], rc1_universe, "refresh_summary", (DAY,), {}, ("classified",)),
    (["rc1-shadow-evening"], rc1_rehearsal, "evening", (), {}, ("projected", "skipped")),
    (["rehearse-rc1", str(DAY), "shadow", str(DIRECTORY), "review.json"],
     rc1_rehearsal, "run", (DAY, "shadow", DIRECTORY, Path("review.json")), {}, ("projected",)),
    (["project-rc1-close", str(DAY), "shadow", "--cash", "123.40"],
     rc1_project, "run", (DAY, "shadow", "123.40"), {}, ("projected",)),
    (["project-rc1-close", str(DAY), "shadow"], rc1_project, "run", (DAY, "shadow", None), {}, ("projected",)),
    (["collect-rc1-close", str(DAY), str(DIRECTORY), "--intervals", str(INTERVALS)],
     rc1_collect, "run", (DIRECTORY, DAY, INTERVALS), {}, ("collected", "reused")),
])
def test_planning_command(monkeypatch, capsys, argv, module, job, args, kwargs, success):
    env = dict(STOCKER_PLANNING_DSN="planning", STOCKER_PAPER_DSN="paper", STOCKER_PAPER_COORDINATOR_DSN="other")
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", *argv])
    monkeypatch.setattr(cli.psycopg, "connect", Mock(side_effect=AssertionError("unexpected connection")))
    if job == "evening":
        args = (env,)
    for status in (*success, "blocked", "unexpected"):
        result = dict(status=status, count=2)
        invoke = Mock(return_value=result)
        monkeypatch.setattr(module, job, invoke)
        assert cli.main() == int(status not in success)
        invoke.assert_called_once_with("planning", *args, **kwargs)
        output = capsys.readouterr()
        assert output.out == json.dumps(result, sort_keys=True) + "\n"
        assert not output.err


@pytest.mark.parametrize("argv, error", [
    (["rc1-shadow-evening"], "STOCKER_PLANNING_DSN"),
    (["rehearse-rc1", str(DAY), "shadow", "directory"], "review"),
    (["project-rc1-close", "invalid", "shadow"], "session"),
    (["collect-rc1-close", str(DAY), "directory", "--paper"], "--paper"),
])
def test_invalid_arguments_or_missing_planning_database_stop_before_dispatch(monkeypatch, capsys, argv, error):
    monkeypatch.setattr(os, "environ", dict(STOCKER_PAPER_DSN="private-value"))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", *argv])
    forbidden = Mock(side_effect=AssertionError("invalid command reached a job"))
    monkeypatch.setattr(rc1_rehearsal, "evening", forbidden)
    monkeypatch.setattr(cli.psycopg, "connect", forbidden)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert not output.out and error in output.err and "private-value" not in output.err
    forbidden.assert_not_called()
