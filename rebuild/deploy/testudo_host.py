"""Run one isolated Testudo shadow operation. No PAPER or network client."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import resource
import sys
from time import monotonic

import psycopg

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import release_digest, shadow_host
from deploy.rc1_files import DIRECTORY, REGULAR, require
from stocker_batch import rc1_daily
from stocker_batch.alpaca_data import MARKET_ZONE
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import PlanningRefused, closing_calendar, session_input

_BASE = Path("/home/stocker-testudo/testudo")
_RELEASE = "release-0a1c5525d"
_ALERTS = {"TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE", "TESTUDO_BACKUP_INVALID",
           "TESTUDO_STORAGE_LOW", "TESTUDO_BACKUP_MISSING", "TESTUDO_BACKUP_PENDING"}


def _due(clock):
    require(clock.utcoffset() == timedelta(0))
    local = clock.astimezone(MARKET_ZONE).date()
    calendar = closing_calendar(local)
    day = calendar.date_to_session(local, direction="previous").date()
    if clock < calendar.session_close(day).to_pydatetime() + timedelta(minutes=45):
        day = calendar.previous_session(day).date()
    return day


def _runtime():
    require(os.getuid() == os.geteuid() == 1002 and pwd.getpwuid(1002).pw_name == "stocker-testudo")
    runner = Path(__file__)
    package = runner.parents[2]
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and runner.resolve(strict=True) == runner
            and package.parent == _BASE / "research" and re.fullmatch("weekend-[0-9a-f]{7,40}", package.name)
            and Path(sys.executable) == _BASE / _RELEASE / ".venv/bin/python")
    _worker(package)


def _worker(package):
    shadow_host.private(package, DIRECTORY)
    revision, expected = (package / "REVISION", package / "APP_SHA256")
    for path in (revision, expected):
        shadow_host.private(path, REGULAR)
        require(path.lstat().st_size <= 65 and path.lstat().st_nlink == 1)
    label = revision.read_text().strip()
    require(re.fullmatch("[0-9a-f]{40}", label) and package.name == "weekend-" + label)
    require(release_digest.application(package) == expected.read_text().strip())


def _json(path):
    shadow_host.private(path, REGULAR)
    info = path.lstat()
    require(info.st_nlink == 1 and info.st_size <= 16384)
    return json.loads(path.read_bytes(), object_pairs_hook=unique_keys)


def _disabled(state):
    cfg = _json(_BASE / "testudo.json")
    require(cfg["trading_enabled"] is False and cfg["revision"].startswith(_RELEASE.removeprefix("release-"))
            and not os.path.lexists(state / "paper-automation.json"))
    return cfg


@contextmanager
def _locked(work):
    fd = os.open(work / ".writer.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(info.st_mode == REGULAR and info.st_nlink == 1 and info.st_uid == os.getuid())
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(info, (work / ".writer.lock").lstat()))
        yield
    finally:
        os.close(fd)


def _dependencies():
    from deploy import testudo_service
    from stocker_batch import testudo_roll

    return testudo_roll, testudo_service


def _receipt(captures, day):
    path = rc1_daily.receipt_path(captures, day)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    shadow_host.private(path.parent, DIRECTORY)
    shadow_host.private(path, REGULAR)
    require(info.st_nlink == 1 and 0 < info.st_size <= 1024)
    return sha256(path.read_bytes()).hexdigest()


def _committed(saved, seed, captures):
    close = saved.tip.state.signals.session
    require((close == seed) == (saved.tip.key == saved.origin))
    if close != seed:
        receipt = _receipt(captures, close)
        if receipt is None:
            return "TESTUDO_CAPTURE_MISSING"
        boundary = json.loads(saved.boundary, object_pairs_hook=unique_keys)
        if boundary != dict(session=str(close), receipt=receipt):
            return "TESTUDO_CAPTURE_CHANGED"
    return None


def _environment():
    require(not any(k.startswith("PG") for k in os.environ))
    _runtime()
    release, state = _BASE / _RELEASE, _BASE / "state"
    work = _BASE / "research/shadow-2016"
    for directory in (_BASE, work.parent, work, state):
        shadow_host.private(directory, DIRECTORY)
    cfg = _disabled(state)
    require(re.fullmatch("[0-9a-f]{64}", cfg["application_sha256"]))
    shadow, _ = shadow_host.inspect(release, state, cfg["revision"], expected_application=cfg["application_sha256"])
    collector = shadow["STOCKER_PLANNING_DSN"]
    require(collector == f"postgresql://rc1_shadow@/planning?host={state}/socket")
    journal = collector.replace("/planning?", "/testudo_shadow?")
    identity = _json(work / "identity.json")
    require(identity.keys() == {"origin", "candidate", "seed"})
    seed = session_input(identity.pop("seed"))
    require(all(re.fullmatch("[0-9a-f]{64}", key) for key in identity.values()))
    return cfg, state, work, collector, journal, identity, seed


def run(action, clock):
    require(action in ("close", "backup", "check"))
    cfg, state, work, collector, journal, identity, seed = _environment()
    release = _BASE / _RELEASE
    with _locked(work):
        require(_disabled(state) == cfg and _json(work / "identity.json") == dict(identity, seed=str(seed)))
        due = _due(clock)
        calendar = closing_calendar(due)
        require(seed <= due and calendar.is_session(seed))
        roll, service = _dependencies()
        captures = state / "captures"
        shadow_host.private(captures, DIRECTORY)
        before = _receipt(captures, due)
        alerts = set()
        with psycopg.connect(journal, autocommit=True, passfile=os.devnull, connect_timeout=5) as db:
            db.read_only = action != "close"
            saved = roll.read(db, **identity)
            close = saved.tip.state.signals.session
            require(seed <= close <= due and calendar.is_session(close))
            conflict = _committed(saved, seed, captures)
            if action == "close" and close != due and not conflict:
                del saved
                with psycopg.connect(collector, autocommit=True, passfile=os.devnull, connect_timeout=5) as source:
                    source.read_only = True
                    while close < due:
                        following = calendar.next_session(close).date()
                        if _receipt(captures, following) is None:
                            alerts.add("TESTUDO_CAPTURE_MISSING")
                            if following < clock.astimezone(MARKET_ZONE).date():
                                alerts.add("TESTUDO_OWNER_REVIEW_REQUIRED")
                            break
                        require(_disabled(state) == cfg)
                        try:
                            require(roll.advance(db, source, captures, due=following, **identity) == following)
                        except PlanningRefused as error:
                            if error.reason != "TESTUDO_OWNER_REVIEW_REQUIRED":
                                raise
                            alerts.add(error.reason)
                            break
                        close = following
                saved = roll.read(db, **identity)
                require(saved.tip.state.signals.session == close)
                conflict = _committed(saved, seed, captures)
        if conflict:
            alerts.add(conflict)
        if due != seed and before is None:
            alerts.add("TESTUDO_CAPTURE_MISSING")
        if close != due:
            alerts.add("TESTUDO_CLOSE_STALE")
        if action == "backup" and not conflict:
            service.backup(work, due=due, close=close, identity=identity["origin"],
                           checkpoint=saved.checkpoint, history=saved.history, links=saved.links,
                           boundary=saved.boundary, journal_dsn=journal, collector_dsn=collector,
                           pg_dump=release / "runtime/pg16/bin/pg_dump", captures=captures)
        if action == "check":
            checks = service.health(work, due=due, identity=identity["origin"], seed=seed)
            require(set(checks) <= _ALERTS)
            alerts.update(checks)
            warnings = roll.identity_warnings(saved)
            require(set(warnings) <= {"TESTUDO_DIVIDEND_IDENTITY_MISSING", "TESTUDO_ISSUER_UNRESOLVED"})
            alerts.update(warnings)
        if _receipt(captures, due) != before:
            alerts.add("TESTUDO_CAPTURE_CHANGED")
        return dict(status="alert" if alerts else "seed-only" if due == seed else "ok",
                    due=str(due), close=str(close), alerts=sorted(alerts))


def main():
    os.umask(0o077)
    start = monotonic()
    now = datetime.now(timezone.utc)
    action = None
    try:
        action, = sys.argv[1:]
        result = run(action, now)
    except PlanningRefused as error:
        safe = {"TESTUDO_IDENTITY_CONFLICT", "TESTUDO_ANNOUNCEMENT_CONFLICT", "TESTUDO_PRIOR_ACTION_CONFLICT",
                "TESTUDO_COLLECTION_CONFLICT", "RC1_COLLECTION_INVENTORY_REQUIRED", "TESTUDO_OWNER_REVIEW_REQUIRED"}
        result = dict(status="alert", alerts=[error.reason if error.reason in safe else "TESTUDO_INPUT_INVALID"])
    except BlockingIOError:
        result = dict(status="alert", alerts=["TESTUDO_WRITER_BUSY"])
    except psycopg.Error:
        result = dict(status="alert", alerts=["TESTUDO_DATABASE_FAILED"])
    except ValueError:
        result = dict(status="alert", alerts=["TESTUDO_EVIDENCE_INVALID"])
    except Exception:
        result = dict(status="alert", alerts=["TESTUDO_JOB_FAILED"])
    if action in ("close", "check", "backup"):
        usage = resource.getrusage(resource.RUSAGE_SELF)
        result.update(operation=action, date=str(now.astimezone(MARKET_ZONE).date()),
                      elapsed_ms=int(1000 * (monotonic() - start)), peak_kib=usage.ru_maxrss,
                      input_blocks=usage.ru_inblock, output_blocks=usage.ru_oublock)
    print(json.dumps(result))
    return int(bool(result["alerts"]))


if __name__ == "__main__":
    raise SystemExit(main())
