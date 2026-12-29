"""Render a separate, unprivileged observer with no dependency from any trading unit."""

from pathlib import PurePosixPath
import re

NAME = "aegis-max-notifications"


def units(revision, destination):
    path = PurePosixPath(destination)
    if (not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision)
            or len(path.parts) != 10 or path.parts[:4] != ("/", "mnt", "c", "Users")
            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", path.parts[4])
            or path.parts[-5:] != ("AppData", "Local", "AegisMax", "state", "health.json")):
        raise ValueError("Expected a pinned Aegis Max display and dedicated health path")
    service = f"""[Unit]
Description=Observe Aegis Max scheduled checks for private notifications
ConditionUser=stocker-testudo
ConditionPathExists=!%h/testudo/max-switch.pending

[Service]
Type=oneshot
WorkingDirectory=%h/testudo/display
UMask=0077
NoNewPrivileges=yes
Nice=16
TimeoutStartSec=40s
TimeoutStopSec=5s
LimitCORE=0
Restart=no
ExecStart=/usr/bin/env -i HOME=%h XDG_RUNTIME_DIR=%t DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 %h/testudo/release-0a1c5525d/.venv/bin/python -IB %h/testudo/display/{revision}/max_health.py {path}
"""
    timer = f"""[Unit]
Description=Check Aegis Max job outcomes each minute
ConditionUser=stocker-testudo

[Timer]
Unit={NAME}.service
OnCalendar=*-*-* *:*:24
AccuracySec=3s
Persistent=false

[Install]
WantedBy=timers.target
"""
    return {NAME + ".service": service.encode("ascii"), NAME + ".timer": timer.encode("ascii")}
