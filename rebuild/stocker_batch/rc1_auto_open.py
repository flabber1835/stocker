"""A single authorized continuation, called under the dedicated PAPER account lock."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import localcontext
from hashlib import sha256
from uuid import UUID

from . import disputes, paper_coordination as coord, paper_morning, paper_orders
from . import rc1_fees, rc1_fractional_history, rc1_opening_cash
from . import rc1_approval, rc1_paper_check as check, rc1_reconcile, rc1_supervised, v3_broker
from .alpaca_paper import PaperReadBlocked
from .rc1_budget import limited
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


def worker_label(digest):
    return "rc1-opening/" + sha256(digest.encode("ascii")).hexdigest()[:32]


def _previous(db, client, planning, mandate, day, close, *, carry_out=None):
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
    with check._planning_connection(planning) as source:
        source.read_only = True
        check.require_parent(source, closing_calendar(close).previous_session(close).date(), mandate.shadow, selected)
    if disputes.paper_held(db, db, close):
        raise PaperReadBlocked("RC1_OPENING_HELD")

    current = v3_broker.observe(client, mandate.paper, day)
    return reconcile_previous(db, client, current, close, selected, key, carry_out)


def reconcile_previous(db, client, current, close, selected, key, carry_out):
    """Prove the previous opening and carry only reconciled fees and fractional balances."""
    day = current.session
    fees = rc1_fees.read(day, current.activity)
    for offset in range(1, (day - close).days):
        posted = close + timedelta(days=offset)
        fees += rc1_fees.read(posted, v3_broker.activity_history(client, posted)[1])
    rc1_opening_cash.prior_fee_pages(selected, client)
    _, history = v3_broker.activity_history(client, close)
    observed = replace(current, session=close, activity=history)
    if fees:
        if carry_out is None or {f.identifier for f in fees}.intersection(a.identifier for a in history):
            raise PaperReadBlocked("RC1_FEE_UNCONFIRMED")
        with localcontext() as ctx:
            ctx.prec = 64
            before = current.cash - rc1_fees.total(fees, close, day)
        observed = replace(observed, cash=before)
        carry_out["cash_review"] = rc1_opening_cash.Review(previous_cash=str(before), links=(), fees=fees)
    rc1_reconcile.complete(db, selected, key, observed)
    if carry_out is not None:
        if history := rc1_fractional_history.verified(db, selected, key):
            carry_out["fractional_history"] = history
    return current


def continuation(db, client, planning, mandate, day, close, build):
    """Read the previous opening and build a fresh preview under the caller's account lock."""
    options = {}
    prior = _previous(db, client, planning, mandate, day, close, carry_out=options)
    if prior is False:
        return None
    account, digest = build(planning, close, client, shadow_account=mandate.shadow, **options)
    if account.cash_review != options.get("cash_review"):
        raise PaperReadBlocked("RC1_FEE_UNCONFIRMED")
    if account.reduce_only or account.recover_from is not None or account.migration is not None:
        raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
    if (account.account != mandate.paper or account.session != day or account.assets.get("BIL") != mandate.bill
            or account.cash != prior.cash or {s: (account.assets[s], q) for s, q in account.balances.items()}
            != {p.symbol: (p.asset_id, p.shares) for p in prior.positions}):
        raise PaperReadBlocked("RC1_ACCOUNT_DISCREPANCY")
    return account, digest


def opening(db, client, planning, mandate, authorize, build):
    """Recheck private authority on the locked connection, before approval and at dispatch."""
    with limited(client):
        return _opening(db, client, planning, mandate, authorize, build)


def _opening(db, client, planning, mandate, authorize, build):
    day, close = window(mandate)

    def guard():
        if (client.account_id != mandate.paper or mandate.paper == mandate.shadow
                or not all(key.int for key in (mandate.paper, mandate.shadow, mandate.bill))
                or authorize(db) != mandate or window(mandate) != (day, close)):
            raise PaperReadBlocked("RC1_AUTOMATION_HELD")

    guard()
    preview = continuation(db, client, planning, mandate, day, close, build)
    if preview is None:
        return dict(status="existing")
    account, digest = preview
    return execute(db, client, planning, close, account, digest, guard)


def execute(db, client, planning, close, account, digest, guard, *, quiet=False):
    """One guarded approval and execution path for a locked, verified opening."""
    day = account.session
    guard()
    previous = db.info.parameter_status("application_name")
    fresh = False

    def before_save():
        nonlocal fresh
        guard()
        fresh = True
        # Visible with the new approval. The monitor also requires our account lock.
        db.execute("SELECT set_config('application_name',%s,false)", (worker_label(digest),))

    def run(approval_id):
        guard()
        guarded = paper_orders.GuardedClient(client, guard)
        from . import aegis_paper
        if type(planning) is aegis_paper.Projection:
            guarded.max_confirmation = True
            if fresh:
                # The approval sweep just verified this exact account and plan.
                guarded.max_checked_approval = approval_id
        return rc1_supervised.run(db, guarded, "open", day, digest, planning)

    def finish(key):
        # approve() independently requires an empty, newly approved plan.
        result = run(key)
        if result.get("status") != "verified" or result.get("filled") != 0:
            raise PaperReadBlocked("AEGIS_QUIET_INCOMPLETE")
        guard()
        return result

    try:
        options = {"finish_quiet": finish} if quiet else {}
        approved = rc1_approval.approve(db, client, planning, close, account, digest,
                                        before_save=before_save, **options)
        if approved["status"] != "approved":
            return approved
        return run(approved["approval_id"])
    finally:
        if not db.closed and db.info.parameter_status("application_name") != previous:
            db.execute("SELECT set_config('application_name',%s,false)", (previous,))
