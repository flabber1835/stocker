"""Compare non-dispatchable RC1 account legs with optional read-only PAPER evidence."""

import argparse
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, localcontext
import json
import os
from pathlib import Path

import psycopg

from . import disputes, planning, rc1_admission, rc1_integrity, rc1_report
from . import alpaca_paper, execution, paper_orders, postgres, rc1_preview, rc1_targets, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import PlanningRefused, closing_calendar, decimal_text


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
        equity = v3_broker.opening_account(client)
        if equity.last_equity != account.prior_equity or equity.cash != account.cash:
            raise PaperReadBlocked("RC1_EQUITY_DISCREPANCY")
        actual = v3_broker.observe(client, account.account, account.session, expected=equity)
        expected = {s: (account.assets[s], q) for s, q in account.balances.items()}
        if getattr(account, "max_delivery", None) is not None:
            from . import aegis_delivery
            aegis_delivery.confirm(account, actual.activity, client=client)
        elif account.cash_review is not None:
            from . import rc1_opening_cash
            rc1_opening_cash.confirm(account, actual.activity, client=client)
        elif actual.activity:
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
        if actual.cash != account.cash or expected != {
                p.symbol: (p.asset_id, p.shares) for p in actual.positions}:
            raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")

    compare()
    verify_assets(client, account, proposal)
    if account.migration:
        from . import rc1_recovery_prices

        account.migration.history(client, account.session)
        rc1_recovery_prices.verify(account, proposal, client)
    compare()


def verify_assets(client, account, proposal=None, progress=None):
    held = required = account.assets.keys()
    if getattr(account, "max_delivery", None) is not None and (
            account.max_delivery.unowned or account.max_delivery.notice.kind == "cash"):
        term = account.max_delivery.notice
        if term.symbol in account.balances or proposal and proposal["legs"]:
            raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")
        held = required = held - {term.symbol}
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


def check_sale_funding(client, account, saved):
    """Prove mixed-order account eligibility without counting anticipated proceeds."""
    from . import rc1_fractional_power, rc1_posted

    proposal = saved["proposal"]
    if proposal.get("funding") == rc1_posted.POLICY and any("shares" in leg for leg in proposal["legs"]):
        rc1_fractional_power.read(client, account.prior_equity, account.cash)


def _observe_preview(account, client, saved):
    if account.reduce_only or account.migration:
        _observe(account, client, saved["proposal"])
    else:
        _observe(account, client)
    check_sale_funding(client, account, saved)


def _planning_connection(dsn):
    return psycopg.connect(dsn, connect_timeout=5)


@contextmanager
def planning_guard(dsn, session):
    if not isinstance(dsn, str):
        from .testudo_engine import is_projection
        if is_projection(dsn):
            dsn = dsn.collector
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


@contextmanager
def publication(dsn, previous, close, opening, paper, shadow, *, account=None):
    with _planning_connection(dsn) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if db.execute(f"SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS "
                      f"(SELECT FROM {execution.PAPER_ACCOUNT})").fetchone()[0]:
            raise PaperReadBlocked("SENTINEL_OFFLINE_REQUIRED")
        if disputes.held(db, opening):
            raise PaperReadBlocked("PLAN_DISPUTED")
        if account is None:
            saved = None
            snapshot, panel = rc1_report._snapshot(db, close)
        else:
            saved, capture = rc1_preview._current(db, close, account)
            snapshot = rc1_report._decision(db, close, capture)
        row = db.execute(f"""
            SELECT p.request_id, p.account FROM stocker_rebuild.rc1_publication p
            JOIN {postgres.TABLE} c ON c.request_id = p.request_id
            JOIN LATERAL json_to_record((c.frozen_input->>'snapshot')::json)
                AS frozen(prior_request_id text, prior_digest text) ON true
            LEFT JOIN stocker_rebuild.rc1_rehearsal r ON r.session = p.session
            LEFT JOIN stocker_rebuild.rc1_publication prev ON prev.session = %s
            WHERE p.session = %s AND (
                (p.seed IS NOT NULL AND r.session IS NULL AND c.result->'plan'->>'action_parent' IS NULL
                    AND frozen.prior_request_id IS NULL AND frozen.prior_digest IS NULL
                    AND NOT EXISTS (SELECT FROM stocker_rebuild.rc1_publication WHERE session < p.session))
                OR (p.seed IS NULL AND prev.account = p.account AND r.account = p.account
                    AND c.result->'plan'->>'action_parent' = prev.request_id
                    AND (frozen.prior_request_id, frozen.prior_digest) = (prev.request_id, prev.plan_digest)
                    AND (r.request_id, r.plan_digest) = (prev.request_id, prev.plan_digest)))
        """, (previous, close)).fetchone()
        if not row:
            raise PaperReadBlocked("RC1_PREDECESSOR_MISMATCH")
        key, owner = row
        if not owner.int or owner == paper or (shadow is not None and owner != shadow):
            raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
        if account is None:
            rc1_integrity.verify_current(db, owner, publication=(key, close), panel=panel)
        yield db, (key, snapshot["plan_digest"], owner, snapshot["capture"]), saved


def require_parent(db, previous, shadow, selected):
    """Bind a verified PAPER opening to the planning journal's preceding close."""
    proposal = selected.saved["proposal"]
    row = db.execute("""
        SELECT account, request_id, plan_digest FROM stocker_rebuild.rc1_publication WHERE session=%s
    """, (previous,)).fetchone()
    if (selected.saved["reviewed_close"] != str(previous)
            or row != (shadow, proposal["request_id"], proposal["plan_digest"])):
        raise PaperReadBlocked("RC1_PREDECESSOR_MISMATCH")


def _scope(day, account):
    previous, opening = planning.adjacent_sessions(closing_calendar(day), day)
    if (opening != account.session or account.quotes.keys() - account.assets.keys()
            or account.price_session is not None and account.quotes.keys() != account.assets.keys()):
        raise PaperReadBlocked("RC1_ACCOUNT_SCOPE_INVALID")
    return previous, opening


def _read(dsn, day, account, parent=None):
    previous, opening = _scope(day, account)
    if not isinstance(dsn, str):
        from .testudo_engine import is_projection
        if is_projection(dsn):
            return dsn.read(day, account, parent)
    with publication(dsn, previous, day, opening, account.account, None, account=account) as (db, source, saved):
        if parent is not None:
            require_parent(db, previous, source[2], parent)
        return saved


def read_account(fields, client):
    """Use the independent account pin when private input omits identity."""
    if isinstance(fields, dict) and "account" not in fields and client is not None:
        fields = {**fields, "account": client.account_id}
    account = rc1_targets.Account.model_validate(fields)
    if client is not None and account.account != client.account_id:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    return account


def review(dsn, day, account, client, expected_digest, parent=None):
    """Verify a particular preview again under the opening operator's control."""
    if client is None or client.account_id != account.account:
        raise PaperReadBlocked("PAPER_ACCOUNT_MISMATCH")
    calendar = closing_calendar(day)
    if not calendar.is_session(day) or calendar.next_session(day).date() != account.session:
        raise PaperReadBlocked("RC1_OPENING_SESSION_MISMATCH")
    saved = None
    if not isinstance(dsn, str):
        from . import aegis_paper
        if type(dsn) is aegis_paper.Projection and dsn.initial is not None:
            _scope(day, account)
            saved = dsn.before_observation(day, account, parent)
    if saved is None:
        saved = _read(dsn, day, account, parent)
    if saved["request_id"] != expected_digest:
        raise PaperReadBlocked("RC1_PREVIEW_DIGEST_MISMATCH")
    _observe_preview(account, client, saved)
    if _read(dsn, day, account, parent) != saved:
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
                    **({"migration": account.migration.mode} if account.migration else {}),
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
