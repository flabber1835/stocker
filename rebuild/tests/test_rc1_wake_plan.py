from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import re
from zoneinfo import ZoneInfo

DEPLOY = Path(__file__).parents[1] / "deploy"


def test_wake_definition_is_inert_and_bounded():
    task = (DEPLOY / "New-RC1WakeTask.ps1").read_text()
    hold = (DEPLOY / "Hold-RC1Window.ps1").read_text()
    for forbidden in ("register-scheduledtask", "enable-scheduledtask", "start-scheduledtask",
                      "powercfg", "wsl.exe", "start-process", "executionpolicy", "password"):
        assert forbidden not in (task + hold).lower()
    for switch in ("-WakeToRun", "-Disable ", "-StartWhenAvailable", "-LogonType S4U",
                   "-RunLevel Limited", "Hold-RC1Window.ps1", "-MultipleInstances IgnoreNew",
                   "-Weekly", "Monday,Tuesday,Wednesday,Thursday,Friday", "-Hours 17"):
        assert switch in task
    assert "-AllowStartIfOnBatteries" not in task and "-DontStopIfGoingOnBatteries" not in task
    assert "finally" in hold and "SetThreadExecutionState" in hold
    assert "0x80000001" in hold and "0x80000000" in hold
    assert "0x80000002" not in hold
    assert "T16:10:00Z" in task and "16:10:00" in hold and "08:30:00" in hold


def test_last_repair_has_time_for_replay_and_backup():
    units = DEPLOY / "rc1-shadow"
    timer = (units / "stocker-rc1-repair.timer").read_text()
    assert "Mon..Fri *-*-* 17..23:40:00 America/New_York" in timer
    timeout = 0
    for name in ("repair", "replay", "backup"):
        lines = (units / f"stocker-rc1-{name}.service").read_text().splitlines()
        limit, = (line for line in lines if line.startswith("TimeoutStartSec="))
        assert limit.endswith("min")
        timeout += int(limit.removeprefix("TimeoutStartSec=").removesuffix("min"))

    hold = (DEPLOY / "Hold-RC1Window.ps1").read_text()
    start_at, end_at = (time.fromisoformat(value) for value in re.findall(r'TimeSpan.Parse\("([0-9:]+)"', hold))
    task = (DEPLOY / "New-RC1WakeTask.ps1").read_text()
    hours = int(re.search(r"ExecutionTimeLimit \(New-TimeSpan -Hours (\d+)\)", task)[1])
    local = ZoneInfo("America/New_York")
    for day in (date(2026, 3, 6), date(2026, 3, 9), date(2026, 10, 30), date(2026, 11, 2)):
        start = datetime.combine(day, start_at, timezone.utc)
        end = datetime.combine(day + timedelta(days=1), end_at, timezone.utc)
        assert start < datetime.combine(day, time(12, 15), local)
        assert end - start < timedelta(hours=hours)
        last = datetime.combine(day, time(23, 40), local).astimezone(timezone.utc)
        assert last + timedelta(minutes=timeout + 25) <= end
