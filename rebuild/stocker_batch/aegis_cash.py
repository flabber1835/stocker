"""Reviewed exchange evidence for completed pre-open, helper-only, all-cash mergers."""

from dataclasses import asdict, dataclass
from decimal import Decimal

from . import rc1_actions, v3_actions
from .aegis_books import MAIN, require


@dataclass(frozen=True)
class Review:
    session: str
    previous: str
    receipt: str
    observation: str
    listing: str
    symbol: str
    exchange: str
    issuer: str
    composite: str
    share_class: str
    cusip: str
    usd_per_share: str
    reference: str


# Data only. Source links and the economic timing convention are in aegis-max-daily.md.
REVIEWED = (
    Review("2026-12-28", "2026-12-24",
           "78c8a99a8c84da2b6621eeef5dab0c4a0ab8d10a44509ff44cbc53e6e8dcf21d",
           "8ed154597ea35785fc6a1e1c6b88669afce08a7e8b454219469854cf30f4e988",
           "417af9bf-c09c-4b76-9121-514390ac7d5e", "VRNS", "NASDAQ", "SEC_CIK:1361113",
           "BBG001Y04TN6", "BBG001Y04TP4", "922280102", "49.75", "Nasdaq ECA2026-985 closed"),
)


def evidence(day, receipt, observation):
    rows = [r for r in REVIEWED if r.receipt == receipt or r.observation == observation]
    require(all((r.session, r.receipt, r.observation) == (str(day), receipt, observation) for r in rows))
    return {"cash_reviews": [asdict(r) for r in rows]} if rows else {}


def resolve(snapshot, obs, previous, eligible, actions):
    deals = {}
    for review in REVIEWED:
        if review.session != str(obs.receipt.session):
            continue
        key = review.listing
        pin = getattr(obs, "receipt_sha256", None)
        digest = getattr(obs, "digest", None)
        if key not in snapshot["assets"] and pin != review.receipt and digest != review.observation:
            continue
        require(pin == review.receipt and digest == review.observation and snapshot["session"] == review.previous
                and key in snapshot["assets"] and key in eligible)
        old, entry = snapshot["assets"][key], eligible[key]
        sid = old["sid"]
        require(sid not in deals and sid not in snapshot["prices"] and old["issuer"] == review.issuer
                and old["ticker"] == entry.asset.ticker == review.symbol and entry.asset.exchange == review.exchange
                and old["figi"] == [review.composite, review.share_class]
                and old.get("cusip") in (None, review.cusip) and old["raw"] and old["raw"] > 0
                and entry.decision.status == "eligible" and entry.decision.kind == "Common Stock")
        quote = obs.prices.equities[review.symbol]
        require(quote.bars == (None,) and quote.raw_open is None and quote.signal_open is None
                and not actions.get(review.symbol))
        for window in (previous, obs.actions):
            require(not any(rc1_actions.overlaps(kind, row, {review.symbol}, {review.cusip})
                            for kind, rows in window.groups.items() for row in rows))
        held = set()
        for name, portfolio in snapshot["books"].items():
            book = portfolio.book
            require(not any(x.security_id == sid for x in (*book.entries, *book.claims)))
            for lot in book.holdings:
                if lot.security_id == sid:
                    require(lot.issuer_id == review.issuer)
                    held.add(name)
        require(held and MAIN not in held)
        deals[sid] = v3_actions.CashDeal(security_id=sid, cash_per_share=Decimal(review.usd_per_share))
    return deals
