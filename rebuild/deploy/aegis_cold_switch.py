"""Replace only the isolated Max directories, with a bounded rollback generation."""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

from deploy import aegis_paper_source as pins, aegis_paper_timer as timer, aegis_timer, release_digest
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require

PAPER = "6e9c7b0c6ba20282df3d069c2a314c291e53635f"
PAPER_APP = "8c10380e585d542ff7c89ffb9884f546ca6356cacc1274576a10553175a99507"
DAILY_DIR = "research/max-" + pins._REVISION
PAPER_DIR = "paper-" + PAPER
PATHS = (DAILY_DIR, "research/max-state", PAPER_DIR, "paper-state")
UNITS = timer.BASE.parent / ".config/systemd/user"
JOBS = ("aegis-max-daily", "aegis-max-paper-preflight", "aegis-max-paper-open",
        "aegis-max-paper-recover", "aegis-max-display")
TIMERS = [job + ".timer" for job in JOBS]
DISPLAY = {"service": "41057041be1afeae2b4da2b7315233cefe965c0ed3bd6889af718c296c9179a2",
           "timer": "728806d1fc30ed76f1ebe96a358e0225d8480479c69aef78b4c8f16d39287b94"}


def private(path: Path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == os.getuid() and info.st_mode == 0o40700)


def materialize(archive, target, revision, expected):
    """Check both tree content and modes before importing any release code."""
    private(target.parent)
    target.mkdir(mode=0o700)
    with ZipFile(archive) as z:
        names = z.namelist()
        require(0 < len(names) <= 512 and len(names) == len(set(names))
                and sum(e.file_size for e in z.infolist()) <= 8 << 20)
        for name in names:
            require(name in ("APP_SHA256", "REVISION", "rebuild/stocker_batch/aegis_history.json",
                             "rebuild/stocker_batch/aegis_successions.json",
                             "rebuild/stocker_batch/aegis_instruments.json") or
                    re.fullmatch(r"rebuild/(deploy|stocker_batch)/[A-Za-z0-9_]+\.py", name))
            out = target / name
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            private(out.parent)
            log.write(out, z.read(name))
    require(log.read(target / "APP_SHA256") == (expected + "\n").encode()
            and log.read(target / "REVISION") == (revision + "\n").encode()
            and release_digest.application(target) == expected)


def _sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _move(src, dst):
    private(src.parent)
    private(dst.parent)
    require(not os.path.lexists(dst) and not src.is_symlink() and src.stat().st_dev == dst.parent.stat().st_dev)
    src.rename(dst)


def publish(base, stage, backup, verify, *, replace):
    """Call under the account and writer locks. Reverse failed renames in order."""
    for path in (base, base / "research", stage, stage / "research"):
        private(path)
    require(stage.parent == backup.parent == base and stage != backup and not os.path.lexists(backup))
    for name in PATHS:
        private(stage / name)
        if replace:
            private(base / name)
        else:
            require(not os.path.lexists(base / name))
    backup.mkdir(mode=0o700)
    (backup / "research").mkdir(mode=0o700)
    moved = []
    try:
        for name in PATHS:
            if replace:
                _move(base / name, backup / name)
                moved.append((base / name, backup / name))
            _move(stage / name, base / name)
            moved.append((stage / name, base / name))
        for directory in (base, base / "research", backup, backup / "research"):
            _sync(directory)
        if replace:
            require(not os.path.lexists(backup / "paper-state/HOLD"))
        verify()
        require(not os.path.lexists(base / "paper-state/HOLD"))
        if replace:
            require(not os.path.lexists(backup / "paper-state/HOLD"))
    except BaseException:
        hold = os.path.lexists(base / "paper-state/HOLD")
        for old, new in reversed(moved):
            _move(new, old)
        if replace and hold and not os.path.lexists(base / "paper-state/HOLD"):
            log.write(base / "paper-state/HOLD", b"Hold retained after interrupted replacement\n")
        _sync(base / "research")
        _sync(base)
        raise


def control(*args):
    runtime = "/run/user/" + str(os.getuid())
    env = dict(PATH="/usr/bin:/bin", HOME=str(timer.BASE.parent), XDG_RUNTIME_DIR=runtime,
               DBUS_SESSION_BUS_ADDRESS="unix:path=" + runtime + "/bus")
    return subprocess.run(["/usr/bin/systemctl", "--user", *args], env=env, timeout=30,
                          check=True, capture_output=True, text=True).stdout.strip()


def _show(name):
    raw = control("show", name, "--all", "--timestamp=utc", "-p",
                  "ActiveState,UnitFileState,FragmentPath,DropInPaths,NeedDaemonReload,"
                  "LoadState,Result,SubState,Triggers,NextElapseUSecRealtime")
    fields = dict(row.split("=", 1) for row in raw.splitlines())
    require(fields["FragmentPath"] == str(UNITS / name) and fields["DropInPaths"] == ""
            and fields["NeedDaemonReload"] == "no")
    return fields


def schedule(pin, *, running, recurring=False):
    expected = aegis_timer.units(pins._REVISION) | timer.units(PAPER, pin, recurring=recurring)
    for name, data in expected.items():
        require(log.read(UNITS / name) == data)
    for suffix, digest in DISPLAY.items():
        require(log.digest(log.read(UNITS / ("aegis-max-display." + suffix))) == digest)
    for job in JOBS:
        spec = _show(job + ".timer")
        require(spec["UnitFileState"] == "enabled" and spec["ActiveState"] == ("active" if running else "inactive"))
        worker = _show(job + ".service")
        if running:
            require(all(unit["LoadState"] == "loaded" and unit["Result"] == "success"
                        for unit in (spec, worker)))
            require(worker["ActiveState"] in ("active", "activating", "inactive")
                    and spec["Triggers"] == job + ".service")
            if spec["SubState"] == "running":
                require(worker["ActiveState"] in ("active", "activating"))
            else:
                stamp = datetime.strptime(spec["NextElapseUSecRealtime"], "%a %Y-%m-%d %H:%M:%S UTC")
                require(spec["SubState"] == "waiting"
                        and stamp.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc))
        else:
            require(worker["ActiveState"] == "inactive")


def identities():
    result = []
    for name in PATHS:
        directory = timer.BASE / name
        private(directory)
        stat = directory.lstat()
        result.append((stat.st_dev, stat.st_ino))
    return tuple(result)


@contextmanager
def paused(pin, *, replace=True):
    """Stop timers only. Never stop an executing worker or launch an order service."""
    schedule(pin, running=replace)
    before = identities() if replace else None
    marker = timer.BASE / "max-switch.pending"
    require(not os.path.lexists(marker))
    # The user manager can start enabled timers after a power cycle. All financial
    # and daily units check this durable fence independently of timer state.
    log.write(marker, pin.encode("ascii"))
    completed = False
    try:
        if replace:
            control("stop", *TIMERS)
            schedule(pin, running=False)
        yield
        completed = True
    finally:
        # Never restore a timer over an incomplete tree or an interrupted rename.
        if completed or replace:
            after = identities()
            if replace:
                require(all(a != b for a, b in zip(before, after)) if completed else after == before)
            require(log.digest(log.read(timer.WORK / "mandate.json")) == pin)
            require(not os.path.lexists(timer.WORK / "HOLD"))
            require(log.read(marker) == pin.encode("ascii"))
            control("start", *TIMERS)
            schedule(pin, running=True)
            require(identities() == after and log.digest(log.read(timer.WORK / "mandate.json")) == pin
                    and not os.path.lexists(timer.WORK / "HOLD") and log.read(marker) == pin.encode("ascii"))
            marker.unlink()
            _sync(timer.BASE)
