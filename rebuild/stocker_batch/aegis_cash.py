"""Replay the released, observation-bound cash evidence from the historical journal."""

from dataclasses import asdict, dataclass
from decimal import Decimal
import json
from pathlib import Path

from . import rc1_actions, v3_actions
from .aegis_books import MAIN, require
from .json_fields import unique_keys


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


def _history():
    raw = Path(__file__).with_name("aegis_history.json").read_bytes()
    rows = json.loads(raw, object_pairs_hook=unique_keys)["cash_reviews"]
    return tuple(Review(**row) for row in rows)


REVIEWED = _history()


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
