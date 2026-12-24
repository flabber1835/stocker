"""Stage a separate, normally absent opening timer or run one authorized continuation."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import stat
import sys
from uuid import UUID

RELEASE = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    os.umask(0o077)
    os.environ.clear()
    sys.path.insert(0, str(RELEASE / "rebuild"))

from deploy import shadow_host
from deploy.shadow_host import require
from stocker_batch import paper_morning, paper_orders, postgres, rc1_auto_open, rc1_manual, rc1_paper_inputs, rc1_quiet
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused, closing_calendar


def stage(release, state, revision, destination, *, monitor=False):
    _, pin = shadow_host.inspect(release, state, revision)
    destination.mkdir(mode=0o700, exist_ok=False)
    stem = "stocker-rc1-opening-watch" if monitor else "stocker-rc1-opening"
    for suffix in ("service", "timer"):
        name = f"{stem}.{suffix}"
        template = release / "rebuild/deploy/rc1-shadow" / name
        (destination / name).write_text(shadow_host.render_unit(template, release, state, revision, pin))


def _policy(state, revision, pin, shadow):
    path = state / "paper-automation.json"
    shadow_host.private(state, stat.S_IFDIR | 0o700)
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and info.st_mode == stat.S_IFREG | 0o600
                and info.st_nlink == 1 and 0 < info.st_size <= 2048)
        raw = src.read(2049)
        require(len(raw) == info.st_size and os.path.samestat(path.lstat(), info))
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=postgres.unique_keys)
    paper, owner, bill = (UUID(data[key]) for key in ("paper", "shadow", "bill"))
    start, end = (date.fromisoformat(data[key]) for key in ("first", "last"))
    require(data == dict(mode="RC1_PAPER_CONTINUATION_V1", revision=revision, pin=pin,
                         paper=str(paper), shadow=str(owner), bill=str(bill), first=str(start), last=str(end)))
    require(str(owner) == shadow["STOCKER_RC1_SHADOW_ACCOUNT"] and start <= end
            and all(x.int for x in (owner, paper, bill)) and len({owner, paper, bill}) == 3)
    return rc1_auto_open.Mandate(paper, owner, bill, start, end)


def _settings(state, mandate):
    journal = f"postgresql://rc1_paper@/paper?host={state}/socket"
    require(shadow_host.settings(state / "paper.env") == dict(
        STOCKER_PAPER_DSN=journal, STOCKER_PAPER_COORDINATOR_DSN=journal))
    market = shadow_host.settings(state / "market.env")
    require(market.keys() == shadow_host.BINDINGS and market["STOCKER_ALPACA_PAPER_ACCOUNT_ID"] == str(mandate.paper))
    return journal, market


def run(release, state, revision, pin, *, command="run"):
    started = False
    try:
        shadow, actual = shadow_host.inspect(release, state, revision)
        require(pin == actual)
        today = paper_morning.utcnow().astimezone(paper_orders.MARKET_ZONE).date()
        if not closing_calendar(today).is_session(today):
            return dict(status="holiday")
        mandate = _policy(state, revision, pin, shadow)
        if command == "run":
            rc1_auto_open.window(mandate)
            worker, argument = rc1_auto_open.opening, rc1_paper_inputs.build
        else:
            require(command in ("quiet-check", "quiet"))
            rc1_quiet.window(mandate)
            worker, argument = rc1_quiet.run, command
        journal, bindings = _settings(state, mandate)

        def authorize(db):
            try:
                require(db.info.host == str(state / "socket") and 160000 <= db.info.server_version < 170000)
                require(db.execute("""
                    SELECT current_database(), current_user, current_setting('listen_addresses'),
                           inet_server_addr() IS NULL, current_setting('transaction_read_only'),
                           current_setting('fsync'), current_setting('full_page_writes'),
                           has_table_privilege('stocker_rebuild.paper_plan_approvals','UPDATE')
                """).fetchone() == ("paper", "rc1_paper", "", True, "off", "on", "on", True))
                require(shadow_host.settings(state / "shadow.env") == shadow)
                require(_settings(state, mandate) == (journal, bindings))
                return _policy(state, revision, pin, shadow)
            except Exception:
                raise PaperReadBlocked("RC1_AUTOMATION_HELD") from None

        os.environ.clear()
        os.environ.update(bindings)
        os.environ["STOCKER_RC1_DIRECTORY"] = shadow["STOCKER_RC1_DIRECTORY"]
        try:
            started = True
            result = paper_orders.run_paper_session(
                journal, worker, shadow["STOCKER_PLANNING_DSN"], mandate, authorize,
                argument, supervised=True, wait_for_lock=False)
            if command == "quiet-check" and result == dict(status="quiet", filled=0):
                return result
            return dict(status="existing") if result.get("status") == "existing" else rc1_manual._report(result)
        finally:
            os.environ.clear()
    except (PlanningRefused, PaperReadBlocked) as exc:
        reason = exc.reason if isinstance(exc, PlanningRefused) else str(exc)
        return rc1_manual._report(dict(status="blocked", reason=reason))
    except (Exception, KeyboardInterrupt):
        if started:
            return dict(status="unknown", reason="RC1_REVIEW_REQUIRED")
        return dict(status="blocked", reason="RC1_AUTOMATION_HELD")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "stage-watch", "watch", "run", "quiet-check", "quiet"))
    parser.add_argument("revision")
    parser.add_argument("state", type=Path)
    parser.add_argument("argument", help="new staging directory or pinned settings digest")
    args = parser.parse_args(argv)
    if args.command in ("stage", "stage-watch"):
        stage(RELEASE, args.state, args.revision, Path(args.argument), monitor=args.command == "stage-watch")
        return 0
    if args.command == "watch":
        from deploy import opening_watch

        shadow, pin = shadow_host.inspect(RELEASE, args.state, args.revision)
        require(pin == args.argument)
        mandate = _policy(args.state, args.revision, pin, shadow)
        missed = opening_watch.check(args.state, mandate, paper_morning.utcnow())
        if isinstance(missed, opening_watch.RestartRequired):
            print(f"RC1 sales verified for {missed.verified}. Supervised restart required.", file=sys.stderr)
            return 1
        if missed:
            print(f"RC1 opening needs review for {missed}", file=sys.stderr)
            return 1
        return 0
    result = run(RELEASE, args.state, args.revision, args.argument, command=args.command)
    print(json.dumps(result, sort_keys=True))
    if args.command != "run":
        return int(result["status"] != ("quiet" if args.command == "quiet-check" else "verified"))
    return int(result["status"] not in ("verified", "existing", "holiday"))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("RC1 opening requires review.", file=sys.stderr)
        raise SystemExit(1) from None
