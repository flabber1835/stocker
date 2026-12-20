"""Measure verified RC1 PAPER openings from offline journal snapshots."""

import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path

import psycopg
from pydantic import TypeAdapter

from . import disputes, execution, paper_coordination as coord, postgres
from . import rc1_approval, rc1_funding, rc1_posted, rc1_resolution, rc1_targets, v3_cycle
from .alpaca_paper import PaperReadBlocked
from .paper_orders import valid_paper_symbol
from .planning import PlanningRefused, Positive, closing_calendar, decimal_text, session_input
from .rc1_alignment_values import Incomplete, Opening, measure
from .v3_allocation import BILL

_PRICES = TypeAdapter(dict[str, Positive])
_BAD_EVIDENCE = (ValueError, TypeError, KeyError, ArithmeticError, AttributeError, PlanningRefused,
                 PaperReadBlocked, coord.CoordinationUnavailable)


def _same_units(db, account, actions):
    from . import rc1_actions, rc1_collect

    _, eligible = rc1_collect.inventory(db, account.session)
    if any(eligible[uid].asset.ticker != name for name, uid in account.assets.items() if name != BILL):
        raise Incomplete("OPENING_MARKS_UNPROVEN")
    rc1_actions.check_families(actions.groups)
    held = set(account.balances)
    for kind in ("forward_splits", "reverse_splits", "unit_splits", "stock_dividends"):
        for event in actions.groups.get(kind, ()):
            if not rc1_actions.overlaps(kind, event, held, set()):
                continue
            day = session_input(event.get(rc1_actions.ACTION_FAMILIES[kind][0]))
            if account.price_session < day <= account.session:
                raise Incomplete("OPENING_MARKS_UNPROVEN")


def _prices(db, account, plan, proposal, shadow):
    scope = proposal.get("account", {})
    repair = bool(scope.get("recover_from"))
    migration = account.migration
    if migration:
        migration.confirm(plan, account)
    tickers = plan["action_tickers"] | {BILL: BILL}
    names = set(tickers.values())
    extra = account.assets.keys() - names
    if (names - account.assets.keys() or len(tickers) != len(names)
            or len(set(account.assets.values())) != len(account.assets)
            or not all(valid_paper_symbol(s) and uid.int for s, uid in account.assets.items())):
        raise Incomplete("ASSET_SCOPE_MISMATCH")
    if extra:
        legs = {leg["symbol"]: leg for leg in proposal.get("legs", [])}
        for name in extra:
            leg = legs.get(name, {})
            if (not (repair or migration) or name not in account.balances or leg.get("asset_id") != str(account.assets[name])
                    or leg.get("retain") != "0" or leg.get("shares") != decimal_text(account.balances[name])):
                raise Incomplete("ASSET_SCOPE_MISMATCH")
    if repair and account.quotes.keys() != account.assets.keys():
        raise Incomplete("RECOVERY_MARKS_INCOMPLETE")
    if ("valuation" not in proposal and (repair or scope.get("reduce_only") or plan["resize_snapshot"] is not None)
            and account.quotes.keys() == account.assets.keys()):
        return account.quotes, "approval"
    row = db.execute("""
        SELECT account, request_id, plan_digest, quotes, input_digest
        FROM stocker_rebuild.rc1_rehearsal WHERE session=%s
    """, (account.session,)).fetchone()
    if not row:
        raise Incomplete("OPENING_MARKS_MISSING")
    if row[:3] != (shadow, proposal["request_id"], proposal["plan_digest"]) or row[3].keys() != tickers.keys():
        raise Incomplete("OPENING_MARKS_MISMATCH")
    from . import rc1_daily, rc1_rehearsal

    root = Path(os.getenv("STOCKER_RC1_DIRECTORY", ""))
    if not root.is_absolute() or ".." in root.parts or not row[4]:
        raise Incomplete("OPENING_MARKS_UNPROVEN")
    try:
        capture, actions = rc1_daily.verify_day(db, root, account.session, expected=row[4])
        if "valuation" in proposal or extra:
            _same_units(db, account, actions)
        verified = rc1_rehearsal._opening_quotes(plan["action_tickers"], capture)
        prices = {tickers[sid]: price for sid, price in verified.items()}
        if extra:
            # The rehearsal omits inherited exits. Its verified daily receipt
            # also pins the full catalog and raw bars in this same snapshot.
            prices.update(rc1_rehearsal._opening_quotes({name: name for name in extra}, capture))
    except (*_BAD_EVIDENCE, OSError, EOFError):
        raise Incomplete("OPENING_MARKS_UNPROVEN") from None
    if _PRICES.validate_python(row[3]) != verified:
        raise Incomplete("OPENING_MARKS_MISMATCH")
    return prices, "rehearsal"


def _opening(db, planning, paper, day, close, identities, scope):
    row = db.execute(f"""
        SELECT approval_id, isfinite(rc1_verified_at), rc1_review FROM {coord.APPROVALS}
        WHERE account_id=%s AND target_session=%s
    """, (paper, day)).fetchone()
    if not row:
        raise Incomplete("APPROVAL_MISSING")
    key, verified, review = row
    selected = rc1_approval.load(db, paper, day, key)
    saved = selected.saved
    proposal = saved["proposal"]
    account = rc1_targets.Account.model_validate(proposal["account"])
    receipts = dict(db.execute(f"""
        SELECT security_id, result FROM {execution.INTENTS} WHERE plan_request_id=%s
    """, (saved["request_id"],)))
    if any(r.get("status") == "unknown" for r in receipts.values()):
        raise Incomplete("ORDER_UNKNOWN")
    if not verified:
        raise Incomplete("OPENING_UNVERIFIED")
    cash, balances = rc1_resolution.closing(db, selected, key)
    opening_cash = proposal["account"].get("cash_review")
    if opening_cash:
        from . import rc1_opening_cash

        rc1_opening_cash.basis(db, account)
    recovery = proposal["account"].get("recover_from")
    if recovery or account.reduce_only:
        from . import rc1_account_basis

        basis = account.model_copy(update={"recover_from": close}) if account.reduce_only else account
        try:
            rc1_account_basis.confirm(db, basis, proposal)
        except PaperReadBlocked:
            raise Incomplete("RECOVERY_BASIS_UNCONFIRMED") from None
        if recovery and not isinstance(proposal.get("recovery_resize"), bool):
            raise Incomplete("RECOVERY_RESIZE_UNKNOWN")
    publication = planning.execute("""
        SELECT account, request_id, plan_digest, capture FROM stocker_rebuild.rc1_publication WHERE session=%s
    """, (close,)).fetchone()
    if (not publication or publication[1:3] != (proposal["request_id"], proposal["plan_digest"])
            or saved["reviewed_close"] != str(close) or account.session != day or account.account != paper
            or disputes.held(planning, day) or disputes.held(db, day)):
        raise Incomplete("PUBLICATION_MISMATCH")
    if "valuation" in proposal or account.price_session is not None:
        expected = dict(source="prior-close-v1", session=str(close), capture=publication[3].hex())
        if account.price_session != close or proposal.get("valuation") != expected:
            raise Incomplete("PUBLICATION_MISMATCH")
    shadow, request, digest = publication[:3]
    if not shadow.int or paper == shadow or identities and identities != (shadow, account.assets[BILL]):
        raise Incomplete("ACCOUNT_SCOPE_MISMATCH")
    plan = v3_cycle.approved(planning, day, request, digest)
    if (plan["source"] != "historical" or plan["close_session"] != str(close)
            or plan["target_core_exposure"] != proposal["exposure"] or plan["action_account"] != str(shadow)):
        raise Incomplete("DECISION_MISMATCH")
    # Verified scope remains useful even if marks or a deferred budget are missing.
    if recovery:
        scope["recover_from"] = recovery
    if proposal["account"].get("reduce_only"):
        scope["reduce_only"] = True
    prices, source = _prices(planning, account, plan, proposal, shadow)
    legs = {leg["symbol"]: leg for leg in proposal["legs"]}
    # Only a verified exception can leave an incomplete sale prefix. No
    # dependent buy was permitted, even if the starting cash was adequate.
    sales = selected.plan.exits
    posted = rc1_posted.active(selected)
    before_funding = False
    if review and any(receipts.get(name, {}).get("status") != "reconciled" for name in sales):
        permitted = {name: legs[name] for name in sales}
    else:
        permitted = rc1_funding.applied(db, selected, key, legs, receipts, opening=not posted or review is None)
        if posted and review and any("approved_notional" not in permitted[name] for name in selected.plan.buys):
            # A reviewed interruption before funding did not authorize the gross budgets.
            permitted = {name: legs[name] for name in sales}
            before_funding = True
    resize = proposal["recovery_resize"] if recovery else plan["resize_snapshot"] is not None
    exits = frozenset(plan["action_tickers"][h["security_id"]] for h in plan["shadow_book"]["holdings"]
                      if h.get("exit_reason"))
    opening = Opening(account, prices, proposal, permitted, cash, balances,
                      bool(opening_cash or review and review["cash_proof"]["links"]), resize, exits, before_funding)
    material = dict(preview=saved["preview_digest"], receipts=receipts, review=review, source=source,
                    prices={name: decimal_text(price) for name, price in prices.items()})
    if posted:
        material["permitted"] = permitted
    evidence = dict(price_source=source, reviewed=bool(review),
                    evidence_sha256=sha256(postgres.canonical_json(material)).hexdigest())
    if review:
        evidence["unattempted"] = sorted(review["unattempted"].values())
        for field in ("terminal", "unsent"):
            if review.get(field):
                evidence[field] = review[field]["security_id"]
    return opening, evidence, (shadow, account.assets[BILL])


def _series(db, planning, first, last):
    calendar = closing_calendar(first)
    if first > last or not calendar.is_session(first) or not calendar.is_session(last):
        raise ValueError("Require ordered exchange sessions")
    if (not coord.dedicated(db) or planning.execute(f"""
        SELECT {execution.PAPER_INITIALIZED_SQL} OR EXISTS(SELECT FROM {execution.PAPER_ACCOUNT})
    """).fetchone()[0]):
        raise ValueError("Require separate journals")
    [(paper,)] = db.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchall()
    if not paper.int:
        raise ValueError("Missing account binding")
    rows = []
    previous = identities = None
    interrupted = False
    for stamp in calendar.sessions_in_range(first, last):
        day = stamp.date()
        close = calendar.previous_session(day).date()
        scope = {}
        try:
            opening, evidence, identities = _opening(db, planning, paper, day, close, identities, scope)
            if scope.get("recover_from", str(close)) != str(close):
                interrupted = True
                previous = None
            evidence["basis"] = "carried" if previous else "restarted" if interrupted else "opening"
            item, previous = measure(opening, previous)
            if interrupted:
                item["wealth_gap_usd"] = None
            rows.append(item | evidence | scope)
        except _BAD_EVIDENCE as exc:
            reason = str(exc) if isinstance(exc, Incomplete) else "EVIDENCE_INVALID"
            rows.append(dict(session=str(day), status="unknown", reason=reason, **scope))
            previous = None
            interrupted = True
    missing = sum(r["status"] == "unknown" for r in rows)
    return dict(status="incomplete" if missing else "measured", mode="verified_openings",
                first=str(first), last=str(last), unmeasured=missing, sessions=rows)


def _snapshot(db):
    db.read_only = True
    db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ


def read(db, planning_dsn, first, last):
    """Use the dashboard's existing PAPER snapshot and a separate offline one."""
    try:
        if not planning_dsn or not planning_dsn.strip():
            raise ValueError("Missing planning journal")
        with psycopg.connect(planning_dsn, connect_timeout=5) as planning:
            _snapshot(planning)
            return _series(db, planning, first, last)
    except (*_BAD_EVIDENCE, psycopg.Error):
        return dict(status="blocked", reason="ALIGNMENT_UNAVAILABLE")


def report(paper_dsn, planning_dsn, first, last):
    try:
        if not paper_dsn or not paper_dsn.strip():
            raise ValueError("Missing PAPER journal")
        with psycopg.connect(paper_dsn, connect_timeout=5) as db:
            _snapshot(db)
            return read(db, planning_dsn, first, last)
    except (ValueError, psycopg.Error):
        return dict(status="blocked", reason="ALIGNMENT_UNAVAILABLE")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=date.fromisoformat)
    parser.add_argument("last", type=date.fromisoformat)
    args = parser.parse_args()
    result = report(os.getenv("STOCKER_PAPER_DSN"), os.getenv("STOCKER_PLANNING_DSN"), args.first, args.last)
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(int(result["status"] != "measured"))
