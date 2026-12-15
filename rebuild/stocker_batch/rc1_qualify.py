"""Observe the real shadow evening and repeat planning before publication."""

from datetime import datetime, timezone
import json
import os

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


if __name__ == "__main__":
    report = observe(os.environ.get("STOCKER_PLANNING_DSN"), os.environ)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(0 if report["status"] == "projected" and report["replay"] == "matched" else 1)
