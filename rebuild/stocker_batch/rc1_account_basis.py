"""Rebuild an exact prior inventory for a supervised current-session repair."""

from datetime import timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import os

import psycopg

from . import disputes, execution, paper_coordination as coord, postgres, rc1_funding, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import decimal_text
from .v3_allocation import BILL


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_RECOVERY_UNPROVEN")


def _unfinished(proposal, review, funded=None):
    """An approved but unfinished buy has at most the original unspent budget."""
    if not review:
        return {}
    legs = {leg["symbol"]: leg for leg in proposal["legs"]}
    names = set(review["unattempted"].values())
    for field in ("unsent", "terminal"):
        if item := review.get(field):
            names.add(item["security_id"])
    amounts = {}
    with localcontext() as ctx:
        ctx.prec = 64
        for name in sorted(names):
            if "notional" not in legs[name]:
                continue
            amount = Decimal((funded or legs)[name]["notional"])
            r = review.get("terminal") or review.get("unsent")
            if r and name == r["security_id"]:
                amount = Decimal(r["notional"]) - round(
                    Decimal(r.get("filled_shares", "0")) * Decimal(r.get("fill_price", "0")), 2)
            zero = (funded is not None and name in review["unattempted"].values() and not r and amount == 0)
            _require(zero or 0 < amount <= Decimal(legs[name]["notional"]))
            amounts[name] = decimal_text(amount)
    return amounts


def _funded(db, selected, review):
    proposal = selected.saved["proposal"]
    if "funding" not in proposal:
        return None
    receipts = dict(db.execute(f"""
        SELECT security_id, result FROM {execution.INTENTS} WHERE plan_request_id=%s
    """, (selected.saved["request_id"],)))
    if not all(receipts.get(s, {}).get("status") == "reconciled" for s in selected.plan.exits):
        return None
    legs = {leg["symbol"]: leg for leg in proposal["legs"]}
    return rc1_funding.reviewed_caps(selected, legs, receipts, review)


def _inventory(db, account, selected, key):
    from . import rc1_resolution

    assets = selected.saved["proposal"]["account"]["assets"]
    cash, held = rc1_resolution.closing(db, selected, key)
    expected = account.cash_review.previous_cash if account.cash_review else account.cash
    _require(cash == expected and held == account.balances
             and all(assets.get(symbol) == str(account.assets.get(symbol)) for symbol in {*held, BILL}))
    return held


def _verified(db, account):
    from . import rc1_approval

    day = account.recover_from
    _require(day and day < account.session and coord.dedicated(db))
    row = db.execute(f"""
        SELECT target_session, approval_id, rc1_review FROM {coord.APPROVALS}
        WHERE account_id=%s AND target_session < %s AND rc1_verified_at IS NOT NULL
        ORDER BY target_session DESC LIMIT 1
    """, (account.account, account.session)).fetchone()
    _require(row and row[0] == day and not disputes.paper_held(db, db, day))
    _require(not any(d < account.session for d in rc1_approval.pending(db)))
    _require(db.execute(f"""
        SELECT FROM {coord.APPROVALS} WHERE account_id=%s AND target_session > %s
        AND target_session < %s AND rc1_review IS NOT NULL
    """, (account.account, day, account.session)).fetchone() is None)
    _, key, review = row
    selected = rc1_approval.load(db, account.account, day, key)
    proposal = selected.saved["proposal"]
    previous = proposal["account"]
    held = _inventory(db, account, selected, key)
    interrupted = bool(review and (review.get("unsent") or review.get("terminal") or review.get("unattempted")))
    exits = {leg["asset_id"]: leg["symbol"] for leg in proposal["legs"]
             if leg.get("retain") == "0" and leg["symbol"] in held and leg["symbol"] != BILL}
    no_fills = interrupted and held == {s: Decimal(q) for s, q in previous["balances"].items()}
    basis = dict(session=str(day), approval_id=key, request_id=proposal["request_id"],
                 plan_digest=proposal["plan_digest"], exposure=proposal["exposure"],
                 interrupted=interrupted, exits=exits, no_fills=no_fills,
                 omitted=proposal.get("issuer_admission", {}).get("omitted", {}),
                 reduced=previous.get("reduce_only", False),
                 resizing=proposal.get("recovery_resize"),
                 inherited=proposal.get("implemented_exposure") if no_fills else None)
    if "ownership" in proposal or basis["reduced"] and proposal.get("basis", {}).get("fractional"):
        from . import rc1_fractional_history, rc1_posted

        _require(rc1_posted.active(selected) == bool(selected.plan.buys))
        try:
            history = rc1_fractional_history.evidence(db, selected, key)
        except ValueError:
            raise PaperReadBlocked("RC1_RECOVERY_UNPROVEN") from None
        basis.update(fractional=True, fractional_history=history, unfinished={})
        if interrupted:
            remaining = history["remaining"] if history else {}
            completed = selected.plan.buys.keys() - remaining.keys()
            completed.update(proposal.get("recovery_completed", ()))
            if completed & held.keys():
                basis["fractional_completed"] = sorted(completed & held.keys())
    else:
        funded = _funded(db, selected, review) if interrupted else None
        basis["unfinished"] = _unfinished(proposal, review, funded)
    if exits and proposal.get("obsolete_security_ids"):
        basis["obsolete_security_ids"] = proposal["obsolete_security_ids"]
    return basis, selected, review


def read(account):
    dsn = os.getenv("STOCKER_PAPER_DSN")
    _require(dsn and dsn.strip())
    with psycopg.connect(dsn, connect_timeout=5) as db:
        db.read_only = True
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        return _verified(db, account)[0]


def confirm(db, account, proposal, client=None):
    """Always verify the journal. Verify intervening activities before approval too."""
    from . import rc1_supervised

    basis, selected, review = _verified(db, account)
    _require(proposal.get("basis") == basis)
    if client is None:
        return
    _history(db, account, account.recover_from, selected, basis["approval_id"], review, client,
             lambda: rc1_supervised._deadline(account.session))


def continuation(db, account, day, selected, key, review, client):
    """Reprove the starting inventory even if some of today's legs have already filled."""
    _require(not disputes.paper_held(db, db, day))
    if getattr(account, "max_delivery", None) is not None:
        from . import aegis_delivery
        _require(review is None and selected.saved["proposal"].get("aegis_series"))
        account = aegis_delivery.before(account)
    _inventory(db, account, selected, key)
    if client is not None:
        _history(db, account, day, selected, key, review, client, lambda: None)


def _history(db, account, day, selected, key, review, client, deadline):
    from . import rc1_opening_cash, rc1_reconcile

    _require(client.account_id == account.account)
    deadline()
    rc1_opening_cash.prior_fee_pages(selected, client)
    rows, activity = rc1_opening_cash.history_rows(account, client, day)
    if review is not None:
        _require(sha256(postgres.canonical_json(rows)).hexdigest() == review["activities"])
    else:
        positions = tuple(v3_broker.Position(symbol=s, asset_id=account.assets[s], qty=str(q), side="long")
                          for s, q in account.balances.items())
        cash = account.cash_review.previous_cash if account.cash_review else account.cash
        observed = v3_broker.Snapshot(account.account, day, cash, positions, activity)
        rc1_reconcile.complete(db, selected, key, observed)
    for i in range(1, (account.session - day).days):
        deadline()
        _require(not rc1_opening_cash.history_rows(account, client, day + timedelta(days=i))[1])

    deadline()
