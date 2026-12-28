"""Inspect rendered user units on any host without invoking systemd."""

from configparser import ConfigParser

import pytest

from deploy import aegis_timer

REVISION = "abc12345" * 5
ROOT = "/home/stocker-testudo/testudo"
STATE = f"{ROOT}/research/max-state"


def parsed(data):
    assert type(data) is bytes and data.endswith(b"\n") and b"\r" not in data
    config = ConfigParser(interpolation=None)
    config.optionxform = str
    config.read_string(data.decode("ascii"))
    assert config["Unit"]["ConditionUser"] == "stocker-testudo"
    return config


def test_one_user_timer_no_other_activation_or_unit_changes():
    units = aegis_timer.units(REVISION)
    assert units == aegis_timer.units(REVISION)
    assert set(units) == {"aegis-max-daily.service", "aegis-max-daily.timer"}
    timer = parsed(units["aegis-max-daily.timer"])
    assert timer.sections() == ["Unit", "Timer", "Install"]
    assert dict(timer["Timer"]) == {
        "Unit": "aegis-max-daily.service",
        "OnCalendar": "Mon..Fri *-*-* 17,19,21,23:20:00 America/New_York",
        "AccuracySec": "1s",
        "Persistent": "true",
    }
    assert dict(timer["Install"]) == {"WantedBy": "timers.target"}


def test_one_pinned_close_command_with_clean_environment_and_bounded_retries():
    config = parsed(aegis_timer.units(REVISION)["aegis-max-daily.service"])
    assert config.sections() == ["Unit", "Service"]
    unit, service = config["Unit"], config["Service"]
    assert unit["After"].split() == ["stocker-rc1-db.service", "stocker-rc1-capture.service",
                                     "testudo-repair.service", "testudo-close.service"]
    assert not {"Requires", "Wants", "Before"}.intersection(unit)
    assert unit["OnFailure"] == "testudo-attention.service"
    assert unit["StartLimitIntervalSec"] == "45min" and unit["StartLimitBurst"] == "2"
    assert service["Type"] == "oneshot" and service["Restart"] == "on-failure"
    assert service["RestartSec"] == "90s" and service["KillMode"] == "control-group"
    assert service["TimeoutStartSec"] == "10min" and service["TimeoutStopSec"] == "20s"
    assert service["WorkingDirectory"] == STATE and service["UMask"] == "0077"
    assert service["NoNewPrivileges"] == "yes" and service["LimitCORE"] == "0"
    assert not {"User", "Group", "EnvironmentFile", "Environment", "PassEnvironment"}.intersection(service)
    assert [k for k in service if k.startswith("Exec")] == ["ExecStart"]
    assert service["ExecStart"].split() == [
        "/usr/bin/env", "-i", "HOME=/home/stocker-testudo", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
        f"TMPDIR={STATE}", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1",
        f"{ROOT}/release-0a1c5525d/.venv/bin/python", "-IB",
        f"{ROOT}/research/max-{REVISION}/rebuild/deploy/aegis_daily.py", "close",
    ]


@pytest.mark.parametrize("revision", [None, b"a" * 40, "a" * 39, "A" * 40, "a" * 41,
                                      REVISION + "\n", "../" + "a" * 37, "f" * 38 + "%h"])
def test_reject_noncanonical_revision_and_path_injection(revision):
    with pytest.raises(ValueError, match="revision"):
        aegis_timer.units(revision)
