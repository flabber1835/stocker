"""Compare non-dispatchable RC1 account legs with optional read-only PAPER evidence."""

import argparse
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path

import psycopg

from . import disputes, rc1_admission
from . import alpaca_paper, execution, paper_orders, postgres, rc1_preview, rc1_targets, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import PlanningRefused, Positive, closing_calendar, decimal_text


class Equity(paper_orders.TradingAccount):
    last_equity: Positive


def _client():
    client = alpaca_paper.client_from_environment()
    if isinstance(client, dict):
        raise PaperReadBlocked(client["reason"])
    return client


def _observe(account, client=None, proposal=None):
    if client is None:
        client = _client()
    if client.account_id != account.account:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")

    def compare():
        equity = client.account(Equity)
        paper_orders.require_trading_enabled(equity)
        if equity.last_equity != account.prior_equity or equity.cash != account.cash:
            raise PaperReadBlocked("RC1_EQUITY_DISCREPANCY")
        actual = v3_broker.observe(client, account.account, account.session)
        expected = {s: (account.assets[s], q) for s, q in account.balances.items()}
        if account.cash_review is not None:
            from . import rc1_opening_cash
            rc1_opening_cash.confirm(account, actual.activity)
        elif actual.activity:
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
        if actual.cash != account.cash or expected != {
                p.symbol: (p.asset_id, p.shares) for p in actual.positions}:
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")

    compare()
    verify_assets(client, account, proposal)
    compare()


def verify_assets(client, account, proposal=None, progress=None):
    held = required = account.assets.keys()
    if account.reduce_only:
        legs = proposal["legs"] if proposal else []
        if not legs or any("shares" not in leg or "notional" in leg for leg in legs):
            raise PaperReadBlocked("RC1_ASSET_DISCREPANCY")
        held, completed = account.balances.keys(), 0
        if progress is not None:
            completed, observed = progress
            held = {p.symbol for p in observed.positions}
        # Reconciliation proves the exact prefix of sorted exits before a resume.
        required = set(sorted(leg["symbol"] for leg in legs)[completed:])
        if not required <= held <= account.assets.keys():
            raise PaperReadBlocked("RC1_ASSET_DISCREPANCY")
    for symbol in sorted(held):
        raw = client.request(f"/v2/assets/{symbol}")
        asset = paper_orders.Asset.model_validate(raw)
        if (raw.get("id") != str(account.assets[symbol]) or asset.symbol != symbol
                or symbol in required and not (asset.tradable and asset.fractionable)):
            raise PaperReadBlocked("RC1_ASSET_DISCREPANCY")


def _observe_preview(account, client, saved):
    if account.reduce_only:
        _observe(account, client, saved["proposal"])
    else:
        _observe(account, client)


def _planning_connection(dsn):
    return psycopg.connect(dsn, connect_timeout=5)


@contextmanager
def planning_guard(dsn, session):
    if not dsn:
        raise PaperReadBlocked("RC1_PLANNING_DSN_REQUIRED")
    with _planning_connection(dsn) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
        if disputes.paper_database(db):
            raise PaperReadBlocked("SENTINEL_OFFLINE_REQUIRED")
        # A writer may have committed while this statement waited. Read in the next statement.
        db.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", disputes.REVIEW_LOCK)
        if disputes.held(db, session):
            raise PaperReadBlocked("PLAN_DISPUTED")
        yield


def _read(dsn, day, account):
    with psycopg.connect(dsn, connect_timeout=5) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if db.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS "
                      f"(SELECT 1 FROM {execution.PAPER_ACCOUNT})").fetchone()[0]:
            raise PaperReadBlocked("SENTINEL_OFFLINE_REQUIRED")
        if disputes.held(db, account.session):
            raise PaperReadBlocked("PLAN_DISPUTED")
        # Scope the account using metadata only. The preview verifies the full panel in this transaction.
        row = db.execute("""
            SELECT p.session, u.account FROM stocker_rebuild.rc1_panel p
            LEFT JOIN stocker_rebuild.rc1_publication u ON (u.session, u.capture) = (p.session, p.digest)
        """).fetchone()
        if not row or row[0] != day:
            raise PaperReadBlocked("RC1_PANEL_NOT_CURRENT")
        if row[1] is None or row[1] == account.account or account.quotes.keys() - account.assets.keys():
            raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
        saved, _ = rc1_preview._current(db, day, account)
        return saved


def read_account(fields, client):
    """Use the independent account pin when private input omits identity."""
    if isinstance(fields, dict) and "account" not in fields and client is not None:
        fields = {**fields, "account": client.account_id}
    account = rc1_targets.Account.model_validate(fields)
    if client is not None and account.account != client.account_id:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    return account


def review(dsn, day, account, client, expected_digest):
    """Verify a particular preview again under the opening operator's control."""
    if client is None or client.account_id != account.account:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    calendar = closing_calendar(day)
    if not calendar.is_session(day) or calendar.next_session(day).date() != account.session:
        raise PaperReadBlocked("RC1_OPENING_SESSION_MISMATCH")
    saved = _read(dsn, day, account)
    if saved["request_id"] != expected_digest:
        raise PaperReadBlocked("RC1_PREVIEW_DIGEST_MISMATCH")
    _observe_preview(account, client, saved)
    if _read(dsn, day, account) != saved:
        raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
    return saved


def run(dsn, day, path, *, observe=False):
    blocked = dict(status="blocked", session=str(day))
    if not dsn:
        return dict(blocked, reason="RC1_PLANNING_DSN_REQUIRED")
    try:
        fields = json.loads(path.read_bytes(), object_pairs_hook=postgres.unique_keys)
        client = _client() if observe else None
        account = read_account(fields, client)
        saved = _read(dsn, day, account)
        if observe:
            _observe_preview(account, client, saved)
            if _read(dsn, day, account) != saved:
                raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
        proposal = saved["proposal"]
        legs = [{k: v for k, v in leg.items() if k != "asset_id"} for leg in proposal["legs"]]
        with localcontext() as ctx:
            ctx.prec = 64
            buys = sum((Decimal(leg["notional"]) for leg in legs if "notional" in leg), Decimal(0))
            shortfall = max(Decimal(0), buys - account.cash)
        return dict(status="preview", evidence="paper_observed" if observe else "operator_only",
                    **rc1_admission.summary(proposal),
                    session=str(day), opening=proposal["session"], plan_digest=proposal["plan_digest"],
                    preview_digest=saved["request_id"], exposure=proposal["exposure"], legs=legs,
                    funding=proposal.get("funding", "exact"),
                    cash=decimal_text(account.cash), buys=decimal_text(buys), shortfall=decimal_text(shortfall))
    except PlanningRefused as error:
        return dict(blocked, reason=error.reason)
    except PaperReadBlocked as error:
        return dict(blocked, reason=str(error))
    except (OSError, psycopg.Error, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
        return dict(blocked, reason="RC1_PREVIEW_INVALID")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    parser.add_argument("account", type=Path)
    parser.add_argument("--observe", action="store_true")
    args = parser.parse_args()
    report = run(os.getenv("STOCKER_PLANNING_DSN"), args.session, args.account, observe=args.observe)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(int(report["status"] != "preview"))
