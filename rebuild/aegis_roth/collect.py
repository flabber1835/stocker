"""Build a single native market frame for separate, offline Roth replay."""

from base64 import b64encode
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from urllib.parse import urlencode

from aegis_backup import archive_days, envelope
from deploy import aegis_context as context, aegis_supplement as extra
from stocker_batch import aegis_journal as log, alpaca_data, figi, figi_cache, rc1_actions
from stocker_batch import rc1_collect, rc1_daily, rc1_evidence, rc1_prices, testudo_evidence as evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json


class Provider(Protocol):
    def listings(self) -> bytes: ...
    def listing(self, cusip: str) -> bytes: ...
    def mapping(self, payload: bytes) -> bytes: ...
    def market(self, path: str) -> bytes: ...
    def public(self, host: str, path: str) -> bytes: ...


def inventory(provider):
    rows = json.loads(provider.listings(), object_pairs_hook=unique_keys)
    assets = figi.inventory(rows)
    require(bool(assets) and all(row["status"] == "active" and row["class"] == "us_equity" for row in rows))
    return assets


def _catalog(previous, day, provider):
    """Same identity and classification carry rules as figi_cache._start for adjacent dates."""
    assets = inventory(provider)
    entries = {}
    for asset in assets:
        prior = previous.entries.get(asset.asset_id)
        if prior and prior.asset == asset:
            require(prior.since <= previous.session and prior.observed <= previous.session)
            item = prior if prior.decision.status != "unresolved" else replace(prior, observed=day, decision=None)
        else:
            item = figi_cache.Entry(asset, day, None, day)
        entries[asset.asset_id] = item

    catalog = figi_cache.Catalog(day, entries)
    pending = catalog.missing
    for start in range(0, len(pending), 10):
        batch = pending[start:start + 10]
        raw = provider.mapping(canonical_json([a.query() for a in batch]))
        result = json.loads(raw, object_pairs_hook=unique_keys)
        require(isinstance(result, list) and len(result) == len(batch))
        for asset, row in zip(batch, result, strict=True):
            entries[asset.asset_id] = replace(entries[asset.asset_id], decision=figi.decide(asset, row))
    return catalog


def _fingerprint(catalog):
    rows = [dict(asset=entry.asset.model_dump(mode="json"), observed=str(entry.observed),
                 since=str(entry.since), decision=entry.decision.model_dump(mode="json"))
            for _, entry in sorted(catalog.entries.items())]
    return log.digest(canonical_json(dict(session=str(catalog.session), policy=figi.POLICY, rows=rows)))


class _Source:
    """Reuse just the validated SIP pagination logic, never construct an environment client."""

    historical_rows = alpaca_data.MarketData.historical_rows
    _bar_page = alpaca_data.MarketData._bar_page

    def __init__(self, provider):
        self.provider = provider

    def _get_json(self, origin, path, params):
        require(origin == alpaca_data.DATA_ORIGIN and path in ("/v2/stocks/bars", rc1_actions.PATH))
        raw = self.provider.market(path + "?" + urlencode(params))
        require(0 < len(raw) <= alpaca_data.MAX_RESPONSE_BYTES)
        return json.loads(raw, object_pairs_hook=unique_keys, parse_int=Decimal, parse_float=Decimal)


def _native(folder, catalog, provider, start):
    day = catalog.session
    symbols = {item.asset.ticker for item in catalog.entries.values() if item.decision.status == "eligible"}
    source = _Source(provider)
    prices = rc1_prices.capture(folder, source, day, symbols, start, initial=False)
    actions = rc1_actions.capture(folder, source, day, day)
    digest = rc1_collect.input_digest(prices, actions)
    stamp = context._clock()
    require(stamp >= start)
    rc1_daily._ready(day, stamp)
    raw = rc1_daily.Receipt(version="rc1-daily-1", session=str(day), captured_at=stamp,
                            catalog_sha256=_fingerprint(catalog), input_sha256=digest.hex()).encode()
    # Match the native immutable row format and run the original decoder before requesting the supplement.
    body = dict(receipt=raw.decode(), catalog=evidence._CATALOG.dump_python(catalog, mode="json", warnings="error"),
                prices=evidence._PRICES.dump_python(prices, mode="json", warnings="error"),
                actions=actions.groups, predecessor=None, approval=None)
    payload = json.dumps(body, default=rc1_actions._encode, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode()
    record = evidence._decode(day, log.digest(raw), log.digest(b"testudo-evidence/1\0" + payload), payload)
    return record, gzip.compress(payload, compresslevel=1, mtime=0)


def _supplement(folder, state, record, provider):
    day = record.receipt.session
    scope = context._scope(day, record, context._clock())

    def fetch(host, path):
        if host == extra.DATA:
            require(path.startswith("/v2/stocks/bars?"))
            raw = provider.market(path)
        elif host == extra.PAPER:
            # Legacy helper's asset type tag. Never forward the host to the transport.
            code = path.removeprefix(extra.ASSET)
            require(path == extra.ASSET + code and rc1_evidence.valid_cusip(code))
            raw = provider.listing(code)
        else:
            require(host in (context._UST, extra.exchange.HOST))
            raw = provider.public(host, path)
        require(0 < len(raw) <= context._LIMIT)
        return b64encode(raw).decode("ascii")

    bodies = {f"https://{host}{path}": fetch(host, path) for host, path in context._targets(*scope)}
    ids = {lot.security_id for p in state["books"].values() for lot in log.books.lots(p.book)}
    ids.update(state["prices"])
    tracked = {x["ticker"]: x.get("cusip") for x in state["assets"].values() if x["sid"] in ids}
    equity = extra.acquire(folder, record, scope[0], scope[2], context._clock(), fetch, tracked)
    return canonical_json(dict(schema="aegis-context/5", session=str(day), captured_at=context._clock().isoformat(),
                               observation=record.digest, receipt=record.receipt_sha256,
                               sources=bodies, equity=equity))


def collect(previous: evidence.Record, state: dict, day: date, destination: Path, *,
            provider: Provider, unheld: Callable[[date, str, str], bool]) -> str:
    """Caller supplies the verified tip and exclusively owns an empty, private scratch destination."""
    envelope._private(destination)
    require(not any(destination.iterdir()) and type(day) is date and day > archive_days.daily.FIRST)
    start = context._clock()
    rc1_daily._ready(day, start)
    calendar = closing_calendar(day)
    prior = calendar.previous_session(day).date()
    require(start >= calendar.session_close(day).to_pydatetime() + timedelta(minutes=45)
            and previous.receipt.session == previous.catalog.session == prior and state["session"] == str(prior)
            and state["context"]["session"] == str(prior) and previous.receipt.version == "rc1-daily-1"
            and previous.receipt.encode() == previous.receipt_bytes
            and previous.receipt_sha256 == log.digest(previous.receipt_bytes)
            and previous.predecessor is None and previous.approval_sha256 is None)
    rc1_daily._ready(prior, previous.receipt.captured_at)
    evidence._symbols(previous.catalog, previous.receipt)
    catalog = _catalog(previous.catalog, day, provider)
    with TemporaryDirectory(dir=destination) as work:
        record, packed = _native(Path(work), catalog, provider, start)
        payload = _supplement(Path(work), state, record, provider)
    # A pending frame is replayed verbatim. Reject missing equity evidence while we can still retry.
    market, yields, terms = context.decode(payload, day, record)
    log.market_context(state, day, market, yields)
    log.aegis_amendments.screen(state, record, previous.actions, terms, unheld=unheld)
    row = dict(session=str(day), receipt_sha256=record.receipt_sha256, digest=record.digest)
    log.write(destination / "observation.gz", packed)
    log.write(destination / "context.json", payload)
    log.write(destination / "day.json", canonical_json(row))
    archive_days._read(destination, day)
    return envelope.frame_digest(destination)
