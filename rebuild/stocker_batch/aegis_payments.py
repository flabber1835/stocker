"""Aegis Max PAPER rights are unspendable until proven against a posted account balance."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .alpaca_paper import PaperReadBlocked
from .planning import Contract, DividendAmount, Positive, Session, decimal_text
from .ranking import Name


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PAYMENT_UNPROVEN")


class Dividend(Contract):
    session: Session
    symbol: Name
    asset: UUID
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: UUID | None = None
    payable: Session | None = None
    rate: DividendAmount | None = None


class Right(Dividend):
    action: UUID
    payable: Session
    rate: DividendAmount
    shares: Positive
    kind: Literal["dividend", "merger"] = "dividend"
    exchange_cusip: str | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def valid(self):
        if not self.action.int or not self.asset.int or self.session > self.payable:
            raise ValueError("Invalid cash entitlement")
        return self

    @property
    def gross(self):
        with localcontext() as ctx:
            ctx.prec = 64
            return round(self.shares * self.rate, 2)


def dividends(capture, opening, marks, assets):
    """Record terms before knowing the account. Only owned lots can earn or block a payment."""
    from . import aegis_actions, rc1_action_index, rc1_actions
    from .planning import PlanningRefused

    group = "cash_dividends"
    merged = {r.get("acquiree_symbol") for r in capture.groups.get("cash_mergers", ())
              if r.get("effective_date") == str(opening)}
    result = []
    for sid, mark in marks.items():
        if mark.symbol in merged:
            continue
        code = assets.get(sid, {}).get("cusip")
        used = set()
        for row in capture.groups.get(group, ()):
            when = row.get("ex_date") or row.get("effective_date") or row.get("process_date")
            if when != str(opening) or not rc1_actions.overlaps(group, row, {mark.symbol}, {code} if code else set()):
                continue
            fields = dict(session=when, symbol=mark.symbol, asset=mark.asset_id,
                          fingerprint=rc1_actions.fingerprint(group, row))
            try:
                event = rc1_action_index._event(group, row)
                aegis_actions._payment(dict(cusip=code, ticker=mark.symbol), opening, row)
                token = event.payable_date, row["special"], row["foreign"]
                if row.get("currency") in (None, "USD") and token not in used:
                    used.add(token)
                    fields.update(action=event.identifier, payable=str(event.payable_date), rate=decimal_text(row["rate"]))
            except (ValueError, KeyError, TypeError, PlanningRefused):
                pass
            result.append(Dividend(**fields))
    return tuple(sorted(result, key=lambda v: (v.symbol, v.fingerprint)))


def outstanding(selected):
    raw = selected.saved["proposal"]["account"]
    rights = tuple(Right.model_validate(v) for v in raw.get("max_rights", ()))
    _require(len({v.action for v in rights}) == len(rights))
    return rights


def earn(close, selected, held):
    """Use the prior verified closing quantities, including positions sold at this opening."""
    rights = list(outstanding(selected))
    previous = selected.saved["proposal"]["account"]
    for term in close.dividends:
        if term.symbol not in held:
            continue
        _require(term.action and term.payable and term.rate and term.session == close.reading.next_open
                 and previous["assets"].get(term.symbol) == str(term.asset))
        rights.append(Right(**term.model_dump(mode="json"), shares=decimal_text(held[term.symbol])))
    _require(len({v.action for v in rights}) == len(rights)
             and len({v.fingerprint for v in rights}) == len(rights))
    return tuple(rights)


def _remaining(rights, links, opening=None):
    paid = [link.claim.action for link in links if link.code in ("DIV", "MA")]
    _require(len(paid) == len(set(paid)) and {link.claim.action for link in links if not link.max_gross} == set(paid)
             and set(paid) <= {v.action for v in rights})
    # Keep the exact quantity and rate through the payable day. An entitlement
    # worth zero posted cents never creates cash or legitimizes a bank entry.
    return tuple(v for v in rights if v.action not in paid and (v.gross or not opening or v.payable >= opening))


def verify_rights(account, close, selected):
    if selected is None:
        _require(not account.max_rights)
    elif not close.notices:
        links = account.cash_review.links if account.cash_review else ()
        _require(account.max_rights == _remaining(earn(close, selected, account.balances), links, close.reading.next_open))


def verify_links(prior, links):
    """Bind each payment to the prior verified right, including after a complete disposal."""
    by_id = {v.action: v for v in outstanding(prior)}
    _require(prior.saved["proposal"].get("aegis_series"))
    _remaining(by_id.values(), links)
    for link in links:
        r = by_id.get(link.claim.action)
        if not r and link.max_gross:
            continue  # The exact earlier payment must also be verified in basis().
        _require(r and r.gross > 0 and r.asset == link.max_asset and r.symbol == link.claim.symbol
                 and r.payable == link.claim.payable and r.gross == link.claim.gross and r.kind == link.claim.kind)


def _provider(right, supplements, day):
    """Bind a later vendor ID only through matching, independently captured terms."""
    from . import aegis_receivables, rc1_actions

    code = right.exchange_cusip
    if not code:
        return right.action
    rows = [r for r in supplements if r.get("ex_date") == str(right.session)
            and rc1_actions.overlaps("cash_dividends", r, {right.symbol}, {code})]
    if not rows:
        return None
    _require(len(rows) == 1)
    row, = rows
    aegis_receivables._match(dict(cusip=code, ticker=right.symbol), right.session,
                             "cash_dividends", row, right.rate)
    _require(not row.get("payable_date") or row["payable_date"] <= str(day))
    return UUID(row["id"])


def _link(rights, day, activity, opening, marks, supplements=(), *, earlier=()):
    try:
        return _matched(rights, day, activity, opening, marks, supplements, earlier)
    except (ArithmeticError, KeyError, ValueError, TypeError):
        raise PaperReadBlocked("AEGIS_PAYMENT_UNPROVEN") from None


def _matched(rights, day, activity, opening, marks, supplements, earlier):
    from . import paper_morning, rc1_opening_cash

    row = json.loads(activity.content)
    code = row["activity_type"]
    _require(code in ("DIV", "MA", "DIVFT", "DIVNRA") and isinstance(row["net_amount"], str))
    amount = Decimal(row["net_amount"])
    tax = code in ("DIVFT", "DIVNRA")
    _require(row["status"] == "executed" and row["currency"] == "USD" and row["date"] == str(day)
             and row["id"] == activity.identifier and sha256(activity.content).hexdigest() == activity.fingerprint
             and not row.get("order_id") and amount.is_finite())
    if row.get("created_at") is not None:
        stamp = datetime.fromisoformat(row["created_at"])
        _require(stamp.tzinfo and stamp <= paper_morning.utcnow())
    options = [v for v in rights if v.gross > 0 and v.symbol == row["symbol"] and v.payable <= day
               and (v.kind == "merger") == (code == "MA")
               and (row.get("asset_id") == str(v.asset) if row.get("asset_id") is not None
                    else marks.get(v.symbol) == v.asset)
               and (-v.gross <= amount < 0 if tax else amount == v.gross)]
    providers = {v.action: _provider(v, supplements, day) for v in options}
    if row.get("corporate_action_id") is not None:
        options = [v for v in options if providers[v.action] and str(providers[v.action]) == row["corporate_action_id"]]
        if tax and any(str(v.claim.action) == row["corporate_action_id"] for _, v in earlier):
            from . import aegis_withholding
            return aegis_withholding.match(earlier, day, opening, activity, row, amount)
    _require(len(options) == 1)
    v, = options
    qty = row.get("qty")
    if qty is not None:
        _require(isinstance(qty, str) and (Decimal(qty) == 0 or code != "MA" and Decimal(qty) == v.shares))
    if code == "MA":
        _require(row.get("activity_sub_type") == "CMA")
    return rc1_opening_cash.Link(
        claim=dict(kind=v.kind, symbol=v.symbol, payable=str(v.payable), action=v.action, gross=decimal_text(v.gross)),
        identifier=activity.identifier, reference=activity.fingerprint, max_asset=v.asset, code=code,
        amount=row["net_amount"], posted=str(day) if day != opening else None)


def _reconcile(db, client, current, close, selected, key, carry):
    from . import rc1_fees, rc1_fractional_history, rc1_opening_cash, rc1_reconcile, rc1_resolution, v3_broker

    prior, opening = close.reading.session, close.reading.next_open
    cash, held = rc1_resolution.closing(db, selected, key)
    rights = earn(close, selected, held)
    previous = selected.saved["proposal"]["account"]
    marks = {m.symbol: m.asset_id for m in close.marks.values()}
    known = {v["identifier"] for v in (previous.get("cash_review") or {}).get("links", ())}
    delivery = previous.get("max_delivery") or {}
    delivered = {delivery.get("reference"), delivery.get("second")}
    links, fees, history = [], [], []
    settled = None
    for i in range((current.session - prior).days + 1):
        day = prior + timedelta(days=i)
        records = current.activity if current.session == day else v3_broker.activity_history(client, day)[1]
        for item in records:
            row = json.loads(item.content)
            _require(row.get("account_id", str(current.account)) == str(current.account))
            kind = row["activity_type"]
            if day == prior and (kind not in ("DIV", "DIVFT", "DIVNRA", "MA")
                                 or item.identifier in known or item.fingerprint in delivered):
                history.append(item)
            elif kind == "FEE":
                fees.extend(rc1_fees.read(day, (item,)))
            else:
                _require(kind in ("DIV", "DIVFT", "DIVNRA", "MA"))
                earlier = []
                if kind in ("DIVFT", "DIVNRA") and row.get("corporate_action_id"):
                    from . import aegis_withholding
                    if settled is None:
                        settled = aegis_withholding.earlier(db, current.account, opening)
                    earlier = settled + [(v.posted, v) for v in links if v.posted and v.posted < day]
                links.append(_link(rights, day, item, opening, marks, getattr(close, "supplements", ()),
                                   earlier=earlier))
    ids = {item.identifier for item in history}
    new_ids = {v.identifier for v in links + fees}
    _require(len(new_ids) == len(links) + len(fees) and ids.isdisjoint(new_ids))
    with localcontext() as ctx:
        ctx.prec = 64
        _require(current.cash == cash + sum(v.amount for v in links) + rc1_fees.total(fees, prior, opening))
    rc1_opening_cash.prior_fee_pages(selected, client)
    rc1_reconcile.complete(db, selected, key, replace(current, session=prior, activity=tuple(history), cash=cash))
    carry["fractional_history"] = rc1_fractional_history.verified(db, selected, key)
    if fees or links:
        carry["cash_review"] = rc1_opening_cash.Review(previous_cash=decimal_text(cash), links=links, fees=fees)
    carry["max_rights"] = _remaining(rights, links, opening)


def ahead(db, client, current, close, selected, key, carry):
    from . import rc1_fractional_history, rc1_reconcile

    if current.session != close.reading.session or _payment_scope(current, close, selected):
        _reconcile(db, client, current, close, selected, key, carry)
    else:
        rc1_reconcile.complete(db, selected, key, current)
        carry["fractional_history"] = rc1_fractional_history.verified(db, selected, key)


def _payment_scope(current, close, selected):
    paid = (selected.saved["proposal"]["account"].get("cash_review") or {}).get("links", ())
    return (close.dividends or outstanding(selected) or any(v["code"] == "DIV" for v in paid)
            or any(json.loads(a.content).get("activity_type") in ("DIVFT", "DIVNRA") for a in current.activity))


def collect(db, client, current, close, selected, key, carry):
    from . import rc1_auto_open

    if not _payment_scope(current, close, selected):
        return rc1_auto_open.reconcile_previous(db, client, current, close.reading.session, selected, key, carry)
    _reconcile(db, client, current, close, selected, key, carry)
    return current
