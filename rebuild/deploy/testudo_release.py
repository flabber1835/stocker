"""Render a disabled Testudo deployment. No installation or service management."""

from pathlib import Path
import re

from deploy.rc1_files import require

ROOT = Path("/home/stocker-testudo/testudo")
_RUNTIME = ROOT / "release-0a1c5525d/.venv/bin/python"
_AFTER = {"close": "stocker-rc1-db", "backup": "testudo-close", "check": "testudo-backup"}
_RULES = b"local postgres rc1_owner peer map=rc1\nlocal planning rc1_shadow peer map=rc1\nlocal paper rc1_paper peer map=rc1\n"


def access(current: bytes) -> bytes:
    """Preserve the exact existing rules and add a single local shadow connection."""
    target = _RULES + b"local testudo_shadow rc1_shadow peer map=rc1\n"
    require(current in (_RULES, target))
    return target


def directory(revision: str) -> Path:
    require(re.fullmatch("[a-f0-9]{40}", revision))
    return ROOT / "research" / f"weekend-{revision}"


def render(revision: str) -> dict[str, bytes]:
    """User services run only the non-trading host, under stocker-testudo."""
    host = directory(revision) / "rebuild/deploy/testudo_host.py"
    units = {"testudo-attention.service": b"""[Unit]
Description=Record a local Testudo warning
[Service]
Type=oneshot
UMask=0077
NoNewPrivileges=yes
ExecStart=/usr/bin/touch -- %h/TESTUDO-ATTENTION
ExecStart=/usr/bin/logger -p user.err -t testudo "Testudo shadow needs attention. Check the failed user unit."
"""}
    for action, previous in _AFTER.items():
        name = f"testudo-{action}"
        units[f"{name}.service"] = f"""[Unit]
Description=Testudo shadow {action}
After={previous}.service
Wants={previous}.service
OnFailure=testudo-attention.service
[Service]
Type=oneshot
UMask=0077
Nice=10
NoNewPrivileges=yes
TimeoutStartSec=15min
ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 {_RUNTIME} -IB {host} {action}
""".encode()
    units["testudo-check.timer"] = b"""[Unit]
Description=Schedule Testudo shadow close, backup and verification
[Timer]
OnCalendar=Mon..Fri *-*-* 17,19,21,23:05:00 America/New_York
AccuracySec=1s
Persistent=true
[Install]
WantedBy=timers.target
"""
    retry = host.with_name("testudo_retry.py")
    units["testudo-repair.service"] = f"""[Unit]
Description=Recover missing Testudo market observations
Wants=stocker-rc1-db.service
After=stocker-rc1-db.service stocker-rc1-capture.service
Before=testudo-close.service
OnFailure=testudo-attention.service
[Service]
Type=oneshot
UMask=0077
Nice=10
NoNewPrivileges=yes
TimeoutStartSec=15min
ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 {_RUNTIME} -IB {retry}
""".encode()
    units["testudo-repair.timer"] = b"""[Unit]
Description=Retry missing Testudo market observations
[Timer]
OnCalendar=Mon..Fri *-*-* 17,18,20,22:25:00 America/New_York
AccuracySec=1s
Persistent=true
[Install]
WantedBy=timers.target
"""
    return units
