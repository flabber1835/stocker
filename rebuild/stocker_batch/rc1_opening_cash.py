"""Supervised proof of cash already included in an opening account balance."""

from typing import Annotated

from pydantic import Field

from . import paper_coordination, postgres, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, ShadowCash, adjacent_sessions, closing_calendar


class Claim(v3_statement.Entitlement):
    # Only the already authenticated PAPER binding may supply this field.
    account: None = Field(default=None, exclude=True)


class Link(v3_statement.Link):
    claim: Claim
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    reverses: None = Field(default=None, exclude=True)


class Review(Contract):
    previous_cash: ShadowCash
    links: tuple[Link, ...] = Field(min_length=1)

    def bound(self, account):
        rows = self.model_dump(mode="json")["links"]
        for entry in rows:
            entry["claim"]["account"] = account
        return tuple(v3_statement.Link.model_validate(entry) for entry in rows)


OptionalReview = Annotated[Review | None, Field(exclude_if=lambda value: value is None)]


def _require(valid):
    if not valid:
        raise PaperReadBlocked("RC1_OPENING_CASH_UNCONFIRMED")


def _previous(day):
    return adjacent_sessions(closing_calendar(day), day)[0]


def confirm(account, activities):
    """Reconcile all and only the reviewed postings, with no simulated credit."""
    review = account.cash_review
    links = review.bound(account.account)
    before = v3_statement.Statement(account=account.account, session=str(_previous(account.session)),
                                    cash=str(review.previous_cash))
    observed = v3_broker.Snapshot(account.account, account.session, account.cash, (), tuple(activities))
    v3_statement.reconcile(before, observed, links, {}, {})
    return links


def history(db, account, day):
    """Use only previously approved opening links, including claims already consumed."""
    from . import rc1_approval

    for session, key in db.execute(f"""
        SELECT a.target_session, a.approval_id FROM {paper_coordination.APPROVALS} a
        JOIN {postgres.TABLE} p ON p.request_id=a.plan_request_id
        WHERE a.account_id=%s AND a.target_session < %s
          AND (p.frozen_input->'account' ? 'cash_review' OR p.result->'proposal'->'account' ? 'cash_review')
        ORDER BY a.target_session
    """, (account, day)):
        selected = rc1_approval.load(db, account, session, key)
        review = Review.model_validate(selected.saved["proposal"]["account"]["cash_review"])
        yield from review.bound(account)


def basis(db, account):
    """Recheck the preceding closing inventory and prior links under the account lock."""
    from . import rc1_approval, rc1_resolution

    previous = _previous(account.session)
    approval = paper_coordination.find_session_approval(db, account.account, previous)
    _require(approval)
    key = approval.approval_id
    prior = rc1_approval.load(db, account.account, previous, key)
    cash, held = rc1_resolution.closing(db, prior, key)
    assets = prior.saved["proposal"]["account"]["assets"]
    _require(held == account.balances and cash == account.cash_review.previous_cash
             and all(assets.get(symbol) == str(account.assets.get(symbol)) for symbol in held))
    history = rc1_resolution._cash_history(db, account.account, account.session, earlier_only=True)
    used_ids = {link.identifier for link in history}
    used_claims = {link.claim.action for link in history}
    _require(all(link.identifier not in used_ids and link.claim.action not in used_claims
                 for link in account.cash_review.links))
