"""One supervised RC1 opening under the existing PAPER account lock."""

from datetime import date
from time import monotonic

from . import disputes, execution, paper_coordination, paper_morning, paper_open, paper_orders
from . import rc1_admission, rc1_approval, rc1_paper_check as check, rc1_posted, rc1_reconcile, rc1_targets, v3_broker
from .alpaca_paper import PaperReadBlocked
from .planning import closing_calendar


def _deadline(day, *, late_start=None, handover_read=False):
    start = monotonic()
    now = paper_morning.utcnow()
    calendar = closing_calendar(day)
    if not calendar.is_session(day):
        raise PaperReadBlocked("INVALID_SESSION")
    opened, end = paper_orders.session_window(day, late_start=late_start, handover_read=handover_read)
    if not opened <= now < end:
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    return start + (end - now).total_seconds()


def _recover(db, client, day, selected, approval_id):
    rows = db.execute(f"""
        SELECT security_id, client_order_id FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND result->>'status'='unknown'
          AND result->>'target_session'=%s AND result->>'plan_approval_id'=%s
    """, (selected.saved["request_id"], str(day), approval_id)).fetchall()
    if len(rows) != 1:
        raise PaperReadBlocked("RC1_RECOVERY_INTENT_REQUIRED")
    symbol, order_id = rows[0]
    # Use the ordinary identity and terms checks, with an expired submission deadline.
    result = paper_open.execute_approved(db, client, db, day, selected, approval_id,
                                         recovery_symbol=symbol, submission_deadline=0)
    if result.get("client_order_id") != order_id:
        raise PaperReadBlocked("PAPER_RECOVERY_INTENT_MISMATCH")
    return result


def _progress(db, client, account, selected, approval_id, *, final=False, sequence_out=None):
    equity = v3_broker.opening_account(client)
    observed = v3_broker.observe(client, account.account, account.session, expected=equity)
    if account.prior_equity != equity.last_equity or equity.cash != observed.cash:
        raise PaperReadBlocked("RC1_EQUITY_DISCREPANCY")
    if final:
        return rc1_reconcile.complete(db, selected, approval_id, observed), observed
    return rc1_reconcile.progress(db, selected, approval_id, observed, sequence_out=sequence_out), observed


def _attest(db, account, key, verified):
    with db.transaction():
        db.execute("SET LOCAL synchronous_commit = on")
        updated = db.execute(f"""
            UPDATE {paper_coordination.APPROVALS}
            SET rc1_verified_at=CASE WHEN %s THEN clock_timestamp() ELSE NULL END
            WHERE approval_id=%s AND account_id=%s AND target_session=%s AND rc1_review IS NULL
              AND rc1_cash_digest IS NULL
        """, (verified, key, account.account, account.session))
        if updated.rowcount != 1:
            raise PaperReadBlocked("RC1_APPROVAL_MISMATCH")


def run(db, client, action, day: date, digest: str, planning_dsn=None):
    """Called only within run_paper_session on the dedicated journal/coordinator."""
    if action not in ("open", "verify", "recover") or not disputes.paper_database(db):
        raise PaperReadBlocked("RC1_SUPERVISION_REQUIRED")
    approval = paper_coordination.find_session_approval(db, client.account_id, day)
    if not approval:
        raise PaperReadBlocked("PAPER_APPROVAL_NOT_FOUND")
    key = approval.approval_id
    selected = rc1_approval.load(db, client.account_id, day, key)
    if selected.saved["preview_digest"] != digest:
        raise PaperReadBlocked("RC1_PREVIEW_DIGEST_MISMATCH")
    if action == "recover":
        return _recover(db, client, day, selected, key)
    rc1_approval.require_plan_pairs(db, client.account_id)

    account = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
    if account.session != day or account.account != client.account_id:
        raise PaperReadBlocked("RC1_APPROVAL_MISMATCH")
    if rc1_posted.active(selected) and db.execute(f"""
        SELECT FROM {paper_coordination.APPROVALS}
        WHERE approval_id=%s AND rc1_verified_at IS NOT NULL AND rc1_review IS NULL
    """, (key,)).fetchone() is not None:
        # Never erase the only evidence that even an all-skipped decision was final.
        rc1_reconcile._receipts(db, db, selected, key, account)
    if action == "open":
        if "testudo_origin" in selected.saved["proposal"]:
            from .testudo_engine import require_guarded
            require_guarded(planning_dsn, client)
        if account.migration:
            from .rc1_budget import limited

            start = rc1_approval.require_first(db, account, selected)

            def guard():
                rc1_approval.confirm_release(account, digest, start)

            with limited(client):
                guarded = (paper_orders.GuardedClient(client, guard) if start is None
                           else paper_orders.LateHandoverClient(client, guard, start))
                return _open(db, guarded, account, selected, key, planning_dsn)
        return _open(db, client, account, selected, key, planning_dsn)
    if paper_morning.utcnow().astimezone(paper_orders.MARKET_ZONE).date() != day:
        raise PaperReadBlocked("RC1_VERIFICATION_DATE_INVALID")
    _attest(db, account, key, False)
    return _verify(db, client, account, selected, key, day)


def _open(db, client, account, selected, key, planning_dsn):
    day, digest = account.session, selected.saved["preview_digest"]
    late = client.start if isinstance(client, paper_orders.LateHandoverClient) else None
    deadline = _deadline(day, late_start=late)
    if not planning_dsn or disputes.paper_held(db, db, day):
        raise PaperReadBlocked("RC1_OPENING_HELD")
    if execution.outstanding_order_id(db, "") is not None:
        raise PaperReadBlocked(execution.ORDER_PENDING)
    if rc1_approval.pending(db, resume=key):
        raise PaperReadBlocked("RC1_OPENING_VERIFICATION_REQUIRED")
    _attest(db, account, key, False)
    close = date.fromisoformat(selected.saved["reviewed_close"])
    proposal = selected.saved["proposal"]
    # Only a new, strictly quiet Max session can reuse this invocation's
    # approval asset sweep. Keep all order paths and resumptions independent.
    quiet = (type(client) is paper_orders.GuardedClient and key and vars(client).get("max_checked_approval") == key
             and proposal.get("aegis_paper") == "continuation/1" and proposal.get("aegis_series")
             and not proposal["legs"] and not selected.plan.buys and not selected.plan.exits
             and not account.max_delivery and not account.max_rights and not account.cash_review
             and account.fractional_history is None)
    if not quiet:
        progress = _progress(db, client, account, selected, key)
        check.verify_assets(client, account, proposal, progress)
    parent = rc1_approval.verified_parent(db, account, close)
    if check._read(planning_dsn, close, account, parent)["request_id"] != digest:
        raise PaperReadBlocked("RC1_PROPOSAL_CHANGED")
    if account.migration:
        from . import rc1_recovery_prices

        account.migration.history(client, day)
        rc1_recovery_prices.verify(account, selected.saved["proposal"], client)
    # Max also rechecks postings from earlier dates. Budget for pagination
    # measured at admission before dispatching any new account order.
    budget = client.opening_budget if isinstance(client, paper_orders.GuardedClient) else None
    review = account.cash_review
    reserve = budget is not None and review and (
        review.fees or selected.saved["proposal"].get("aegis_series") and any(
            v.posted or v.max_gross for v in review.links))
    if reserve:
        first = budget.calls
    rc1_approval.admission(db, account, close, selected.saved["proposal"], client=client)
    if reserve:
        budget.history_reads = budget.calls - first
    sequence = []
    completed, observed = _progress(db, client, account, selected, key, sequence_out=sequence)
    if paper_orders.past_deadline(deadline):
        raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
    if account.migration:
        client.guard()
    if isinstance(client, paper_orders.GuardedClient):
        options = {}
        if paper_orders.max_opening(client):
            options["posting"] = True
        if rc1_posted.active(selected):
            if rc1_posted._prior(db, selected) is None:
                options["fractional"] = True
                if "testudo_band" in proposal or proposal.get("aegis_paper") == "continuation/1" and selected.plan.exits:
                    from .rc1_budget import OBSERVATION_READS
                    budget.history_reads += OBSERVATION_READS
            else:
                options["funded_buys"] = len(sequence) - len(selected.plan.exits)
        client.opening_budget.check(selected.plan, deadline, completed=completed,
                                    reserve_confirmation=client.poll, **options)
    result = paper_open.execute_approved(db, client, db, day, selected, key, submission_deadline=deadline,
                                         planning_dsn=planning_dsn, verified_prefix=(completed, observed.cash))
    if result["status"] not in ("reconciled", "no_trade"):
        return result

    try:
        return _verify(db, client, account, selected, key, day)
    except PaperReadBlocked:
        return dict(status="unknown", reason="RC1_OPENING_VERIFICATION_REQUIRED")


def final_proof(db, client, account, selected, key):
    """Re-entry proves exactly the same cash and receipt history without writing."""
    from . import rc1_opening_cash

    rc1_opening_cash.recheck(db, account, client)
    # Even a quiet day needs a durable receipt. A successful lookup is not settlement.
    count, _ = _progress(db, client, account, selected, key, final=True)
    return count


def _verify(db, client, account, selected, key, day):
    count = final_proof(db, client, account, selected, key)
    _attest(db, account, key, True)
    return dict(status="verified", opening=str(day), filled=count,
                **rc1_admission.summary(selected.saved["proposal"]))
