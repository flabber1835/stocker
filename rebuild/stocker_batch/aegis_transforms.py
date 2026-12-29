"""Resolve effective structural events once across the main and all helper books."""

from collections import defaultdict

from . import aegis_actions as terms, rc1_actions, rc1_evidence, v3_actions
from .aegis_books import require


def bind(assets, cusips):
    for key, code in (cusips or {}).items():
        if key not in assets:
            continue
        require(rc1_evidence.valid_cusip(code) and assets[key].get("cusip") in (None, code))
        if not assets[key].get("cusip"):
            assets[key] = dict(assets[key], cusip=code)


def missing(quote):
    return quote is None or (quote.bars == (None,) and quote.raw_open is None and quote.signal_open is None)


def _prior(snapshot, key, asset):
    require(key in snapshot["assets"] and all(asset["figi"]) and not asset["issuer"].startswith("UNRESOLVED:")
            and asset["raw"] and asset["raw"] > 0 and asset["scale"] > 0)


def _terminal(snapshot, key, asset, quote, completed, event):
    _prior(snapshot, key, asset)
    require(missing(quote))
    if completed is not None:
        code, amount = completed
        require(rc1_evidence.valid_cusip(code) and asset.get("cusip") == code)
        terms._positive(amount)
        if event is None:
            event = v3_actions.CashDeal(security_id=asset["sid"], cash_per_share=amount)
        require(isinstance(event, v3_actions.CashDeal) and event.cash_per_share == amount)
    require(event is not None)
    return event


def _unique(source, day, previous, current):
    """A second scheduled deal on our disappearing target can change terms or payment timing."""
    for capture in (previous, current):
        for kind in rc1_actions.MERGERS | {"reorganizations"}:
            for row in capture.groups.get(kind, ()):
                if (row.get("effective_date") or row["process_date"]) > str(day):
                    require(not rc1_actions.overlaps(kind, row, {source["ticker"]}, {source["cusip"]}))


def resolve(snapshot, obs, previous, assets, eligible, required, owned, actions, completed):
    """A continuing leader uses its own actual signal close, including across a spin-off."""
    day = obs.receipt.session
    prices = obs.prices.equities
    by_symbol = defaultdict(list)
    for key, item in assets.items():
        by_symbol[item["ticker"]].append(key)
    events, consumed = {}, set()

    def listing(symbol):
        require(len(by_symbol[symbol]) == 1)
        key, = by_symbol[symbol]
        return key, assets[key]

    def recipient(symbol, item):
        key, target = listing(symbol)
        require(key in eligible and actions.get(symbol) == [item] and symbol not in completed
                and symbol in prices and not missing(prices[symbol]))
        consumed.add(symbol)
        required.add(target["sid"])
        return target, prices[symbol].raw_open

    # Keep the price requirement for a delivered asset independent of iteration order.
    relevant = {x["ticker"] for x in assets.values() if x["sid"] in required}
    vanished = {x["ticker"] for key, x in snapshot["assets"].items()
                if key in eligible and missing(prices.get(x["ticker"])) and x.get("cusip")
                and x["raw"] and x["raw"] >= 1 and x["dollars"][-1] >= 5e6 and sum(x["dollars"]) >= 4e8}
    tracked = {x["ticker"] for x in snapshot["assets"].values()}
    notified = completed.keys() & tracked
    for symbol in sorted(notified | ((relevant | vanished) & actions.keys())):
        rows = actions.get(symbol, ())
        if symbol not in completed and not any(k in rc1_actions.MERGERS or k == "spin_offs" for k, _ in rows):
            continue
        key, source = listing(symbol)
        sid = source["sid"]
        quote = prices.get(symbol)
        require(len(rows) <= 1 and sid not in events)
        external = completed.get(symbol)
        if external is not None and symbol not in relevant and source.get("cusip") != external[0]:
            continue
        if not rows:
            events[sid] = (_terminal(snapshot, key, source, quote, external, None),)
            _unique(source, day, previous, obs.actions)
            continue
        item, = rows
        kind, row = item
        consumed.add(symbol)
        if kind in rc1_actions.MERGERS and row.get("acquiree_symbol") == symbol:
            target = (None, None) if kind == "cash_mergers" else recipient(row.get("acquirer_symbol"), item)
            event = terms.deal(source, day, kind, row, *target, corroborated=external is not None)
            events[sid] = (_terminal(snapshot, key, source, quote, external, event),)
            _unique(source, day, previous, obs.actions)
            continue
        require(external is None and key in eligible and not missing(quote))
        _prior(snapshot, key, source)
        if kind in rc1_actions.MERGERS:
            # Buying another company does not convert the buyer's own existing shares.
            terms.merger(day, kind, row)
            terms._party(source, row, "acquirer")
        elif kind == "spin_offs" and row.get("source_symbol") == symbol:
            terms.parent(source, day, row)
            if sid in owned:
                target = recipient(row["new_symbol"], item)
                events[sid] = (terms.spin(source, day, row, *target),)
        else:
            require(kind == "spin_offs")
            terms._separate(row, "source", "new")
            terms._party(source, row, "new")
    return events, consumed
