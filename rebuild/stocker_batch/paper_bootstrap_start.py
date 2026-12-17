"""Bind a prepared book to an idle PAPER account and publish its first close."""

from hashlib import sha256
import json
from pathlib import Path

import psycopg
from pydantic import ValidationError

from . import paper_coordination as coordination
from .alpaca_close import run_alpaca_close, utcnow
from .alpaca_data import SIP_DELAY
from .alpaca_paper import PaperClient, PaperReadBlocked
from .execution import INTENTS, PAPER_ACCOUNT, PAPER_INITIALIZED_SQL, PREFLIGHT
from .paper_bootstrap import PaperBootstrap, bootstrap_ranking
from .paper_orders import TradingAccount, require_trading_enabled, run_paper_session
from .paper_price_refresh import install_bootstrap_window, matches_bootstrap_window
from .planning import BootstrapBinding, PlanningRefused, adjacent_sessions, closing_calendar
from .postgres import TABLE, alpaca_capture_id, canonical_json, captured_plan_matches, read_committed_transaction, unique_keys


def verify_starting_account(client: PaperClient, prepared: PaperBootstrap) -> None:
    account = client.account(TradingAccount)
    require_trading_enabled(account)
    if account.cash < prepared.prior.cash:
        raise PaperReadBlocked("PAPER_BOOTSTRAP_CASH_MISMATCH")
    actual = {}
    for position in client.positions():
        if position.side != "long" or position.shares <= 0 or position.symbol in actual:
            raise PaperReadBlocked("PAPER_BOOTSTRAP_BOOK_MISMATCH")
        actual[position.symbol] = position.shares
    expected = {symbol: lot.shares for symbol, lot in prepared.prior.positions.items()}
    if actual != expected:
        raise PaperReadBlocked("PAPER_BOOTSTRAP_BOOK_MISMATCH")
    if client.open_orders():
        raise PaperReadBlocked("PAPER_OPEN_ORDERS_EXIST")


def start_once(connection, client, coordinator_dsn: str, prepared: PaperBootstrap, directory: Path, check_only: bool) -> dict:
    binding = BootstrapBinding(package_sha256=sha256(canonical_json(prepared.model_dump(mode="json", by_alias=True))).hexdigest(),
                               account_id=client.account_id)
    window = prepared.window
    session = window.session
    day = {"close_session": session.isoformat(), "status": "blocked"}
    try:
        calendar = closing_calendar(session)
        _, target = adjacent_sessions(calendar, session, prepared.prior.session)
        initialized, = connection.execute(f"SELECT {PAPER_INITIALIZED_SQL}").fetchone()
        if not initialized:
            raise PlanningRefused("PAPER_JOURNAL_NOT_INITIALIZED", "Initialize the dedicated PAPER journal")
        account_row = connection.execute(f"SELECT account_id FROM {PAPER_ACCOUNT}").fetchone()
        if account_row is not None and account_row[0] != client.account_id:
            raise PaperReadBlocked("PAPER_JOURNAL_ACCOUNT_MISMATCH")

        row = connection.execute(f"""
            SELECT request_id, frozen_input, result FROM {TABLE} WHERE target_session IS NOT NULL
            ORDER BY target_session LIMIT 1
        """).fetchone()
        if row is not None:
            capture_id, frozen, result = row
            if frozen.get("bootstrap") != binding.model_dump(mode="json"):
                raise PlanningRefused("PAPER_BOOTSTRAP_JOURNAL_IN_USE", "The first plan belongs to a different starting package")
            if (account_row is None or result.get("status") != "planned" or result.get("request_id") != capture_id
                    or alpaca_capture_id(frozen) != capture_id
                    or not captured_plan_matches(frozen, result.get("plan"))):
                raise PlanningRefused("PAPER_BOOTSTRAP_CAPTURE_MISMATCH", "Verify the published first plan")
            return result
        used, = connection.execute(f"""
            SELECT EXISTS (SELECT 1 FROM {INTENTS}) OR
                   EXISTS (SELECT 1 FROM {PREFLIGHT} WHERE plan_request_id IS NOT NULL)
        """).fetchone()
        if used:
            raise PlanningRefused("PAPER_BOOTSTRAP_JOURNAL_IN_USE", "Start with a dedicated unused journal")
        now = utcnow()
        if now < calendar.session_close(session).to_pydatetime() + SIP_DELAY:
            raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait until 15 minutes after the regular close")
        if now >= calendar.session_open(target).to_pydatetime():
            raise PlanningRefused("PAPER_BOOTSTRAP_TARGET_OPENED", "Prepare a first plan before its target session opens")

        rank = bootstrap_ranking(prepared)
        with coordination.connect(coordinator_dsn) as coordinator:
            try:
                if coordination.dedicated(coordinator):
                    raise PaperReadBlocked("RC1_DEDICATED_JOURNAL")
                claims_ready, = coordinator.execute("SELECT to_regclass(%s) IS NOT NULL", (coordination.CLAIMS,)).fetchone()
            except psycopg.Error:
                raise coordination.CoordinationUnavailable from None
            if not claims_ready:
                raise coordination.CoordinationUnavailable
            approval = coordination.find_session_approval(coordinator, client.account_id, target)
            if approval is not None:
                raise PlanningRefused("PAPER_BOOTSTRAP_APPROVAL_EXISTS", "The account already has an approval for this target session")
        verify_starting_account(client, prepared)
        if check_only:
            present = matches_bootstrap_window(directory / f"{session.isoformat()}.json", window)
            return {**day, "status": "ready", "target_session": target.isoformat(),
                    "bootstrap_sha256": binding.package_sha256, "window_installed": present}
        install_bootstrap_window(directory, window)
        with read_committed_transaction(connection):
            result = run_alpaca_close(
                connection, session, canonical_json(prepared.prior.model_dump(mode="json")), paper_coordinator_dsn=coordinator_dsn,
                raw_ranking=canonical_json(rank.model_dump(mode="json", by_alias=True)), bootstrap=binding,
            )
            if result["status"] == "planned" and account_row is None:
                connection.execute(f"INSERT INTO {PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
        return result
    except (PlanningRefused, PaperReadBlocked) as error:
        reason = error.reason if isinstance(error, PlanningRefused) else str(error)
        return {**day, "reason": reason}
    except coordination.CoordinationUnavailable:
        return {**day, "reason": "PAPER_COORDINATOR_UNAVAILABLE"}
    except (OSError, ValidationError):
        return {**day, "reason": "PAPER_BOOTSTRAP_INPUT_UNAVAILABLE"}


def start_paper(dsn: str, coordinator_dsn: str, package: Path, directory: Path, *, check_only: bool = False) -> dict:
    try:
        prepared = PaperBootstrap.model_validate(json.loads(package.read_bytes(), object_pairs_hook=unique_keys))
    except (OSError, ValueError, RecursionError):
        return {"status": "blocked", "reason": "PAPER_BOOTSTRAP_INVALID"}
    return run_paper_session(dsn, start_once, coordinator_dsn, prepared, directory, check_only)
