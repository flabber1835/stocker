"""Model effective-session actions and separate spendable cash from claims."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .planning import Contract
from .ranking import Name
from .v3_entries import Amount, Count, Holding


class Split(Contract):
    kind: Literal["split"] = "split"
    security_id: Name
    ratio: Amount


class Dividend(Contract):
    kind: Literal["dividend"] = "dividend"
    security_id: Name
    source: Name
    per_share: Amount


class CashDeal(Contract):
    kind: Literal["cash"] = "cash"
    security_id: Name
    cash_per_share: Amount
    delay: Count = 0


Action = Annotated[Split | Dividend | CashDeal, Field(discriminator="kind")]


class Claim(Contract):
    security_id: Name
    amount: Amount
    # Dividends settle next open. Deal proceeds settle at a decision close.
    kind: Literal["dividend", "deal"]
    remaining: Annotated[Count, Field(ge=1)]
    source: Name | None = None

    @model_validator(mode="after")
    def check_payment(self):
        if self.kind == "dividend":
            if self.source is None or self.remaining != 1:
                raise ValueError("dividends require a source and next-open payment")
        elif self.source is not None:
            raise ValueError("a deal has one aggregate claim per security")
        return self


@dataclass(frozen=True)
class Settlement:
    holdings: tuple[Holding, ...]
    claims: tuple[Claim, ...]
    open_credit: Decimal
    close_credit: Decimal
    released: tuple[tuple[int, str], ...]
    terminal: tuple[str, ...]


def settle(holdings: tuple[Holding, ...], claims: tuple[Claim, ...],
           events: tuple[Action, ...]) -> Settlement:
    """Apply one session to a prior close, before any opening purchases or sales."""
    with localcontext() as ctx:
        ctx.prec = 64
        due_open = due_close = Decimal(0)
        outstanding = []
        if len({(c.kind, c.security_id, c.source) for c in claims}) != len(claims):
            raise ValueError("duplicate carried claim")
        for claim in claims:
            if claim.remaining > 1:
                outstanding.append(claim.model_copy(update={"remaining": claim.remaining - 1}))
            elif claim.kind == "dividend":
                due_open += claim.amount
            else:
                due_close += claim.amount

        splits = {}
        dividends = {}
        deals = {}
        seen = set()
        for event in events:
            sid = event.security_id
            key = (sid, event.kind, event.source if isinstance(event, Dividend) else "")
            if key in seen:
                raise ValueError("duplicate corporate action")
            seen.add(key)
            if isinstance(event, Split):
                splits[sid] = event.ratio
            elif isinstance(event, Dividend):
                dividends.setdefault(sid, []).append(event)
            else:
                deals[sid] = event

        if any(c.kind == "deal" and c.security_id in deals for c in claims):
            raise ValueError("duplicate outstanding deal")
        survivors = []
        released = []
        quantities = {}
        for lot in holdings:
            sid = lot.security_id
            if sid in splits:
                lot = lot.model_copy(update={"shares": lot.shares * splits[sid]})
            quantities[sid] = quantities.get(sid, 0) + lot.shares
            if sid in deals:
                released.append((lot.slot, sid))
            else:
                survivors.append(lot)

        for sid, shares in sorted(quantities.items()):
            for dividend in sorted(dividends.get(sid, ()), key=lambda d: d.source):
                outstanding.append(Claim(kind="dividend", security_id=sid, remaining=1,
                                         source=dividend.source, amount=shares * dividend.per_share))
            deal = deals.get(sid)
            if deal is None:
                continue
            amount = shares * deal.cash_per_share
            if deal.delay:
                outstanding.append(Claim(kind="deal", security_id=sid, remaining=deal.delay,
                                         amount=amount))
            else:
                due_close += amount
        return Settlement(tuple(survivors), tuple(outstanding), due_open, due_close,
                          tuple(released), tuple(sorted(deals)))
