"""Prove which records can affect one continuing buyer's price. Never infer a party."""

from dataclasses import dataclass
from decimal import Decimal

from . import rc1_action_index, rc1_evidence
from .paper_orders import valid_paper_symbol


@dataclass(frozen=True)
class Evidence:
    other_cash: tuple[str, ...]
    removal: str | None


def _identified(party):
    return party.symbol and valid_paper_symbol(party.symbol) and rc1_evidence.valid_cusip(party.cusip)


def _cash_only(event, row):
    rate = row.get("rate")
    return (row.keys() <= {"id", "acquiree_symbol", "acquiree_cusip", "effective_date", "process_date",
                           "payable_date", "rate", "currency"}
            and event.session and event.payable_date and event.payable_date >= event.session
            and row.get("currency") in (None, "USD")
            and isinstance(rate, Decimal) and rate.is_finite() and rate > 0)


class Scope:
    """Use only with the full capture and its original participant index."""

    def __init__(self, groups):
        self.index = rc1_action_index.build(groups)
        self.removals = {r["id"]: r for r in groups.get("worthless_removals", ())}
        cash = {r["id"]: r for r in groups["cash_mergers"]}
        self.blocked = set()
        self.unnamed = []
        for event in self.index.events:
            if event.kind == "cash_mergers":
                if all(_identified(p) for p in event.participants):
                    if len(event.participants) == 2:
                        continue
                    if _cash_only(event, cash.get(str(event.identifier), {})):
                        self.unnamed.append(event)
                        continue
            elif not event.incomplete:
                continue
            self.blocked.add(event.session)

    def check(self, event, previous) -> Evidence | None:
        """An absent buyer can pay cash, but cannot convert existing buyer shares."""
        day = event.session
        if (not day or previous >= day or event.kind != "cash_mergers" or len(event.participants) != 2
                or any(d is None or previous <= d <= day for d in self.blocked)):
            return None
        target, buyer = event.participants
        target_hints, acquired = self.index.connections(target.symbol, target.cusip)
        buyer_hints, continuing = self.index.connections(buyer.symbol, buyer.cusip)
        if target_hints & buyer_hints or event not in acquired or event not in continuing:
            return None

        def relevant(record):
            return record.session is None or previous <= record.session <= day

        seen = target_hints | buyer_hints
        other = []
        for deal in self.unnamed:
            if previous <= deal.session <= day:
                party, = deal.participants
                hints, records = self.index.connections(party.symbol, party.cusip)
                if seen & hints or any(r != deal and relevant(r) for r in records):
                    return None
                seen |= hints
                other.append(deal.fingerprint)

        def overlaps(record):
            return record != event and relevant(record)

        if any(map(overlaps, continuing)):
            return None
        removal = None
        for record in filter(overlaps, acquired):
            if (len(acquired) != 2 or record.kind != "worthless_removals" or record.session is not None
                    or not event.payable_date or event.payable_date < day or record.process_date <= day
                    or self.removals.get(str(record.identifier)) != dict(
                        id=str(record.identifier), symbol=target.symbol, cusip=target.cusip,
                        process_date=str(record.process_date))):
                return None
            removal = record.fingerprint
        return Evidence(tuple(sorted(other)), removal)
