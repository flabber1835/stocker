"""Read only selected properties of the rebuild's own systemd user units."""

from datetime import datetime, timezone
import os
import subprocess


TIMERS = ("inventory", "shadow", "capture", "replay", "backup", "backup-check", "repair", "watch")
OPENING = ("opening", "opening-watch")
PREFIX = "stocker-rc1-"
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
PROPERTIES = ("Id,LoadState,ActiveState,SubState,UnitFileState,NeedDaemonReload,"
              "Result,NextElapseUSecRealtime,Triggers")


def _units(opening):
    names = [f"{name}.{suffix}" for name in TIMERS for suffix in ("service", "timer")]
    names.extend(("db.service", "alert.service", "opening.timer", "opening.service"))
    if opening:
        names.extend(("opening-watch.timer", "opening-watch.service"))
    runtime = f"/run/user/{os.getuid()}"
    result = subprocess.run(
        ["/usr/bin/systemctl", "--user", "--no-pager", "show", "--all", "--timestamp=utc", "--property=" + PROPERTIES,
         *(PREFIX + name for name in names)],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC", "XDG_RUNTIME_DIR": runtime,
             "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus"},
        timeout=4, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE)
    if result.returncode not in (0, 4) or len(result.stdout) > 131072:
        raise ValueError()
    rows = {}
    for block in result.stdout.decode("ascii").strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines())
        name = fields["Id"]
        key = name.removeprefix(PREFIX)
        if not name.startswith(PREFIX) or key not in names or key in rows:
            raise ValueError()
        rows[key] = fields
    if rows.keys() != set(names):
        raise ValueError()
    return rows


def _ready(row, *, result="success"):
    return (row.get("LoadState") == "loaded" and row.get("NeedDaemonReload") == "no"
            and row.get("Result") == result)


def _scheduled(rows, name, now):
    row = rows[name + ".timer"]
    if (not _ready(row) or row.get("UnitFileState") != "enabled" or row.get("ActiveState") != "active"
            or row.get("Triggers") != PREFIX + name + ".service"):
        return False
    if row.get("SubState") == "running":
        return rows[name + ".service"].get("ActiveState") in {"active", "activating"}
    try:
        value = row["NextElapseUSecRealtime"]
        stamp = datetime.fromisoformat(value[4:-4])
        canonical = f"{WEEKDAYS[stamp.weekday()]} {stamp.isoformat(' ', timespec='seconds')} UTC"
        return (row.get("SubState") == "waiting" and stamp.tzinfo is None and value == canonical
                and stamp.replace(tzinfo=timezone.utc) > now)
    except (ValueError, KeyError):
        return False


def _service(row):
    if row["Id"] in {PREFIX + "repair.service", PREFIX + "backup-check.service"}:
        if _ready(row, result="exec-condition"):
            return row.get("ActiveState") == "inactive" and row.get("SubState") == "dead"
    return _ready(row) and row.get("ActiveState") in {"inactive", "active", "activating", "deactivating"}


def _group(names, check, healthy):
    bad = [name for name in names if not check(name)]
    return (False, ", ".join(bad)) if bad else (True, healthy)


def check(now, opening):
    """A missing or malformed response never proves that an opening is disabled."""
    rows = _units(opening)
    db = rows["db.service"]
    running = (_ready(db) and db.get("UnitFileState") == "enabled" and db.get("ActiveState") == "active"
               and db.get("SubState") == "running")
    if opening:
        ready = _group(OPENING, lambda name: _scheduled(rows, name, now) and _service(rows[name + ".service"]),
                       "scheduled")
    else:
        timer = rows["opening.timer"]
        off = (timer.get("ActiveState") == rows["opening.service"].get("ActiveState") == "inactive"
               and (timer.get("LoadState") == "not-found"
                    or timer.get("UnitFileState") in {"disabled", "masked"}))
        ready = (off, "disabled" if off else "check opening activation")
    return {
        "manager": (True, "responding"),
        "database": (running, "running" if running else "not ready"),
        "timers": _group(TIMERS, lambda name: _scheduled(rows, name, now), "scheduled"),
        "services": _group((*TIMERS, "alert"), lambda name: _service(rows[name + ".service"]), "healthy"),
        "opening": ready,
    }
