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
from uuid import UUID

from aegis_backup import archive_days, envelope
from deploy import aegis_context as context, aegis_supplement as extra
from stocker_batch import aegis_journal as log, aegis_notices, alpaca_data, figi, figi_cache, rc1_actions
from stocker_batch import rc1_collect, rc1_daily, rc1_evidence, rc1_prices, testudo_evidence as evidence
from stocker_batch import rc1_history, rc1_issuer_cache, rc1_issuer_reference
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import PlanningRefused, closing_calendar
from stocker_batch.postgres import canonical_json


class Provider(Protocol):
    def listings(self) -> bytes: ...
    def listing(self, cusip: str) -> bytes: ...
    def retirement(self, asset_id: UUID) -> bytes: ...
    def mapping(self, payload: bytes) -> bytes: ...
    def market(self, path: str) -> bytes: ...
    def public(self, host: str, path: str) -> bytes: ...


def inventory(provider, labels=None):
    rows = json.loads(provider.listings(), object_pairs_hook=unique_keys)
    assets = figi.inventory(rows)
    require(bool(assets) and all(row["status"] == "active" and row["class"] == "us_equity" for row in rows))
    if labels is not None:
        tickers = {asset.ticker: str(asset.asset_id) for asset in assets}
        for row in rows:
            symbol, name = row["symbol"], row.get("name")
            if (symbol in tickers and isinstance(name, str) and name.isprintable()
                    and 0 < len(name.strip()) <= 160 and not any(c in name for c in "<>")):
                labels[tickers[symbol]] = [symbol, name.strip()]
    return assets


def _removals(previous, assets, provider):
    missing = previous.entries.keys() - {asset.asset_id for asset in assets}
    if len(missing) > 100:
        raise PlanningRefused("ROTH_DIRECTORY_INCOMPLETE", "Review broad active-directory loss")
    for key in sorted(missing):
        row = json.loads(provider.retirement(key), object_pairs_hook=unique_keys)
        if not (isinstance(row, dict) and row.get("id") == str(key) and row.get("class") == "us_equity"
                and row.get("symbol") == previous.entries[key].asset.ticker
                and isinstance(row.get("exchange"), str) and row["exchange"].strip()
                and (row.get("status") == "inactive" or
                     row.get("status") == "active" and row["exchange"] == "OTC")):
            raise PlanningRefused("ROTH_DIRECTORY_INCOMPLETE", "Verify each disappeared listing by UUID")


def _catalog(previous, day, provider, *, labels=None):
    """Same identity and classification carry rules as figi_cache._start for adjacent dates."""
    assets = inventory(provider, labels)
    _removals(previous, assets, provider)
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
    if labels is not None:
        eligible = {str(key) for key, item in entries.items() if item.decision.status == "eligible"}
        for key in labels.keys() - eligible:
            del labels[key]
    return catalog


def _fingerprint(catalog):
    rows = [dict(asset=entry.asset.model_dump(mode="json"), observed=str(entry.observed),
                 since=str(entry.since), decision=entry.decision.model_dump(mode="json"))
            for _, entry in sorted(catalog.entries.items())]
    return log.digest(canonical_json(dict(session=str(catalog.session), policy=figi.POLICY, rows=rows)))


class _Source:
    """Reuse just the validated SIP pagination logic, never construct an environment client."""

    _bar_page = alpaca_data.MarketData._bar_page

    def __init__(self, provider, pairs=None):
        self.provider = provider
        self.pairs = pairs

    def historical_rows(self, symbols, days, adjustment, close):
        # Include the prior date in the existing requests. The published
        # native panel still contains exactly one equity session.
        pair = self.pairs is not None and adjustment in ("raw", "split") and len(days) == 1
        if pair:
            prior = closing_calendar(days[0]).previous_session(days[0]).date()
            days = [prior, *days]
        bars = alpaca_data.MarketData.historical_rows(self, symbols, days, adjustment, close)
        if pair:
            self.pairs[adjustment].update((name, series.pop(prior, None)) for name, series in bars.items())
        return bars

    def _get_json(self, origin, path, params):
        require(origin == alpaca_data.DATA_ORIGIN and path in ("/v2/stocks/bars", rc1_actions.PATH))
        raw = self.provider.market(path + "?" + urlencode(params))
        require(0 < len(raw) <= alpaca_data.MAX_RESPONSE_BYTES)
        return json.loads(raw, object_pairs_hook=unique_keys, parse_int=Decimal, parse_float=Decimal)


def _native(folder, catalog, provider, start, *, pairs=None):
    day = catalog.session
    symbols = {item.asset.ticker for item in catalog.entries.values() if item.decision.status == "eligible"}
    source = _Source(provider, pairs)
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


def previous_reference(contexts):
    """Only for a new reviewed input after a gap. These contexts already passed held replay."""
    for path in sorted(contexts.iterdir(), reverse=True):
        saved = json.loads(log.read(path), object_pairs_hook=unique_keys).get("equity", {}).get("reference")
        if saved is not None:
            return rc1_issuer_reference.restore(saved["snapshot"], saved["digest"])
    return None


def _reference(path, prior, cutoff):
    """Never refresh a timestamp here. Only a reviewed offline cache may add evidence."""
    latest = prior
    if path is not None:
        current, _ = rc1_issuer_cache._load(path, cutoff)
        require(current.version == "rc1.sec-issuer/2")
        if prior is not None:
            require(current.observed >= prior.observed and
                    (current.observed > prior.observed or current.digest == prior.digest))
            anchors = dict(current.anchors)
            # Retire an ambiguous symbol permanently. An intervening review
            # may add symbols or quarantine a formerly unique anchor.
            reserved = set(prior.reserved)
            if prior.disclosure:
                reserved.add(prior.disclosure.split("/")[-3].zfill(10))
            require(all(key in anchors and anchors[key] in (old, None) for key, old in prior.anchors)
                    and reserved <= set(current.reserved))
        latest = current
    if latest is None:
        return None, "missing"
    if not latest.valid_at(cutoff):
        return None, "expired"
    return latest, "current"


def _tracked(state, previous):
    if state is None:
        # During a replay delay we do not know the new leaders or positions.
        # Request the supplement for the whole preceding eligible universe.
        return {item.asset.ticker: None for item in previous.eligible.values()}
    ids = {lot.security_id for p in state["books"].values() for lot in log.books.lots(p.book)}
    ids.update(state["prices"])
    return {x["ticker"]: x.get("cusip") for x in state["assets"].values() if x["sid"] in ids}


def _queued_scope(record, tracked):
    """Diagnose possible request limits only after the full immutable decoder refuses."""
    codes, dividends, retired, partners = extra._scope(record, record.receipt.session)
    names = (dividends & tracked.keys()) - retired
    scoped = {name for symbol in tracked for name in partners.get(symbol, ())}
    needed = {code for name in scoped for code in codes[name] if code != tracked.get(name)}
    if len(needed) > 100 or len(names) > 256:
        raise PlanningRefused("ROTH_PENDING_SCOPE", "Recover the predecessor and retry today's supplement")


def _supplement(folder, tracked, record, provider, reference):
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
    equity = extra.acquire(folder, record, scope[0], scope[2], context._clock(), fetch, tracked)
    require(equity["reference"] is None)
    if reference is not None:
        equity["reference"] = dict(snapshot=reference.model_dump(mode="json"), digest=reference.digest)
    return canonical_json(dict(schema="aegis-context/5", session=str(day), captured_at=context._clock().isoformat(),
                               observation=record.digest, receipt=record.receipt_sha256,
                               sources=bodies, equity=equity))


def _basis(ok):
    if not ok:
        raise PlanningRefused("ROTH_EQUITY_BASIS", "Verify adjacent raw and adjusted bars against action terms")


def _check_pairs(previous, record, pairs, tracked, terms, provider):
    """Compare the prior mark in *today's* price domains. A gap alone proves nothing."""
    prior, day = previous.receipt.session, record.receipt.session
    splits, eligible = {}, record.eligible
    relevant = {item.asset.ticker for item in eligible.values()}
    for kind in ("forward_splits", "reverse_splits"):
        for action in record.actions.groups.get(kind, ()):
            if action.get("ex_date") == str(day) and action.get("symbol") in relevant:
                name = action.get("symbol")
                _basis(name not in splits)
                splits[name] = rc1_history.split_ratio(action)
    plain = {}
    earlier = previous.eligible
    for key, item in eligible.items():
        name = item.asset.ticker
        bar, = record.prices.equities[name].bars
        if bar and bar.volume:
            _basis(bar.signal_close == float(bar.raw_close))
        if key not in earlier or earlier[key].asset.ticker != name:
            continue  # There is no continuous raw symbol across a rename.
        old, = previous.prices.equities[name].bars
        if not old or not bar or not old.volume or not bar.volume:
            continue  # Missing required quotes still stop the normal strategy screen.
        raw, adjusted = pairs["raw"].get(name), pairs["split"].get(name)
        _basis(raw and adjusted)
        before = alpaca_data.positive_bar_value(raw, "c", "prior raw close", name)
        comparable = alpaca_data.positive_bar_value(adjusted, "c", "prior split close", name)
        ratio = splits.get(name, Decimal(1))
        _basis(ratio and (before == comparable if ratio == 1 else
                          before != comparable and abs(comparable - before / ratio) <= Decimal(".005")))
        if name in tracked or ratio != 1 or old.raw_close * Decimal(str(old.volume)) >= 5_000_000:
            _basis(old.raw_close == before)
        if name in tracked and name not in terms["adjustments"]:
            plain[name] = (before, bar.raw_close)
    if plain:
        close = closing_calendar(day).session_close(day).to_pydatetime()
        bars = _Source(provider).historical_rows(set(plain), [prior, day], "dividend", close)
        for name, expected in plain.items():
            _basis(set(bars[name]) == {prior, day})
            _basis(tuple(alpaca_data.positive_bar_value(bars[name][d], "c", "dividend close", name)
                         for d in (prior, day)) == expected)


def _warnings(state, cross, source):
    if state is None:
        return dict(issuer=source, near=None, unresolved=None, conflicts=None)
    view = dict(state, assets=cross.assets, identities=cross.identities)
    alerts = aegis_notices.warnings(view, cross.unsupported)
    near = alerts.get("AEGIS_ISSUER_NEAR_RANKING", ())
    return dict(issuer=source, near=len(near), unresolved=len(alerts.get("AEGIS_ISSUER_UNRESOLVED", ())),
                conflicts=len(alerts.get("AEGIS_ISSUER_CONFLICT", ())))


def collect(previous: evidence.Record, state: dict | None, day: date, destination: Path, *,
            provider: Provider, unheld: Callable[[date, str, str], bool] | None,
            issuer=None, prior_reference=None, warnings=None, labels=None,
            retain: Callable[[str, dict[str, str], bytes], None] | None = None) -> str:
    """Caller supplies the verified tip and exclusively owns an empty, private scratch destination."""
    envelope._private(destination)
    require(not any(destination.iterdir()) and type(day) is date and day > archive_days.daily.FIRST)
    start = context._clock()
    rc1_daily._ready(day, start)
    calendar = closing_calendar(day)
    prior = calendar.previous_session(day).date()
    require(state is None and unheld is None or state is not None and callable(unheld)
            and state["session"] == state["context"]["session"] == str(prior))
    require(start >= calendar.session_close(day).to_pydatetime() + timedelta(minutes=45)
            and previous.receipt.session == previous.catalog.session == prior and previous.receipt.version == "rc1-daily-1"
            and previous.receipt.encode() == previous.receipt_bytes
            and previous.receipt_sha256 == log.digest(previous.receipt_bytes)
            and previous.predecessor is None and previous.approval_sha256 is None)
    rc1_daily._ready(prior, previous.receipt.captured_at)
    evidence._symbols(previous.catalog, previous.receipt)
    catalog = _catalog(previous.catalog, day, provider, labels=labels)
    pairs = dict(raw={}, split={})
    with TemporaryDirectory(dir=destination) as work:
        record, packed = _native(Path(work), catalog, provider, start, pairs=pairs)
        row = dict(session=str(day), receipt_sha256=record.receipt_sha256, digest=record.digest)
        if retain is not None:
            retain("native", row.copy(), packed)
        reference, source = _reference(issuer, prior_reference, record.receipt.captured_at)
        tracked = _tracked(state, previous)
        try:
            payload = _supplement(Path(work), tracked, record, provider, reference)
        except PlanningRefused:
            if state is None:
                _queued_scope(record, tracked)
            raise
        if retain is not None:
            retain("context", row.copy(), payload)
    # A pending frame is replayed verbatim. Reject missing equity evidence while we can still retry.
    market, yields, terms = context.decode(payload, day, record)
    cross = None
    if state is not None:
        log.market_context(state, day, market, yields)
        cross, _, _ = log.aegis_amendments.screen(state, record, previous.actions, terms, unheld=unheld)
    _check_pairs(previous, record, pairs, tracked, terms, provider)
    health = _warnings(state, cross, source)
    if health["near"]:
        # Do not seal a rankable unresolved issuer while a same-day
        # reference correction is still possible.
        log.books.ranked(cross.assets, day, cross.identities)
    if warnings is not None:
        warnings.update(health)
    rc1_daily._ready(day, context._clock())
    log.write(destination / "observation.gz", packed)
    log.write(destination / "context.json", payload)
    log.write(destination / "day.json", canonical_json(row))
    archive_days._read(destination, day)
    return envelope.frame_digest(destination)
