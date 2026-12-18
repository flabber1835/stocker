"""A single authorized continuation, called under the dedicated PAPER account lock."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from uuid import UUID

from . import disputes, paper_coordination as coord, paper_morning, paper_orders
from . import rc1_approval, rc1_paper_check as check, rc1_reconcile, rc1_supervised, v3_broker
from .alpaca_paper import PaperReadBlocked
from .rc1_budget import OpeningBudget
from .planning import closing_calendar


@dataclass(frozen=True)
class Mandate:
    paper: UUID
    shadow: UUID
    bill: UUID
    first: date
    last: date


def window(mandate):
    now = paper_morning.utcnow()
    day = now.astimezone(paper_orders.MARKET_ZONE).date()
    cal = closing_calendar(day)
    if not mandate.first <= day <= mandate.last or not cal.is_session(day):
        raise PaperReadBlocked("RC1_AUTOMATION_DATE_INVALID")
    start = cal.session_open(day).to_pydatetime()
    if not start + timedelta(minutes=1) <= now < start + paper_orders.OPENING_WINDOW:
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    return day, cal.previous_session(day).date()


def _publication(dsn, shadow, selected):
    proposal = selected.saved["proposal"]
    with check._planning_connection(dsn) as db:
        db.read_only = True
        row = db.execute("""
            SELECT account, request_id, plan_digest FROM stocker_rebuild.rc1_publication WHERE session=%s
        """, (selected.saved["reviewed_close"],)).fetchone()
        if row != (shadow, proposal["request_id"], proposal["plan_digest"]):
            raise PaperReadBlocked("RC1_PREDECESSOR_MISMATCH")


def _previous(db, client, planning, mandate, day, close):
    if not rc1_approval._journal(db, mandate.paper):
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    if disputes.paper_held(db, db, day):
        raise PaperReadBlocked("RC1_OPENING_HELD")
    if db.execute(f"""
        SELECT FROM {coord.APPROVALS} WHERE target_session > %s
            OR (target_session >= %s AND rc1_verified_at IS NULL) LIMIT 1
    """, (day, close)).fetchone() is not None:
        raise PaperReadBlocked("RC1_OPENING_VERIFICATION_REQUIRED")
    existing = coord.find_session_approval(db, mandate.paper, day)
    if existing:
        rc1_approval.load(db, mandate.paper, day, existing.approval_id)
        return False
    prior = coord.find_session_approval(db, mandate.paper, close)
    if not prior or db.execute(f"""
        SELECT FROM {coord.APPROVALS} WHERE approval_id=%s AND rc1_review IS NULL
    """, (prior.approval_id,)).fetchone() is None:
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    key = prior.approval_id
    selected = rc1_approval.load(db, mandate.paper, close, key)
    if selected.saved["proposal"]["account"].get("reduce_only"):
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    if selected.saved["proposal"]["account"]["assets"].get("BIL") != str(mandate.bill):
        raise PaperReadBlocked("RC1_PREDECESSOR_MISMATCH")
    _publication(planning, mandate.shadow, selected)
    if disputes.paper_held(db, db, close):
        raise PaperReadBlocked("RC1_OPENING_HELD")

    current = v3_broker.observe(client, mandate.paper, day)
    if current.activity:
        raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY")
    for offset in range(1, (day - close).days):
        if v3_broker.activity_history(client, close + timedelta(days=offset))[1]:
            raise PaperReadBlocked("RC1_ACTIVITY_DISCREPANCY")
    _, history = v3_broker.activity_history(client, close)
    observed = replace(current, session=close, activity=history)
    count = rc1_reconcile.progress(db, selected, key, observed)
    if count != len(selected.saved["proposal"]["legs"]):
        raise PaperReadBlocked("RC1_OPENING_INCOMPLETE")
    if not count:
        rc1_reconcile._receipts(db, db, selected, key, observed)
    return current


def opening(db, client, planning, mandate, authorize, build):
    """Recheck private authority on the locked connection, before approval and at dispatch."""
    if vars(client).get("opening_budget") is not None:
        raise PaperReadBlocked("RC1_AUTOMATION_HELD")
    client.opening_budget = OpeningBudget()
    try:
        return _opening(db, client, planning, mandate, authorize, build)
    finally:
        client.opening_budget = None


def _opening(db, client, planning, mandate, authorize, build):
    day, close = window(mandate)

    def guard():
        if (client.account_id != mandate.paper or mandate.paper == mandate.shadow
                or not all(key.int for key in (mandate.paper, mandate.shadow, mandate.bill))
                or authorize(db) != mandate or window(mandate) != (day, close)):
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    guard()
    prior = _previous(db, client, planning, mandate, day, close)
    if prior is False:
        return dict(status="existing")
    account, digest = build(planning, close, client, shadow_account=mandate.shadow)
    if account.reduce_only or account.recover_from is not None:
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    if (account.account != mandate.paper or account.session != day or account.assets.get("BIL") != mandate.bill
            or account.cash != prior.cash or {s: (account.assets[s], q) for s, q in account.balances.items()}
            != {p.symbol: (p.asset_id, p.shares) for p in prior.positions}):
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    guard()
    approved = rc1_approval.approve(db, client, planning, close, account, digest, before_save=guard)
    if approved["status"] != "approved":
        return approved
    guard()
    return rc1_supervised.run(db, paper_orders.GuardedClient(client, guard), "open", day, digest, planning)
