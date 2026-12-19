"""Exercise command boundaries without touching a host task or a market provider."""

from datetime import date
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import shadow_host as host
from sentinel_cases import reading
from stocker_batch import __main__ as cli, paper_price_refresh, rc1_repair, rc1_schedule
from stocker_batch.planning import PlanningRefused


def test_inspect_reads_only_shadow_settings(tmp_path, monkeypatch):
    release, state = tmp_path / "release", tmp_path / "state"
    release.mkdir()
    (state / "data").mkdir(parents=True)
    (state / "socket").mkdir()
    (state / "captures/reviews").mkdir(parents=True)
    (release / "REVISION").write_text("a" * 40)
    (release / "rebuild").mkdir()
    code = release / "rebuild/module.py"
    code.write_text("original")
    (state / "initialized").touch()
    (state / "data/PG_VERSION").write_text("16")
    shadow = state / "shadow.env"
    shadow.write_text(
        f"STOCKER_PLANNING_DSN=postgresql://rc1_shadow@/planning?host={state}/socket\n"
        f"STOCKER_RC1_DIRECTORY={state}/captures\n"
        "STOCKER_RC1_SHADOW_ACCOUNT=00000000-0000-0000-0000-000000000001\n"
    )
    (state / "market.env").write_text("UNEXPECTED=synthetic\n")
    monkeypatch.setattr(host, "os", SimpleNamespace(getuid=lambda: 1000, path=os.path))
    monkeypatch.setattr(host, "private", Mock())
    read = Mock(wraps=host.settings)
    monkeypatch.setattr(host, "settings", read)
    monkeypatch.setattr(host.subprocess, "check_output", Mock(side_effect=[
        "", str(state / "socket"), str(state / "data"), "on",
        "Database system identifier: 42\nData page checksum version: 1\n",
    ] * 2))
    _, pin = host.inspect(release, state, "a" * 40)
    read.assert_called_once_with(shadow)
    code.write_text("modified")
    assert host.inspect(release, state, "a" * 40)[1] != pin


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    shadow = {"STOCKER_RC1_DIRECTORY": str(tmp_path / "captures")}
    fake = SimpleNamespace(environ={"UNRELATED": "private"}, umask=Mock(), path=os.path, getuid=os.getuid)
    monkeypatch.setattr(host, "os", fake)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(host, "inspect", Mock(return_value=(shadow, "expected")))
    actions = {}
    for module, name in ((host, "stage"), (host, "refresh"), (rc1_repair, "run"), (rc1_schedule, "run_job")):
        actions[name] = Mock(return_value=75)
        monkeypatch.setattr(module, name, actions[name])

    def launch(command, argument="expected"):
        monkeypatch.setattr(sys, "argv", ["shadow_host", command, "a" * 40, str(tmp_path), argument])
        return host.main()

    return launch, actions, shadow, fake


@pytest.mark.parametrize("command, mode", [
    ("inventory", rc1_schedule.Mode.INVENTORY), ("capture", rc1_schedule.Mode.CAPTURE),
    ("run", rc1_schedule.Mode.AUTOMATIC), ("review", rc1_schedule.Mode.LATE_REVIEW), ("repair", None),
])
def test_jobs_forward_only_scoped_settings_and_exit_status(launcher, tmp_path, command, mode):
    launch, calls, shadow, fake = launcher
    bindings = {f"STOCKER_ALPACA_PAPER_{suffix}": "synthetic"
                for suffix in ("KEY_ID", "SECRET_KEY", "ACCOUNT_ID")}
    market = tmp_path / "market.env"
    market.write_text("".join(f"{k}={v}\n" for k, v in bindings.items()))
    market.chmod(0o600)
    assert launch(command) == 75
    if mode is None:
        calls["run"].assert_called_once_with(shadow | bindings)
    else:
        calls["run_job"].assert_called_once_with(shadow | bindings, mode)
    assert fake.environ == shadow | bindings
    assert sum(call.call_count for call in calls.values()) == 1


def test_watch_log_warning_preserves_the_refresh_failure(launcher, monkeypatch, capsys):
    launch, calls, _, _ = launcher
    monkeypatch.setattr(host, "_log_warning", lambda state: True)
    assert launch("watch") == 75
    calls["refresh"].return_value = 0
    assert launch("watch") == 1
    assert capsys.readouterr().err.count("logs need review") == 2


@pytest.mark.parametrize("command", ["watch", "publish", "check"])
def test_read_only_modes_never_open_market_settings(launcher, tmp_path, monkeypatch, command):
    launch, calls, shadow, fake = launcher
    (tmp_path / "market.env").write_text("unreadable")
    forbidden = Mock(side_effect=AssertionError("read market file"))
    monkeypatch.setattr(host, "settings", forbidden)
    assert launch(command) == (0 if command == "check" else 75)
    if command != "check":
        calls["refresh"].assert_called_once_with(tmp_path, shadow, command)
        assert fake.environ == {}
    assert not calls["run_job"].called and not calls["run"].called
    forbidden.assert_not_called()


def test_wrong_pin_and_unexpected_market_binding_stop_before_dispatch(launcher, tmp_path):
    launch, calls, _, fake = launcher
    with pytest.raises(ValueError):
        launch("capture", "wrong")
    market = tmp_path / "market.env"
    market.write_text("STOCKER_PLANNING_DSN=other\n")
    market.chmod(0o600)
    with pytest.raises(ValueError):
        launch("repair")
    assert fake.environ == {"UNRELATED": "private"}
    assert not any(call.called for call in calls.values())


@pytest.mark.parametrize("result, status, code", [
    ((None, True), "published", 0), ((None, False), "reused", 0),
    (PlanningRefused("ALPACA_DATA_UNAVAILABLE", "temporary"), "blocked", os.EX_TEMPFAIL),
    (OSError("private path"), "blocked", 1),
])
def test_price_window_exit_codes_and_error_redaction(monkeypatch, capsys, result, status, code):
    publish = Mock(side_effect=result if isinstance(result, Exception) else None, return_value=result)
    monkeypatch.setattr(paper_price_refresh, "publish_window", publish)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "update-paper-prices", "2026-12-09", "prices"])
    assert cli.main() == code
    assert publish.call_args.args[:2] == (Path("prices"), date(2026, 12, 9))
    output = capsys.readouterr()
    assert not output.err and "private path" not in output.out
    assert json.loads(output.out)["status"] == status


def test_replay_rejects_malformed_and_conflicting_input_without_changing_saved_close(
        disposable_database, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("STOCKER_PLANNING_DSN", disposable_database)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "init-db"])
    assert cli.main() == 0
    capsys.readouterr()
    path = tmp_path / "close.json"
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "replay-sentinel", str(path), "--origin"])

    def run(payload, expected):
        path.write_text(payload)
        assert cli.main() == expected
        return json.loads(capsys.readouterr().out)

    day = date(2026, 12, 9)
    saved = reading(day).model_dump_json()
    duplicate = '{"session":"2026-12-09",' + saved[1:]
    for payload in ("[]", duplicate):
        assert run(payload, 1)["reason"] == "SENTINEL_OBSERVATION_INVALID"
    first = run(saved, 0)
    assert first["status"] == "saved" and first["next_open"] == "2026-12-10"
    assert run(reading(day, shadow_nav=80).model_dump_json(), 1)["reason"] == "SENTINEL_CLOSE_CONFLICT"
    assert run(saved, 0) == first
