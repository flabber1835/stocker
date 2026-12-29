"""Resolve effective structural events once across the main and all helper books."""

from collections import defaultdict
from decimal import Decimal

from . import aegis_actions as terms, aegis_receivables, rc1_actions, rc1_evidence, v3_actions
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


def resolve(snapshot, obs, previous, assets, eligible, required, owned, actions, completed, *, entitlements=None,
            legacy_model=False):
    """A continuing leader uses its own actual signal close, including across a spin-off."""
    day = obs.receipt.session
    prices = obs.prices.equities
    by_symbol = defaultdict(list)
    for key, item in assets.items():
        by_symbol[item["ticker"]].append(key)
    events, consumed, rights, payments = {}, set(), {}, {}
    strict = entitlements is not None
    if strict:
        require(completed.keys() == entitlements.keys())
        for name, (code, amount, extra) in entitlements.items():
            require(completed[name] == (code, amount) and isinstance(extra, Decimal)
                    and extra.is_finite() and extra >= 0)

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
        require(sid not in events)
        external = completed.get(symbol)
        if external is not None and symbol not in relevant and source.get("cusip") != external[0]:
            continue
        companion = None
        if strict and external is not None:
            distributions = [r for k, r in rows if k == "cash_dividends"]
            require(len(distributions) <= 1)
            if distributions:
                companion, = distributions
                rows = [(k, r) for k, r in rows if k != "cash_dividends"]
        require(len(rows) <= 1)
        item = rows[0] if rows else (None, None)
        kind, row = item
        consumed.add(symbol)
        if not rows or (kind in rc1_actions.MERGERS and row.get("acquiree_symbol") == symbol):
            event = None
            if rows:
                target = (None, None) if kind == "cash_mergers" else recipient(row.get("acquirer_symbol"), item)
                event = terms.deal(source, day, kind, row, *target, corroborated=external is not None,
                                   precise=strict and not (legacy_model and kind == "stock_mergers"))
            event = _terminal(snapshot, key, source, quote, external, event)
            extra = ()
            if strict and not legacy_model and kind == "stock_mergers" and sid in owned:
                # Only books with a fractional cash claim will retain this lock.
                rights["deal:" + sid] = aegis_receivables.stock_schedule(source, day, event, row)
            if strict and isinstance(event, v3_actions.CashDeal):
                # A scheduled principal alone cannot exclude additional cash
                # owed on retirement. Only a verified total may settle owned lots.
                require(external is not None or sid not in owned)
                if not rows:
                    event = event.model_copy(update={"delay": 1})
                amount = entitlements[symbol][2] if external else Decimal(0)
                extra, locks, dates = aegis_receivables.components(
                    source, day, event.cash_per_share, amount, row, companion, previous, obs.actions)
                if sid in owned:
                    rights.update(locks)
                    payments.update(dates)
            events[sid] = (event, *extra)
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
    return events, consumed, rights, payments
