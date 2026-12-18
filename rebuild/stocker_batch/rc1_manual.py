"""Perform one explicitly confirmed RC1 PAPER step in a private terminal."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys

from . import paper_orders, postgres, rc1_approval, rc1_paper_check, rc1_supervised
from .alpaca_paper import PaperReadBlocked
from .planning import PlanningRefused


ACTIONS = ("approve", "open", "recover", "verify", "resolve")
SUCCESS = {"approve": "approved", "open": "verified", "verify": "verified", "recover": "reconciled", "resolve": "resolved"}


def _step(db, client, action, day, digest, planning, fields):
    if action == "resolve":
        from .rc1_resolution import resolve
        return resolve(db, client, day, digest, fields)
    if action == "approve":
        account = rc1_paper_check.read_account(fields, client)
        return rc1_approval.approve(db, client, planning, day, account, digest)
    return rc1_supervised.run(db, client, action, day, digest, planning)


def _confirm(action, day):
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise PaperReadBlocked("RC1_TERMINAL_REQUIRED")
    if action == "open":
        print("This step can submit PAPER orders.", file=sys.stderr)
    answer = input(f"PAPER {day} — type {action.upper()} and the reviewed preview digest: ")
    match = re.fullmatch(action.upper() + r" ([0-9a-f]{64})", answer)
    if not match:
        raise PaperReadBlocked("RC1_CONFIRMATION_REQUIRED")
    return match[1]


def _report(result):
    status = result["status"]
    if status not in {"approved", "verified", "reconciled", "blocked", "unknown", "partial", "resolved"}:
        return dict(status="unknown", reason="RC1_REVIEW_REQUIRED")
    report = dict(status=status)
    reason = result.get("reason")
    if isinstance(reason, str) and re.fullmatch(r"[A-Z][A-Z_0-9]{1,70}", reason):
        report["reason"] = reason
    if type(result.get("filled")) is int:
        report["filled"] = result["filled"]
    if isinstance(result.get("issuer_omissions"), list):
        report["issuer_omissions"] = len(result["issuer_omissions"])
    return report


def run(action, day, path=None):
    journal = os.getenv("STOCKER_PAPER_DSN")
    coordinator = os.getenv("STOCKER_PAPER_COORDINATOR_DSN")
    planning = os.getenv("STOCKER_PLANNING_DSN")
    if action not in ACTIONS or (path is not None) != (action in ("approve", "resolve")):
        return dict(status="blocked", reason="RC1_ARGUMENTS_INVALID")
    if not journal or not journal.strip() or journal != coordinator:
        return dict(status="blocked", reason="RC1_DEDICATED_COORDINATOR_REQUIRED")
    if action in ("open", "approve") and (not planning or not planning.strip() or planning == journal):
        return dict(status="blocked", reason="RC1_PLANNING_DSN_REQUIRED")

    try:
        fields = None
        if path is not None:
            fields = json.loads(path.read_bytes(), object_pairs_hook=postgres.unique_keys)
            if not isinstance(fields, dict) or "account" in fields:
                return dict(status="blocked", reason="RC1_PRIVATE_INPUT_INVALID")
        digest = _confirm(action, day)
    except (EOFError, OSError, ValueError, KeyboardInterrupt, PaperReadBlocked):
        return dict(status="blocked", reason="RC1_CONFIRMATION_OR_INPUT_INVALID")

    try:
        result = paper_orders.run_paper_session(journal, _step, action, day, digest, planning, fields,
                                                supervised=True)
        return _report(result)
    except (PlanningRefused, PaperReadBlocked) as exc:
        reason = exc.reason if isinstance(exc, PlanningRefused) else str(exc)
        return _report(dict(status="blocked", reason=reason))
    except (Exception, KeyboardInterrupt):
        # The request may have reached the broker or the transaction may have committed.
        # Never print raw exceptions, a connection string or broker payload.
        return dict(status="unknown", reason="RC1_REVIEW_REQUIRED")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("account_file", nargs="?", type=Path)
    args = parser.parse_args(argv)
    result = run(args.action, args.day, args.account_file)
    print(json.dumps(result, sort_keys=True))
    if args.action == "resolve" and result["status"] == "verified":
        return 0
    return int(result["status"] != SUCCESS[args.action])


if __name__ == "__main__":
    raise SystemExit(main())
