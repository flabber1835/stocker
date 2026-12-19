"""Read and replay scoped, checksummed reference pages for a fresh RC1 origin."""

from collections import defaultdict
from datetime import datetime, time
import gzip
from hashlib import sha256
from itertools import batched
import json
from time import sleep

from . import alpaca_data, alpaca_paper, postgres, rc1_actions, rc1_evidence as ev
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused, session_input
from .ranking_window import LOOKBACK


class Reader:
    def __init__(self, root, day, source, client):
        self.root, self.day = root, day
        self.source, self.client = source, client
        self.digest = sha256()

    def location(self, origin, path, params):
        scope = postgres.canonical_json(["rc1-reference-1", str(self.day), origin, path, params])
        file = self.root / ("ref-" + sha256(scope).hexdigest() + ".gz")
        return scope, file

    def read(self, origin, path, params, *, validate=None, parse=None):
        scope, file = self.location(origin, path, params)
        return self._read(origin, path, params, scope, file, validate, parse, retry=True)

    def _read(self, origin, path, params, scope, file, validate, parse, *, retry):
        saved = file.exists()
        if saved:
            frozen = file.read_bytes()
            if frozen[:32] != sha256(scope + frozen[32:]).digest():
                raise ev.invalid()
            result = json.loads(gzip.decompress(frozen[32:]), object_hook=rc1_actions._decode)
        else:
            if self.source is None:
                raise ev.invalid()
            if params is None:
                sleep(0.32)
                result = self.client.request(path, allow_missing=True)
            else:
                result = self.source._get_json(origin, path, params)
        checked = validate(result) if validate else result
        if parse:
            try:
                rows, token = checked
                checked = parse(rows), token
            except ev.ContractConflict:
                raise
            except PlanningRefused:
                # Only content failures in older, checksummed partial captures qualify.
                if not saved or not retry or self.root.name not in {"quotes", "contracts"}:
                    raise
                stage = "price-proof" if self.root.name == "quotes" else "identifiers.json"
                root = self.root.parent
                corrected = self.root / ("corrected-" + frozen[:32].hex() + ".gz")
                if not corrected.exists() and (self.source is None or not (root / "request.json").is_file()
                        or any((root / name).exists() for name in (stage, "inputs.sha256", "formation.json"))):
                    raise

                def same_page(response):
                    page = validate(response)
                    if page[1] != token:
                        raise ev.invalid()
                    return page

                return self._read(origin, path, params, scope + frozen[:32], corrected, same_page, parse, retry=False)
        if not saved:
            raw = json.dumps(result, default=rc1_actions._encode, allow_nan=False).encode()
            if json.loads(raw, object_hook=rc1_actions._decode) != result:
                raise ev.invalid()
            compressed = gzip.compress(raw, compresslevel=1, mtime=0)
            frozen = sha256(scope + compressed).digest() + compressed
            publish_bytes(file, frozen)
        self.digest.update(frozen[:32])
        return checked

    def pages(self, origin, path, params, key, kind, *, parse=None):
        seen = set()

        def validate(page):
            if not alpaca_data._valid_page(page) or not isinstance(page.get(key), kind):
                raise ev.invalid()
            items, token = page[key], page["next_page_token"]
            if token is not None and (
                    not isinstance(token, str) or not token.strip() or token in seen
                    or not items or kind is dict and not any(items.values())):
                raise ev.invalid()
            return items, token

        while True:
            items, token = self.read(origin, path, params, validate=validate, parse=parse)
            yield items
            if token is None:
                return
            seen.add(token)
            params = dict(params, page_token=token)


def option_calls(reader, expiry, assets):
    params = dict(status="inactive", expiration_date=str(expiry), limit=1000,
                  type="call", show_deliverables="true")
    calls, bad, seen = set(), set(), set()
    known = {str(a.asset_id): symbol for symbol, a in assets.items()}

    def parse(rows):
        return ev.contract_ids(rows, expiry, assets, previous=seen, known=known)

    for admitted, conflicts in reader.pages(alpaca_paper.PAPER_ORIGIN, "/v2/options/contracts", params,
                                             "option_contracts", list, parse=parse):
        calls.update(admitted)
        bad.update(conflicts)
    return calls - bad, bad


def identities(reader, calendar, days, assets, groups):
    cutoff = days[-(LOOKBACK + 41)]
    expiry = ev.monthly_expiry(calendar, cutoff)
    calls, bad = option_calls(reader, expiry, assets)
    dividends, conflict = ev.dividend_ids(groups.get("cash_dividends", []), days, cutoff)
    excluded = bad | conflict
    dates = {s: expiry for s in calls - excluded}
    for symbol in sorted((assets.keys() & dividends.keys()) - excluded - calls):
        cusip, day = dividends[symbol]
        row = reader.read(alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + cusip, None)
        if ev.matches(row, assets[symbol], cusip):
            dates[symbol] = day
    return dates


def confirmed(reader, days, assets, dates, end):
    result = {}
    for batch in batched(sorted(dates, key=lambda s: (dates[s], s)), 40):
        first = dates[batch[0]]
        start = datetime.combine(first, time.min, alpaca_data.MARKET_ZONE)
        params = dict(symbols=",".join(batch), asof="-", start=start.isoformat(), end=end.isoformat(),
                      limit=10000, feed="sip")
        rows = defaultdict(list)
        sessions = set(days[days.index(first):])
        seen = set()

        def parse(page):
            accepted = defaultdict(list)
            for symbol, records in page.items():
                if symbol not in batch or not isinstance(records, list):
                    raise ev.invalid()
                for row in records:
                    try:
                        day = session_input(row["d"])
                    except (KeyError, TypeError, ValueError):
                        raise ev.invalid() from None
                    if day not in sessions or (symbol, day) in seen:
                        raise ev.invalid()
                    seen.add((symbol, day))
                    if day >= dates[symbol]:
                        accepted[symbol].append(row)
            return accepted

        for page in reader.pages(alpaca_data.DATA_ORIGIN, "/v2/stocks/auctions", params, "auctions", dict,
                                 parse=parse):
            for symbol, records in page.items():
                rows[symbol].extend(records)
        for symbol in batch:
            if ev.auctions(rows[symbol], assets[symbol], set(days[days.index(dates[symbol]):])):
                result[symbol] = dates[symbol]
    return result
