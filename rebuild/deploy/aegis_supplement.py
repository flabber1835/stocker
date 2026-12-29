"""Acquire bounded same-day equity evidence and verify it again without a network."""

from base64 import b64decode
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal
import json
import re
from urllib.parse import urlencode
from xml.etree.ElementTree import ParseError
from zoneinfo import ZoneInfo

from stocker_batch import aegis_exchange as exchange, rc1_evidence, rc1_issuer_cache, rc1_issuer_reference
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import PlanningRefused

PAPER = "paper-api.alpaca.markets"
DATA = "data.alpaca.markets"
ASSET = "/v2/assets/"
NY = ZoneInfo("America/New_York")
LIMIT = 256 * 1024


def _scope(obs, day):
    codes = defaultdict(set)
    dividends, retired = set(), set()
    partners = defaultdict(set)
    for kind, rows in obs.actions.groups.items():
        for row in rows:
            when = row.get("process_date") if kind == "name_changes" else row.get("ex_date") or row.get("effective_date")
            if when != str(day):
                continue
            if row.get("acquiree_symbol"):
                retired.add(row["acquiree_symbol"])
            names = set()
            for field in ("", "source_", "new_", "old_", "acquiree_", "acquirer_"):
                name = row.get(field + "symbol") or (row.get("symbol") if field in ("new_", "old_") else None)
                code = row.get(field + "cusip")
                if name:
                    names.add(name)
                if kind == "reverse_splits" and field == "old_" and row.get("new_cusip"):
                    continue
                if rc1_evidence.valid_cusip(code) and name:
                    codes[name].add(code)
            for name in names:
                partners[name].update(names)
            if kind == "cash_dividends" and row.get("symbol"):
                dividends.add(row["symbol"])
    return codes, dividends, retired, partners


def _targets(names, prior, close):
    require(names == sorted(set(names)) and 0 < len(names) <= 256
            and all(re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}", n) for n in names))
    for adjustment in ("raw", "dividend"):
        query = dict(symbols=",".join(names), timeframe="1Day",
                     start=datetime.combine(prior, time.min, NY).isoformat(), end=close.isoformat(),
                     feed="sip", asof="-", currency="USD", limit=10000, adjustment=adjustment)
        yield "/v2/stocks/bars?" + urlencode(query)


def _alerts(data, prior, day, stamp, *, components=False, legacy=False):
    if not data:
        return {}
    if components and not legacy:
        return _components(data, prior, day, stamp)
    # Reproduce contexts 2 and 3, including their original conflict semantics.
    require(set(data) == {"feed", "pages"})
    keys = exchange.candidates(_raw(data["feed"]), stamp)
    require(data["pages"].keys() == keys.keys())
    matches = {}
    for key, headline in keys.items():
        page = _raw(data["pages"][key])
        parsed = exchange.completed(key, headline, page, prior, day)
        if parsed and components:
            # Unsupported terms cannot prove a held cash exit. Leave unrelated alerts out of scope.
            try:
                parsed = exchange.components(key, headline, page, prior, day, legacy=True)
            except ValueError:
                require(parsed[0] not in matches)
                matches[parsed[0]] = None
                continue
        if parsed:
            symbol, *terms = parsed
            require(symbol not in matches)
            matches[symbol] = tuple(terms)
    return {name: terms for name, terms in matches.items() if terms is not None}


def _components(data, prior, day, stamp):
    keys = exchange.candidates(_raw(data["feed"]), stamp, strict=True)
    pages = data["pages"]
    missing = data.get("missing", [])
    require(set(data) in ({"feed", "pages"}, {"feed", "pages", "missing"})
            and isinstance(pages, dict) and isinstance(missing, list)
            and missing == sorted(keys.keys() - pages.keys()) and pages.keys() <= keys.keys())
    # Include failed pages and amendments in the scope before parsing any price.
    seen = defaultdict(set)
    for key, title in keys.items():
        for name in exchange.targets(title):
            seen[name].add(key)
    matches = {}
    for key, content in pages.items():
        page = _raw(content)
        title = keys[key]
        names = exchange.targets(title)
        if len(names) != 1 or len(seen[next(iter(names))]) != 1:
            continue
        try:
            parsed = exchange.components(key, title, page, prior, day)
        except ValueError:
            continue
        if parsed:
            symbol, *terms = parsed
            matches[symbol] = tuple(terms)
    return matches


def _raw(encoded):
    raw = b64decode(encoded, validate=True)
    require(0 < len(raw) <= LIMIT)
    return raw


def _adjusted(data, dividends, obs, prior, day, close):
    if not data:
        return {}
    names = data["names"]
    require(set(data) == {"names", "bars"} and set(names) <= dividends)
    urls = list(_targets(names, prior, close))
    require(set(urls) == data["bars"].keys())
    rows = {}
    for url in urls:
        captured = json.loads(_raw(data["bars"][url]), parse_int=Decimal, parse_float=Decimal,
                              object_pairs_hook=unique_keys)
        require(set(captured) == {"next_page_token", "bars"} and captured["next_page_token"] in (None, "")
                and set(captured["bars"]) == set(names))
        for name, bars in captured["bars"].items():
            require(len(bars) == 2)
            for session, bar in zip((prior, day), bars, strict=True):
                require(datetime.fromisoformat(bar["t"]) == datetime.combine(session, time.min, NY)
                        and all(isinstance(bar[k], Decimal) and bar[k].is_finite() and bar[k] > 0
                                for k in ("c", "v")))
                rows[url, name, session] = bar["c"]
    result = {}
    for name in names:
        prices = tuple(rows[url, name, d] for url in urls for d in (prior, day))
        bar, = obs.prices.equities[name].bars
        require(bar and bar.session == day and bar.raw_close == prices[1] == prices[3])
        result[name] = prices
    return result


def verify(data, obs, prior, close, stamp, *, components=False, legacy=False):
    day = obs.receipt.session
    require(set(data) == {"exchange", "reference", "listings", "prices"})
    reference = data["reference"]
    if reference is not None:
        require(set(reference) == {"digest", "snapshot"})
        reference = rc1_issuer_reference.restore(reference["snapshot"], reference["digest"])
        require(reference.valid_at(obs.receipt.captured_at))
    codes, dividends, retired, _ = _scope(obs, day)
    details = _alerts(data["exchange"], prior, day, stamp, components=components, legacy=legacy)
    completed = {symbol: terms[:2] for symbol, terms in details.items()}
    if components:
        dividends = dividends - retired - completed.keys()
    for name, (code, _) in completed.items():
        codes[name].add(code)
    bindings = {}
    require(len(data["listings"]) <= 100)
    for code, content in data["listings"].items():
        asset = json.loads(_raw(content), object_pairs_hook=unique_keys)
        symbol = asset["symbol"]
        require(code in codes[symbol] and rc1_evidence.valid_cusip(code) and rc1_evidence.asset_response(asset)
                and asset["class"] == "us_equity" and asset.get("cusip", code) == code
                and asset["id"] not in bindings and asset["status"] in ("active", "inactive"))
        if symbol in completed:
            require(asset["exchange"] == "NASDAQ")
        entry = obs.catalog.entries.get(_uuid(asset["id"]))
        if entry:
            require(entry.asset.exchange == asset["exchange"] and entry.asset.ticker == symbol
                    and str(entry.asset.asset_id) == asset["id"])
        else:
            require((symbol in completed or symbol in retired) and asset["status"] == "inactive")
        bindings[asset["id"]] = code
    return dict(adjustments=_adjusted(data["prices"], dividends, obs, prior, day, close),
                cusips=bindings, completed=completed, reference=reference,
                **({"entitlements": details} if components else {}),
                **({"legacy_schedule": True} if components and legacy else {}))


def _uuid(value):
    from uuid import UUID

    key = UUID(value)
    require(str(key) == value and key.int)
    return key


def acquire(directory, obs, prior, close, stamp, fetch, tracked):
    """Select requests by market evidence. The consumer proves each entitlement separately."""
    day = obs.receipt.session
    data = dict(exchange={}, reference=None, listings={}, prices={})
    try:
        reference = rc1_issuer_cache.read(directory)
    except PlanningRefused:
        reference = None
    if reference is not None and reference.valid_at(obs.receipt.captured_at):
        data["reference"] = dict(snapshot=reference.model_dump(mode="json"), digest=reference.digest)
    codes, dividends, retired, partners = _scope(obs, day)
    try:
        feed = fetch(exchange.HOST, exchange.FEED)
        keys = exchange.candidates(_raw(feed), stamp, strict=True)
    except (ValueError, ParseError, OSError, TypeError, KeyError):
        # The feed is supplemental. Missing marks still block independently.
        alerts = {}
    else:
        pages = {}
        for key in keys:
            try:
                pages[key] = fetch(exchange.HOST, exchange.ALERT + key)
            except (ValueError, OSError, TypeError, KeyError):
                continue
        alerts = dict(feed=feed, pages=pages, missing=sorted(keys.keys() - pages.keys()))
    data["exchange"] = alerts
    approved = _alerts(alerts, prior, day, stamp, components=True)
    completed = {symbol: terms[:2] for symbol, terms in approved.items()}
    names = sorted((dividends & tracked.keys()) - retired - completed.keys())
    if names:
        data["prices"] = dict(names=names, bars={url: fetch(DATA, url) for url in _targets(names, prior, close)})
    for name, (code, _) in completed.items():
        codes[name].add(code)
    scope = set(completed)
    for symbol in tracked:
        scope.update(partners.get(symbol, ()))
    needed = {code for name in scope for code in codes[name]
              if code != tracked.get(name) or name in completed}
    require(len(needed) <= 100)
    for code in sorted(needed):
        try:
            content = fetch(PAPER, ASSET + code)
        except ValueError:
            continue
        asset = json.loads(_raw(content), object_pairs_hook=unique_keys)
        if code in codes.get(asset.get("symbol"), set()):
            data["listings"][code] = content
    return data
