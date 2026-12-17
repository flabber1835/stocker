"""Read the latest native RC1 shadow projection without advancing the journal."""

import argparse
from datetime import date
from decimal import Decimal
import json
import os

import psycopg

from . import execution, postgres, rc1_collect, rc1_integrity, sentinel_checkpoints, v3_cycle
from .planning import PlanningRefused, closing_calendar


def _snapshot(db, session: date) -> dict:
    panel = rc1_collect.latest(db)
    if not panel or panel[0] != session:
        raise PlanningRefused("RC1_PANEL_NOT_CURRENT", "Check the requested exchange close")
    rc1_collect.verify_capture(panel)
    return _decision(db, session, panel[3])


def _decision(db, session: date, capture: bytes) -> dict:
    """Match the decision to a capture verified in this same planning snapshot."""
    row = db.execute(f"""
        SELECT p.request_id, p.plan_digest, p.account, e.equity, c.frozen_input->>'snapshot'
        FROM stocker_rebuild.rc1_publication p
        JOIN stocker_sim.closing_equity e ON (e.plan_request_id, e.session) = (p.request_id, p.session)
        JOIN {postgres.TABLE} c ON c.request_id = p.request_id
        WHERE p.session = %s AND p.capture = %s
          AND NOT EXISTS (SELECT 1 FROM stocker_rebuild.rc1_publication WHERE session > %s)
    """, (session, capture, session)).fetchone()
    if not row:
        raise PlanningRefused("RC1_PUBLICATION_UNAVAILABLE", "Check the panel, publication and simulator mark")
    key, digest, account, equity, snapshot = row
    opening = closing_calendar(session).next_session(session).date()
    plan = v3_cycle.approved(db, opening, key, digest)
    saved = db.execute(f"""
        SELECT session, checkpoint_id, previous_id, payload FROM {sentinel_checkpoints.TABLE}
        WHERE session=%s AND checkpoint_id=%s
    """, (session, plan["sentinel_checkpoint_id"])).fetchone()
    if not saved or plan["action_account"] != str(account) or plan["source"] != "historical":
        raise PlanningRefused("RC1_PUBLICATION_MISMATCH", "Verify the checkpoint and simulated account")
    record = sentinel_checkpoints._restore(*saved)
    state = record.decision.checkpoint
    measurement = plan["measurement_state"]
    book = plan["shadow_book"]
    if (record.decision.next_open != opening or record.decision.target != Decimal(plan["target_core_exposure"])
            or measurement["session"] != str(session) or book["session"] != str(session)
            or float(plan["shadow_nav"]) != record.observation.shadow_nav):
        raise PlanningRefused("RC1_PUBLICATION_MISMATCH", "Verify the shadow decision")

    market = json.loads(snapshot)["market"]["securities"]

    def position(lot, fields):
        sid = lot["security_id"]
        return dict(symbol=plan["action_tickers"][sid], slot=lot["slot"], close=market[sid]["raw_close"],
                    **{k: lot.get(k) for k in fields})

    return dict(
        status="observed", mode="shadow", session=str(session), opening=str(opening),
        plan_digest=digest, capture=bytes(capture).hex(), simulator_equity=str(equity),
        shadow_nav=plan["shadow_nav"], shadow_cash=book["cash"], nav_history=measurement["navs"],
        exposure=plan["target_core_exposure"], previous=str(plan["prior_exposure"]), bills=plan["bil_weight"],
        observation=record.observation.model_dump(mode="json"),
        controls=dict(fast=bool(state.stress.fast), slow=bool(state.stress.slow),
                      recovering=state.recovering and not state.stress.defensive,
                      owned=state.owned_cap, divergence=state.divergence),
        holdings=[position(r, ("shares", "age", "exit_reason")) for r in book["holdings"]],
        entries=[position(r, ("intended",)) for r in book["entries"]],
        deferred=len(plan.get("deferred", [])),
    )


def report(dsn: str, session: date) -> dict:
    blocked = dict(status="blocked", mode="shadow", session=str(session))
    if not dsn.strip():
        return blocked | dict(reason="PLANNING_DSN_REQUIRED")
    try:
        with psycopg.connect(dsn, connect_timeout=5) as db:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            if db.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS "
                          f"(SELECT 1 FROM {execution.PAPER_ACCOUNT})").fetchone()[0]:
                return blocked | dict(reason="SENTINEL_OFFLINE_REQUIRED")
            snapshot = _snapshot(db, session)
            rc1_integrity.verify_current(db)
            return snapshot
    except PlanningRefused as error:
        return blocked | dict(reason=error.reason)
    except (psycopg.Error, ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
        return blocked | dict(reason="RC1_REPORT_UNAVAILABLE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    result = report(os.getenv("STOCKER_PLANNING_DSN", ""), parser.parse_args().session)
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(0 if result["status"] == "observed" else 1)
