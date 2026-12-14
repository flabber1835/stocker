"""Final signal prices for unheld leaders exchanged into a new listing."""

from collections import defaultdict
from decimal import Decimal
from uuid import UUID

from .alpaca_paper import parse_nonzero_uuid
from .planning import Contract, PlanningRefused
from .v3_feed import Listing


class Exchange(Contract):
    reference: str
    provider_id: UUID
    source: Listing
    successor: Listing


def _invalid():
    return PlanningRefused("RC1_LEADER_EXCHANGE_UNRESOLVED", "Check the retiring leaders and delivered stock")


def _index(groups, day):
    by_source = defaultdict(list)
    for kind, rows in groups.items():
        for row in rows:
            if (row.get("ex_date") or row.get("effective_date") or row.get("process_date")) != day:
                continue
            for key in ("symbol", "acquiree_symbol", "old_symbol", "source_symbol"):
                if row.get(key):
                    by_source[row[key]].append((kind, row))
    return by_source


def _terms(review, candidates):
    source, target = review.source, review.successor
    if len(candidates) != 1:
        raise _invalid()
    kind, row = candidates[0]
    rate = row.get("acquiree_rate")
    if (kind != "stock_mergers" or row.get("effective_date") != str(target.session)
            or parse_nonzero_uuid(row.get("id")) != review.provider_id
            or row.get("acquiree_symbol") != source.ticker or row.get("acquirer_symbol") != target.ticker
            or row.get("acquiree_cusip") != source.cusip or row.get("acquirer_cusip") != target.cusip
            or source.cusip == target.cusip or row.get("cash_rate") is not None
            or not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
            or not isinstance(row.get("acquirer_rate"), Decimal) or row["acquirer_rate"] != rate):
        raise _invalid()


def terminal_marks(plan, previous, catalog, prices, groups, reviews):
    leaders = plan["measurement_state"]["prices"]
    prior = {str(row.permanent_id or k): row for k, row in previous.items()}
    needed = {sid for sid in leaders.keys() - plan["action_tickers"].keys()
              if prior[sid].asset.asset_id not in catalog.entries}
    if len(reviews) != len(needed) or len({r.source.cusip for r in reviews}) != len(reviews):
        raise _invalid()
    if not reviews:
        return {}
    actions = _index(groups, str(catalog.session))
    retiring = {r.source.ticker for r in reviews}
    symbols = {item.asset.ticker: key for key, item in catalog.entries.items()}
    if len(symbols) != len(catalog.entries):
        raise _invalid()
    marks, targets = {}, {}
    for review in reviews:
        source, target = review.source, review.successor
        row = previous.get(source.asset_id)
        sid = str(row.permanent_id or source.asset_id) if row else None
        item = catalog.entries.get(target.asset_id)
        if (sid not in needed or not review.reference.strip() or not target.asset_id.int
                or source.ticker != row.asset.ticker or source.issuer_id != "SID:" + sid
                or str(source.session) != plan["close_session"] or target.session != catalog.session
                or target.asset_id in previous or target.issuer_id != "SID:" + str(target.asset_id)
                or not item or item.asset.ticker != target.ticker or item.decision.status != "eligible"
                or symbols.get(source.ticker, target.asset_id) != target.asset_id
                or (target.ticker not in retiring and actions.get(target.ticker))
                or targets.setdefault(target.asset_id, target) != target):
            raise _invalid()
        needed.remove(sid)
        _terms(review, actions[source.ticker])
        before = row.bars[-1]
        quote = prices.equities.get(target.ticker)
        after = quote.bars[-1] if quote and quote.bars else None
        if (not before or before.session != source.session or before.signal_close != leaders[sid]
                or not after or after.session != target.session or not after.volume):
            raise _invalid()
        marks[sid] = float(after.raw_close * Decimal(str(before.signal_close)) / before.raw_close)
    return marks
