"""Acquire and verify private inputs for a retrospective 426-session formation."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from itertools import batched
import gzip
import json
import os
from pathlib import Path
import time

from pydantic import TypeAdapter, ValidationError

from . import alpaca_data as api, alpaca_paper as paper, figi, postgres
from . import rc1_actions, rc1_evidence as ev, rc1_prices, rc1_reference
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused, Positive, closing_calendar
from .ranking import MINIMUM_LEADERS, Finite
from .rc1_signals import Price

SESSIONS = 426
FORMATION = 126


def invalid():
    return PlanningRefused("RC1_FORMATION_INVALID", "Check the acquisition and source evidence")


def now():
    return datetime.now(timezone.utc)


def axis(day):
    calendar = closing_calendar(day)
    if not calendar.is_session(day):
        raise invalid()
    days = tuple(calendar.sessions_window(day, -SESSIONS).date)
    close = calendar.session_close(day).to_pydatetime()
    if len(days) != SESSIONS or now() < close + api.SIP_DELAY + timedelta(minutes=5):
        raise invalid()
    return days, close


def freeze(path, data, online):
    if online and not path.exists():
        publish_bytes(path, data)
    if not path.is_file() or path.read_bytes() != data:
        raise invalid()


def _save(path, record):
    raw = gzip.compress(postgres.canonical_json(record), compresslevel=1, mtime=0)
    publish_bytes(path, sha256(path.name.encode() + raw).digest() + raw)


def _load(path):
    raw = path.read_bytes()
    if raw[:32] != sha256(path.name.encode() + raw[32:]).digest():
        raise invalid()
    return json.loads(gzip.decompress(raw[32:]), object_pairs_hook=postgres.unique_keys)


def private(path: Path):
    if (not path.is_absolute() or path.resolve() != path or not path.is_dir()
            or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077):
        raise invalid()
    for child in path.iterdir():
        if child.is_symlink() or child.stat().st_uid != os.getuid():
            raise invalid()
        if child.is_dir():
            private(child)
        elif not child.is_file() or child.stat().st_nlink != 1:
            raise invalid()


def active(client):
    return figi.inventory(client.request("/v2/assets?status=active&asset_class=us_equity"))


def directory(root, day, client, *, resume=False):
    axis(day)
    if not root.is_absolute() or root.resolve() != root:
        raise invalid()
    if not resume:
        if client is None or root.exists() or now().astimezone(api.MARKET_ZONE).date() != day:
            raise invalid()
        client.account()
        started = now()
        rows = active(client)
        received = now()
        if received.astimezone(api.MARKET_ZONE).date() != day:
            raise invalid()
        root.mkdir(mode=0o700)
        _save(root / "start.gz", dict(session=str(day), started=started.isoformat(),
                                      received=received.isoformat(), identity=[_identity(a) for a in rows]))
    elif client is not None:
        client.account()
    private(root)
    return listings(_load(root / "start.gz"), day)


def listings(record, day):
    """Validate the complete directory from the original acquisition response."""
    seen = datetime.fromisoformat(record["received"])
    if (record["session"] != str(day) or not seen.tzinfo or seen.astimezone(api.MARKET_ZONE).date() != day
            or not datetime.fromisoformat(record["started"]) <= seen <= now()):
        raise invalid()
    rows = tuple(figi.Identity.model_validate(row) for row in record["identity"])
    if (not rows or len({a.asset_id for a in rows}) != len(rows)
            or len({a.ticker for a in rows}) != len(rows)):
        raise invalid()
    return rows


def _identity(asset):
    return asset.model_dump(mode="json")


def _lookup(mapper, batch):
    for wait in (0, 4, 10, 20, 45):
        time.sleep(wait)
        try:
            return mapper.lookup(batch)
        except PlanningRefused as error:
            if error.reason != "RC1_FIGI_UNAVAILABLE" or wait == 45:
                raise


def classify(root, universe, mapper):
    # Stable ten-row requests also allow replay without an OpenFIGI key.
    totals = Counter()
    for i, batch in enumerate(batched(universe, 10)):
        path = root / "classifications" / f"{i:04d}.gz"
        query = [_identity(a) for a in batch]
        if mapper is not None and not path.exists():
            started = now()
            answers = _lookup(mapper, batch)
            if len(answers) != len(batch):
                raise invalid()
            _save(path, dict(query=query, answers=[a.model_dump(mode="json") for a in answers],
                             started=started.isoformat(), received=now().isoformat(), policy=figi.POLICY))
        totals.update(a.status for a in _answers(path, query))
    return dict(totals)


def _answers(path, query):
    row = _load(path)
    if (row["query"] != query or row["policy"] != figi.POLICY or len(row["answers"]) != len(query)
            or not datetime.fromisoformat(row["started"]) <= datetime.fromisoformat(row["received"]) <= now()):
        raise invalid()
    return tuple(figi.Decision.model_validate(a) for a in row["answers"])


def _classified_batches(root, universe):
    for group, members in enumerate(batched(universe, 200)):
        eligible = {}
        for i, batch in enumerate(batched(members, 10)):
            path = root / "classifications" / f"{group * 20 + i:04d}.gz"
            answers = _answers(path, [_identity(a) for a in batch])
            for asset, decision in zip(batch, answers, strict=True):
                if decision.status == "eligible":
                    eligible[asset.ticker] = (asset, decision)
        yield group, eligible


def batches(root, universe):
    for group, eligible in _classified_batches(root, universe):
        yield group, {symbol: asset for symbol, (asset, _) in eligible.items()}


def identifiers(root, days, universe, actions, source):
    calendar = closing_calendar(days[-1])
    assets = {a.ticker: a for a in universe}
    reader = rc1_reference.Reader(root / "contracts", days[-1], source, None)
    dates, conflicts, sizes, dividends = {}, set(), [], []
    # A 252-session feature window, the first 167-session ranking and the final one.
    for cutoff in (days[-378], days[133], days[-167]):
        expiry = ev.monthly_expiry(calendar, cutoff)
        calls, bad = rc1_reference.option_calls(reader, expiry, assets)
        conflicts.update(bad)
        sizes.append(len(calls))
        for symbol in calls:
            dates.setdefault(symbol, expiry)
        rows, bad = ev.dividend_ids(actions.groups.get("cash_dividends", []), days, cutoff)
        conflicts.update(bad)
        dividends.append(rows)
    record = dict(calls=sizes, actions=sum(len(v) for v in actions.groups.values()),
                  conflicts=sorted(conflicts & assets.keys()), source=reader.digest.hexdigest(),
                  first={s: str(d) for s, d in dates.items() if s not in conflicts})
    freeze(root / "identifiers.json", postgres.canonical_json(record), source is not None)
    return dates, conflicts, dividends


def evidence(root, days, close, universe, actions, source, client):
    dates, conflicts, dividends = identifiers(root, days, universe, actions, source)
    reader = rc1_reference.Reader(root / "reference", days[-1], source, client)
    verified = {}
    for group, stocks in batches(root, universe):
        proposed = {}
        for symbol in sorted(stocks.keys() - conflicts):
            first = dates.get(symbol)
            if not first or first > days[-378]:
                candidate = next((values[symbol] for values in dividends if symbol in values), None)
                if candidate and (not first or candidate[1] < first):
                    code, ex = candidate
                    answer = reader.read(paper.PAPER_ORIGIN, "/v2/assets/" + code, None)
                    if ev.matches(answer, stocks[symbol], code):
                        first = ex
                    elif answer is not None:
                        conflicts.add(symbol)
                        continue
            if first:
                proposed[symbol] = first
        proof = rc1_reference.confirmed(reader, days, stocks, proposed, close + timedelta(minutes=5))
        verified.update(proof)
        receipt = dict(identified=len(proposed), first={s: str(d) for s, d in proof.items()},
                       receipt=reader.digest.hexdigest())
        freeze(root / f"group-{group:03d}.json", postgres.canonical_json(receipt), source is not None)
    if sum(first <= days[133] for first in verified.values()) < MINIMUM_LEADERS:
        raise PlanningRefused("RC1_LISTING_HISTORY_REQUIRED", "Require coverage for the first warm-up ranking")
    return verified, conflicts


_DECIMAL_PRICE = TypeAdapter(Positive)
_SIGNAL_PRICE = TypeAdapter(Price)
_VOLUME = TypeAdapter(Finite)


def _check_bar(symbol, bar, adjustment, last):
    close = api.positive_bar_value(bar, "c", "close", symbol)
    try:
        if adjustment == "raw":
            if symbol != rc1_prices.BILL or last:
                _DECIMAL_PRICE.validate_python(str(close))
            if symbol != rc1_prices.BILL:
                _VOLUME.validate_python(rc1_prices.volume_of(bar))
        else:
            _SIGNAL_PRICE.validate_python(float(close))
        if last and symbol != rc1_prices.BILL and adjustment in {"raw", "split"}:
            opening = api.positive_bar_value(bar, "o", "opening price", symbol)
            _DECIMAL_PRICE.validate_python(str(opening))
    except ValidationError:
        raise invalid() from None


class Bars(api.MarketData):
    """Use the canonical literal-symbol SIP parser, including in network-free replay."""

    def __init__(self, root, day, source):
        self.reader = rc1_reference.Reader(root / "quotes", day, source, None)

    def _bar_page(self, params, validate):
        def parse(rows):
            for (symbol, day), bar in rows.items():
                _check_bar(symbol, bar, params["adjustment"], day == self.reader.day)
            return rows

        return self.reader.read(api.DATA_ORIGIN, "/v2/stocks/bars", params, validate=validate, parse=parse)


def benchmarks(market, days, close):
    result = {}
    for symbol, kind in (("SPY", "all"), ("BIL", "raw")):
        rows = market.historical_rows({symbol}, days, kind, close)[symbol]
        if rows.keys() != set(days):
            raise invalid()
        result[symbol] = {d: api.positive_bar_value(row, "c", "mark", symbol) for d, row in rows.items()}
    return result


def equities(root, market, universe, days, close):
    for _, stocks in _classified_batches(root, universe):
        if not stocks:
            continue
        raw = market.historical_rows(set(stocks), days, "raw", close)
        split = market.historical_rows(set(stocks), days, "split", close)
        for symbol, (asset, decision) in sorted(stocks.items()):
            quotes = rc1_prices._quotes(symbol, days, raw[symbol], split[symbol])
            yield asset, quotes, raw[symbol], split[symbol], decision
        del raw, split
    freeze(root / "price-proof", market.reader.digest.hexdigest().encode(), market.reader.source is not None)
