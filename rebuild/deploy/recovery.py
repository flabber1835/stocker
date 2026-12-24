"""Pinned, local RC1 backup and startup commands. No provider bindings or broker access."""

import argparse
import errno
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
import stat
import sys
from time import monotonic, sleep
from uuid import UUID


RELEASE = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    os.umask(0o077)
    os.environ.clear()
    sys.path.insert(0, str(RELEASE / "rebuild"))

import psycopg

from deploy import rc1_backup, rc1_database, rc1_files, rc1_scratch, shadow_host, staged_work
from stocker_batch import rc1_daily, rc1_restart, sentinel_checkpoints
from stocker_batch.alpaca_data import MARKET_ZONE
from stocker_batch.planning import PlanningRefused, closing_calendar


def due(clock):
    """A persistent wake may have happened after midnight or on a holiday."""
    return rc1_daily.completed_session(clock)[1]


def pending(env, session, clock):
    """ExecCondition for the optional late timer. Never contact a provider here."""
    local = clock.astimezone(MARKET_ZONE)
    if time(12, 30) <= local.time() < time(17, 40):
        return False
    with psycopg.connect(env["STOCKER_PLANNING_DSN"], connect_timeout=5) as db:
        db.read_only = True
        sentinel_checkpoints.lock_offline(db)
        last, valid = db.execute("""
            SELECT max(session), bool_and(account=%s) FROM stocker_rebuild.rc1_publication
        """, (UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"]),)).fetchone()
        shadow_host.require(valid and last <= session)
        if last < session:
            return True
        root = Path(env["STOCKER_RC1_DIRECTORY"])
        for day, pin in ({session: None} | rc1_daily.publication_pins(db)).items():
            if not rc1_daily.receipt_path(root, day).exists():
                if day == session and pin is None and rc1_daily.formation_seed(db, day):
                    continue
                return True
            rc1_daily.timer_check(db, root, day, pin, clock)
        return False


def _opening_reserved(args, shadow, clock):
    """Leave a full backup timeout before an authorized automated opening."""
    day = clock.astimezone(MARKET_ZONE).date()
    calendar = closing_calendar(day)
    if not calendar.is_session(day):
        return False
    opening = calendar.session_open(day).to_pydatetime()
    if not opening - timedelta(minutes=90) <= clock < opening + timedelta(minutes=16):
        return False
    from deploy import paper_host

    try:
        policy = paper_host._policy(args.state, args.revision, args.pin, shadow)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # An unavailable or invalid policy cannot enable automation or disable backups.
        return False
    return policy.first <= day <= policy.last


def command(args, clock):
    pg = RELEASE / "runtime/pg16/bin"
    action = args.command
    if action in {"verify", "restore", "drill"}:
        shadow_host.private(RELEASE, rc1_files.DIRECTORY)
        shadow_host.require((RELEASE / "REVISION").read_text().strip() == args.revision)
        bundle = (args.source, args.revision, args.sha256)
        if action == "verify":
            return rc1_files.verify(*bundle).result()
        if action == "drill":
            return rc1_backup.drill(pg, *bundle, args.parent)
        shadow_host.require(not args.destination.is_relative_to(RELEASE))
        return rc1_backup.restore(pg, *bundle, args.destination)

    env, pin = shadow_host.inspect(RELEASE, args.state, args.revision)
    shadow_host.require(pin == args.pin)
    if action == "review-stage":
        shadow_host.private(args.state / "backups", rc1_files.DIRECTORY)
        with rc1_backup._exclusive(args.state) as folder:
            return staged_work.review(folder, args.basename, args.remove_confirmed)
    session = due(clock)
    if action == "backup-due":
        from deploy import backup_status

        ok = backup_status.current(args.state, args.revision, env["STOCKER_RC1_SHADOW_ACCOUNT"], session)
        return dict(status="idle" if ok else "pending", session=str(session))
    if action == "pending":
        return dict(status="pending" if pending(env, session, clock) else "idle", session=str(session))
    if action == "backup":
        if getattr(args, "scheduled", False) and _opening_reserved(args, env, clock):
            return dict(status="deferred", reason="RC1_OPENING_RESERVED", session=str(session))
        from deploy import backup_status

        scheduled = getattr(args, "scheduled", False)
        marker_ok = not scheduled or backup_status.record(args.state)
        report = rc1_backup.backup(pg, args.state, args.revision, session)
        if report["status"] == "verified" and (
                not (report["captured"] or report.get("formation_seed"))
                or report["published"] != str(session) or report.get("missing_receipts")):
            report.update(status="attention", reason="RC1_DAILY_INCOMPLETE", backup_verified=True)
        if scheduled and report["status"] == "verified":
            if not backup_status.record(args.state, report["sha256"]) or not marker_ok:
                report.update(status="attention", reason="RC1_BACKUP_MARKER_FAILED", backup_verified=True)
        scratch = rc1_scratch.warning(args.state)
        if scratch:
            report.update(scratch)
            if report["status"] == "verified":
                report.update(status="attention", reason="RC1_SCRATCH_REVIEW", backup_verified=True)
        return report
    options = {}
    if getattr(args, "review_distribution", None):
        shadow_host.require(action == "replay" and not args.scheduled)
        directory, record, digest = args.review_distribution
        shadow_host.private(Path(directory), rc1_files.DIRECTORY)
        shadow_host.private(Path(record), stat.S_IFREG | 0o600)
        with Path(record).open("rb") as stream:
            data = stream.read(16385)
        shadow_host.require(len(data) <= 16384)
        options["distribution"] = (Path(directory), data, digest)
    report = rc1_restart.recover(env["STOCKER_PLANNING_DSN"], Path(env["STOCKER_RC1_DIRECTORY"]),
                                 UUID(env["STOCKER_RC1_SHADOW_ACCOUNT"]), session, apply=action == "replay",
                                 now=clock, scheduled=True, **options)
    if action != "replay" or report["status"] != "ready":
        return report
    if report["last_verified"] != str(session) or report["pending"] != 0:
        return report | dict(status="blocked", reason="RC1_RESTART_CONFLICT")
    try:
        published = shadow_host.publish_dashboard(args.state, env, session)
    except Exception:
        # Preserve the verified close even if the private page could not be replaced.
        published = False
    if not published:
        return report | dict(status="attention", reason="RC1_DASHBOARD_FAILED")
    return report


def _attempt(args, clock):
    try:
        return command(args, clock)
    except PlanningRefused as error:
        if error.reason != "RC1_SHADOW_BUSY":
            raise
    except (BlockingIOError, rc1_database.SnapshotBusy, psycopg.errors.LockNotAvailable):
        pass
    return dict(status="blocked", reason="RC1_LOCAL_BUSY")


def _scheduled(args):
    """One short contention retry within the original systemd job timeout."""
    start = monotonic()
    clock = datetime.now(MARKET_ZONE)
    report = _attempt(args, clock)
    if (report.get("status") != "blocked" or report.get("reason") not in {"RC1_LOCAL_BUSY", "RC1_SHADOW_BUSY"}
            or monotonic() - start >= 120):
        return report
    sleep(120)
    wake = datetime.now(MARKET_ZONE)
    if wake.timestamp() < clock.timestamp() + 120 or due(wake) != due(clock):
        return report
    return _attempt(args, wake)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    tasks = parser.add_subparsers(dest="command", required=True)
    for name in ("assess", "replay", "backup", "verify", "restore", "drill", "pending", "backup-due", "review-stage"):
        task = tasks.add_parser(name, allow_abbrev=name != "review-stage")
        task.add_argument("revision", help="installed release commit")
        if name == "replay":
            mode = task.add_mutually_exclusive_group()
            mode.add_argument("--scheduled", action="store_true")
            mode.add_argument("--review-distribution", nargs=3, metavar=("FORMATION", "EVIDENCE", "SHA256"))
        if name == "backup":
            task.add_argument("--scheduled", action="store_true")
        if name in {"verify", "restore", "drill"}:
            task.add_argument("source", type=Path)
            task.add_argument("sha256", help="independently retained manifest digest")
            if name == "restore":
                task.add_argument("destination", type=Path, help="new private installation state path")
            if name == "drill":
                task.add_argument("parent", type=Path, help="private scratch parent directory")
        else:
            task.add_argument("state", type=Path)
            task.add_argument("pin", help="cluster and settings digest from staged units")
            if name == "review-stage":
                task.add_argument("basename")
                task.add_argument("--remove-confirmed", metavar="PREVIEW_SHA256")
    args = parser.parse_args(argv)
    try:
        report = _scheduled(args) if getattr(args, "scheduled", False) else command(args, datetime.now(MARKET_ZONE))
    except rc1_backup.ReviewConflict:
        report = dict(status="blocked", reason="RC1_PUBLISHED_REVIEW_CONFLICT")
    except Exception as error:
        low = (isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
               or isinstance(error, psycopg.errors.DiskFull))
        report = dict(status="blocked", reason="RC1_LOCAL_LOW_SPACE" if low else "RC1_LOCAL_RECOVERY_FAILED")
    if args.command in ("pending", "backup-due"):
        # Only the explicit idle code may be translated to a skipped ExecCondition.
        code = {"pending": 0, "idle": 42}.get(report["status"], 255)
        print(json.dumps(report, sort_keys=True), file=sys.stderr if code == 255 else sys.stdout)
        return code
    deferred = args.command == "backup" and args.scheduled and report["status"] == "deferred"
    failed = not deferred and report["status"] not in ("ready", "verified", "restored-stopped")
    print(json.dumps(report, sort_keys=True), file=sys.stderr if failed else sys.stdout)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
