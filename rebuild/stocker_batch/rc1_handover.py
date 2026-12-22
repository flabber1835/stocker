"""Publish one independently reproduced formation to a fresh offline RC1 journal."""

import argparse
from dataclasses import asdict, replace
from decimal import Decimal
import json
import os
from pathlib import Path
from uuid import UUID

import psycopg

from . import execution, postgres, rc1_cold_start, rc1_collect, rc1_signals, sentinel_checkpoints as journal
from . import rc1_actions, rc1_history, sentinel_planning, sentinel_replay, v3_cycle, wealth_v3
from .planning import PlanningRefused, decimal_text, session_input
from .rc1_universe import Series


def _invalid():
    return PlanningRefused("RC1_HANDOVER_CONFLICT", "Verify the formation, account and empty offline journal")


def _capture(panel, book, evidence, *, legacy_splits=False):
    day = book.session
    if not panel.bill or day != panel.days[-1]:
        raise _invalid()
    rows = panel.histories(len(panel.days) - 1)
    series = {}
    for key, row in sorted(rows.items()):
        splits = () if legacy_splits else rc1_history.applied_splits(panel.boundaries, row.ticker, row.first, day)
        series[UUID(key)] = Series(panel.stocks[key].asset, row.first, day, row.bars, applied_splits=splits)
    rolling = rc1_collect.Rolling(series=series, spy={d: panel.spy[d] for d in panel.days[-300:]},
                                  opens={}, bill=str(panel.bill),
                                  formation_types=dict(sorted(panel.classifications.items())),
                                  exit_marks=dict(sorted(panel.exit_marks.items())))
    tickers, securities, signals = {}, {}, {}
    for lot in (*book.holdings, *book.entries):
        key = lot.security_id
        row = rows[key]
        bar = row.bars[-1]
        if (not bar or bar.session != day or not bar.volume or not bar.signal_close
                or row.issuer != lot.issuer_id or str(panel.stocks[key].asset.asset_id) != key):
            raise _invalid()
        tickers[key] = row.ticker
        securities[key] = dict(ticker=row.ticker, raw_close=decimal_text(bar.raw_close))
        signals[key] = bar.signal_close
    digest, data = rc1_collect.encode(day, True, evidence, rolling)
    return digest, data, tickers, dict(securities=securities, signals=signals)


def _replay(db, result):
    parent = None
    peak = Decimal(result["capital"])
    for item in result["trail"]:
        observation = sentinel_replay.Observation.model_validate_json(postgres.canonical_json(item["observation"]))
        nav = Decimal(item["nav"])
        peak = max(peak, nav)
        if (nav <= 0 or Decimal(item["peak"]) != peak or observation.shadow_nav != float(nav)
                or observation.shadow_drawdown != sentinel_replay.research_drawdown(float(nav), float(peak))):
            raise _invalid()
        parent, decision = journal.replay_locked(db, observation, previous_id=parent)
        if (str(observation.session) != item["session"] or str(decision.next_open) != item["opening"]
                or decimal_text(decision.target) != item["exposure"]):
            raise _invalid()
    restored = asdict(decision.checkpoint)
    restored["session"] = str(restored["session"])
    if postgres.canonical_json(restored) != postgres.canonical_json(result["controller"]):
        raise _invalid()
    return parent, decision


def _unused(db):
    if not postgres.planning_journal_empty(db) or db.execute(f"""
        SELECT EXISTS (SELECT FROM {postgres.TABLE}) OR EXISTS (SELECT FROM {journal.TABLE})
            OR EXISTS (SELECT FROM {execution.INTENTS}) OR EXISTS (SELECT FROM {execution.PREFLIGHT})
            OR EXISTS (SELECT FROM stocker_rebuild.rc1_publication)
            OR EXISTS (SELECT FROM stocker_rebuild.rc1_rehearsal)
            OR EXISTS (SELECT FROM stocker_rebuild.figi_inventory)
            OR EXISTS (SELECT FROM stocker_sim.positions) OR EXISTS (SELECT FROM stocker_sim.cash)
            OR EXISTS (SELECT FROM stocker_sim.quotes) OR EXISTS (SELECT FROM stocker_sim.closing_equity)
            OR EXISTS (SELECT FROM stocker_sim.order_ids) OR EXISTS (SELECT FROM stocker_sim.fills)
            OR EXISTS (SELECT FROM stocker_sim.rejections) OR EXISTS (SELECT FROM stocker_sim.claims)
            OR EXISTS (SELECT FROM stocker_sim.opening_actions) OR EXISTS (SELECT FROM stocker_sim.opening_lots)
            OR EXISTS (SELECT FROM stocker_sim.action_ids)
    """).fetchone()[0]:
        raise _invalid()


def publish(db, root, day, cash, account, expected, *, evidence=None):
    if not account.int:
        raise _invalid()
    summary, result, panel = rc1_cold_start._calculate(root, day, cash, verify=True, evidence=evidence)
    book = wealth_v3.Book.model_validate(result["book"])
    state = rc1_signals.State.model_validate(result["measurements"])
    if (summary["sha256"] != expected or book.session != day or state.session != day
            or len(result["trail"]) != 127 or result["capital"] != decimal_text(cash)):
        raise _invalid()
    origin = rc1_collect.FORMATION + expected
    capture, data, tickers, market = _capture(panel, book, origin)
    last = result["trail"][-1]
    with postgres.read_committed_transaction(db):
        journal.lock_offline(db)
        row = rc1_collect.latest(db)
        if row is None:
            if (result["version"] != rc1_cold_start.formation.VERSION
                    or result.get("action_scope") != rc1_actions.DELIVERY_SCOPE):
                raise _invalid()
            _unused(db)
        else:
            rc1_collect.verify_capture(row)
            if row[:3] == (day, True, origin) and row[3] != capture:
                # Reproduce the original encoding on a retry. Never rewrite or upgrade a saved panel.
                _, original = rc1_collect.restore(db, row)
                if not original.formation_types:
                    panel = replace(panel, classifications={})
                if not original.exit_marks:
                    panel = replace(panel, exit_marks={})
                legacy = not any(s.applied_splits for s in original.series.values())
                capture, data, tickers, market = _capture(panel, book, origin, legacy_splits=legacy)
            if row[:4] != (day, True, origin, capture) or db.execute(
                    f"SELECT count(*) FROM {journal.TABLE}").fetchone() != (127,):
                raise _invalid()
        formation = dict(sha256=expected, cash=result["capital"], capture=capture.hex())
        snapshot = postgres.canonical_json(dict(formation=formation, market=market, action_account=str(account)))
        key = v3_cycle._request_id(snapshot)
        frozen = dict(snapshot=snapshot.decode())
        checkpoint, decision = _replay(db, result)
        plan = v3_cycle.projection(book, Decimal(last["nav"]), Decimal(last["peak"]), state, checkpoint, decision)
        plan.update(source="historical", formation=formation, action_account=str(account), action_tickers=tickers)
        if row is None:
            saved = sentinel_planning.save_projection(db, key, plan, frozen, decision.next_open,
                                                      version=v3_cycle.VERSION)
            db.execute("INSERT INTO stocker_rebuild.rc1_panel(session, initial, evidence, digest, payload)"
                       " VALUES (%s,true,%s,%s,%s)", (day, origin, capture, data))
            db.execute("INSERT INTO stocker_sim.cash(balance) VALUES (%s)", (cash,))
            db.execute("INSERT INTO stocker_sim.closing_equity VALUES (%s,%s,%s)", (key, day, cash))
            db.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,%s,%s,%s)",
                       (day, capture, account, cash, key, saved["plan_digest"]))
        else:
            saved = sentinel_planning.cached(db, key, frozen, version=v3_cycle.VERSION)
            if not saved or saved.get("plan") != plan:
                raise _invalid()
        v3_cycle.approved(db, decision.next_open, key, saved["plan_digest"])
        # Once preflight exists, the frozen batch and its receipts own recovery.
        if not db.execute(f"SELECT 1 FROM {execution.PREFLIGHT} WHERE plan_request_id=%s", (key,)).fetchone():
            if (db.execute("SELECT balance FROM stocker_sim.cash").fetchall() != [(cash,)]
                    or db.execute("SELECT 1 FROM stocker_sim.positions").fetchone()):
                raise _invalid()
        return dict(status="published", opening=str(decision.next_open), exposure=last["exposure"],
                    holdings=len(book.holdings), plan_digest=saved["plan_digest"], sha256=expected)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=session_input)
    parser.add_argument("directory", type=Path)
    parser.add_argument("account", type=UUID)
    parser.add_argument("--cash", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)
    try:
        dsn = os.getenv("STOCKER_PLANNING_DSN", "")
        if not dsn.strip():
            raise _invalid()
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
            output = publish(db, args.directory, args.session, Decimal(args.cash), args.account,
                             args.sha256, evidence=args.evidence)
    except PlanningRefused as error:
        output = dict(status="blocked", reason=error.reason)
    except (psycopg.Error, ArithmeticError, OSError, KeyError, ValueError, TypeError):
        output = dict(status="blocked", reason="RC1_HANDOVER_INVALID")
    print(json.dumps(output, sort_keys=True))
    return int(output["status"] == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
