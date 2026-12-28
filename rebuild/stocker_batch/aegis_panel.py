"""Map a native, digest-checked Testudo observation onto the v7 price and ID basis."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from math import isfinite

from . import rc1_actions, rc1_history, rc1_prices, testudo_collection, v3_actions, wealth_v3
from .aegis_books import CrossSection, lots, require
from .planning import adjacent_sessions, closing_calendar, session_input


def _dividend(asset, day, record):
    payable = session_input(record["payable_date"])
    rate = Decimal(str(record["rate"]))
    require(record.get("symbol") == asset["ticker"] and record["ex_date"] == str(day)
            and record.get("currency") in (None, "USD") and asset.get("cusip")
            and record.get("cusip") == asset["cusip"]
            and record.get("foreign") is False and record.get("special") is False
            and not record.get("sub_type") and not record.get("stock_movements")
            and not any(record.get(k) for k in ("due_bill_on_date", "due_bill_off_date",
                                                "due_bill_redemption_date"))
            and rate.is_finite() and rate > 0 and payable > day)
    source = "cash-" + str(day) + "-" + asset["sid"]
    return v3_actions.Dividend(security_id=asset["sid"], source=source, per_share=rate), str(payable)


def _events(asset, day, terms, owned, required):
    events, releases = [], {}
    ratio = Decimal(1)
    reset = False
    for kind, record in terms:
        if kind == "cash_dividends":
            if owned:
                dividend, payable = _dividend(asset, day, record)
                require(not releases)
                events.append(dividend)
                releases[dividend.source] = payable
        elif kind in ("forward_splits", "reverse_splits"):
            code = record.get("old_cusip", record.get("cusip"))
            if (record.get("symbol") != asset["ticker"] or rc1_history.split_identity_conflict(record)
                    or not code or (asset.get("cusip") and code != asset["cusip"])):
                require(not required)
                reset = True
                continue
            require(ratio == 1 and record["ex_date"] == str(day) and (not required or asset.get("cusip")))
            ratio = rc1_history.split_ratio(record)
            require(ratio and ratio != 1 and (ratio < 1) == (kind == "reverse_splits"))
            if owned:
                events.append(v3_actions.Split(security_id=asset["sid"], ratio=ratio))
        else:
            # Do not invent a conversion rate, payment, forced sale or a successor.
            require(not required)
            reset = True
    require(not releases or ratio == 1)
    return events, releases, float(ratio), reset


def _actions(prior, day, observation, previous, names, by_code):
    actions = observation.actions
    groups = actions.groups
    codes = {k for k, v in by_code.items() if v in names}
    rc1_actions.check_interval(groups, prior, day, names, codes)
    testudo_collection.check_earlier(prior, names, codes, actions, previous)
    index = defaultdict(list)

    def terms(capture):
        for kind, rows in capture.groups.items():
            for record in rows:
                when = record.get("ex_date") or record.get("effective_date") or record["process_date"]
                if when <= str(day) and (when > str(prior) or record["process_date"] >= str(actions.start)):
                    yield rc1_actions.fingerprint(kind, record), (when, kind, record)

    before, now = dict(terms(previous)), dict(terms(actions))
    for key, (when, kind, record) in {**before, **now}.items():
        if when <= str(prior) and (key in now and key in before or kind == "cash_dividends"):
            continue
        affected = rc1_actions._symbols(record)
        moves = rc1_actions.deliveries(kind, record)
        affected.update(k for k, _ in moves if k)
        affected.update(by_code[v] for k, v in record.items() if k.endswith("cusip") and v in by_code)
        affected.update(by_code[v] for _, v in moves if v in by_code)
        if key not in now or when != str(day):
            # Changed history or missing due terms. Never rank across the break.
            require(affected.isdisjoint(names))
            kind = "reset"
        for name in affected:
            index[name].append((kind, record))
    return index


def _new(key, item):
    return dict(ticker=item.asset.ticker, issuer="UNRESOLVED:" + key, sid=key,
                figi=[item.decision.composite, item.decision.share_class],
                scale=1., closes=[None] * 254, dollars=[0.] * 20, raw=None)


def _update(old, quote, day, ratio, reset, required):
    bar, = quote.bars
    rc1_prices.check_opening(quote.raw_open, quote.signal_open, bar)
    valid = bar is not None and bar.session == day and bar.volume and bar.volume > 0 and bar.signal_close
    require(valid or not required)
    scale = old["scale"] * ratio
    current = float(bar.raw_close) if valid else None
    volume = current * bar.volume if valid else 0.
    mark = current * scale if valid else None
    if valid:
        require(isfinite(volume) and isfinite(mark) and mark > 0 and bar.signal_close == current)
    closes = [None] * 253 if reset else old["closes"][1:]
    dollars = [0.] * 19 if reset else old["dollars"][1:]
    asset = dict(old, raw=current, scale=scale, closes=[*closes, mark], dollars=[*dollars, volume])
    if not required:
        return asset, None
    require(quote.raw_open and quote.raw_open == quote.signal_open)
    with localcontext() as ctx:
        ctx.prec = 64
        opening = wealth_v3.Quote(raw_open=quote.raw_open, signal_open=quote.raw_open * Decimal(str(scale)))
    return asset, opening


def roll(snapshot, observation, previous):
    prior = date.fromisoformat(snapshot["session"])
    day = observation.receipt.session
    adjacent_sessions(closing_calendar(day), day, prior)
    require(observation.receipt.version == "rc1-daily-1" and observation.catalog.session == day
            and not observation.catalog.missing and tuple(observation.prices.sessions) == (day,))
    assets = snapshot["assets"]
    required = {l.security_id for p in snapshot["books"].values() for l in lots(p.book)}
    owned = {l.security_id for p in snapshot["books"].values() for l in p.book.holdings}
    required.update(snapshot["prices"])
    names = {x["ticker"] for x in assets.values() if x["sid"] in required}
    codes = {x["cusip"]: x["ticker"] for x in assets.values() if x.get("cusip")}
    require(len(codes) == sum(bool(x.get("cusip")) for x in assets.values()))
    actions = _actions(prior, day, observation, previous, names, codes)
    updated, quotes, events, payments = {}, {}, {}, {}
    for asset_id, item in observation.eligible.items():
        key = str(asset_id)
        old = assets.get(key) or _new(key, item)
        symbol, sid = old["ticker"], old["sid"]
        require(item.asset.asset_id == asset_id and item.asset.ticker == symbol
                and old["figi"] == [item.decision.composite, item.decision.share_class])
        news, releases, ratio, reset = _events(old, day, actions.get(symbol, ()), sid in owned, sid in required)
        value, opening = _update(old, observation.prices.equities[symbol], day, ratio, reset, sid in required)
        updated[key] = value
        if opening:
            quotes[sid] = opening
        if news:
            events[sid] = tuple(news)
            payments.update(releases)
    require(quotes.keys() == required)
    return CrossSection(updated, quotes, events, payments)
