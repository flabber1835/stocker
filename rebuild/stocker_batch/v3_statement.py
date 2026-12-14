"""Reconcile isolated PAPER cash evidence. Never issue a simulated posting."""

import json
from datetime import date
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID

from .alpaca_paper import FiniteDecimal, PaperReadBlocked
from .planning import Contract, Session, ShadowCash, adjacent_sessions, closing_calendar
from .ranking import Name
from .v3_broker import Snapshot, compare
from .v3_feed import Listing


class Entitlement(Contract):
    account: UUID
    action: UUID
    symbol: Name
    payable: Session
    kind: Literal["dividend", "merger"]
    gross: ShadowCash


class Link(Contract):
    claim: Entitlement
    identifier: Name
    reference: Name
    code: Literal["DIV", "MA", "DIVFT", "DIVNRA"]
    amount: FiniteDecimal
    reverses: Name | None = None


class Statement(Contract):
    account: UUID
    session: Session
    cash: ShadowCash
    outstanding: tuple[Link, ...] = ()
    seen: frozenset[Name] = frozenset()
    claims: tuple[Entitlement, ...] = ()


def _require(valid):
    if not valid:
        raise PaperReadBlocked("RC1_STATEMENT_UNRESOLVED")


def _component(link):
    return link.claim.action, link.code in ("DIVFT", "DIVNRA")


def reconcile(prior: Statement, observed: Snapshot, links: tuple[Link, ...],
              holdings: dict[str, Decimal], listings: dict[str, Listing]) -> Statement:
    """Return a new closing state, leaving the prior statement untouched."""
    session = observed.session
    previous, _ = adjacent_sessions(closing_calendar(session), session)
    _require(prior.session == previous and prior.account.int and prior.account == observed.account
             and observed.cash.is_finite() and observed.cash >= 0)
    active = {_component(link): link for link in prior.outstanding}
    claims = {c.action: c for c in prior.claims}
    _require(len(active) == len(prior.outstanding) and len(claims) == len(prior.claims))
    _require(all(v.identifier in prior.seen and claims.get(v.claim.action) == v.claim for v in active.values()))
    records = {a.identifier: a for a in observed.activity}
    reviewed = {}
    with localcontext() as ctx:
        ctx.prec = 64
        cash = prior.cash
        # Process reversals of previous sessions before replacement components.
        for link in sorted(links, key=lambda v: (v.reverses is None, v.identifier)):
            claim = link.claim
            identifier = link.identifier
            _require(identifier in records and identifier not in prior.seen and identifier not in reviewed
                     and identifier.strip() and link.reference.strip() and claim.action.int
                     and claim.account == prior.account and session >= claim.payable and claim.gross > 0
                     and claims.setdefault(claim.action, claim) == claim)
            activity = records[identifier]
            row = json.loads(activity.content)
            _require(row.get("status") == "executed" and row.get("currency") == "USD"
                     and row.get("symbol") == claim.symbol and row.get("activity_type") == link.code
                     and row.get("id") == identifier and row.get("date") == str(session)
                     and isinstance(row.get("net_amount"), str))
            try:
                recorded = Decimal(row["net_amount"])
            except ArithmeticError:
                raise PaperReadBlocked("RC1_STATEMENT_UNRESOLVED") from None
            _require(recorded.is_finite() and recorded == link.amount)
            key = _component(link)
            if link.reverses is not None:
                original = active.pop(key, None)
                _require(original and original.identifier == link.reverses and link.code == original.code
                         and link.amount == -original.amount)
            else:
                _require(key not in active)
                if key[1]:
                    _require(claim.kind == "dividend" and -claim.gross <= recorded < 0)
                else:
                    _require(recorded == claim.gross
                             and link.code == ("DIV" if claim.kind == "dividend" else "MA"))
                active[key] = link
            reviewed[identifier] = activity.fingerprint
            cash += recorded
    _require(all((sid, False) in active for sid, tax in active if tax))
    compare(observed, prior.account, session, cash, holdings, listings, reviewed)
    return Statement(account=prior.account, session=str(session), cash=str(cash), claims=tuple(claims.values()),
                     seen=prior.seen.union(reviewed), outstanding=tuple(active.values()))
