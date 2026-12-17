"""Commands for the Stocker rebuild."""

import argparse
from datetime import date
import json
import os
from pathlib import Path
import sys

import psycopg

from . import disputes, execution, simulator
from .postgres import block, canonical_json, initialize, record_unavailable_snapshot, request_id, run_close, unique_keys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Create the planning, execution and simulator tables")
    history = commands.add_parser("rc1-history-coverage", help="Inspect offline listing coverage without fetching")
    history.add_argument("session", type=date.fromisoformat)
    history.add_argument("--intervals", type=Path)
    history.add_argument("--details", action="store_true")
    classify = commands.add_parser("refresh-rc1-universe", help="Classify active US listings for offline RC1")
    classify.add_argument("session", type=date.fromisoformat)
    commands.add_parser("rc1-shadow-evening", help="Rehearse today's completed exchange session offline")
    rehearse = commands.add_parser("rehearse-rc1", help="Replay an offline session with simulated fills")
    rehearse.add_argument("session", type=date.fromisoformat)
    rehearse.add_argument("account")
    rehearse.add_argument("directory", type=Path)
    rehearse.add_argument("review", type=Path)
    project = commands.add_parser("project-rc1-close", help="Project a collected RC1 simulation")
    project.add_argument("session", type=date.fromisoformat)
    project.add_argument("account")
    project.add_argument("--cash")
    collect = commands.add_parser("collect-rc1-close", help="Collect an offline RC1 closing panel")
    collect.add_argument("session", type=date.fromisoformat)
    collect.add_argument("directory", type=Path)
    collect.add_argument("--intervals", type=Path)
    paper = commands.add_parser("init-paper-db", help="Create the planning and execution tables for PAPER")
    paper.add_argument("--rc1", action="store_true", help="Reserve an empty journal for supervised RC1")
    review = commands.add_parser("review-plan", help="Record verified evidence for one disputed close")
    review.add_argument("plan_request_id")
    review.add_argument("conflict_request_id")
    review.add_argument("decision", choices=("confirm-original", "retire"))
    review.add_argument("--evidence", required=True)
    review.add_argument("--paper", action="store_true")
    close = commands.add_parser("plan-close", help="Plan from a frozen closing snapshot")
    close.add_argument("snapshot", type=Path)
    replay = commands.add_parser("replay-sentinel", help="Save one offline Sentinel close without planning orders")
    replay.add_argument("observation", type=Path)
    predecessor = replay.add_mutually_exclusive_group(required=True)
    predecessor.add_argument("--origin", action="store_true", help="Start a fresh research history")
    predecessor.add_argument("--after", action="append", metavar="CHECKPOINT_ID", help="Continue the preceding close")
    generate = commands.add_parser("generate-ranking", help="Compile a frozen V5 ranking from a retained price window")
    generate.add_argument("window", type=Path)
    seed = commands.add_parser("seed-paper-prices", help="Download the initial historical SIP windows")
    seed.add_argument("session", type=date.fromisoformat)
    seed.add_argument("universe", type=Path)
    seed.add_argument("directory", type=Path)
    refresh = commands.add_parser("update-paper-prices", help="Publish the next completed session's PAPER price window")
    refresh.add_argument("session", type=date.fromisoformat)
    refresh.add_argument("directory", type=Path)
    prepare = commands.add_parser("prepare-paper-bootstrap", help="Prepare the first PAPER close from retained windows")
    prepare.add_argument("session", type=date.fromisoformat)
    prepare.add_argument("starting_state", type=Path, nargs="?")
    prepare.add_argument("directory", type=Path)
    prepare.add_argument("--cash-usd", help="Seed an empty shadow book with this cash allocation")
    prepare.add_argument("--formation-started", action="store_true", help="Carry formation known to precede the retained windows")
    prepare.add_argument("--portfolio-initialized", action="store_true", default=None,
                         help="The starting-book file describes a portfolio that has already filled an entry")
    formation = commands.add_parser("plan-initial-formation", help="Model the first Wealth Core formation cohort offline")
    formation.add_argument("package", type=Path)
    launch = commands.add_parser("bootstrap-paper", help="Verify a prepared PAPER book and publish its first close")
    launch.add_argument("package", type=Path)
    launch.add_argument("directory", type=Path)
    launch.add_argument("--check", action="store_true", help="Verify the bootstrap prerequisites without publishing")
    alpaca_close = commands.add_parser("plan-alpaca-close", help="Capture Alpaca SIP closes and publish the next-session plan")
    alpaca_close.add_argument("session", type=date.fromisoformat)
    alpaca_close.add_argument("prior_state", type=Path, nargs="?", help="Seed a starting state from a file")
    alpaca_close.add_argument("--paper", action="store_true", help="Use the isolated PAPER journal and approvals")
    admission = alpaca_close.add_mutually_exclusive_group()
    admission.add_argument("--admission", metavar="SYMBOL", help="Select one eligible admission for this PAPER close")
    admission.add_argument("--ranking", type=Path, metavar="PATH", help="Select a PAPER admission from a frozen V5 ranking")
    morning = commands.add_parser("simulate-open", help="Execute a saved order in the simulator")
    morning.add_argument("session", type=date.fromisoformat)
    commands.add_parser("observe-paper", help="Read the bound Alpaca PAPER account once")
    for command, help_text in (
        ("paper-buy", "Submit or reconcile a one-time $100 PAPER buy"),
        ("paper-sell", "Submit or reconcile the full exit from the PAPER buy"),
    ):
        paper = commands.add_parser(command, help=help_text)
        paper.add_argument("session", type=date.fromisoformat)
        paper.add_argument("symbol")
        if command == "paper-sell":
            paper.add_argument("--resume-after", metavar="CLIENT_ORDER_ID", help="Sell a terminal order's remainder")
    paper_open = commands.add_parser("paper-open", help="Execute a committed PAPER exit plan")
    paper_open.add_argument("session", type=date.fromisoformat)
    paper_open.add_argument("plan_approval_id")
    paper_open.add_argument("--resume-after", metavar="CLIENT_ORDER_ID", help="Sell a terminal order's remainder")
    paper_approve = commands.add_parser("paper-approve", help="Approve the exact saved PAPER plan")
    paper_approve.add_argument("session", type=date.fromisoformat)
    paper_approve.add_argument("plan_request_id")
    commands.add_parser("paper-morning", help="Run one scheduled PAPER opening for the current exchange session")
    commands.add_parser("paper-evening", help="Run one scheduled PAPER close for the current exchange session")
    paper_status = commands.add_parser("paper-status", help="Inspect the saved PAPER plan and opening evidence for a session")
    paper_status.add_argument("session", type=date.fromisoformat)
    args = parser.parse_args()
    if args.command == "replay-sentinel" and args.after and len(args.after) > 1:
        parser.error("replay-sentinel requires exactly one preceding checkpoint ID")
    if args.command == "seed-paper-prices":
        from decimal import DecimalException

        from .alpaca_close import utcnow
        from .paper_price_seed import publish_seed
        from .planning import PlanningRefused

        try:
            published = publish_seed(args.session, args.universe, args.directory, utcnow())
            result = {"session": args.session.isoformat(), "status": "published" if published else "reused"}
        except PlanningRefused as error:
            print(json.dumps({"status": "blocked", "reason": error.reason, "detail": str(error)}), file=sys.stderr)
            return 1
        except (OSError, ValueError, DecimalException, RecursionError):
            print(json.dumps({"status": "blocked", "reason": "PAPER_SEED_INPUT_INVALID"}), file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.command == "prepare-paper-bootstrap":
        from .paper_bootstrap import prepare_bootstrap
        from .planning import PlanningRefused

        try:
            prepared = prepare_bootstrap(args.session, args.starting_state, args.directory,
                                         formation_started=args.formation_started, cash_usd=args.cash_usd,
                                         portfolio_initialized=args.portfolio_initialized)
        except PlanningRefused as error:
            print(json.dumps({"status": "blocked", "reason": error.reason, "detail": str(error)}), file=sys.stderr)
            return 1
        except (ValueError, RecursionError):
            print(json.dumps({"status": "blocked", "reason": "PAPER_BOOTSTRAP_INVALID"}), file=sys.stderr)
            return 1
        print(canonical_json(prepared.model_dump(mode="json", by_alias=True)).decode())
        return 0
    if args.command == "plan-initial-formation":
        from .formation import plan_initial_formation
        from .paper_bootstrap import PaperBootstrap
        from .planning import PlanningRefused

        try:
            prepared = PaperBootstrap.model_validate(json.loads(args.package.read_bytes(), object_pairs_hook=unique_keys))
            result = plan_initial_formation(prepared)
        except PlanningRefused as error:
            print(json.dumps({"status": "blocked", "reason": error.reason, "detail": str(error)}), file=sys.stderr)
            return 1
        except (OSError, ValueError, RecursionError):
            print(json.dumps({"status": "blocked", "reason": "PAPER_BOOTSTRAP_INVALID"}), file=sys.stderr)
            return 1
        print(canonical_json(result).decode())
        return 0
    if args.command == "update-paper-prices":
        from .alpaca_close import utcnow
        from .paper_price_refresh import publish_window
        from .paper_recovery import retry_exit_code
        from .planning import PlanningRefused, closing_calendar

        session = args.session
        try:
            _, published = publish_window(args.directory, session, closing_calendar(session), utcnow())
            result = {"session": session.isoformat(), "status": "published" if published else "reused"}
        except PlanningRefused as error:
            result = {"status": "blocked", "reason": error.reason, "detail": str(error)}
        except (OSError, ValueError):
            result = {"status": "blocked", "reason": "PAPER_RANKING_WINDOW_INVALID"}
        print(json.dumps(result, sort_keys=True))
        return retry_exit_code(result, {"published", "reused"})
    if args.command == "generate-ranking":
        from .planning import PlanningRefused
        from .ranking_window import RankingWindow, compile_ranking

        try:
            window = RankingWindow.model_validate(json.loads(args.window.read_bytes(), object_pairs_hook=unique_keys))
            frame = compile_ranking(window)
        except PlanningRefused as error:
            print(json.dumps({"status": "blocked", "reason": error.reason, "detail": str(error)}), file=sys.stderr)
            return 1
        except (OSError, ValueError, RecursionError):
            print(json.dumps({"status": "blocked", "reason": "RANKING_WINDOW_INVALID"}), file=sys.stderr)
            return 1
        print(canonical_json(frame.model_dump(mode="json", by_alias=True)).decode())
        return 0
    if args.command == "observe-paper":
        from .alpaca_paper import observe_paper

        result = observe_paper()
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "observed" else 1

    paper_close = args.command == "plan-alpaca-close" and args.paper
    scheduled = args.command in {"paper-morning", "paper-evening"}
    on_paper = paper_close or scheduled or args.command in {
        "init-paper-db", "bootstrap-paper", "paper-buy", "paper-sell", "paper-approve", "paper-open", "paper-status",
    }
    dsn_variable = "STOCKER_PAPER_DSN" if on_paper else "STOCKER_PLANNING_DSN"
    dsn = os.getenv(dsn_variable)
    if args.command == "review-plan" and args.paper:
        dsn_variable = "STOCKER_PAPER_COORDINATOR_DSN"
        dsn = os.getenv(dsn_variable)
    if not dsn:
        parser.error(f"set {dsn_variable} to the isolated rebuild PostgreSQL database")

    if args.command == "rc1-shadow-evening":
        from .rc1_rehearsal import evening

        result = evening(dsn, os.environ)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"projected", "skipped"} else 1

    if args.command == "rehearse-rc1":
        from .rc1_rehearsal import run

        result = run(dsn, args.session, args.account, args.directory, args.review)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "projected" else 1

    if args.command == "project-rc1-close":
        from .rc1_project import run

        result = run(dsn, args.session, args.account, args.cash)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "projected" else 1

    if args.command == "rc1-history-coverage":
        from .rc1_coverage import inspect

        result = inspect(dsn, args.session, args.intervals, details=args.details)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "inspected" else 1

    if args.command == "collect-rc1-close":
        from .rc1_collect import run

        result = run(dsn, args.directory, args.session, args.intervals)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"collected", "reused"} else 1

    if args.command == "refresh-rc1-universe":
        from .rc1_universe import refresh_summary

        result = refresh_summary(dsn, args.session)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "classified" else 1

    if args.command == "paper-status":
        from .paper_status import paper_session_status

        result = paper_session_status(dsn, args.session)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "observed" else 1

    coordinator = None
    if paper_close or scheduled or args.command in {"bootstrap-paper", "paper-approve", "paper-open"}:
        coordinator = os.getenv("STOCKER_PAPER_COORDINATOR_DSN")
        if not coordinator:
            parser.error("set STOCKER_PAPER_COORDINATOR_DSN to the shared PAPER coordinator database")

    if args.command == "bootstrap-paper":
        from .paper_bootstrap_start import start_paper
        from .paper_recovery import retry_exit_code

        result = start_paper(dsn, coordinator, args.package, args.directory, check_only=args.check)
        print(json.dumps(result, sort_keys=True))
        return retry_exit_code(result, {"ready", "planned"})

    if args.command == "paper-morning":
        from .paper_morning import run_paper_morning
        from .paper_recovery import retry_exit_code

        result = run_paper_morning(dsn, coordinator)
        print(json.dumps(result, sort_keys=True))
        return retry_exit_code(result, {"reconciled", "no_trade", "skipped"})

    if args.command == "paper-evening":
        from .paper_evening import run_paper_evening
        from .paper_recovery import retry_exit_code

        ranking_directory = os.getenv("STOCKER_PAPER_RANKING_DIR")
        refresh = os.getenv("STOCKER_PAPER_REFRESH_WINDOWS", "0")
        if refresh not in {"0", "1"} or (refresh == "1" and not ranking_directory):
            parser.error("STOCKER_PAPER_REFRESH_WINDOWS must be 0 or 1 and requires STOCKER_PAPER_RANKING_DIR when enabled")
        result = run_paper_evening(dsn, coordinator, ranking_directory=Path(ranking_directory) if ranking_directory else None,
                                   refresh_ranking=refresh == "1")
        print(json.dumps(result, sort_keys=True))
        return retry_exit_code(result, {"planned", "skipped"})

    if args.command in {"paper-buy", "paper-sell", "paper-approve", "paper-open"}:
        if args.command == "paper-buy":
            from .paper_buy import run_paper_buy

            result = run_paper_buy(dsn, args.session, args.symbol)
        elif args.command == "paper-sell":
            from .paper_sell import run_paper_sell

            result = run_paper_sell(dsn, args.session, args.symbol, resume_after=args.resume_after)
        else:
            from .paper_open import run_paper_approve, run_paper_open

            if args.command == "paper-approve":
                result = run_paper_approve(dsn, coordinator, args.session, args.plan_request_id)
            else:
                result = run_paper_open(dsn, coordinator, args.session, args.plan_approval_id,
                                        resume_after=args.resume_after)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"approved", "reconciled", "no_trade"} else 1

    if args.command == "simulate-open":
        result = execution.run_simulated_open(dsn, args.session)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] in {"reconciled", "no_trade"} else 1

    with psycopg.connect(dsn) as connection:
        if args.command == "replay-sentinel":
            from .planning import PlanningRefused, session_input
            from .sentinel_checkpoints import replay_close

            try:
                data = json.loads(args.observation.read_bytes(), object_pairs_hook=unique_keys)
                if not isinstance(data, dict):
                    raise ValueError("Expected an observation")
                data["session"] = session_input(data.get("session"))
                key, decision = replay_close(connection, data, previous_id=None if args.origin else args.after[0])
            except PlanningRefused as error:
                print(json.dumps({"status": "blocked", "reason": error.reason}))
                return 1
            except (OSError, ValueError, RecursionError):
                print(json.dumps({"status": "blocked", "reason": "SENTINEL_OBSERVATION_INVALID"}))
                return 1
            print(json.dumps({"status": "saved", "checkpoint_id": key, "next_open": decision.next_open.isoformat(),
                              "target": str(decision.target)}, sort_keys=True))
            return 0
        if args.command == "review-plan":
            result = disputes.review(connection, args.plan_request_id, args.conflict_request_id, args.decision,
                                     args.evidence, paper=args.paper)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["status"] == "reviewed" else 1
        if args.command in {"init-db", "init-paper-db"}:
            connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", execution.ACCOUNT_LOCK)
            conflict = execution.SIMULATOR_SQL if on_paper else execution.PAPER_INITIALIZED_SQL
            if connection.execute(f"SELECT {conflict}").fetchone()[0]:
                print(json.dumps(dict(status="blocked", reason="JOURNAL_MODE_CONFLICT")))
                return 1
            if on_paper:
                connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", disputes.REVIEW_LOCK)
            initialize(connection)
            execution.initialize(connection)
            if args.command == "init-db":
                from . import figi_cache, rc1_collect, sentinel_checkpoints

                simulator.initialize(connection)
                sentinel_checkpoints.initialize(connection)
                figi_cache.initialize(connection)
                rc1_collect.initialize(connection)
            else:
                from . import paper_coordination

                paper_coordination.initialize(connection)
                if args.rc1 and not paper_coordination.reserve_rc1(connection):
                    connection.rollback()
                    print(json.dumps(dict(status="blocked", reason="JOURNAL_MODE_CONFLICT")))
                    return 1
                if paper_coordination.dedicated(connection):
                    return 0
                connection.commit()
                connection.execute("SELECT pg_advisory_xact_lock(%s, %s)", execution.ACCOUNT_LOCK)
                if not disputes.forward_pending(connection, os.getenv("STOCKER_PAPER_COORDINATOR_DSN")):
                    print(json.dumps({"status": "blocked", "reason": "PAPER_COORDINATOR_UNAVAILABLE"}))
                    return 1
            return 0
        capture = args.command == "plan-alpaca-close"
        input_path = args.prior_state if capture else args.snapshot
        try:
            raw = input_path.read_bytes() if input_path is not None else None
        except OSError as error:
            path_key = os.fsencode(os.path.abspath(input_path))
            if capture:
                path_key = args.session.isoformat().encode() + b"\0" + path_key
            result = record_unavailable_snapshot(
                connection, path_key, missing=isinstance(error, FileNotFoundError), prior_state=capture,
            )
        else:
            if capture:
                from .alpaca_close import run_alpaca_close

                try:
                    ranking = args.ranking.read_bytes() if args.ranking is not None else None
                except OSError:
                    key = request_id(args.session.isoformat().encode() + b"\0" + os.fsencode(args.ranking.absolute()),
                                     namespace=b"paper-unavailable-ranking\0")
                    result = block(connection, key, "PAPER_RANKING_UNAVAILABLE", "Read the frozen V5 ranking file")
                else:
                    result = run_alpaca_close(connection, args.session, raw, paper_coordinator_dsn=coordinator,
                                              admission_candidate=args.admission, raw_ranking=ranking)
            else:
                result = run_close(connection, raw, paper_coordinator_dsn=os.getenv("STOCKER_PAPER_COORDINATOR_DSN"))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"planned", "projected"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
