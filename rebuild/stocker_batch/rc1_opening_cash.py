"""Supervised proof of cash already included in an opening account balance."""

from datetime import timedelta
from decimal import localcontext
import json
from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from . import execution, paper_coordination, postgres, rc1_fees, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Session, ShadowCash, adjacent_sessions, closing_calendar


class Claim(v3_statement.Entitlement):
    # Only the already authenticated PAPER binding may supply this field.
    account: None = Field(default=None, exclude=True)


class GrossReceipt(Contract):
    """Earlier Max dividend receipt required for an independently posted debit."""
    identifier: str = Field(min_length=1)
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    posted: Session


class Link(v3_statement.Link):
    claim: Claim
    max_asset: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    max_provider: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    max_gross: GrossReceipt | None = Field(default=None, exclude_if=lambda value: value is None)
    posted: Session | None = Field(default=None, exclude_if=lambda value: value is None)
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")
    reverses: None = Field(default=None, exclude=True)


class Review(Contract):
    previous_cash: ShadowCash
    links: tuple[Link, ...]
    fees: tuple[rc1_fees.Fee, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def distinct_postings(self):
        rows = self.links + self.fees
        if any(v.max_provider and (not v.max_provider.int or not v.max_asset or v.claim.kind != "dividend")
               for v in self.links):
            raise ValueError("Invalid provider identity")
        if any(link.max_gross and (not link.max_asset or not link.max_asset.int
                                   or link.code not in ("DIVFT", "DIVNRA") or link.claim.kind != "dividend"
                                   or link.max_gross.identifier == link.identifier) for link in self.links):
            raise ValueError("Invalid withholding evidence")
        if not rows or len({row.identifier for row in rows}) != len(rows):
            raise ValueError("expected distinct cash activities")
        if self.fees and any(link.max_asset is None and (link.claim.kind != "dividend" or link.posted)
                             for link in self.links):
            raise ValueError("combined postings require opening-day dividends")
        return self

    def bound(self, account):
        rows = self.model_dump(mode="json")["links"]
        for entry in rows:
            entry.pop("posted", None)
            entry.pop("max_asset", None)
            entry.pop("max_provider", None)
            entry.pop("max_gross", None)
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
    """Keep claim components on one date unless Max proves the earlier gross receipt."""
    review = account.cash_review
    links = review.bound(account.account)
    _require(len({link.identifier for link in links}) == len(links))
    groups, claims, components = {}, {}, set()
    for source, link in zip(review.links, links, strict=True):
        day = source.posted or account.session
        if source.posted:
            _require(_anchor(account) <= day < account.session and closing_calendar(day).is_session(day)
                     and (link.claim.kind == "dividend" or source.max_asset is not None))
        gross_day = source.max_gross.posted if source.max_gross else day
        _require(not source.max_gross or link.claim.payable <= gross_day <= day
                 and (gross_day < day or day == _anchor(account)))
        _require(claims.setdefault(link.claim.action, gross_day) == gross_day)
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
    links = tuple(groups.get(day, ()))
    earlier = {source.identifier: source.max_gross for source in account.cash_review.links if source.max_gross}
    if earlier:
        gross = tuple(v3_statement.Link(
            claim=link.claim, code="DIV", amount=str(link.claim.gross),
            identifier=earlier[link.identifier].identifier, reference=earlier[link.identifier].reference)
            for link in links if link.identifier in earlier)
        before = before.model_copy(update=dict(outstanding=gross, seen=frozenset(v.identifier for v in gross),
                                                claims=tuple(v.claim for v in gross)))
    assets = {link.identifier: account.assets.get(link.claim.symbol) for link in links}
    refs = {item.identifier: item for item in observed.activity}
    for source in account.cash_review.links:
        if source.max_asset is not None and source.identifier in assets:
            item = refs.get(source.identifier)
            _require(assets[source.identifier] in (None, source.max_asset)
                     and item and source.reference == item.fingerprint)
            if source.max_provider or source.max_gross:
                _require(json.loads(item.content).get("corporate_action_id")
                         == str(source.max_provider or source.claim.action))
            assets[source.identifier] = source.max_asset
    for item in observed.activity:
        asset = json.loads(item.content).get("asset_id")
        if asset is not None:
            expected = assets.get(item.identifier)
            _require(expected and expected.int and isinstance(asset, str) and asset.lower() == str(expected))
    v3_statement.reconcile(before, observed, links, {}, {})


def history_rows(account, client, day):
    """Return the original history only after proving every adjustment for this date."""
    if account.cash_review and day == _anchor(account):
        # The normal interval replays the anchor and everything after it. A delayed
        # withholding may cite an older dividend. Verify only its referenced pages.
        dates = {}
        for link in account.cash_review.links:
            gross = link.max_gross
            if gross and gross.posted < day:
                dates.setdefault(gross.posted, {})[gross.identifier] = gross.reference
        for posted, expected in sorted(dates.items()):
            raw, received = v3_broker.activity_history(client, posted)
            _require(client.account_id == account.account and v3_broker.capture(posted, raw) == received
                     and {v.identifier: v.fingerprint for v in received if v.identifier in expected} == expected)
    rows, activities = v3_broker.activity_history(client, day)
    if account.cash_review and account.cash_review.fees:
        fees = account.cash_review.fees
        if day > _anchor(account):
            _require(client.account_id == account.account and v3_broker.capture(day, rows) == activities)
            rc1_fees.confirm(fees, day, activities)
            return [], ()
        _require({f.identifier for f in fees}.isdisjoint(a.identifier for a in activities))
    if not account.cash_review or not any(link.posted == day for link in account.cash_review.links):
        return rows, activities
    groups = _groups(account)
    ids = {link.identifier for link in groups[day]}
    _require(client.account_id == account.account and v3_broker.capture(day, rows) == activities)
    _check(account, groups, day, (item for item in activities if item.identifier in ids))
    return [r for r in rows if r["id"] not in ids], tuple(a for a in activities if a.identifier not in ids)


def prior_fee_pages(selected, client):
    """An intervening weekend page is not present in the session-day response."""
    from .rc1_targets import Account

    raw = selected.saved["proposal"]["account"]
    if (raw.get("cash_review") or {}).get("fees"):
        previous = Account.model_validate(raw)
        _intervening(previous, client)


def _intervening(account, client):
    for day in sorted({fee.posted for fee in account.cash_review.fees if fee.posted != account.session}):
        history_rows(account, client, day)


def _before_fees(account):
    """Remove verified debits only from the dividend comparison, never the spending basis."""
    review = account.cash_review
    if not review.fees:
        return account
    _require(not account.recover_from and not account.reduce_only and not account.migration)
    with localcontext() as ctx:
        ctx.prec = 64
        debit = rc1_fees.total(review.fees, _anchor(account), account.session)
        _require(_amount(account, _groups(account), account.session, through=True) + debit == account.cash)
        return account.model_copy(update={"cash": account.cash - debit})


def dated(account, previous_cash, pages, *, links=()):
    """Build a review from complete native pages and independently reviewed opening links.

    The journal must still establish ownership, the fill basis and non-reuse.
    A page is a list of raw activity records, including empty intervening dates.
    """
    first = _anchor(account)
    _require(first < account.session and account.cash_review is None and
             set(pages) == {first + timedelta(days=i) for i in range(1, (account.session - first).days + 1)})
    groups = {day: v3_broker.capture(day, rows) for day, rows in pages.items()}
    ids = {link.identifier for link in links}
    fees = tuple(fee for day in sorted(groups) for fee in rc1_fees.read(
        day, (a for a in groups[day] if day != account.session or a.identifier not in ids)))
    if not links and not fees:
        _require(previous_cash == account.cash)
        return None
    _require(all(link.posted is None and link.claim.kind == "dividend" for link in links))
    review = Review(previous_cash=str(previous_cash), links=links, fees=fees)
    confirm(account.model_copy(update={"cash_review": review}), groups[account.session])
    return review


def confirm(account, activities, *, client=None):
    """Reconcile reviewed postings without crediting the account a second time."""
    fees = account.cash_review.fees
    if fees:
        activities = tuple(activities)
        links = {link.identifier for link in account.cash_review.links}
        rc1_fees.confirm(fees, account.session, (a for a in activities if a.identifier not in links))
        activities = tuple(a for a in activities if a.identifier in links)
        account = _before_fees(account)
        if client is not None:
            _intervening(account, client)
        if not links:
            return ()
    groups = _groups(account)
    if client is not None:
        for day in sorted(groups.keys() - {account.session}):
            history_rows(account, client, day)
    _check(account, groups, account.session, activities)
    return tuple(link for rows in groups.values() for link in rows)


def recheck(db, account, client):
    """Verification and manual resolution also require the original verified history."""
    if not account.cash_review or not (account.cash_review.fees or any(
            link.posted or link.max_gross for link in account.cash_review.links)):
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


def history(db, account, day, *, fee_ids=None, max_rows=None):
    """Only a wholly unused approval leaves the payment unconsumed."""
    from . import rc1_approval

    for session, key in db.execute(f"""
        SELECT a.target_session, a.approval_id FROM {paper_coordination.APPROVALS} a
        JOIN {postgres.TABLE} p ON p.request_id=a.plan_request_id
        WHERE a.account_id=%s AND a.target_session < %s
          AND (p.frozen_input->'account' ? 'cash_review' OR p.result->'proposal'->'account' ? 'cash_review'
            OR p.frozen_input->'account'->'max_delivery' ? 'dividend_id'
            OR p.result->'proposal'->'account'->'max_delivery' ? 'dividend_id')
          AND (a.rc1_verified_at IS NOT NULL OR a.rc1_review IS NOT NULL OR a.rc1_cash_digest IS NOT NULL
            OR EXISTS (SELECT FROM {execution.INTENTS} WHERE plan_request_id=a.plan_request_id)
            OR EXISTS (SELECT FROM {execution.PREFLIGHT} WHERE plan_request_id=a.plan_request_id)
            OR EXISTS (SELECT FROM {paper_coordination.CLAIMS} WHERE approval_id=a.approval_id))
        ORDER BY a.target_session
    """, (account, day)):
        selected = rc1_approval.load(db, account, session, key)
        raw = selected.saved["proposal"]["account"]
        if (raw.get("max_delivery") or {}).get("dividend_id"):
            from . import aegis_delivery

            delivery = aegis_delivery.Delivery.model_validate(raw["max_delivery"])
            _require(selected.saved["proposal"].get("aegis_series") and session == delivery.notice.session)
            link = aegis_delivery.dividend_link(delivery)
            if max_rows is not None:
                max_rows.append((session, link))
            yield from Review(previous_cash=str(delivery.before_cash), links=(link,)).bound(account)
        if "cash_review" not in raw:
            continue
        review = Review.model_validate(raw["cash_review"])
        if max_rows is not None and selected.saved["proposal"].get("aegis_series"):
            max_rows.extend((v.posted or session, v) for v in review.links if v.max_asset)
        if fee_ids is not None:
            fee_ids.update(fee.identifier for fee in review.fees)
        yield from review.bound(account)


def basis(db, account):
    """Recheck the preceding closing inventory and prior links under the account lock."""
    from . import rc1_approval, rc1_resolution

    if getattr(account, "max_delivery", None) is not None:
        from . import aegis_delivery
        account = aegis_delivery.before(account)
    previous = _anchor(account)
    fees = account.cash_review.fees
    if fees:
        _before_fees(account)
    else:
        _require(_amount(account, _groups(account), account.session, through=True) == account.cash)
    _require(previous < account.session)
    approval = paper_coordination.find_session_approval(db, account.account, previous)
    _require(approval)
    key = approval.approval_id
    prior = rc1_approval.load(db, account.account, previous, key)
    cash, held = rc1_resolution.closing(db, prior, key)
    assets = prior.saved["proposal"]["account"]["assets"]
    _require(held == account.balances and cash == account.cash_review.previous_cash
             and all(assets.get(symbol) == str(account.assets.get(symbol)) for symbol in held))
    if any(link.max_asset is not None for link in account.cash_review.links):
        from . import aegis_payments
        _require(not account.recover_from and not account.reduce_only and not account.migration)
        aegis_payments.verify_links(prior, account.cash_review.links)
        _require({r.action for r in account.max_rights}.isdisjoint(link.claim.action for link in account.cash_review.links))
    used_ids = set()
    delayed = [v for v in account.cash_review.links if v.max_gross]
    sources = [] if delayed else None
    history = rc1_resolution._cash_history(db, account.account, account.session, earlier_only=True,
                                           fee_ids=used_ids, max_rows=sources)
    used_ids.update(link.identifier for link in history)
    if fees:
        _require(all(f.identifier not in used_ids for f in fees))
        fills = list(db.execute(f"""
            SELECT kind, result->>'broker_order_id', security_id FROM {execution.INTENTS} WHERE plan_request_id=%s
            AND result->>'status'='reconciled' AND (result->>'filled_shares')::numeric > 0
        """, (prior.saved["request_id"],)))
        _require(all(any((f.order is None or order == str(f.order)) and (f.code == "CAT" or kind == "paper_exit")
                         and (f.max_symbol is None or symbol == f.max_symbol)
                         and (f.max_asset is None or assets.get(symbol) == str(f.max_asset))
                         for kind, order, symbol in fills) for f in fees))
    used_claims = {link.claim.action for link in history}
    _require(all(link.identifier not in used_ids and (link.max_gross or link.claim.action not in used_claims)
                 for link in account.cash_review.links))
    if delayed:
        from . import aegis_withholding
        for link in delayed:
            aegis_withholding.verify(link, sources, history, account.cash_review.links, account.session)
