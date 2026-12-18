"""Observe the real shadow evening and repeat planning before publication."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import postgres, rc1_collect, rc1_project, rc1_rehearsal, sentinel_checkpoints
from .planning import PlanningRefused, closing_calendar


class Observation:
    def __init__(self):
        self.checked = {}
        self.replay = "unverified"
        self.capture = None

    def stamp(self, name):
        self.checked[name] = datetime.now(timezone.utc).isoformat()

    def project(self, db, day, account):
        def calculate():
            saved = rc1_project.project(db, day, account)
            equity = db.execute("SELECT equity FROM stocker_sim.closing_equity WHERE session=%s",
                                (day,)).fetchone()
            if not equity:
                raise PlanningRefused("RC1_MARK_UNAVAILABLE", "Verify the simulator equity")
            return saved, (postgres.canonical_json(saved), equity[0])

        with postgres.read_committed_transaction(db):
            sentinel_checkpoints.lock_offline(db)
            panel = rc1_collect.latest(db)
            if not panel or panel[0] != day:
                raise PlanningRefused("RC1_PANEL_NOT_CURRENT", "Check the collected panel")
            rc1_collect.verify_capture(panel)
            self.capture = panel[3].hex()
            target = closing_calendar(day).next_session(day).date()
            if db.execute(f"SELECT 1 FROM {postgres.TABLE} WHERE target_session=%s", (target,)).fetchone():
                if not db.execute("SELECT 1 FROM stocker_rebuild.rc1_publication WHERE session=%s",
                                  (day,)).fetchone():
                    raise PlanningRefused("RC1_PREEXISTING_PLAN", "Check the publication")
                saved, _ = calculate()
                outcome = "reused"
            else:
                with db.transaction(force_rollback=True):
                    _, reference = calculate()
                self.stamp("first_pass_rolled_back")
                saved, repeated = calculate()
                if reference != repeated:
                    raise PlanningRefused("RC1_REPLAY_DIVERGED", "Review both projections before proceeding")
                outcome = "matched"
        self.replay = outcome
        self.stamp("published" if outcome == "matched" else "verified_existing")
        return saved


def observe(dsn, env, *, now=None):
    evidence = Observation()
    evidence.stamp("started")
    if not dsn:
        return dict(status="blocked", reason="RC1_PLANNING_DSN_REQUIRED")
    result = rc1_rehearsal.evening(dsn, env, now=now, audit=evidence)
    return dict(result, replay=evidence.replay, capture=evidence.capture, checked_utc=evidence.checked)


def main(argv=None, env=os.environ):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retain", action="store_true", help="Save a private receipt beside captures")
    args = parser.parse_args(argv)
    if args.retain:
        root = Path(env.get("STOCKER_RC1_DIRECTORY", ""))
        if root.name != "captures" or not root.is_dir() or root.resolve() != root:
            parser.error("Require the installed capture directory")
    report = observe(env.get("STOCKER_PLANNING_DSN"), env)
    result = json.dumps(report, sort_keys=True)
    if args.retain:
        with NamedTemporaryFile("w", dir=root.parent, prefix="evening.", delete=False) as receipt:
            print(result, file=receipt)
    print(result)
    return 0 if report["status"] == "projected" and report["replay"] == "matched" else 1


if __name__ == "__main__":
    raise SystemExit(main())
