"""Supervised proof of cash already included in an opening account balance."""

from decimal import localcontext
from typing import Annotated

from pydantic import Field

from . import execution, paper_coordination, postgres, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Session, ShadowCash, adjacent_sessions, closing_calendar


class Claim(v3_statement.Entitlement):
    # Only the already authenticated PAPER binding may supply this field.
    account: None = Field(default=None, exclude=True)


class Link(v3_statement.Link):
    claim: Claim
    posted: Session | None = Field(default=None, exclude_if=lambda value: value is None)
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    reverses: None = Field(default=None, exclude=True)


class Review(Contract):
    previous_cash: ShadowCash
    links: tuple[Link, ...] = Field(min_length=1)

    def bound(self, account):
        rows = self.model_dump(mode="json")["links"]
        for entry in rows:
            entry.pop("posted", None)
            entry["claim"]["account"] = account
        return tuple(v3_statement.Link.model_validate(entry) for entry in rows)


OptionalReview = Annotated[Review | None, Field(exclude_if=lambda value: value is None)]


def _require(valid):
    if not valid:
        raise PaperReadBlocked("RC1_OPENING_CASH_UNCONFIRMED")


def _previous(day):
    return adjacent_sessions(closing_calendar(day), day)[0]


def _anchor(account):
    return account.recover_from or _previous(account.session)


def _groups(account):
    """Bind a claim and its withholding to one date, with unique activity IDs."""
    review = account.cash_review
    links = review.bound(account.account)
    _require(len({link.identifier for link in links}) == len(links))
    groups, claims, components = {}, {}, set()
    for source, link in zip(review.links, links, strict=True):
        day = source.posted or account.session
        if source.posted:
            _require(_anchor(account) <= day < account.session and closing_calendar(day).is_session(day)
                     and link.claim.kind == "dividend")
        _require(claims.setdefault(link.claim.action, day) == day)
        component = link.claim.action, link.code in ("DIVFT", "DIVNRA")
        _require(component not in components)
        components.add(component)
        groups.setdefault(day, []).append(link)
    return groups


def _amount(account, groups, day, *, through=False):
    with localcontext() as ctx:
        ctx.prec = 64
        return account.cash_review.previous_cash + sum(
            link.amount for date, links in groups.items() if date < day or through and date == day for link in links)


def _check(account, groups, day, activities):
    before = v3_statement.Statement(account=account.account, session=str(_previous(day)),
                                    cash=str(_amount(account, groups, day)))
    after = account.cash if day == account.session else _amount(account, groups, day, through=True)
    observed = v3_broker.Snapshot(account.account, day, after, (), tuple(activities))
    v3_statement.reconcile(before, observed, tuple(groups.get(day, ())), {}, {})


def history_rows(account, client, day):
    """Return the original history only after proving every adjustment for this date."""
    rows, activities = v3_broker.activity_history(client, day)
    if not account.cash_review or not any(link.posted == day for link in account.cash_review.links):
        return rows, activities
    groups = _groups(account)
    ids = {link.identifier for link in groups[day]}
    _require(client.account_id == account.account and v3_broker.capture(day, rows) == activities)
    _check(account, groups, day, (item for item in activities if item.identifier in ids))
    return [r for r in rows if r["id"] not in ids], tuple(a for a in activities if a.identifier not in ids)


def confirm(account, activities, *, client=None):
    """Reconcile reviewed postings without crediting the account a second time."""
    groups = _groups(account)
    if client is not None:
        for day in sorted(groups.keys() - {account.session}):
            history_rows(account, client, day)
    _check(account, groups, account.session, activities)
    return tuple(link for rows in groups.values() for link in rows)


def recheck(db, account, client):
    """Verification and manual resolution also require the original verified history."""
    if not account.cash_review or not any(link.posted for link in account.cash_review.links):
        return
    from . import rc1_account_basis, rc1_approval

    day = _anchor(account)
    row = db.execute(f"""
        SELECT approval_id, rc1_review FROM {paper_coordination.APPROVALS}
        WHERE account_id=%s AND target_session=%s AND rc1_verified_at IS NOT NULL
    """, (account.account, day)).fetchone()
    _require(row)
    key, review = row
    selected = rc1_approval.load(db, account.account, day, key)
    rc1_account_basis.continuation(db, account, day, selected, key, review, client)


def history(db, account, day):
    """Only a wholly unused approval leaves the payment unconsumed."""
    from . import rc1_approval

    for session, key in db.execute(f"""
        SELECT a.target_session, a.approval_id FROM {paper_coordination.APPROVALS} a
        JOIN {postgres.TABLE} p ON p.request_id=a.plan_request_id
        WHERE a.account_id=%s AND a.target_session < %s
          AND (p.frozen_input->'account' ? 'cash_review' OR p.result->'proposal'->'account' ? 'cash_review')
          AND (a.rc1_verified_at IS NOT NULL OR a.rc1_review IS NOT NULL OR a.rc1_cash_digest IS NOT NULL
            OR EXISTS (SELECT FROM {execution.INTENTS} WHERE plan_request_id=a.plan_request_id)
            OR EXISTS (SELECT FROM {execution.PREFLIGHT} WHERE plan_request_id=a.plan_request_id)
            OR EXISTS (SELECT FROM {paper_coordination.CLAIMS} WHERE approval_id=a.approval_id))
        ORDER BY a.target_session
    """, (account, day)):
        selected = rc1_approval.load(db, account, session, key)
        review = Review.model_validate(selected.saved["proposal"]["account"]["cash_review"])
        yield from review.bound(account)


def basis(db, account):
    """Recheck the preceding closing inventory and prior links under the account lock."""
    from . import rc1_approval, rc1_resolution

    groups = _groups(account)
    _require(_amount(account, groups, account.session, through=True) == account.cash)
    previous = _anchor(account)
    _require(previous < account.session)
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
