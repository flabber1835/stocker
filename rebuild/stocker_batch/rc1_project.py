"""Publish a collected RC1 panel and the simulator mark atomically."""

from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from uuid import UUID

import psycopg

from . import postgres, rc1_collect, rc1_integrity, rc1_panel, rc1_prices, sentinel_checkpoints, v3_cycle, v3_posting
from .planning import PlanningRefused, closing_calendar
from .v3_allocation import BILL


def _invalid():
    return PlanningRefused("RC1_PUBLICATION_MISMATCH", "Verify the native projection, account and panel")


def _inputs(db, day, account, cash, row):
    catalog, state = rc1_collect.restore(db, row)
    if catalog is None:
        raise _invalid()
    quotes = {ticker: rc1_prices.Quotes(bars=(), raw_open=str(o), signal_open=str(s))
              for ticker, (o, s) in state.opens.items()}
    panel = rc1_panel.Panel(catalog, state.series, state.spy, rc1_prices.Prices((day,), quotes, state.spy))
    if row[1]:
        if (not cash or not cash.is_finite() or cash <= 0 or not postgres.planning_journal_empty(db)
                or db.execute("SELECT 1 FROM stocker_sim.cash UNION ALL SELECT 1 FROM stocker_sim.positions"
                              " UNION ALL SELECT 1 FROM stocker_sim.fills LIMIT 1").fetchone()):
            raise _invalid()
        origin = panel.origin(cash, account)
        db.execute("INSERT INTO stocker_sim.cash(balance) VALUES (%s)", (cash,))
        return origin, state.bill
    previous = closing_calendar(day).previous_session(day).date()
    prior = db.execute("""
        SELECT p.request_id, p.plan_digest, r.leader_marks FROM stocker_rebuild.rc1_publication p
        LEFT JOIN stocker_rebuild.rc1_rehearsal r
          ON r.session=%s AND r.account=p.account AND r.request_id=p.request_id AND r.plan_digest=p.plan_digest
        WHERE p.session=%s AND p.account=%s
    """, (day, previous, account)).fetchone()
    if not prior:
        raise _invalid()
    plan = v3_cycle.approved(db, day, *prior[:2])
    events = v3_posting.require_prepared(db, prior[0], plan)
    symbols = rc1_collect.current_symbols(plan, v3_posting._saved(db, prior[0])[2])
    market, signals = panel.closing_inputs(symbols, events, terminal=prior[2])
    inputs = v3_cycle.Continuation(source="historical", action_account=account, prior_request_id=prior[0],
                                   prior_digest=prior[1], market=market.model_copy(update={"events": events}),
                                   signals=signals)
    return inputs, state.bill


def closing_equity(cash, positions, marks, bill):
    """Mark settled simulator assets at the frozen raw closes. Exclude unpaid claims."""
    with localcontext() as ctx:
        ctx.prec = 64
        equity = cash
        for sid, shares in positions:
            mark = bill if sid == BILL else marks.get(sid)
            if not mark:
                raise _invalid()
            equity += shares * mark
        return equity


def project(db, day: date, account: UUID, cash: Decimal | None = None):
    with postgres.read_committed_transaction(db):
        sentinel_checkpoints.lock_offline(db)
        row = rc1_collect.latest(db)
        if (not account.int or not row or row[0] != day or row[1] != (cash is not None)):
            raise _invalid()
        rc1_integrity.verify_current(db, account)
        saved = db.execute("""
            SELECT capture, account, seed, request_id, plan_digest FROM stocker_rebuild.rc1_publication
            WHERE session=%s
        """, (day,)).fetchone()
        if saved:
            rc1_collect.verify_capture(row)
            if saved[:3] != (row[3], account, cash):
                raise _invalid()
            target = closing_calendar(day).next_session(day).date()
            v3_cycle.approved(db, target, saved[3], saved[4])
            return postgres.load_result(db, saved[3])

        inputs, bill = _inputs(db, day, account, cash, row)
        result = v3_cycle.project(db, inputs.model_dump_json().encode())
        if result["status"] != "projected":
            raise _invalid()
        balance = db.execute("SELECT balance FROM stocker_sim.cash WHERE account").fetchone()
        if not balance:
            raise _invalid()
        positions = db.execute("SELECT security_id, shares FROM stocker_sim.positions WHERE shares>0")
        marks = {sid: mark.raw_close for sid, mark in inputs.market.securities.items()}
        equity = closing_equity(balance[0], positions, marks, bill)
        db.execute("INSERT INTO stocker_sim.closing_equity VALUES (%s,%s,%s)", (result["request_id"], day, equity))
        db.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,%s,%s,%s)",
                   (day, row[3], account, cash, result["request_id"], result["plan_digest"]))
        return result


def run(dsn, day, account, cash):
    try:
        with psycopg.connect(dsn, autocommit=True) as db:
            saved = project(db, day, UUID(account), Decimal(cash) if cash is not None else None)
        plan = saved["plan"]
        return dict(status="projected", request_id=saved["request_id"], plan_digest=saved["plan_digest"],
                    opening=plan["target_session"], positions=len(plan["shadow_book"]["holdings"]),
                    entries=len(plan["shadow_book"]["entries"]), exposure=plan["target_core_exposure"])
    except PlanningRefused as error:
        return dict(status="blocked", reason=error.reason)
    except (ValueError, KeyError, InvalidOperation, psycopg.Error):
        return dict(status="blocked", reason="RC1_PUBLICATION_INVALID")
