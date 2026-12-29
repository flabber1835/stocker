"""Render independently pinned dated or recurring Max PAPER workers."""

from pathlib import Path
import re

BASE = Path("/home/stocker-testudo/testudo")
WORK = BASE / "paper-state"
RUNTIME = BASE / "release-0a1c5525d/.venv/bin/python"
SCHEDULE = {
    "preflight": ("2026-12-28 17,19,21,23:45:00", "2026-12-29 08:45:00", "2026-12-29 09:20:00"),
    "open": ("2026-12-29 09:32:00",),
    "recover": ("2026-12-29 09:47:00", "2026-12-29 10:05:00"),
}
DAILY = {
    "preflight": ("Mon..Fri *-*-* 17,19,21,23:45:00", "Mon..Fri *-*-* 08:45:00", "Mon..Fri *-*-* 09:20:00"),
    "open": ("Mon..Fri *-*-* 09:32:00",),
    "recover": ("Mon..Fri *-*-* 09:47:00", "Mon..Fri *-*-* 10:05:00"),
}


def release(revision: str, pin: str) -> Path:
    if (type(revision) is not str or not re.fullmatch("[0-9a-f]{40}", revision)
            or type(pin) is not str or not re.fullmatch("[0-9a-f]{64}", pin)):
        raise ValueError("Expected an exact revision and mandate digest")
    return BASE / f"paper-{revision}"


def units(revision: str, pin: str, *, recurring=False) -> dict[str, bytes]:
    if type(recurring) is not bool:
        raise ValueError("Invalid Aegis schedule")
    label = "on exchange sessions" if recurring else "for December 29"
    runner = release(revision, pin) / "rebuild/deploy/aegis_paper_host.py"
    result = {}
    for action, times in (DAILY if recurring else SCHEDULE).items():
        name = f"aegis-max-paper-{action}"
        calendar = "\n".join(f"OnCalendar={when} America/New_York" for when in times)
        service = f"""[Unit]
Description=Aegis Max PAPER {action} {label}
OnFailure=testudo-attention.service
ConditionUser=stocker-testudo
ConditionPathExists=!{BASE.as_posix()}/max-switch.pending
Requires=stocker-rc1-db.service
After=stocker-rc1-db.service

[Service]
Type=oneshot
WorkingDirectory={WORK.as_posix()}
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
TimeoutStartSec={"13min" if action == "open" else "8min"}
TimeoutStopSec=20s
KillMode=control-group
Restart=no
ExecStart=/usr/bin/env -i HOME={BASE.parent.as_posix()} PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR={WORK.as_posix()} OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 {RUNTIME.as_posix()} -IB {runner.as_posix()} {action} {revision} {pin}
"""
        timer = f"""[Unit]
Description=Schedule Aegis Max PAPER {action} {label}
ConditionUser=stocker-testudo

[Timer]
Unit={name}.service
{calendar}
AccuracySec=1s
Persistent=false

[Install]
WantedBy=timers.target
"""
        result[name + ".service"] = service.encode("ascii")
        result[name + ".timer"] = timer.encode("ascii")
    return result
