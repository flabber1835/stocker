"""Switch only the output pair and the data-only backup timer on the original WSL host."""

from datetime import datetime
import fcntl
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import envelope
from aegis_display import health_units
from deploy import aegis_cold_switch as cold
from stocker_batch.json_fields import unique_keys

HOME = Path("/home/stocker-testudo")
BASE = HOME / "testudo"
UNITS = HOME / ".config/systemd/user"
ENVIRONMENT = BASE / "display/paths.env"
RUNTIME = BASE / "release-0a1c5525d/.venv/bin/python"
BRIDGE = "aegis-max-backup-bridge"
DISPLAY = "aegis-max-display"
HEALTH = health_units.NAME
REQUEST = Path("/mnt/c/ProgramData/AegisMaxTransfer53/Inbox/request.json")
TIMERS = (DISPLAY + ".timer", HEALTH + ".timer")


def require(condition):
    if not condition:
        raise ValueError("Unexpected support installation")


def destination(user):
    require(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9_-])?", user)
            and not re.match(r"(?:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\.|$)", user, re.I))
    return Path("/mnt/c/Users") / user / "AppData/Local/AegisMax/state/view.json"


def render(user, revision):
    require(re.fullmatch(r"[0-9a-f]{40}", revision) and user.lower() != "aegissvc")
    app = destination(user).parents[2] / "AegisMaxBackup" / ("app-" + revision) / "rebuild/aegis_backup"
    return {
        UNITS / (BRIDGE + ".service"): f"""[Unit]
Description=Handle a single requested Aegis backup
ConditionUser=stocker-testudo
ConditionPathExists={REQUEST}
After=stocker-rc1-db.service

[Service]
Type=oneshot
WorkingDirectory=%h/testudo
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
Nice=15
TimeoutStartSec=40min
Restart=no
ExecStart=/usr/bin/env -i HOME=%h PATH=/usr/bin:/bin LANG=C.UTF-8 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 {RUNTIME} -IB {app}/archive_bridge.py
""".encode("ascii"),
        UNITS / (BRIDGE + ".timer"): b"""[Unit]
Description=Check for a pending Aegis backup exchange
ConditionUser=stocker-testudo

[Timer]
OnCalendar=*-*-* *:*:00,30
AccuracySec=2s
Persistent=false

[Install]
WantedBy=timers.target
"""}


def checked(path, *, windows=False):
    info = envelope._regular(path, (1 << 20) if windows else 8192, private=False)
    require(windows or (info.st_uid == os.getuid() and not info.st_mode & 0o077))
    out = BytesIO()
    envelope._snapshot(path, info, out)
    return out.getvalue()


def pair(original, target, data):
    require(original != target and data.count(b"DESTINATION=") == 1)
    match = re.fullmatch(rb"PROJECTOR=/home/stocker-testudo/testudo/display/([a-f0-9]{40})/project.py\n"
                         rb"DESTINATION=" + re.escape(str(destination(original)).encode()) + rb"\n", data)
    require(match)
    dest = destination(target)
    return {ENVIRONMENT: data.replace(str(destination(original)).encode(), str(dest).encode()),
            UNITS / (HEALTH + ".service"): health_units.units(match[1].decode(), str(dest.with_name("health.json")))[HEALTH + ".service"]}


def bus():
    runtime = "/run/user/" + str(os.getuid())
    return dict(PATH="/usr/bin:/bin", HOME=str(HOME), XDG_RUNTIME_DIR=runtime,
                DBUS_SESSION_BUS_ADDRESS="unix:path=" + runtime + "/bus")


def control(*args):
    return subprocess.check_output(["/usr/bin/systemctl", "--user", *args], env=bus(),
                                   text=True, timeout=150, stderr=subprocess.PIPE).strip()


def idle(unit):
    name = unit + ".service"
    state = control("show", "-p", "ActiveState", "--value", name)
    return state == "inactive" or (state == "failed" and
                                   all(control("show", "-p", p, "--value", name) == "0"
                                       for p in ("MainPID", "ControlPID")))


def scheduled(unit):
    timer = cold._show(unit + ".timer")
    worker = cold._show(unit + ".service")
    require(timer["UnitFileState"] == "enabled" and timer["ActiveState"] == "active"
            and timer["Triggers"] == unit + ".service" and timer["Result"] == "success"
            and timer["LoadState"] == worker["LoadState"] == "loaded")


def drain():
    control("stop", *TIMERS)
    for _ in range(130):
        if idle(DISPLAY) and idle(HEALTH):
            return
        time.sleep(1)
    raise TimeoutError("Output worker still active")


def replace(path, before, after):
    if after is None:
        require(checked(path) == before)
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(after)
        out.flush()
        os.fsync(out.fileno())
    tmp = Path(out.name)
    try:
        if before is None:
            os.link(tmp, path)
        else:
            require(checked(path) == before)
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def outputs(dest, *, started=None, previous=None):
    # A condition-skipped oneshot can exit successfully without publishing.
    for path, age in ((dest, 900), (dest.with_name("health.json"), 120)):
        if previous and path in previous:
            # Both installed workers publish by atomic replace. A copied
            # preflight file can have the same second-resolution timestamp.
            require(not os.path.samestat(previous[path], path.lstat()))
        data = json.loads(checked(path, windows=True), object_pairs_hook=unique_keys)
        stamp = datetime.fromisoformat(data["observed"])
        require(stamp.tzinfo is not None and 0 <= time.time() - stamp.timestamp() <= age
                and (started is None or stamp.timestamp() >= int(started)))
        if path == dest:
            require(len(data["slots"]) == 20 and "paper" in data and "session" in data)
        else:
            require(data.keys() == {"observed", "issues", "filled"} and type(data["issues"]) is list)


def available():
    require(not os.path.lexists(REQUEST) and not os.path.lexists(BASE / "max-switch.pending"))


def transition(user, revision, operation):
    require(operation in {"Check", "Switch", "Verify", "Rollback", "CheckRollback"})
    bridge = render(user, revision)
    installed = destination(user).parents[2] / "AegisMaxBackup" / ("app-" + revision) / "rebuild/aegis_backup"
    require(Path(__file__).resolve(strict=True) == installed / "support_linux.py"
            and envelope.STAGE == installed.parents[2] / "stage")
    envelope._regular(installed / "archive_bridge.py", 1 << 20, private=False)
    available()
    undo = operation in ("Rollback", "Verify", "CheckRollback")
    prior, next_user = ("AegisSvc", user) if undo else (user, "AegisSvc")
    new = pair(prior, next_user, checked(ENVIRONMENT))
    old = pair(next_user, prior, new[ENVIRONMENT])
    for path, expected in old.items():
        require(checked(path) == expected)
    for suffix, digest in cold.DISPLAY.items():
        require(sha256(checked(UNITS / (DISPLAY + "." + suffix))).hexdigest() == digest)
    health_timer = HEALTH + ".timer"
    require(checked(UNITS / health_timer) == health_units.units("0" * 40, str(
        destination(prior).with_name("health.json")))[health_timer])
    for path, raw in bridge.items():
        require(checked(path) == raw if undo else not os.path.lexists(path))
    scheduled(DISPLAY)
    scheduled(HEALTH)
    if undo:
        scheduled(BRIDGE)
        require(idle(BRIDGE))
    if operation == "Verify":
        outputs(destination(prior))
        return

    dest = destination(next_user)
    require(dest.parent.resolve(strict=True) == dest.parent and dest.parent.is_dir())
    with tempfile.NamedTemporaryFile(dir=dest.parent):
        pass
    service = HEALTH + ".service"
    with tempfile.TemporaryDirectory(dir="/var/tmp") as folder:
        paths = []
        for file, data in {**bridge, UNITS / service: new[UNITS / service]}.items():
            path = Path(folder) / file.name
            path.write_bytes(data)
            paths.append(path)
        subprocess.run(["/usr/bin/systemd-analyze", "--user", "verify", *paths], env=bus(),
                       check=True, capture_output=True, timeout=30)
    if operation in ("Check", "CheckRollback"):
        return

    timer = BRIDGE + ".timer"
    writes = []
    changed_timer = False
    try:
        drain()
        available()
        if undo:
            changed_timer = True
            control("disable", "--now", timer)
            require(idle(BRIDGE))
            available()
        for path, value in {**new, **bridge}.items():
            before = old.get(path) if path not in bridge else (value if undo else None)
            after = None if undo and path in bridge else value
            replace(path, before, after)
            writes.append((path, before, after))
        control("daemon-reload")
        available()
        previous = {path: envelope._regular(path, 1 << 20, private=False)
                    for path in (dest, dest.with_name("health.json")) if os.path.lexists(path)}
        started = time.time()
        control("start", DISPLAY + ".service")
        # The notification worker checks the display schedule itself.
        control("start", DISPLAY + ".timer")
        control("start", service)
        control("start", HEALTH + ".timer")
        scheduled(DISPLAY)
        scheduled(HEALTH)
        outputs(dest, started=started, previous=previous)
        available()
        if not undo:
            for name in (BRIDGE + ".service", timer):
                require(cold._show(name)["LoadState"] == "loaded")
            changed_timer = True
            control("enable", "--now", timer)
            scheduled(BRIDGE)
    except (Exception, KeyboardInterrupt):
        # The original output timers must be restarted even if a config
        # write, reload, refresh or bridge registration failed part-way.
        try:
            if changed_timer and not undo:
                control("disable", "--now", timer)
                require(idle(BRIDGE))
            if writes:
                drain()
                for path, before, after in reversed(writes):
                    replace(path, after, before)
                control("daemon-reload")
            if changed_timer and undo:
                control("enable", "--now", timer)
                scheduled(BRIDGE)
        finally:
            control("start", *TIMERS)
        raise


def switch(user, revision, operation):
    require(UNITS.resolve(strict=True) == UNITS)
    fd = os.open(UNITS, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        transition(user, revision, operation)
    finally:
        os.close(fd)


def main():
    try:
        os.umask(0o077)
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
                and os.getuid() == os.geteuid() == 1002 and Path.home() == HOME
                and Path(sys.executable) == RUNTIME and len(sys.argv) == 4)
        switch(*sys.argv[1:])
        return 0
    except Exception as error:
        import traceback
        stack = traceback.extract_tb(error.__traceback__)
        site = next((f for f in reversed(stack) if f.filename == __file__ and f.name != "require"), stack[0])
        print("Blocked Linux support transition", site.lineno)
        return 1


if __name__ == "__main__":
    sys.exit(main())
