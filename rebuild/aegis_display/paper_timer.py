"""Render a private display observer independently of any order worker."""

import re

NAME = "aegis-max-display-paper"


def units(display, revision, pin, app):
    for value, digits in ((display, 40), (revision, 40), (pin, 64), (app, 64)):
        if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{%d}" % digits, value):
            raise ValueError("Invalid release or digest")
    service = f"""[Unit]
Description=Read Aegis Max PAPER positions, fills and next-session preview
ConditionUser=stocker-testudo
ConditionPathExists=!%h/testudo/max-switch.pending
Wants=stocker-rc1-db.service
After=stocker-rc1-db.service

[Service]
Type=oneshot
WorkingDirectory=%h/testudo/display
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
Nice=12
TimeoutStartSec=2min
TimeoutStopSec=10s
KillMode=control-group
Restart=no
ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 %h/testudo/release-0a1c5525d/.venv/bin/python -IB %h/testudo/display/{display}/paper_snapshot.py {revision} {pin} {app}
"""
    timer = f"""[Unit]
Description=Refresh the private Aegis Max PAPER observation
ConditionUser=stocker-testudo

[Timer]
Unit={NAME}.service
OnCalendar=*-*-* 00..08,11..23:07,37:00 America/New_York
OnCalendar=*-*-* 09:07,37,57:00 America/New_York
OnCalendar=*-*-* 10:17,37:00 America/New_York
AccuracySec=5s
Persistent=false

[Install]
WantedBy=timers.target
"""
    return {NAME + ".service": service.encode("ascii"), NAME + ".timer": timer.encode("ascii")}
