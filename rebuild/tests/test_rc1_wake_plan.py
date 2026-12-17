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
    hours = int(re.search(r"\$limit = New-TimeSpan -Hours (\d+)", task)[1])
    local = ZoneInfo("America/New_York")
    for day in (date(2026, 3, 6), date(2026, 3, 9), date(2026, 10, 30), date(2026, 11, 2)):
        start = datetime.combine(day, start_at, timezone.utc)
        end = datetime.combine(day + timedelta(days=1), end_at, timezone.utc)
        assert start < datetime.combine(day, time(12, 15), local)
        assert end - start < timedelta(hours=hours)
        last = datetime.combine(day, time(23, 40), local).astimezone(timezone.utc)
        assert last + timedelta(minutes=timeout + 25) <= end


def test_separate_opening_wake_covers_both_offsets_and_the_alert():
    task = (DEPLOY / "New-RC1WakeTask.ps1").read_text()
    hold = (DEPLOY / "Hold-RC1Window.ps1").read_text()
    assert "if ($Opening)" in task and "$arguments += ' -Opening'" in task
    assert "$trigger.StartBoundary = $boundary" in task and "-ExecutionTimeLimit $limit" in task
    begin, finish = map(int, re.findall(r"opening \? day.AddHours\((\d+)\)", hold))
    assert f"T{begin:02}:00:00Z" in task and finish - begin < 3 and "-Hours 3" in task
    units = DEPLOY / "rc1-shadow"
    timer = (units / "stocker-rc1-opening.timer").read_text()
    check = (units / "stocker-rc1-opening-watch.timer").read_text()
    assert "09:32:00 America/New_York" in timer and "Persistent=false" in timer
    assert "09:48:00 America/New_York" in check and "Persistent=true" in check and "OnStartupSec=" in check
    local = ZoneInfo("America/New_York")
    for day in (date(2026, 3, 6), date(2026, 3, 9), date(2026, 10, 30), date(2026, 11, 2)):
        start = datetime.combine(day, time(begin), timezone.utc)
        end = datetime.combine(day, time(finish), timezone.utc)
        assert start + timedelta(minutes=30) <= datetime.combine(day, time(9, 32), local)
        assert datetime.combine(day, time(9, 48), local) + timedelta(minutes=3) <= end
