from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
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
                   "-Weekly", "Monday,Tuesday,Wednesday,Thursday,Friday", "-Hours 14"):
        assert switch in task
    assert "-AllowStartIfOnBatteries" not in task and "-DontStopIfGoingOnBatteries" not in task
    assert "finally" in hold and "SetThreadExecutionState" in hold
    assert "0x80000001" in hold and "0x80000000" in hold
    assert "0x80000002" not in hold
    assert "T16:10:00Z" in task and "16:10:00" in hold and "05:15:00" in hold
    for day in (date(2026, 3, 6), date(2026, 3, 9), date(2026, 10, 30), date(2026, 11, 2)):
        local = ZoneInfo("America/New_York")
        start = datetime.combine(day, time(16, 10), timezone.utc)
        end = datetime.combine(day, time(5, 15), timezone.utc) + timedelta(days=1)
        assert start < datetime.combine(day, time(12, 15), local)
        assert datetime.combine(day, time(23, 40), local) < end
