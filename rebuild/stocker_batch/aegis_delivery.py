"""An isolated, no-order Max opening can recognize a fully posted corporate action."""

from decimal import Decimal, localcontext
from hashlib import sha256
import json
import re
from typing import Literal
from uuid import UUID

from pydantic import Field

from . import rc1_actions, rc1_evidence, rc1_history
from .alpaca_paper import PaperReadBlocked
from .planning import Contract, Positive, Session, ShadowCash, decimal_text


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_DELIVERY_UNPROVEN")


class Notice(Contract):
    session: Session
    symbol: str
    asset: UUID
    kind: Literal["cash", "split", "hold"]
    rate: Positive
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")


class Delivery(Contract):
    notice: Notice
    before_cash: ShadowCash
    before_shares: Positive
    reference: str = Field(pattern="^[0-9a-f]{64}$")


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
                kind, rate = "hold", Decimal(1)
                if sid != BILL and rc1_evidence.valid_cusip(code):
                    if (family == "cash_mergers" and row.get("acquiree_symbol") == symbol
                            and row.get("acquiree_cusip") == code and row.get("effective_date") == when
                            and row.get("payable_date") in (None, when)):
                        aegis_actions.merger(opening, family, row)
                        kind, rate = "cash", row["rate"]
                    if (family in ("forward_splits", "reverse_splits") and row.get("symbol") == symbol
                            and row.get("ex_date") == when and row.get("old_cusip", row.get("cusip")) == code
                            and row.get("new_cusip", code) == code and not rc1_actions.extra_split_party(row)
                            and not rc1_history.split_identity_conflict(row)):
                        _require(row.keys() <= {"id", "symbol", "ex_date", "old_cusip", "cusip", "new_cusip",
                                                "payable_date", "process_date", "record_date", "old_rate", "new_rate",
                                                "due_bill_redemption_date"})
                        aegis_actions.split(opening, family, row)
                        ratio = rc1_history.split_ratio(row)
                        if ratio and ratio != 1 and (ratio < 1) == (family == "reverse_splits"):
                            kind, rate = "split", ratio
                result.append(Notice(session=when, symbol=symbol, asset=mark.asset_id, kind=kind,
                                     rate=decimal_text(rate), fingerprint=rc1_actions.fingerprint(family, row)))
    return tuple(sorted(result, key=lambda v: (v.symbol, v.fingerprint)))


def _number(value):
    _require(isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?", value))
    return Decimal(value)


def before(account):
    """Restore the previous day solely for prior receipt verification and the quiet-plan proof."""
    proof = account.max_delivery
    term = proof.notice
    _require(term.session == account.session and account.assets.get(term.symbol) == term.asset
             and term.asset.int and not account.cash_review and not account.fractional_history
             and not account.migration and not account.reduce_only and not account.recover_from)
    balances = {**account.balances, term.symbol: proof.before_shares}
    return account.model_copy(update=dict(balances=balances, cash=proof.before_cash, max_delivery=None))


def confirm(account, activity):
    original = before(account)
    proof = account.max_delivery
    terms = proof.notice
    _require(len(activity) == 1)
    item, = activity
    _require(proof.reference == item.fingerprint == sha256(item.content).hexdigest())
    row = json.loads(item.content)
    _require(row["id"] == item.identifier and row["symbol"] == terms.symbol and row["status"] == "executed"
             and row["date"] == str(terms.session) and row["asset_id"] == str(terms.asset)
             and row["currency"] == "USD" and not row.get("order_id"))
    old = proof.before_shares
    qty, amount = _number(row["qty"]), _number(row["net_amount"])
    with localcontext() as ctx:
        ctx.prec = 64
        _require(account.cash == original.cash + amount)
        held = account.balances.get(terms.symbol, Decimal(0))
        _require(old + qty == held)
        if terms.kind == "cash":
            _require(row["activity_type"] == "MA" and row["activity_sub_type"] == "CMA" and held == 0
                     and amount == round(old * terms.rate, 2) and amount > 0)
        else:
            _require(terms.kind == "split" and row["activity_type"] == "SPLIT" and amount == 0 and qty != 0
                     and row["activity_sub_type"] == ("FSPLIT" if terms.rate > 1 else "RSPLIT")
                     and old * terms.rate == held)
    return original


def prove(db, client, current, close, selected, key):
    from . import rc1_auto_open, rc1_resolution, v3_broker
    from dataclasses import replace

    _require(len(close.notices) == 1 and len(current.activity) == 1 and current.session == close.reading.next_open)
    term, = close.notices
    cash, held = rc1_resolution.closing(db, selected, key)
    prior_assets = selected.saved["proposal"]["account"]["assets"]
    _require(term.kind != "hold" and term.symbol in held and prior_assets[term.symbol] == str(term.asset))
    proof = Delivery(notice=term, before_cash=str(cash), before_shares=str(held[term.symbol]),
                     reference=current.activity[0].fingerprint)
    original = replace(current, cash=cash, positions=tuple(
        v3_broker.Position(symbol=s, asset_id=UUID(prior_assets[s]), qty=str(q), side="long")
        for s, q in held.items()), activity=())
    carry = {}
    rc1_auto_open.reconcile_previous(db, client, original, close.reading.session, selected, key, carry)
    _require(not carry)
    return proof
