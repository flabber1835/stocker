"""Record explicit supervised approvals in the isolated RC1 PAPER journal."""

from datetime import date

from . import disputes, execution, paper_coordination as coord, postgres, rc1_paper_check as check, rc1_preview
from . import rc1_admission, rc1_posted, rc1_reconcile, rc1_targets
from .alpaca_paper import PaperReadBlocked
from .paper_orders import BROKER_EVIDENCE, UNSENT_REASONS, past_deadline


# Compare the journal to the receipt proven against the approved leg. Match
# decimal_text without casting potentially damaged JSON to a numeric type.
_ORIGINAL_TERMS = """
    i.client_order_id=i.result->>'client_order_id'
    AND i.plan_request_id=i.result->>'plan_request_id'
    AND i.security_id=i.result->>'security_id'
    AND i.previous_order_id IS NULL AND NOT (i.result ? 'previous_client_order_id')
    AND ((i.kind='paper_exit' AND i.notional IS NULL AND NOT (i.result ? 'notional')
          AND trim_scale(i.shares)::text=i.result->>'shares')
      OR (i.kind='paper_entry' AND i.shares IS NULL AND NOT (i.result ? 'shares')
          AND trim_scale(i.notional)::text=i.result->>'notional'))
"""

UNSENT_INTENT = f"""
    i.result->>'status'='blocked' AND i.result->>'reason' IN {UNSENT_REASONS}
    AND NOT (i.result ?| ARRAY{list(BROKER_EVIDENCE)})
    AND ({_ORIGINAL_TERMS})
    AND NOT EXISTS (SELECT FROM {coord.CLAIMS} c WHERE c.client_order_id=i.client_order_id)
"""

TERMINAL_INTENT = f"""
    i.result->>'status' IN ('blocked', 'partial')
    AND i.result->>'broker_status' IN ('canceled', 'expired', 'rejected')
    AND ({_ORIGINAL_TERMS})
    AND EXISTS (SELECT FROM {coord.CLAIMS} c WHERE c.client_order_id=i.client_order_id
                AND c.approval_id=i.result->>'plan_approval_id')
"""

REVIEWED_TERMINAL = f"""
    EXISTS (SELECT FROM {coord.APPROVALS} a WHERE a.approval_id=i.result->>'plan_approval_id'
        AND a.plan_request_id=i.plan_request_id AND a.rc1_verified_at IS NOT NULL
        AND a.target_session::text=i.result->>'target_session'
        AND a.rc1_review->'terminal'=i.result AND ({TERMINAL_INTENT}))
"""

REVIEWED_UNSENT = f"""
    EXISTS (SELECT FROM {coord.APPROVALS} a WHERE a.approval_id=i.result->>'plan_approval_id'
        AND a.plan_request_id=i.plan_request_id AND a.rc1_verified_at IS NOT NULL
        AND a.target_session::text=i.result->>'target_session'
        AND a.rc1_review->'unsent'=i.result AND ({UNSENT_INTENT}))
"""


def pending(db, *, resume=None):
    # The first intent commits before dispatch. Claims and no-trade receipts
    # independently attest an attempt even if another record is missing.
    # Probe the entire journal by each excluded ID, even if an attempt was
    # recorded against another plan. Never interpret a damaged map as empty.
    # Materialize pending dates once so a join driven by close_runs cannot
    # recheck every approval for every supervised plan.
    return [day for day, in db.execute(f"""
        WITH unresolved AS MATERIALIZED (
          SELECT a.target_session, a.plan_request_id FROM {coord.APPROVALS} a
          WHERE a.approval_id IS DISTINCT FROM %s
          AND (a.rc1_cash_digest IS DISTINCT FROM a.rc1_review->'cash_proof'->>'digest'
            OR CASE
                WHEN a.rc1_review->'unattempted' IS NULL THEN false
                WHEN jsonb_typeof(a.rc1_review->'unattempted') <> 'object' THEN true
                ELSE EXISTS (
                    SELECT FROM jsonb_object_keys(a.rc1_review->'unattempted') AS u(client_order_id)
                    WHERE EXISTS (SELECT FROM {coord.CLAIMS} c WHERE c.client_order_id=u.client_order_id)
                       OR EXISTS (SELECT FROM {execution.INTENTS} i WHERE i.client_order_id=u.client_order_id))
               END
            OR (a.rc1_review->>'unsent' IS NOT NULL AND NOT EXISTS (
                SELECT FROM {execution.INTENTS} i WHERE i.plan_request_id=a.plan_request_id
                    AND a.rc1_review->'unsent'=i.result AND ({REVIEWED_UNSENT})))
            OR ((a.rc1_review ? 'terminal') IS TRUE AND NOT EXISTS (
                SELECT FROM {execution.INTENTS} i WHERE i.plan_request_id=a.plan_request_id
                    AND a.rc1_review->'terminal'=i.result AND ({REVIEWED_TERMINAL})))
            OR (a.rc1_verified_at IS NULL AND (EXISTS (SELECT FROM {execution.INTENTS} i WHERE i.plan_request_id=a.plan_request_id)
            OR EXISTS (SELECT FROM {coord.CLAIMS} c WHERE c.approval_id=a.approval_id)
            OR EXISTS (SELECT FROM {execution.PREFLIGHT} f WHERE f.plan_request_id=a.plan_request_id))))
        )
        SELECT u.target_session FROM unresolved u
        JOIN {postgres.TABLE} p ON p.request_id=u.plan_request_id
        WHERE p.result->>'status'='rc1_supervised'
        ORDER BY u.target_session
    """, (resume,))]


def require_plan_pairs(db, account_id):
    """Even a quiet plan must have its own approval, and vice versa."""
    mismatch = db.execute(f"""
        SELECT a.approval_id IS NULL FROM {postgres.TABLE} p FULL JOIN {coord.APPROVALS} a
          ON (p.request_id, p.target_session) = (a.plan_request_id, a.target_session)
        WHERE a.account_id IS DISTINCT FROM %s
           OR p.result->>'status' IS DISTINCT FROM 'rc1_supervised'
        LIMIT 1
    """, (account_id,)).fetchone()
    if mismatch:
        raise PaperReadBlocked("RC1_PLAN_CONFLICT" if mismatch[0] else "RC1_APPROVAL_MISMATCH")


def journal_state(db, account_id):
    """Check the journal and report outstanding verifications to read-only observers."""
    if not disputes.paper_database(db):
        raise PaperReadBlocked("PAPER_JOURNAL_NOT_INITIALIZED")
    bound = db.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchone()
    if bound and bound[0] != account_id:
        raise PaperReadBlocked("PAPER_JOURNAL_ACCOUNT_MISMATCH")
    if not bound and db.execute(f"""
        SELECT EXISTS (SELECT FROM {execution.INTENTS}) OR EXISTS (SELECT FROM {execution.PREFLIGHT})
            OR EXISTS (SELECT FROM {coord.APPROVALS}) OR EXISTS (SELECT FROM {postgres.TABLE})
    """).fetchone()[0]:
        raise PaperReadBlocked("PAPER_JOURNAL_ALREADY_IN_USE")
    if db.execute(f"""
        SELECT FROM {execution.INTENTS} i WHERE result->>'status' IS DISTINCT FROM 'reconciled'
        AND NOT ({REVIEWED_UNSENT}) AND NOT ({REVIEWED_TERMINAL}) LIMIT 1
    """).fetchone() is not None:
        raise PaperReadBlocked("RC1_UNRESOLVED_INTENT")
    if db.execute(f"""
        SELECT FROM {postgres.TABLE} WHERE result->>'status' IS DISTINCT FROM 'rc1_supervised' LIMIT 1
    """).fetchone() is not None:
        raise PaperReadBlocked("PAPER_JOURNAL_ALREADY_IN_USE")
    if bound and not coord.dedicated(db):
        raise PaperReadBlocked("PAPER_JOURNAL_ALREADY_IN_USE")
    require_plan_pairs(db, account_id)
    outstanding = pending(db)
    from . import rc1_resolution
    for day, key in db.execute(f"""
        SELECT target_session, approval_id FROM {coord.APPROVALS} WHERE rc1_review ? 'terminal'
    """):
        rc1_resolution.closing(db, load(db, account_id, day, key), key)
    return bound, outstanding


def _journal(db, account_id):
    bound, outstanding = journal_state(db, account_id)
    if outstanding:
        raise PaperReadBlocked("RC1_OPENING_VERIFICATION_REQUIRED")
    return bound


def verified_parent(db, account, close):
    """Select the ordinary continuation's parent under the PAPER account lock."""
    if account.recover_from or account.reduce_only:
        return None  # These proposals reprove the full sequence in rc1_catchup.
    row = db.execute(f"""
        SELECT approval_id FROM {coord.APPROVALS}
        WHERE account_id=%s AND target_session=%s AND rc1_verified_at IS NOT NULL
    """, (account.account, close)).fetchone()
    return load(db, account.account, close, row[0]) if row else None


def require_first_inventory(account):
    """An ordinary first approval cannot import positions from another operator."""
    if account.balances:
        raise PaperReadBlocked("RC1_MIGRATION_REQUIRED")


def admission(db, account, close, proposal, *, client=None):
    """Only the last verified opening can explain a missing shadow position."""
    delivery = getattr(account, "max_delivery", None)
    review = getattr(account, "cash_review", None)
    max_only = delivery or getattr(account, "max_rights", ()) or (
        review and any(getattr(link, "max_asset", None) for link in review.links))
    if max_only:
        if (account.recover_from or account.reduce_only or account.migration
                or (delivery and (proposal["legs"] or (delivery.unowned and proposal["exposure"] != "0")))
                or proposal.get("aegis_paper") != "continuation/1" or not proposal.get("aegis_series")
                or not proposal.get("testudo_origin") or not proposal.get("aegis_parent")
                or account.model_dump(mode="json") != proposal["account"]):
            raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")
    rc1_admission.validate(proposal)
    if client is not None and not account.migration and (
            account.price_session is not None or account.recover_from or account.reduce_only):
        from . import rc1_recovery_prices
        rc1_recovery_prices.verify(account, proposal, client)
    if account.recover_from or account.reduce_only:
        from . import rc1_account_basis
        if account.fractional_history is not None:
            raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")
        basis = account.model_copy(update={"recover_from": close}) if account.reduce_only else account
        rc1_account_basis.confirm(db, basis, proposal, client)
        return
    prior_state = db.execute(f"""
        SELECT a.target_session, a.rc1_review, c.frozen_input->'account'->>'reduce_only'
        FROM {coord.APPROVALS} a JOIN {postgres.TABLE} c ON c.request_id=a.plan_request_id
        WHERE a.account_id=%s AND a.target_session <= %s AND a.rc1_verified_at IS NOT NULL
        ORDER BY a.target_session DESC LIMIT 1
    """, (account.account, close)).fetchone()
    if prior_state:
        prior_date, review, reduced = prior_state
        if (prior_date != close or reduced or
                review and (review.get("terminal") or review.get("unsent") or review.get("unattempted"))):
            raise PaperReadBlocked("RC1_RECOVERY_REQUIRED")
    elif account.migration is None:
        require_first_inventory(account)
    missing = proposal.get("issuer_admission", {}).get("previous", {})
    prior = coord.find_session_approval(db, account.account, close)
    if max_only and (not prior_state or not prior):
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")
    if not prior:
        if account.fractional_history is not None:
            raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")
        if prior_state:
            raise PaperReadBlocked("RC1_RECOVERY_REQUIRED")
        if missing:
            raise PaperReadBlocked("RC1_ISSUER_HISTORY_REQUIRED")
        return
    previous = load(db, account.account, close, prior.approval_id)
    if max_only and (
            not prior_state or previous.saved["request_id"] != proposal["aegis_parent"]
            or previous.saved["proposal"].get("aegis_series") != proposal["aegis_series"]):
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")
    allowed = previous.saved["proposal"].get("issuer_admission", {}).get("omitted", {})
    if missing != allowed:
        raise PaperReadBlocked("RC1_ISSUER_HISTORY_REQUIRED")
    if prior_state:
        from . import rc1_account_basis
        rc1_account_basis.continuation(db, account, close, previous, prior.approval_id, review, client)
    from . import rc1_fractional_history
    expected = rc1_fractional_history.verified(db, previous, prior.approval_id) if prior_state else None
    if account.fractional_history != expected:
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")
    if not missing:
        return
    original = rc1_targets.Account.model_validate(previous.saved["proposal"]["account"])
    required = len(previous.saved["proposal"]["legs"])
    if rc1_posted.active(previous):
        _, receipts = rc1_reconcile._receipts(db, db, previous, prior.approval_id, original)
        required = len(receipts)
    if disputes.paper_held(db, db, close) or db.execute(f"""
        SELECT FROM {coord.APPROVALS} a WHERE approval_id=%s AND rc1_verified_at IS NOT NULL
        AND (SELECT count(*) FROM {coord.CLAIMS} c WHERE c.approval_id=a.approval_id)=%s
    """, (prior.approval_id, required)).fetchone() is None:
        raise PaperReadBlocked("RC1_ISSUER_HISTORY_REQUIRED")
    if rc1_posted.active(previous):
        return
    if (prior_state and review and review.get("unused_handover") is True
            and not previous.saved["proposal"]["legs"]):
        # continuation already proved the unused closing, including absence of preflight.
        return
    rc1_reconcile._receipts(db, db, previous, prior.approval_id, original)


def confirm_release(account, digest, start):
    from .rc1_supervised import _deadline

    if account.migration.released(digest) != start:
        raise PaperReadBlocked("RC1_MIGRATION_NOT_RELEASED")
    _deadline(account.session, late_start=start)


def require_first(db, account, selected):
    """Permit only an empty journal or the same unfinished migration."""
    from .rc1_supervised import _deadline

    start = account.migration.released(selected.saved["preview_digest"])
    if start is not None and account.price_session != account.migration.close:
        raise PaperReadBlocked("RC1_MIGRATION_NOT_RELEASED")
    _deadline(account.session, late_start=start)
    key = selected.saved["request_id"]
    if db.execute(f"""
        SELECT EXISTS (SELECT FROM {coord.APPROVALS}
                       WHERE plan_request_id <> %s OR rc1_verified_at IS NOT NULL OR rc1_review IS NOT NULL)
            OR EXISTS (SELECT FROM {postgres.TABLE} WHERE request_id <> %s)
            OR EXISTS (SELECT FROM {execution.INTENTS} WHERE plan_request_id IS DISTINCT FROM %s)
            OR EXISTS (SELECT FROM {execution.PREFLIGHT} WHERE plan_request_id IS DISTINCT FROM %s)
            OR EXISTS (SELECT FROM {postgres.REJECTED_CAPTURES})
    """, (key, key, key, key)).fetchone()[0]:
        raise PaperReadBlocked("RC1_MIGRATION_JOURNAL_IN_USE")
    return start


def approve(db, client, planning_dsn, close: date, account, digest: str, *, before_save=None, finish_quiet=None):
    """Caller holds the account lock. Journal and coordinator share one transaction."""
    _journal(db, client.account_id)
    reviewed = check.review(planning_dsn, close, account, client, digest, verified_parent(db, account, close))
    if "testudo_origin" in reviewed["proposal"] and before_save is None:
        raise PaperReadBlocked("TESTUDO_EXECUTION_HELD")
    selected = rc1_preview.supervised(reviewed, close)
    if finish_quiet is not None and (account.migration or selected.plan.exits or selected.plan.buys):
        raise PaperReadBlocked("RC1_QUIET_REQUIRED")
    saved, day = selected.saved, account.session
    key = saved["request_id"]
    with check.planning_guard(planning_dsn, day), disputes.approval_lock(db, db):
        db.execute("SET LOCAL synchronous_commit = on")
        bound = _journal(db, client.account_id)
        if disputes.paper_held(db, db, day):
            raise PaperReadBlocked("PLAN_DISPUTED")
        if account.cash_review is not None:
            from . import rc1_opening_cash
            rc1_opening_cash.basis(db, account)
        admission(db, account, close, saved["proposal"], client=client)
        if account.migration:
            from . import rc1_paper_inputs
            from .planning import closing_calendar

            if before_save is not None:
                raise PaperReadBlocked("RC1_SUPERVISED_START_REQUIRED")
            start = require_first(db, account, selected)
            opened = closing_calendar(day).session_open(day).to_pydatetime()
            deadline = rc1_paper_inputs._check_clock(client, day, opened, resize=True, late_start=start)
            confirm_release(account, digest, start)
        existing = coord.find_session_approval(db, client.account_id, day)
        if bound and not existing:
            if account.migration:
                raise PaperReadBlocked("RC1_MIGRATION_JOURNAL_IN_USE")
            # _journal already checked every pair. A binding alone cannot start the journal.
            if db.execute(f"SELECT 1 FROM {coord.APPROVALS} LIMIT 1").fetchone() is None:
                raise PaperReadBlocked("PAPER_JOURNAL_ALREADY_IN_USE")
        if existing:
            if finish_quiet is not None:
                raise PaperReadBlocked("RC1_OPENING_ALREADY_APPROVED")
            if existing.plan_request_id != key:
                disputes.record(db, day, existing.plan_request_id, key, saved)
                return dict(status="blocked", reason="PAPER_APPROVAL_CONFLICT")
            load(db, client.account_id, day, existing.approval_id)
            approval_id = existing.approval_id
        else:
            if before_save is not None:
                before_save()
            if not bound:
                if not coord.reserve_rc1(db):
                    raise PaperReadBlocked("PAPER_JOURNAL_ALREADY_IN_USE")
                db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (client.account_id,))
            if db.execute(f"SELECT FROM {postgres.TABLE} WHERE request_id=%s OR target_session=%s",
                          (key, day)).fetchone() is not None:
                raise PaperReadBlocked("RC1_PLAN_CONFLICT")
            if postgres.save_result(db, key, saved, target=day, payload=saved["proposal"]) != saved:
                raise PaperReadBlocked("RC1_PLAN_CONFLICT")
            approval_id = coord.approve(db, saved, client.account_id, day)
            if not approval_id:
                raise PaperReadBlocked("PAPER_APPROVAL_CONFLICT")
            if account.migration:
                confirm_release(account, digest, start)
                if past_deadline(deadline):
                    raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
            if finish_quiet is not None:
                # The approval, quiet receipt and attestation share these locks and this commit.
                return finish_quiet(approval_id)
    return dict(status="approved", opening=str(day), approval_id=approval_id,
                **rc1_admission.summary(saved["proposal"]))


def load(db, account_id, day: date, approval_id: str):
    """Verify all stored material before reuse, including ordering lost by JSONB maps."""
    error = PaperReadBlocked("RC1_APPROVAL_MISMATCH")
    if not disputes.paper_database(db):
        raise error
    row = db.execute(f"""
        SELECT request_id, frozen_input, result FROM {postgres.TABLE}
        WHERE target_session=%s AND EXISTS (SELECT FROM {execution.PAPER_ACCOUNT} WHERE account_id=%s)
    """, (day, account_id)).fetchone()
    if not row:
        raise error
    return recheck(coord.find_approval(db, approval_id), account_id, day, row)


def recheck(approval, account_id, day, row):
    """Apply identical plan and approval checks to single or batched reads."""
    error = PaperReadBlocked("RC1_APPROVAL_MISMATCH")
    key, proposal, saved = row
    try:
        preview = rc1_preview._compile(proposal, bind_account=False)
        selected = rc1_preview._supervised(preview.saved, date.fromisoformat(saved["reviewed_close"]), original=preview)
        if (key != selected.saved["request_id"] or saved != selected.saved or not approval
                or not coord.approval_matches(approval, saved, account_id, day)
                or proposal["account"]["account"] != str(account_id) or selected.plan.target_session != day):
            raise error
    except (ValueError, KeyError, TypeError, AttributeError):
        raise error from None
    return selected
