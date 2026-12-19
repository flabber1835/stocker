from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from deploy import health_units as units


NOW = datetime(2026, 12, 18, 16, tzinfo=timezone.utc)


def _status(monkeypatch, changes=None, *, enabled=False, code=0):
    def query(cmd, **opts):
        assert cmd[:4] == ["/usr/bin/systemctl", "--user", "--no-pager", "show"]
        assert opts["timeout"] == 4 and opts["env"]["TZ"] == "UTC" and opts["env"]["LC_ALL"] == "C"
        blocks = []
        assert cmd[5] == "--timestamp=utc"
        for name in cmd[7:]:
            assert name.startswith("stocker-rc1-")
            key = name.removeprefix(units.PREFIX)
            row = dict(Id=name, LoadState="loaded", ActiveState="inactive", NeedDaemonReload="no", Result="success")
            if key == "db.service":
                row.update(UnitFileState="enabled", ActiveState="active", SubState="running")
            if key.endswith(".timer"):
                row.update(UnitFileState="enabled", ActiveState="active", SubState="waiting",
                           NextElapseUSecRealtime="Fri 2026-12-18 19:55:00 UTC",
                           Triggers=name.removesuffix("timer") + "service")
            if not enabled and key.startswith("opening"):
                row = dict(Id=name, LoadState="not-found", ActiveState="inactive")
            row.update((changes or {}).get(key, {}))
            blocks.append("\n".join(f"{k}={v}" for k, v in row.items()))
        return SimpleNamespace(returncode=code, stdout="\n\n".join(blocks).encode())

    monkeypatch.setattr(units.subprocess, "run", query)


def test_opening_is_optional_and_explicit(monkeypatch):
    _status(monkeypatch, code=4)
    assert all(ok for ok, _ in units.check(NOW, False).values())
    assert not units.check(NOW, True)["opening"][0]
    _status(monkeypatch, enabled=True)
    assert not units.check(NOW, False)["opening"][0]
    assert all(ok for ok, _ in units.check(NOW, True).values())


@pytest.mark.parametrize("key,fields,failed", [
    ("db.service", {"SubState": "dead"}, "database"),
    ("inventory.timer", {"UnitFileState": "disabled"}, "timers"),
    ("backup.timer", {"NextElapseUSecRealtime": "n/a"}, "timers"),
    ("shadow.timer", {"NextElapseUSecRealtime": "Fri 2026-12-18 15:00:00 UTC"}, "timers"),
    ("backup.timer", {"NextElapseUSecRealtime": "Thu 2026-12-18 19:55:00 UTC"}, "timers"),
    ("watch.timer", {"NextElapseUSecRealtime": "Fri 2026-12-18 19:55:00 EST"}, "timers"),
    ("replay.timer", {"NextElapseUSecRealtime": "Fri 2026-12-18 16:00:00 UTC"}, "timers"),
    ("repair.timer", {"Triggers": "other.service"}, "timers"),
    ("backup-check.timer", {"LoadState": "not-found"}, "timers"),
    ("backup-check.service", {"Result": "exit-code"}, "services"),
    ("watch.service", {"NeedDaemonReload": "yes"}, "services"),
    ("capture.service", {"ActiveState": "failed"}, "services"),
    ("opening-watch.service", {"LoadState": "not-found"}, "opening"),
])
def test_report_only_affected_group(monkeypatch, key, fields, failed):
    _status(monkeypatch, {key: fields}, enabled=True)
    assert [name for name, (ok, _) in units.check(NOW, True).items() if not ok] == [failed]


@pytest.mark.parametrize("name", ["repair.service", "backup-check.service"])
def test_idle_conditions_are_expected_only_when_stopped(monkeypatch, name):
    idle = dict(Result="exec-condition", ActiveState="inactive", SubState="dead")
    _status(monkeypatch, {name: idle})
    assert all(ok for ok, _ in units.check(NOW, False).values())
    for problem in (dict(ActiveState="failed"), dict(ActiveState="active"),
                    dict(SubState="failed"), dict(NeedDaemonReload="yes"),
                    dict(LoadState="not-found"), dict(Result="exit-code")):
        _status(monkeypatch, {name: idle | problem})
        assert not units.check(NOW, False)["services"][0]
    _status(monkeypatch, {name: idle, name.replace(".service", ".timer"): {"UnitFileState": "disabled"}})
    assert not units.check(NOW, False)["timers"][0]


@pytest.mark.parametrize("name,group", [
    ("backup.service", "services"), ("alert.service", "services"), ("opening.service", "opening"),
])
def test_unexpected_skip_remains_an_alert(monkeypatch, name, group):
    _status(monkeypatch, {name: dict(Result="exec-condition", SubState="dead")}, enabled=True)
    assert not units.check(NOW, True)[group][0]


def test_active_timer_run_and_unavailable_manager(monkeypatch):
    _status(monkeypatch, {"backup.timer": {"SubState": "running"},
                          "backup.service": {"ActiveState": "activating"}})
    assert units.check(NOW, False)["timers"][0]
    _status(monkeypatch, code=1)
    with pytest.raises(ValueError):
        units.check(NOW, False)
    _status(monkeypatch, {"db.service": {"Id": "unrelated.service"}})
    with pytest.raises(ValueError):
        units.check(NOW, False)


def test_inert_systemd_calendar_output(monkeypatch):
    # Check option parsing and calendar formatting without contacting a manager.
    analyzer = shutil.which("systemd-analyze")
    assert analyzer
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"}
    subprocess.run(["/usr/bin/systemctl", "--timestamp=utc", "--version"], env=env,
                   timeout=4, check=True, stdout=subprocess.DEVNULL)
    folder = Path(__file__).parents[1] / "deploy/rc1-shadow"
    updates = {}
    for name in (*units.TIMERS, *units.OPENING):
        timer = name + ".timer"
        path = folder / (units.PREFIX + timer)
        if name == "backup-check":
            # This independent observer also runs before the backup timer PR lands.
            expressions = ["Mon..Fri *-*-* 09:50:00 America/New_York",
                           "Mon..Fri *-*-* 19:25:00 America/New_York"]
            if path.exists():
                assert [s.split("=", 1)[1] for s in path.read_text().splitlines()
                        if s.startswith("OnCalendar=")] == expressions
            expression = expressions[0]
        else:
            expression = next(s.split("=", 1)[1] for s in path.read_text().splitlines()
                              if s.startswith("OnCalendar="))
        output = subprocess.check_output(
            [analyzer, "--no-pager", "--base-time=2026-12-18 16:00:00 UTC", "calendar", expression],
            env=env, timeout=4, text=True)
        stamp = next(line.split("Next elapse:", 1)[1].strip()
                     for line in output.splitlines() if "Next elapse:" in line)
        updates[timer] = {"NextElapseUSecRealtime": stamp}
    assert updates["opening.timer"]["NextElapseUSecRealtime"] == "Mon 2026-12-21 14:32:00 UTC"
    assert updates["backup-check.timer"]["NextElapseUSecRealtime"] == "Mon 2026-12-21 14:50:00 UTC"
    _status(monkeypatch, updates, enabled=True)
    assert all(ok for ok, _ in units.check(NOW, True).values())
