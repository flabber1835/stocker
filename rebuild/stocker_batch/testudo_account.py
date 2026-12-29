"""Read-only qualification of Testudo's isolated PAPER inventory under the account lock."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
import re
from uuid import UUID

from . import disputes, paper_coordination, postgres, rc1_account_basis, rc1_approval
from . import rc1_fractional_history, rc1_fractional_power, rc1_opening_cash, rc1_paper_check
from . import rc1_posted, rc1_reconcile, testudo_rehearsal, v3_broker
from .alpaca_paper import PaperClient, PaperReadBlocked
from .paper_orders import valid_paper_symbol
from .planning import adjacent_sessions, closing_calendar
from .rc1_targets import Account
from .v3_allocation import BILL


@dataclass(frozen=True)
class Verified:
    account: Account = field(repr=False)
    multiplier: Decimal
    buying_power: Decimal
    prior_exposure: Decimal | None


def _require(condition):
    if not condition:
        raise PaperReadBlocked("TESTUDO_ACCOUNT_UNPROVEN")


def _inventory(client, account, expected_account, expected_bill, *, max_payments=False):
    account = Account.model_validate_json(account.model_dump_json())
    _require(client.account_id == account.account == expected_account and expected_account.int
             and not account.migration and not account.reduce_only
             and account.assets.get(BILL) == expected_bill
             and all(valid_paper_symbol(s) and uid.int for s, uid in account.assets.items())
             and len(set(account.assets.values())) == len(account.assets)
             and account.balances.keys() <= account.assets.keys()
             and closing_calendar(account.session).is_session(account.session))
    if account.cash_review:
        _require(all(link.claim.kind == "dividend" or
                     (max_payments and link.claim.kind == "merger" and link.max_asset is not None)
                     for link in account.cash_review.links))
    return account


def _power(client, account, exposure):
    actual = rc1_fractional_power._observe(client, account.prior_equity, account.cash)
    _require(actual.id == account.account)
    return Verified(account, actual.multiplier, actual.buying_power, exposure)


def first(db, client: PaperClient, account: Account, *, expected_account: UUID, expected_bill: UUID,
          _max_review_follows=False) -> Verified:
    """Qualify an untouched Testudo opening. Never import an invested inventory."""
    account = _inventory(client, account, expected_account, expected_bill)
    _require(not rc1_approval._journal(db, expected_account)
             and not disputes.paper_held(db, db, account.session)
             and not account.balances and account.cash == account.prior_equity > 0
             and account.fractional_history is None and account.cash_review is None and not account.recover_from)
    bound = testudo_rehearsal._account(client, expected_account)
    rc1_fractional_power._check_power(bound)
    _require(bound.cash == account.cash)
    if not _max_review_follows:
        rc1_paper_check._observe(account, client)
    return _power(client, account, None)


def _latest(db, client, expected_account, expected_bill, session, approval_id, expected_digest, *, sales=False):
    bound, pending = rc1_approval.journal_state(db, expected_account)
    _require(bound and not disputes.paper_held(db, db, session))
    selected = rc1_approval.load(db, expected_account, session, approval_id)
    proposal = selected.saved["proposal"]
    mixed = sales and bool(selected.plan.buys)
    _require(pending == ([session] if mixed else []))
    row = db.execute(f"""
        SELECT target_session, approval_id, rc1_review, rc1_cash_digest, isfinite(rc1_verified_at)
        FROM {paper_coordination.APPROVALS} WHERE account_id=%s ORDER BY target_session DESC LIMIT 1
    """, (expected_account,)).fetchone()
    _require(row == (session, approval_id, None, None, None if mixed else True))
    _require(("deficits" in proposal) == (sales and not mixed))
    if mixed:
        _require(rc1_posted.active(selected) and rc1_posted._prior(db, selected) is None)
    _require(sha256(postgres.canonical_json(proposal)).hexdigest() == expected_digest
             and isinstance(proposal.get("testudo"), str) and re.fullmatch("[a-f0-9]{64}", proposal["testudo"])
             and selected.saved["reviewed_close"] == str(adjacent_sessions(closing_calendar(session), session)[0])
             and proposal.get("exposure") in ("0", "0.55", "1"))
    opening = _inventory(client, Account.model_validate(proposal["account"]), expected_account, expected_bill)
    _require(opening.session == session)
    return selected, opening, Decimal(proposal["exposure"])


def continuation(db, client: PaperClient, account: Account, *, expected_account: UUID, expected_bill: UUID,
                 approval_id: str, expected_digest: str) -> Verified:
    """Match the latest verified opening, all intervening activity and today's posted cash."""
    account = _inventory(client, account, expected_account, expected_bill)
    previous = adjacent_sessions(closing_calendar(account.session), account.session)[0]
    day = account.recover_from or previous
    _require(day <= previous and not disputes.paper_held(db, db, account.session))
    selected, _, exposure = _latest(db, client, expected_account, expected_bill, day, approval_id, expected_digest)
    if account.cash_review:
        rc1_opening_cash.basis(db, account)
    rc1_account_basis.continuation(db, account, day, selected, approval_id, None, client)
    _require(account.fractional_history == rc1_fractional_history.verified(db, selected, approval_id))
    rc1_paper_check._observe(account, client)
    return _power(client, account, exposure)


def sale_proceeds(db, client: PaperClient, *, expected_account: UUID, expected_bill: UUID, session: date,
                  approval_id: str, expected_digest: str) -> Verified:
    """Rehearse funding after all sales and before any purchase in this approval."""
    selected, opening, exposure = _latest(db, client, expected_account, expected_bill, session, approval_id,
                                          expected_digest, sales=True)
    _require(selected.plan.exits and (selected.plan.buys or selected.saved["proposal"].get("deficits")))
    rc1_paper_check.verify_assets(client, opening)
    rc1_opening_cash.recheck(db, opening, client)
    observed = v3_broker.observe(client, expected_account, session)
    _require(rc1_reconcile.progress(db, selected, approval_id, observed) == len(selected.plan.exits))
    balances = {p.symbol: p.shares for p in observed.positions}
    posted = opening.model_copy(update={"balances": balances, "cash": observed.cash})
    return _power(client, posted, exposure)
