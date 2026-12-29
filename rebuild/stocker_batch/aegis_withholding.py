"""Bind later Aegis Max withholding to an already verified gross dividend."""

from decimal import Decimal

from . import rc1_opening_cash as cash
from .alpaca_paper import PaperReadBlocked


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_PAYMENT_UNPROVEN")


def earlier(db, account, opening):
    sources = []
    # Scope is the isolated PAPER account and the prefix before this approval.
    # Only the Max journal can supply the asset and the actual posting day.
    for _ in cash.history(db, account, opening, max_rows=sources):
        pass
    return sources


def _receipt(day, source):
    return cash.GrossReceipt(identifier=source.identifier, reference=source.reference, posted=str(day))


def _gross(found):
    _require(len(found) == 1)
    posted, source = found[0]
    _require(source.code == "DIV" and source.max_asset and source.claim.kind == "dividend"
             and source.amount == source.claim.gross > 0 and source.claim.payable <= posted)
    return posted, source


def match(rows, day, opening, item, row, amount):
    """An unidentified debit cannot consume a newer gross while an earlier one is plausible."""
    action = row.get("corporate_action_id")
    if action is None:
        taxed = {v.claim.action for _, v in rows if v.code in ("DIVFT", "DIVNRA")}
        _require(not any(v.code == "DIV" and v.claim.action not in taxed and d <= day
                         and v.claim.symbol == row["symbol"] and -v.amount <= amount < 0
                         and row.get("asset_id") in (None, str(v.max_asset)) for d, v in rows))
        return None
    matches = [(d, v) for d, v in rows if str(v.max_provider or v.claim.action) == action]
    if not matches:
        return None
    posted, gross = _gross(matches)
    _require(posted <= day and item.identifier != gross.identifier and row.get("asset_id") == str(gross.max_asset)
             and row["symbol"] == gross.claim.symbol and -gross.amount <= amount < 0
             and (row.get("qty") is None or isinstance(row["qty"], str) and Decimal(row["qty"]) == 0))
    return cash.Link(claim=gross.claim, identifier=item.identifier, reference=item.fingerprint,
                     code=row["activity_type"], amount=row["net_amount"], max_asset=gross.max_asset,
                     max_gross=_receipt(posted, gross), max_provider=gross.max_provider,
                     posted=str(day) if day != opening else None)


def verify(tax, previous, history, current, opening):
    """The only historical component that may already exist is the exact gross."""
    prior = [v for v in history if v.claim.action == tax.claim.action]
    combined = previous + [(v.posted or opening, v) for v in current if v is not tax]
    day, source = _gross([(d, v) for d, v in combined if v.claim.action == tax.claim.action])
    _require(tax.max_gross == _receipt(day, source) and day <= (tax.posted or opening)
             and tax.max_asset == source.max_asset and tax.max_provider == source.max_provider
             and tax.claim == source.claim
             and -source.amount <= tax.amount < 0)
    if source in current:
        # Same-date separation requires a distinct earlier verified opening.
        _require(not prior and day < (tax.posted or opening))
    else:
        _require(len(prior) == 1 and prior[0].identifier == source.identifier and prior[0].code == "DIV"
                 and prior[0].reference == source.reference)
