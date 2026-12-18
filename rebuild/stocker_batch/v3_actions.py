"""Model effective-session actions and separate spendable cash from claims."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .planning import Contract
from .ranking import Name
from .v3_distributions import Conversion, Spin, convert, liquidate_children
from .v3_entries import Amount, Count, Holding, Quote
from .v3_pending import Notice, Release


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


class TerminalNotice(Contract):
    """Block admission for this session without settling an existing holding."""
    kind: Literal["notice"] = "notice"
    security_id: Name


Action = Annotated[Split | Dividend | CashDeal | Spin | Conversion | TerminalNotice | Notice | Release,
                   Field(discriminator="kind")]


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
           events: tuple[Action, ...], quotes: dict[str, Quote] | None = None) -> Settlement:
    """Apply one session to a prior close, before any opening purchases or sales."""
    if not events and not claims:
        return Settlement(holdings, (), Decimal(0), Decimal(0), (), ())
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
        children = {}
        seen = set()
        for event in events:
            if isinstance(event, (Notice, Release)):
                raise ValueError("pending dividend events require the dated shadow book")
            sid = event.security_id
            detail = event.source if isinstance(event, Dividend) else ""
            if isinstance(event, Spin):
                detail = event.child
            key = (sid, event.kind, detail)
            if key in seen:
                raise ValueError("duplicate corporate action")
            seen.add(key)
            if isinstance(event, Split):
                splits[sid] = event.ratio
            elif isinstance(event, Dividend):
                dividends.setdefault(sid, []).append(event)
            elif isinstance(event, Spin):
                if event.child == sid:
                    raise ValueError("parent cannot be its own child")
                children.setdefault(sid, []).append(event)
            elif sid in deals:
                raise ValueError("conflicting terminal terms")
            else:
                deals[sid] = event

        if any(isinstance(d, Conversion) and d.delivered in deals for d in deals.values()):
            raise ValueError("cannot deliver a terminating security")
        if children.keys() & (splits.keys() | deals.keys()):
            raise ValueError("ambiguous same-day parent transformations")

        if any(c.kind == "deal" and c.security_id in deals for c in claims):
            raise ValueError("duplicate outstanding deal")
        survivors = []
        released = []
        groups = {}
        for lot in sorted(holdings, key=lambda h: h.slot):
            sid = lot.security_id
            if sid in splits:
                lot = lot.model_copy(update={"shares": lot.shares * splits[sid]})
            groups.setdefault(sid, []).append(lot)

        for sid, lots in groups.items():
            if sid in dividends:
                shares = sum(lot.shares for lot in lots)
                for dividend in sorted(dividends[sid], key=lambda d: d.source):
                    outstanding.append(Claim(kind="dividend", security_id=sid, remaining=1,
                                             source=dividend.source, amount=shares * dividend.per_share))
            deal = deals.get(sid)
            if sid in children:
                lots, proceeds = liquidate_children(lots, children[sid], quotes or {})
                due_open += proceeds
            if deal is None or isinstance(deal, TerminalNotice):
                survivors.extend(lots)
                continue
            if isinstance(deal, Conversion):
                delivered, amount = convert(lots, deal, quotes or {})
                survivors.extend(delivered)
            else:
                delivered, amount = [], sum(h.shares for h in lots) * deal.cash_per_share
            if not delivered:
                released.extend((lot.slot, sid) for lot in lots)
            if isinstance(deal, Conversion) and deal.credit == "open":
                due_open += amount
            elif amount and deal.delay:
                outstanding.append(Claim(kind="deal", security_id=sid, remaining=deal.delay,
                                         amount=amount))
            else:
                due_close += amount
        survivors.sort(key=lambda lot: lot.slot)
        return Settlement(tuple(survivors), tuple(outstanding), due_open, due_close,
                          tuple(sorted(released)), tuple(sorted(deals)))
