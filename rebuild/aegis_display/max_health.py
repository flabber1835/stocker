"""Private heartbeat for a passive dashboard. No account, database or order access."""

from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo


BASE = Path("/home/stocker-testudo/testudo")
MODEL = BASE / "research/max-state"
FENCE = BASE / "max-switch.pending"
FIRST = date(2026, 12, 29)  # First authorized opening of the installed recurring mandate.
NY = ZoneInfo("America/New_York")
UNITS = {
    "close": "aegis-max-daily",
    "preflight": "aegis-max-paper-preflight",
    "open": "aegis-max-paper-open",
    "recover": "aegis-max-paper-recover",
    "paper": "aegis-max-display-paper",
    "display": "aegis-max-display",
}
# Allow the bounded worker timeout, plus the daily job's single retry.
LIMIT = {"close": 23, "preflight": 9, "open": 14, "recover": 9}
ACTION_ERRORS = {
    "AEGIS_DELIVERY_UNPROVEN", "AEGIS_ACTION_DATE", "RC1_ACTION_SCOPE_UNPROVEN",
    "RC1_ACTION_DATE_INVALID", "RC1_ACTION_CAPTURE_MISSING", "TESTUDO_PRIOR_ACTION_CONFLICT",
    "TESTUDO_ANNOUNCEMENT_CONFLICT", "AEGIS_PAYMENT_UNPROVEN",
}


def require(ok):
    if not ok:
        raise ValueError("Invalid monitor evidence")


def _run(*args):
    return subprocess.check_output(args, timeout=8, text=True, stderr=subprocess.DEVNULL).strip()


def _units():
    keys = "Id,ActiveState,LoadState,UnitFileState,NeedDaemonReload,Result,Triggers"
    names = [n + ext for n in UNITS.values() for ext in (".timer", ".service")]
    raw = _run("/usr/bin/systemctl", "--user", "show", "--all", "-p", keys, *names)
    states = {}
    for block in raw.split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines())
        states[props["Id"]] = props
    return states


def _events(since, now):
    # Journal-owned unit and transport fields, never text copied from another service.
    jobs = {UNITS[k] + ".service": k for k in LIMIT}
    args = [arg for unit in jobs for arg in ("-u", unit)]
    raw = _run("/usr/bin/journalctl", "--user", "--no-pager", *args, "--all", "-o", "json",
               "--output-fields=_SYSTEMD_USER_UNIT,_TRANSPORT,__REALTIME_TIMESTAMP,MESSAGE",
               "--since=@" + str(int(since.timestamp())), "-n", "512")
    events = []
    for line in raw.splitlines():
        row = json.loads(line)
        job = jobs.get(row.get("_SYSTEMD_USER_UNIT"))
        if not job or row.get("_TRANSPORT") != "stdout":
            continue
        stamp = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"]) / 1e6, timezone.utc).astimezone(NY)
        message = row.get("MESSAGE")
        if not since <= stamp <= now or not isinstance(message, str):
            continue
        if job == "close" and message.startswith(("AEGIS_DAILY_REVIEW_REQUIRED", "AEGIS_DAILY_BUSY")):
            events.append((job, stamp, {"stage": message.partition(" ")[2]}))
        elif message.startswith("{"):
            data = json.loads(message)
            if isinstance(data, dict):
                events.append((job, stamp, data))
    return sorted(events, key=lambda record: record[1])


def schedule(now, calendar):
    """Most recent exchange sessions, including an evening across a weekend or holiday."""
    day = calendar.date_to_session(now.date(), direction="previous").date()
    slots = {k: [] for k in LIMIT}
    for session in (calendar.previous_session(day).date(), day):
        upcoming = calendar.next_session(session).date()

        def add(job, hour, minute, target):
            stamp = datetime.combine(session, time(hour, minute), NY)
            if stamp <= now:
                slots[job].append((stamp, str(target)))

        if session >= FIRST:
            add("preflight", 8, 45, session)
            add("preflight", 9, 20, session)
            add("open", 9, 32, session)
            add("recover", 9, 47, session)
            add("recover", 10, 5, session)
        if upcoming >= FIRST:
            for hour in (17, 19, 21, 23):
                add("close", hour, 20, session)
                add("preflight", hour, 45, upcoming)
    return slots


def _success(job, report, target):
    if job == "close":
        return (report.get("session") == target and report.get("voters") == 60
                and report.get("trading_enabled") is False)
    return (report.get("opening") == target and report.get("unknown_orders", 0) == 0
            and report.get("status") == ("ready" if job == "preflight" else "verified"))


def _inspect(job, slots, now, events, running):
    # Never mistake a previous successful run for the current one. Keep an earlier
    # fault through a retry until we actually see a replacement result.
    for start, target in reversed(slots):
        end = start + timedelta(minutes=LIMIT[job])
        runs = [report for key, at, report in events if key == job and start <= at <= end]
        if runs:
            report = runs[-1]
            if not _success(job, report, target):
                return target, report
            return target, None
        if now >= end or (not running and now >= start + timedelta(minutes=2)):
            return target, {}
    return None, None


def _late_recovery(now, slots, events, target, prior):
    """Only a later independent recovery can settle a counted partial opening."""
    if not slots or not prior:
        return None
    start, day = slots[-1]
    if (start.time() != time(10, 5) or day != target or prior.get("opening") != day
            or prior.get("status") != "partial" or type(prior.get("unknown_orders")) is not int
            or prior["unknown_orders"] != 0):
        return None
    purchases, sales, partial = prior.get("purchases"), prior.get("sales", 0), prior.get("filled")
    if (not all(type(n) is int and n >= 0 for n in (purchases, sales, partial))
            or not 0 < partial < purchases + sales <= 100):
        return None
    end = start + timedelta(minutes=LIMIT["recover"])
    later = [(job, at, report) for job, at, report in events
             if job in ("open", "recover") and end < at <= now and at.date() == start.date()]
    if not later:
        return None
    job, at, report = later[-1]
    # Verified re-entry reports only the final fill count after full account
    # reconciliation. The scheduled partial supplies the original funded total.
    if (job == "recover" and at.time() < time(16) and _success(job, report, target)
            and type(report.get("unknown_orders", 0)) is int
            and type(report.get("filled")) is int and report["filled"] == purchases + sales
            and report.get("purchases", purchases) == purchases and report.get("sales", sales) == sales
            and "reason" not in report):
        return report
    return None


def _action_dates(accepted, events):
    """Only the accepted close's unsupported actions, grouped by economic date."""
    dates = {}
    for job, _, report in events:
        if (job == "close" and _success(job, report, accepted["session"])
                and report.get("lineage") == accepted["lineage"]):
            warnings = report.get("input_warnings")
            items = warnings.get("AEGIS_ACTION_REVIEW") if isinstance(warnings, dict) else None
            if isinstance(items, list):
                for line in items:
                    if isinstance(line, str) and re.fullmatch(r"\d{4}-\d\d-\d\d [A-Z][A-Z0-9.-]{0,14}", line):
                        dates.setdefault(line[:10], set()).add(line[11:])
    return dates


def assess(now, slots, states, events, accepted, attention, held, main=frozenset()):
    issues = set()
    if attention:
        issues.add("close")
    if held:
        issues.add("hold")
    faults = {}
    verified = set()
    late = None
    for job, name in UNITS.items():
        timer, worker = states.get(name + ".timer", {}), states.get(name + ".service", {})
        if (timer.get("ActiveState") != "active" or timer.get("UnitFileState") != "enabled"
                or timer.get("Triggers") != name + ".service" or timer.get("Result") != "success"
                or any(x.get("LoadState") != "loaded" or x.get("NeedDaemonReload") != "no"
                       for x in (worker, timer))):
            issues.add("schedule")
        failed = worker.get("ActiveState") == "failed" or worker.get("Result") != "success"
        if job not in LIMIT:
            if failed:
                issues.add("paper" if job == "paper" else "schedule")
            continue
        target, failure = _inspect(job, slots[job], now, events, worker.get("ActiveState") in {"active", "activating"})
        if job == "recover" and not failed and worker.get("ActiveState") == "inactive":
            late = _late_recovery(now, slots[job], events, target, failure)
            if late is not None:
                failure = None
        if failed or failure is not None:
            faults[job] = (target, failure or {})
        elif target and job in {"recover", "open"}:
            verified.add(target)
        if job == "close" and target and accepted["session"] < target:
            issues.add("close")

    # A verified recovery of the same opening clears the earlier incident.
    # Carry a short-lived failure for three polls even if its retry was immediate.
    flagged = _action_dates(accepted, events)
    filled = None
    overdue = False
    for job, at, report in events:
        for start, target in reversed(slots[job]):
            if not (start <= at <= start + timedelta(minutes=LIMIT[job])
                    or job == "recover" and report is late and report["opening"] == target):
                continue
            if now - at <= timedelta(minutes=3) and not _success(job, report, target):
                issues.add(job)
                if report.get("opening") == target and report.get("reason") in ACTION_ERRORS:
                    issues.add("corporate")
            if job in ("open", "recover") and _success(job, report, target):
                # Only a newer verified account observation can clear an overdue
                # right. Never infer a missed payment from a holiday rollover.
                due = report.get("earliest_payment")
                pending = report.get("pending_payments")
                overdue = (type(pending) is int and 0 < pending and isinstance(due, str)
                           and re.fullmatch(r"\d{4}-\d\d-\d\d", due) is not None and due < target)
            count = report.get("filled")
            if (job in ("open", "recover") and report.get("opening") == target == str(now.date())
                    and report.get("status") in ("verified", "partial", "blocked", "unknown", "reconciled")
                    and type(count) is int and 1 <= count <= 100):
                filled = dict(day=target, count=count)
            break

    if overdue:
        issues.add("corporate")
    for job, (target, report) in faults.items():
        if job in ("preflight", "open") and target in verified:
            continue
        issues.add(job)
        # A mere pending notice never pages the owner. A dated notice becomes
        # relevant on an actual blocked delivery, screening or opening.
        if job == "close" and attention and target in flagged and report.get("stage") in {"roll", "advance"}:
            issues.add("corporate")
        if (target and report.get("opening") == target and
                (report.get("reason") in ACTION_ERRORS or
                 (report.get("reason") == "AEGIS_PAPER_HELD" and main.intersection(flagged.get(target, ()))))):
            issues.add("corporate")
    return dict(issues=sorted(issues), filled=filled)


def _private(path, limit=8192):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o077 and 0 < info.st_size <= limit)
        data = stream.read(limit + 1)
        require(len(data) == info.st_size)
        return data


def _main(accepted):
    """An optional hint only. Never lose an incident when the projector lags."""
    try:
        raw = _private(BASE / "display/projection.cache", 262144)
        require(sha256(raw[64:]).hexdigest().encode() == raw[:64])
        cache = json.loads(raw[64:])
        cursor = cache["cursor"]
        require(cache["schema"] == "aegis-max-display/3" and cursor["session"] == accepted["session"]
                and cursor["lineage"] == accepted["lineage"] and len(cursor["positions"]) <= 20
                and cursor["assets"].keys() == cursor["positions"].keys())
        return {ticker for ticker, _ in cursor["assets"].values()}
    except (ValueError, OSError, AttributeError, KeyError, TypeError, RecursionError, OverflowError):
        return set()


def _checks(now):
    from exchange_calendars import get_calendar

    require(now.utcoffset() is not None)
    now = now.astimezone(NY)
    margin = timedelta(days=400)
    calendar = get_calendar("XNYS", start=str(now.date() - margin), end=str(now.date() + margin))
    slots = schedule(now, calendar)
    earliest = min((stamp for job in slots.values() for stamp, _ in job), default=now)
    states, events = _units(), _events(earliest, now)
    status = json.loads(_private(MODEL / "status.json"))
    day = date.fromisoformat(status["session"])
    require(day <= now.date() and str(day) == status["session"] and status["voters"] == 60
            and status["next_open"] == str(calendar.next_session(day).date())
            and status["trading_enabled"] is False and re.fullmatch("[0-9a-f]{64}", status["lineage"]))
    main = _main(status) if any(r.get("reason") == "AEGIS_PAPER_HELD" for _, _, r in events) else frozenset()
    held = os.path.lexists(BASE / "paper-state/HOLD") or os.path.lexists(BASE / "max-incident.json")
    return assess(now, slots, states, events, status, os.path.lexists(MODEL / "ATTENTION"), held, main)


def observe(now):
    try:
        return _checks(now)
    except Exception:
        # Loss of the model, journal or calendar cannot hide a direct stop.
        # Never publish an all-clear from an incomplete assessment.
        if not (os.path.lexists(BASE / "paper-state/HOLD") or os.path.lexists(BASE / "max-incident.json")):
            raise
        return dict(issues=["hold", "schedule"], filled=None)


def _destination(path):
    settings = _private(BASE / "display/paths.env").decode().splitlines()
    dest, = [shlex.split(line.partition("=")[2]) for line in settings if line.startswith("DESTINATION=")]
    require(len(dest) == 1 and path == Path(dest[0]).with_name("health.json")
            and path.parts[:4] == ("/", "mnt", "c", "Users") and len(path.parts) == 10
            and path.parts[-5:] == ("AppData", "Local", "AegisMax", "state", "health.json")
            and path.parent.resolve(strict=True) == path.parent and not path.is_symlink())


def run(path):
    import fcntl

    require(os.getuid() == os.geteuid() == 1002 and sys.flags.isolated and sys.flags.dont_write_bytecode
            and Path(sys.executable) == BASE / "release-0a1c5525d/.venv/bin/python")
    _destination(path)
    fd = os.open(BASE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if os.path.lexists(FENCE):
            return
        now = datetime.now(NY)
        data = observe(now)
        data["observed"] = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        handle, temp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(json.dumps(data, allow_nan=False).encode())
                out.flush()
                os.fsync(out.fileno())
            if not os.path.lexists(FENCE):
                os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        destination, = sys.argv[1:]
        run(Path(destination))
    except Exception:
        raise SystemExit("Aegis Max monitor unavailable") from None
