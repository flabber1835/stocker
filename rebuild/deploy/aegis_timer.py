"""Render only the Aegis Max research user units. No host operations."""

import re

_HOME = "/home/stocker-testudo"
_ROOT = f"{_HOME}/testudo"
_PYTHON = f"{_ROOT}/release-0a1c5525d/.venv/bin/python"
_STATE = f"{_ROOT}/research/max-state"


def units(revision: str) -> dict[str, bytes]:
    """Pin one isolated research close command to a full Git revision."""
    if type(revision) is not str or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Expected a full lowercase Aegis Max revision")
    runner = f"{_ROOT}/research/max-{revision}/rebuild/deploy/aegis_daily.py"
    service = f"""[Unit]
Description=Aegis Max daily research close
OnFailure=testudo-attention.service
ConditionUser=stocker-testudo
ConditionPathExists=!{_ROOT}/max-switch.pending
After=stocker-rc1-db.service stocker-rc1-capture.service testudo-repair.service testudo-close.service
StartLimitIntervalSec=45min
StartLimitBurst=2

[Service]
Type=oneshot
WorkingDirectory={_STATE}
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
Nice=10
TimeoutStartSec=10min
TimeoutStopSec=20s
KillMode=control-group
Restart=on-failure
RestartSec=90s
ExecStart=/usr/bin/env -i HOME={_HOME} PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR={_STATE} OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 {_PYTHON} -IB {runner} close
"""
    timer = b"""[Unit]
Description=Schedule Aegis Max after the Testudo research close
ConditionUser=stocker-testudo

[Timer]
Unit=aegis-max-daily.service
OnCalendar=Mon..Fri *-*-* 17,19,21,23:20:00 America/New_York
AccuracySec=1s
Persistent=true

[Install]
WantedBy=timers.target
"""
    return {"aegis-max-daily.service": service.encode("ascii"), "aegis-max-daily.timer": timer}
