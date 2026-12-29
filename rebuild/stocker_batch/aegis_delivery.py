"""Bind structural deliveries and separate cash rights on isolated Max PAPER openings."""

from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import re
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, model_validator

from . import rc1_actions, rc1_evidence, rc1_history
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Positive, Session, ShadowCash, closing_calendar, decimal_text


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")


class Proof(Contract):
    """Independent, effective-day exchange terms. The digest covers both source documents."""
    symbol: str
    asset: UUID
    session: Session
    cusip: str
    principal: Positive
    additional: ShadowCash
    digest: str = Field(pattern="^[0-9a-f]{64}$")


class Notice(Contract):
    session: Session
    symbol: str
    asset: UUID
    kind: Literal["cash", "split", "hold"]
    rate: Positive
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    cusip: str | None = Field(default=None, exclude_if=lambda value: value is None)
    action: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    payable: Session | None = Field(default=None, exclude_if=lambda value: value is None)
    distribution: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    old_rate: Positive | None = Field(default=None, exclude_if=lambda value: value is None)
    new_rate: Positive | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def exact_split(self):
        if self.old_rate is not None or self.new_rate is not None:
            if (self.kind != "split" or not self.old_rate or not self.new_rate
                    or self.new_rate == self.old_rate or not self.action or not self.action.int
                    or self.rate != _display_rate(self.new_rate, self.old_rate)):
                raise ValueError("Invalid split terms")
        return self


def _display_rate(new, old):
    with localcontext() as ctx:
        ctx.prec = 64
        return round(new / old, 9)


class Delivery(Contract):
    notice: Notice
    before_cash: ShadowCash
    before_shares: Positive | None = Field(default=None, exclude_if=lambda v: v is None)
    reference: str | None = Field(default=None, pattern="^[0-9a-f]{64}$", exclude_if=lambda v: v is None)
    proof: Proof | None = Field(default=None, exclude_if=lambda value: value is None)
    second: str | None = Field(default=None, pattern="^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    dividend_id: str | None = Field(default=None, min_length=1, exclude_if=lambda v: v is None)
    outstanding: tuple[Literal["merger", "dividend"], ...] = Field(default=(), exclude_if=lambda v: not v)
    unowned: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def evidence(self):
        if self.dividend_id and (not self.second or self.notice.kind != "cash" or not self.notice.distribution
                                 or not self.dividend_id.strip() or "dividend" in self.outstanding):
            raise ValueError("Unidentified delivery dividend")
        if self.unowned:
            if (self.notice.kind not in ("split", "cash") or self.before_shares or self.reference
                    or self.proof or self.second or self.outstanding):
                raise ValueError("Unexpected delivery evidence for an unowned action")
        elif not self.before_shares or not self.reference:
            raise ValueError("Expected a verified opening delivery")
        return self


def _cash_notice(capture, symbol, code, opening, row):
    from . import aegis_receivables

    details = dict(cusip=code, payable=row.get("payable_date"), action=UUID(row["id"]))
    items = [r for r in capture.groups.get("cash_dividends", ())
             if (r.get("ex_date") or r.get("effective_date")) == str(opening)
             and rc1_actions.overlaps("cash_dividends", r, {symbol}, {code})]
    if items:
        _require(len(items) == 1)
        item, = items
        _require(item["id"] != row["id"])
        aegis_receivables._match(dict(cusip=code, ticker=symbol), opening, "cash_dividends", item, item["rate"])
        details["distribution"] = dict(action=str(UUID(item["id"])), rate=decimal_text(item["rate"]),
                                       payable=item.get("payable_date"),
                                       fingerprint=rc1_actions.fingerprint("cash_dividends", item))
    return details


def notices(capture, opening, marks, assets, watches=None):
    """Bind all main-book structural boundaries even when no order was anticipated."""
    from . import aegis_actions
    from .v3_allocation import BILL

    names = {m.symbol for m in marks.values()}
    codes = {item["cusip"] for item in assets.values() if item.get("cusip")}
    rc1_actions.check_interval(capture.groups, marks[BILL].session, opening, names, codes)
    due = {term["fingerprint"] for m in marks.values() for term in (watches or {}).get(str(m.asset_id), ())
           if term["due"] <= str(opening)}
    if due:
        found = {rc1_actions.fingerprint(k, r) for k, rows in capture.groups.items() for r in rows
                 if (r.get("ex_date") or r.get("effective_date") or r.get("process_date")) == str(opening)
                 and rc1_actions.overlaps(k, r, names, codes)}
        _require(due <= found)
    result = []
    for sid, mark in marks.items():
        symbol, code = mark.symbol, assets.get(sid, {}).get("cusip")
        for family, rows in capture.groups.items():
            if family == "cash_dividends":
                continue
            for row in rows:
                when = row.get("ex_date") or row.get("effective_date") or row.get("process_date")
                if when != str(opening) or not rc1_actions.overlaps(family, row, {symbol}, {code} if code else set()):
                    continue
                kind, rate, details = "hold", Decimal(1), {}
                if sid != BILL and rc1_evidence.valid_cusip(code):
                    if (family == "cash_mergers" and row.get("acquiree_symbol") == symbol
                            and row.get("acquiree_cusip") == code and row.get("effective_date") == when
                            and (not row.get("payable_date") or row["payable_date"] >= when)):
                        aegis_actions.merger(opening, family, row)
                        aegis_actions._delay(opening, row, True)
                        kind, rate = "cash", row["rate"]
                        details = _cash_notice(capture, symbol, code, opening, row)
                    if (family in ("forward_splits", "reverse_splits") and row.get("symbol") == symbol
                            and row.get("ex_date") == when and row.get("old_cusip", row.get("cusip")) == code
                            and row.get("new_cusip", code) == code and not rc1_actions.extra_split_party(row)
                            and not rc1_history.split_identity_conflict(row)):
                        try:
                            aegis_actions.split_terms(opening, family, row)
                            old, new = Decimal(row["old_rate"]), Decimal(row["new_rate"])
                            kind, rate = "split", _display_rate(new, old)
                            details = dict(action=UUID(row["id"]), old_rate=decimal_text(old), new_rate=decimal_text(new))
                        except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
                            raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN") from None
                result.append(Notice(session=when, symbol=symbol, asset=mark.asset_id, kind=kind,
                                     rate=decimal_text(rate), fingerprint=rc1_actions.fingerprint(family, row),
                                     **details))
    return tuple(sorted(result, key=lambda v: (v.symbol, v.fingerprint)))


def _number(value):
    _require(isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?", value))
    return Decimal(value)


def before(account):
    """Restore the previous day solely for prior receipt verification and the quiet-plan proof."""
    proof = account.max_delivery
    term = proof.notice
    _require(term.session == account.session and account.assets.get(term.symbol) == term.asset
             and term.asset.int and not account.fractional_history
             and not account.migration and not account.reduce_only and not account.recover_from)
    balances = account.balances.copy()
    if proof.unowned:
        from .v3_allocation import BILL
        _require(term.symbol != BILL and balances.keys() <= {BILL} and account.cash == proof.before_cash)
    else:
        balances[term.symbol] = proof.before_shares
    if account.cash_review:
        _require(all(link.max_asset and link.max_asset != term.asset and link.claim.symbol != term.symbol
                     for link in account.cash_review.links))
    return account.model_copy(update=dict(balances=balances, cash=proof.before_cash, max_delivery=None))


def corroborate(term):
    """Read public exchange evidence only for a closing cash transaction, before approval."""
    from . import aegis_exchange as exchange, paper_morning, paper_orders
    from deploy import aegis_context

    stamp = paper_morning.utcnow()
    _require(stamp.astimezone(paper_orders.MARKET_ZONE).date() == term.session)
    prior = closing_calendar(term.session).previous_session(term.session).date()
    try:
        feed = aegis_context._get(exchange.HOST, exchange.FEED, {})
        results = []
        for key, title in exchange.candidates(feed, stamp, strict=True).items():
            if term.symbol not in exchange.targets(title):
                continue
            _require(exchange.targets(title) == {term.symbol})
            page = aegis_context._get(exchange.HOST, exchange.ALERT + key, {})
            info = exchange.components(key, title, page, prior, term.session)
            _require(info is not None)
            symbol, code, principal, additional = info
            results.append(Proof(symbol=symbol, asset=term.asset, session=str(term.session), cusip=code,
                                 principal=decimal_text(principal), additional=decimal_text(additional),
                                 digest=sha256(feed + b"\0" + page).hexdigest()))
        _require(len(results) == 1)
        return results[0]
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError, SyntaxError):
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN") from None


def _rights(term, shares, proof):
    from .aegis_payments import Right

    _require(proof is not None and proof.symbol == term.symbol and proof.asset == term.asset
             and term.cusip == proof.cusip and rc1_evidence.valid_cusip(term.cusip)
             and proof.session == term.session and proof.principal == term.rate)
    if term.distribution:
        _require(proof.additional > 0 and Decimal(term.distribution["rate"]) == proof.additional)
    rights = {}
    for kind, rate in (("merger", proof.principal), ("dividend", proof.additional)):
        if rate:
            raw = term.distribution if kind == "dividend" else None
            source = sha256(f"{term.fingerprint}/{kind}/{proof.digest}".encode()).hexdigest()
            earliest = (term.payable if kind == "merger" else None) or term.session
            action = term.action if kind == "merger" else None
            rights[kind] = Right(kind=kind, session=str(term.session), symbol=term.symbol, asset=term.asset,
                                 shares=decimal_text(shares), rate=decimal_text(rate),
                                 exchange_cusip=term.cusip if kind == "dividend" and not raw else None,
                                 payable=(raw and raw["payable"]) or str(earliest),
                                 action=UUID(raw["action"]) if raw else action or uuid5(term.asset, term.fingerprint + kind),
                                 fingerprint=raw["fingerprint"] if raw else source)
            _require(rights[kind].payable >= term.session)
    return rights


def _match(term, shares, proof, activity, *, account=None, prior=()):
    """Accept only a proven removal and identified postings. Never add a credit to observed cash."""
    try:
        return _posted(term, shares, proof, activity, account, prior)
    except (KeyError, ValueError, ArithmeticError, TypeError):
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN") from None


def _posted(term, shares, proof, activity, account, prior):
    from . import paper_morning

    _require(1 <= len(activity) <= 2 and len({a.identifier for a in activity}) == len(activity))
    items = {}
    for item in activity:
        _require(item.fingerprint == sha256(item.content).hexdigest())
        row = json.loads(item.content)
        code = row["activity_type"]
        _require("account_id" not in row or account is not None and row["account_id"] == str(account))
        _require(row["id"] == item.identifier and row["symbol"] == term.symbol and row["status"] == "executed"
                 and row["date"] == str(term.session) and row["asset_id"] == str(term.asset)
                 and row["currency"] == "USD" and not row.get("order_id") and code not in items)
        if row.get("created_at") is not None:
            stamp = datetime.fromisoformat(row["created_at"])
            _require(stamp.tzinfo and stamp <= paper_morning.utcnow())
        items[code] = row, item.fingerprint
    if term.kind == "split":
        _require(set(items) == {"SPLIT"} and proof is None)
        row, ref = items["SPLIT"]
        qty = _number(row["qty"])
        # Retained notices may predate exact terms. New notices carry the original two rates.
        old, new = term.old_rate or Decimal(1), term.new_rate or term.rate
        with localcontext() as ctx:
            ctx.prec = 64
            _require(_number(row["net_amount"]) == 0 and qty != 0 and (shares + qty) * old == shares * new
                     and row["activity_sub_type"] == ("FSPLIT" if new > old else "RSPLIT")
                     and (row.get("corporate_action_id") is None
                          or term.action and row["corporate_action_id"] == str(term.action))
                     and all(row.get(k) is None or _number(row[k]) == v
                             for k, v in (("old_rate", term.old_rate), ("new_rate", term.new_rate))))
        return ref, None, (), shares + qty, Decimal(0)
    _require(term.kind == "cash" and "MA" in items and set(items) <= {"MA", "DIV"})
    right = _rights(term, shares, proof)
    row, ref = items["MA"]
    _require(row["activity_sub_type"] == "CMA" and _number(row["qty"]) == -shares
             and (row.get("corporate_action_id") is None or row["corporate_action_id"] == str(right["merger"].action)))
    amount = _number(row["net_amount"])
    paid = set()
    second = None
    if amount:
        if amount == right["merger"].gross:
            paid.add("merger")
        else:
            # A single broker line may round once across the combined per-share amount.
            _require("dividend" in right and amount in (
                right["merger"].gross + right["dividend"].gross,
                round(shares * (proof.principal + proof.additional), 2)))
            paid.update(right)
    if "DIV" in items:
        _require("dividend" in right and "dividend" not in paid)
        row, second = items["DIV"]
        _require(row.get("qty") is None or _number(row["qty"]) in (Decimal(0), shares))
        if row.get("corporate_action_id") is not None:
            _require(term.distribution and row["corporate_action_id"] == str(right["dividend"].action))
        else:
            _require(not any(r.kind == "dividend" and r.asset == term.asset and r.payable <= term.session
                             and r.gross == right["dividend"].gross for r in prior))
        _require(_number(row["net_amount"]) == right["dividend"].gross > 0)
        paid.add("dividend")
        amount += right["dividend"].gross
    _require(all(right[k].payable <= term.session for k in paid))
    return ref, second, tuple(sorted(right.keys() - paid)), Decimal(0), amount


def pending(delivery, close, selected, balances, review=None):
    from . import aegis_payments

    original = balances.copy()
    if not delivery.unowned:
        original[delivery.notice.symbol] = delivery.before_shares
    ordinary = aegis_payments._remaining(aegis_payments.earn(close, selected, original),
                                         review.links if review else (), close.reading.next_open)
    return _adjust(delivery, close, ordinary)


def _adjust(delivery, close, ordinary):
    rights = list(ordinary)
    if delivery.unowned:
        _require(close.reading.exposure == close.reading.target == 0
                 and all(r.asset != delivery.notice.asset and r.symbol != delivery.notice.symbol for r in rights))
    elif delivery.notice.kind == "cash":
        active = _rights(delivery.notice, delivery.before_shares, delivery.proof)
        _require(all(r.action != v.action for r in rights for v in active.values()))
        rights.extend(active[k] for k in delivery.outstanding)
    _require(len({r.action for r in rights}) == len(rights))
    return tuple(rights)


def verify_rights(account, close, selected):
    proof = account.max_delivery
    _require(proof is not None and close.notices == (proof.notice,)
             and account.max_rights == pending(proof, close, selected, account.balances, account.cash_review))


def _partition(term, activity):
    event, ordinary = [], []
    _require(len({item.identifier for item in activity}) == len(activity))
    for item in activity:
        row = json.loads(item.content)
        related = row.get("symbol") == term.symbol or row.get("asset_id") == str(term.asset)
        (event if related else ordinary).append(item)
    return tuple(event), tuple(ordinary)


def _dividend_id(term, event, reference):
    """Only a distinct, authenticated, vendor-identified DIV can support a later debit."""
    if reference and term.distribution:
        item, = (item for item in event if item.fingerprint == reference)
        if json.loads(item.content).get("corporate_action_id") == term.distribution["action"]:
            return item.identifier
    return None


def dividend_link(delivery):
    """Reconstruct only a separately posted gross, never a combined cash merger payment."""
    from . import rc1_opening_cash

    notice = delivery.notice
    right = _rights(notice, delivery.before_shares, delivery.proof)["dividend"]
    _require(delivery.dividend_id and right.payable <= notice.session and right.gross > 0)
    return rc1_opening_cash.Link(
        claim=dict(kind="dividend", symbol=notice.symbol, payable=str(right.payable),
                   action=right.action, gross=decimal_text(right.gross)),
        identifier=delivery.dividend_id, reference=delivery.second, code="DIV",
        max_asset=notice.asset, amount=decimal_text(right.gross))


def confirm(account, activity, *, client=None):
    original = before(account)
    proof = account.max_delivery
    event, ordinary = _partition(proof.notice, activity)
    if account.cash_review:
        from . import rc1_opening_cash
        reserved = {v.identifier for v in (*account.cash_review.links, *account.cash_review.fees)}
        _require(reserved.isdisjoint(v.identifier for v in event))
        rc1_opening_cash.confirm(original, ordinary, client=client)
    else:
        _require(not ordinary)
    if proof.unowned:
        _require(not event)
        return original
    with localcontext() as ctx:
        ctx.prec = 64
        ref, second, due, held, amount = _match(proof.notice, proof.before_shares, proof.proof, event,
                                              account=account.account)
        _require((ref, second, due) == (proof.reference, proof.second, proof.outstanding)
                 and (not proof.dividend_id or proof.dividend_id == _dividend_id(proof.notice, event, second))
                 and account.cash == original.cash + amount
                 and account.balances.get(proof.notice.symbol, Decimal(0)) == held)
        if proof.notice.kind == "cash":
            rights = _rights(proof.notice, proof.before_shares, proof.proof)
            _require(all((right in account.max_rights) == (kind in due) for kind, right in rights.items()))
    return original


def prove(db, client, current, close, selected, key, *, carry=None):
    from . import aegis_payments, rc1_resolution, v3_broker
    from .v3_allocation import BILL
    from dataclasses import replace

    _require(len(close.notices) == 1 and current.session == close.reading.next_open)
    term, = close.notices
    cash, held = rc1_resolution.closing(db, selected, key)
    prior_assets = selected.saved["proposal"]["account"]["assets"]
    _require(term.kind != "hold" and term.session == current.session and term.symbol != BILL)
    event, other = _partition(term, current.activity)
    if term.symbol not in held:
        _require(not event and close.reading.exposure == close.reading.target == 0
                 and held.keys() <= {BILL} and all(p.symbol == BILL for p in current.positions)
                 and all(prior_assets[s] != str(term.asset) for s in held)
                 and all(p.asset_id != term.asset for p in current.positions)
                 and all(r.asset != term.asset and r.symbol != term.symbol for r in aegis_payments.outstanding(selected)))
        proof = Delivery(notice=term, before_cash=str(current.cash), unowned=True)
    else:
        _require(prior_assets.get(term.symbol) == str(term.asset))
        evidence = corroborate(term) if term.kind == "cash" else None
        with localcontext() as ctx:
            ctx.prec = 64
            ref, second, outstanding, _, amount = _match(term, held[term.symbol], evidence, event,
                                                         account=current.account, prior=aegis_payments.outstanding(selected))
            _require(current.cash >= amount)
            proof = Delivery(notice=term, before_cash=str(current.cash - amount), before_shares=str(held[term.symbol]),
                             reference=ref, second=second, dividend_id=_dividend_id(term, event, second),
                             outstanding=outstanding, proof=evidence)
    # Reconcile the rest of the statement once using the actual pre-delivery
    # position inventory. Never allow these receipts to certify a delivery.
    original = replace(current, cash=proof.before_cash, positions=tuple(
        v3_broker.Position(symbol=s, asset_id=UUID(prior_assets[s]), qty=str(q), side="long")
        for s, q in held.items()), activity=other)
    extra = {}
    aegis_payments.collect(db, client, original, close, selected, key, extra, _closing=(cash, held))
    _require(cash == (extra["cash_review"].previous_cash if extra.get("cash_review") else proof.before_cash))
    _require(not extra.get("fractional_history") and (carry is not None or not extra.get("cash_review")))
    if carry is not None:
        carry["max_rights"] = _adjust(proof, close, extra["max_rights"])
        if extra.get("cash_review"):
            carry["cash_review"] = extra["cash_review"]
    return proof
