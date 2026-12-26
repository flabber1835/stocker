"""Render and validate RC1 user units. No installation or service management."""

import argparse
from datetime import datetime, time, timedelta
import json
import tempfile
from hashlib import sha256
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
from uuid import UUID


RELEASE = Path(__file__).resolve().parents[2]
BINDINGS = {"STOCKER_ALPACA_PAPER_KEY_ID", "STOCKER_ALPACA_PAPER_SECRET_KEY",
            "STOCKER_ALPACA_PAPER_ACCOUNT_ID"}
ISSUER_WARNING = "issuer-warning"
ISSUER_MESSAGE = "RC1 issuer reference needs review."


def require(condition):
    if not condition:
        raise ValueError("RC1 host validation failed")


def private(path, mode):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == os.getuid()
            and info.st_mode == mode)


def settings(path):
    private(path, stat.S_IFREG | 0o600)
    result = {}
    for line in path.read_text().splitlines():
        assignment, = shlex.split(line)
        name, value = assignment.split("=", 1)
        require(name not in result and value.strip())
        result[name] = value
    require(result)
    return result


def local_settings(release, state, revision):
    """Read the private simulator settings without invoking cluster tools."""
    require(os.getuid() != 0 and re.fullmatch("[0-9a-f]{40}", revision))
    for path in (release, state, state / "data", state / "socket"):
        require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)))
        private(path, stat.S_IFDIR | 0o700)
    require(not (state.is_relative_to(release) or release.is_relative_to(state)))
    require((release / "REVISION").read_text().strip() == revision)
    private(state / "initialized", stat.S_IFREG | 0o600)
    require((state / "data/PG_VERSION").read_text().strip() == "16")
    require((state / "captures").resolve(strict=True) == state / "captures")
    require((state / "captures/reviews").resolve(strict=True) == state / "captures/reviews")
    shadow = settings(state / "shadow.env")
    account = shadow["STOCKER_RC1_SHADOW_ACCOUNT"]
    require(UUID(account).int and shadow == dict(
        STOCKER_PLANNING_DSN=f"postgresql://rc1_shadow@/planning?host={state}/socket",
        STOCKER_RC1_DIRECTORY=str(state / "captures"), STOCKER_RC1_SHADOW_ACCOUNT=account))
    return shadow


def inspect(release, state, revision, *, expected_application=None):
    from deploy.release_digest import application

    shadow = local_settings(release, state, revision)
    pg = release / "runtime/pg16/bin"
    for name, expected in {"listen_addresses": "", "unix_socket_directories": str(state / "socket"),
                           "data_directory": str(state / "data"), "fsync": "on"}.items():
        value = subprocess.check_output(
            [pg / "postgres", "-D", state / "data", "-C", name],
            env={"PATH": "/usr/bin:/bin"}, text=True, stderr=subprocess.DEVNULL, timeout=10)
        require(value.rstrip("\n") == expected)
    control = subprocess.check_output([pg / "pg_controldata", state / "data"],
                                      env={"LC_ALL": "C"}, text=True, stderr=subprocess.DEVNULL, timeout=10)
    cluster = re.search(r"^Database system identifier: +([0-9]+)$", control, re.MULTILINE)
    require(cluster and re.search(r"^Data page checksum version: +1$", control, re.MULTILINE))
    measured = application(release)
    if expected_application is not None:
        require(measured == expected_application)
    identity = (cluster[1], sorted(shadow.items()), measured)
    return shadow, sha256(repr(identity).encode()).hexdigest()


def render_unit(template, release, state, revision, pin):
    text = template.read_text()
    for key, value in (("@RELEASE@", str(release)), ("@STATE@", str(state)),
                       ("@SHA@", revision), ("@PIN@", pin)):
        text = text.replace(key, value)
    return text


def stage(release, state, revision, destination, *, issuer_only=False):
    _, pin = inspect(release, state, revision)
    templates = release / "rebuild/deploy/rc1-shadow"
    destination.mkdir(mode=0o700, exist_ok=False)
    units = ("db.service", "alert.service", "shadow.service", "shadow.timer", "inventory.service",
                 "inventory.timer", "watch.service", "watch.timer", "capture.service", "capture.timer",
                 "replay.service", "replay.timer", "backup.service", "backup.timer",
                 "repair.service", "repair.timer", "backup-check.service", "backup-check.timer")
    for unit in (("issuer.service", "issuer.timer") if issuer_only else units):
        name = "stocker-rc1-" + unit
        (destination / name).write_text(render_unit(templates / name, release, state, revision, pin))


def refresh(state, shadow, mode, *, now=None):
    from deploy import rc1_scratch
    from stocker_batch.alpaca_data import MARKET_ZONE, SIP_DELAY
    from stocker_batch.planning import closing_calendar

    clock = now or datetime.now(MARKET_ZONE)
    require(clock.utcoffset() is not None and mode in ("publish", "watch"))
    local = clock.astimezone(MARKET_ZONE)
    day = local.date()
    calendar = closing_calendar(day)
    scratch = rc1_scratch.warning(state) if mode == "watch" else {}
    if scratch:
        print(json.dumps(dict(reason="RC1_SCRATCH_REVIEW", **scratch)), file=sys.stderr)
    if mode == "publish":
        if not calendar.is_session(day):
            return 0
        require(local.time() >= time(16, 16))
    else:
        if local.time() < time(17):
            if calendar.is_session(day) and local >= calendar.session_close(day).to_pydatetime() + SIP_DELAY:
                return int(bool(scratch))
            day -= timedelta(days=1)
        day = calendar.date_to_session(day, direction="previous").date()

    ok = publish_dashboard(state, shadow, day, watch=mode == "watch")
    if not ok:
        print(f"RC1 dashboard needs review for {day}", file=sys.stderr)
    return int(not ok or bool(scratch))


def publish_dashboard(state, shadow, day, *, watch=False) -> bool:
    """Use the exact requested session. Watch must also flag a previously stale page."""
    from stocker_batch import dashboard, rc1_report

    private(state, stat.S_IFDIR | 0o700)
    path = state / "dashboard.html"
    if os.path.lexists(path):
        try:
            private(path, stat.S_IFREG | 0o600)
        except ValueError:
            return False
    try:
        snapshot = rc1_report.report(shadow["STOCKER_PLANNING_DSN"], day)
        rendered = subprocess.run([sys.executable, "-IB", dashboard.__file__, str(day)], env={},
                                  input=json.dumps(snapshot, allow_nan=False).encode(), capture_output=True,
                                  timeout=30)
        page = rendered.stdout
        require(rendered.returncode in (0, 1) and page.startswith(b"<!doctype html>") and b"<head>" in page)
        ok = rendered.returncode == 0
    except Exception:
        page = b"<!doctype html><html><head></head><body>Snapshot unavailable</body></html>"
        ok = False
    page = page.replace(b"<head>", b'<head><meta http-equiv="refresh" content="300">', 1)
    # A change to this local maintenance notice alone does not mean a missed close.
    banner = f'<aside role="alert"><strong>{ISSUER_MESSAGE}</strong></aside>'.encode()
    warned = page.replace(b"<body>", b"<body>" + banner, 1)
    previous = path.read_bytes() if path.exists() else None
    same = previous in (page, warned)
    if os.path.lexists(state / ISSUER_WARNING):
        page = warned
    if previous != page:
        with tempfile.NamedTemporaryFile(dir=state, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(page)
                out.flush()
                os.fsync(out.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
    return ok and (not watch or same)


def _issuer_marker(state, *, active):
    """Persist only the presence of a private warning, never any provider data."""
    private(state, stat.S_IFDIR | 0o700)
    path = state / ISSUER_WARNING
    if os.path.lexists(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 0)
        private(path, stat.S_IFREG | 0o600)
        if active:
            return
        path.unlink()
    elif active:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
    else:
        return
    directory = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _issuer_alert(state):
    print(ISSUER_MESSAGE, file=sys.stderr)
    try:
        _issuer_marker(state, active=True)
    except (OSError, ValueError, RuntimeError):
        print("RC1 issuer warning unavailable.", file=sys.stderr)


def _issuer(state, *, initialize, evening=False):
    from stocker_batch import rc1_issuer_cache

    try:
        contact = state / "issuer.env"
        if evening and not os.path.lexists(contact):
            return 0
        info = contact.lstat()
        require(info.st_nlink == 1 and 0 < info.st_size <= 512)
        binding = settings(contact)
        require(binding.keys() == {"SENTINEL_SEC_CONTACT_EMAIL"})
        result = rc1_issuer_cache.maintain(state, binding["SENTINEL_SEC_CONTACT_EMAIL"], initialize=initialize,
                                            evening=evening)
        require(result in {"refreshed", "current", "partial", "deferred"} or evening and result == "idle")
        if result in {"refreshed", "current"}:
            _issuer_marker(state, active=False)
    except Exception:
        _issuer_alert(state)
        raise
    if result == "partial":
        _issuer_alert(state)
    print(json.dumps(dict(job="rc1-issuer", status=result)))
    if evening:
        _issuer_counts(state)
    return int(result == "partial" and not evening)


def _issuer_counts(state):
    try:
        from stocker_batch import rc1_issuer_cache

        counts = rc1_issuer_cache.queue(state)
    except Exception:
        counts = {"unavailable": True}
    print(json.dumps(dict(job="rc1-issuer-queue", **counts)))


def _after_inventory(state, revision, pin):
    """Do not pass inventory credentials or the SEC contact through the child environment."""
    try:
        if not os.path.lexists(state / "issuer.env"):
            return
        from stocker_batch.alpaca_data import MARKET_ZONE
        from stocker_batch.planning import closing_calendar

        local = datetime.now(MARKET_ZONE)
        if (time(12, 30) <= local.time() < time(16, 16)
                and closing_calendar(local.date()).is_session(local.date())):
            try:
                subprocess.run([sys.executable, "-IB", __file__, "issuer-refresh", revision, str(state), pin],
                               env={}, timeout=15, check=True, stdin=subprocess.DEVNULL, capture_output=True)
            finally:
                _issuer_counts(state)
    except Exception:
        _issuer_alert(state)


def _log_warning(state):
    """Check only the scheduled cluster's private log metadata."""
    try:
        logs = state / "data/log"
        private(logs, stat.S_IFDIR | 0o700)
        paths = [p for p in logs.iterdir() if re.fullmatch(r"rc1-[0-6]-(?:[01][0-9]|2[0-3])\.log", p.name)]
        if not paths:
            return True
        for path in [*paths, state / "postgres.log"]:
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or info.st_size >= 64 * 1024**2):
                return True
    except (OSError, RuntimeError, ValueError):
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "check", "run", "inventory", "capture", "repair",
                                            "review", "publish", "watch", "issuer-init", "issuer-refresh",
                                            "stage-issuer", "issuer-extra"))
    parser.add_argument("revision")
    parser.add_argument("state", type=Path)
    parser.add_argument("argument", help="new staging directory or pinned settings digest")
    args = parser.parse_args()
    os.umask(0o077)
    if args.command in ("stage", "stage-issuer"):
        stage(RELEASE, args.state, args.revision, Path(args.argument), issuer_only=args.command == "stage-issuer")
        return 0
    shadow, pin = inspect(RELEASE, args.state, args.revision)
    require(pin == args.argument)
    if args.command == "check":
        return 0

    if args.command in ("issuer-init", "issuer-refresh", "issuer-extra"):
        os.environ.clear()
        sys.path.insert(0, str(RELEASE / "rebuild"))
        return _issuer(args.state, initialize=args.command == "issuer-init", evening=args.command == "issuer-extra")

    if args.command in ("publish", "watch"):
        os.environ.clear()
        sys.path.insert(0, str(RELEASE / "rebuild"))
        result = refresh(args.state, shadow, args.command)
        if args.command == "watch" and _log_warning(args.state):
            print("RC1 PostgreSQL logs need review.", file=sys.stderr)
            return result or 1
        return result
    market = args.state / "market.env"
    bindings = settings(market) if os.path.lexists(market) else {}
    require(not bindings or bindings.keys() == BINDINGS)
    os.environ.clear()
    os.environ.update(shadow | bindings)
    sys.path.insert(0, str(RELEASE / "rebuild"))
    if args.command == "repair":
        from stocker_batch import rc1_repair
        return rc1_repair.run(os.environ)
    from stocker_batch.rc1_schedule import Mode, run_job
    outcome = run_job(os.environ, Mode(args.command))
    if outcome == 0 and args.command == "inventory":
        _after_inventory(args.state, args.revision, pin)
    return outcome


if __name__ == "__main__":
    sys.path.insert(0, str(RELEASE / "rebuild"))
    try:
        raise SystemExit(main())
    except Exception:
        print("RC1 shadow startup blocked. Check the private release and settings.", file=sys.stderr)
        raise SystemExit(1) from None
