"""Public issuer evidence for PAPER admission. Only refresh() performs network reads."""

from datetime import datetime, timedelta, timezone
from functools import cached_property
from hashlib import sha256
from http.client import HTTPException
import json
import re
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import AwareDatetime, Field, model_validator

from . import figi
from .rc1_issuer_filings import Archive, CIK, Confirmation, Digest, MAX_AGE, Reviews, _text
from .alpaca_paper import RefuseRedirects
from .paper_orders import valid_paper_symbol
from .planning import Contract, PlanningRefused
from .postgres import canonical_json, unique_keys

DIRECTORY = "https://www.sec.gov/files/company_tickers_exchange.json"
LIMIT = 2 * 1024 * 1024
EXCHANGES = {"NYSE": "NYSE", "NASDAQ": "Nasdaq", "Nasdaq": "Nasdaq",
             "CBOE": "CBOE", "BATS": "CBOE", "TXSE": "TXSE"}
OPERATING = {"Common Stock", "REIT", "MLP", "Ltd Part"}
RECEIPTS = {"ADR", "GDR", "NY Reg Shrs"}
CONTACT = (r"[A-Za-z0-9][A-Za-z0-9.!#$%&'*+/=?^_{}|~-]{0,63}@"
           r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
           r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")

# Keep provider spellings. Admission applies the narrower broker syntax separately.
Symbol = Annotated[str, Field(pattern=r"^[!-~](?:[ -~]{0,62}[!-~])?$")]
Association = tuple[Symbol, Annotated[str, Field(min_length=1, max_length=64)] | None, CIK]
Anchor = tuple[Symbol, CIK | None]


def _symbol(ticker: str) -> str:
    return ticker.replace(".", "-") if re.fullmatch(r"[A-Z0-9]+\.[A-Z]", ticker) else ticker


def _update(rows, prior):
    """None is sticky quarantine, including after a symbol disappears and returns."""
    catalog = dict(prior)
    seen = set()
    for ticker, exchange, cik in rows:
        key = _symbol(ticker)
        if (key, exchange) in seen or catalog.setdefault(key, cik) != cik:
            catalog[key] = None
        seen.add((key, exchange))
    return tuple(sorted(catalog.items()))


def _unresolved():
    return PlanningRefused("RC1_ISSUER_UNRESOLVED", "Require current verified operating issuer evidence")


class Snapshot(Contract):
    version: Literal["rc1.sec-issuer/1", "rc1.sec-issuer/2"] = "rc1.sec-issuer/2"
    source: Literal[DIRECTORY] = DIRECTORY
    disclosure: Archive | None = Field(default=None, exclude_if=lambda item: item is None)
    observed: AwareDatetime
    source_sha256: Digest
    adr_sha256: Digest | None
    filings: tuple[Confirmation, ...] = Field(default=(), max_length=64, exclude_if=lambda items: not items)
    cursor: CIK | None = Field(default=None, exclude_if=lambda item: item is None)
    reserved: tuple[CIK, ...] = Field(default=(), max_length=30_000, exclude_if=lambda items: not items)
    rows: tuple[Association, ...] = Field(min_length=1, max_length=30_000)
    anchors: tuple[Anchor, ...] = Field(min_length=1, max_length=50_000)

    @model_validator(mode="after")
    def check(self):
        if (self.observed.utcoffset() != timedelta(0) or _update(self.rows, self.anchors) != self.anchors
                or any(cik == "0000000000" for _, cik in self.anchors)
                or any(not int(cik) for _, _, cik in self.rows)):
            raise ValueError("Invalid issuer observation")
        if self.version == "rc1.sec-issuer/1":
            if not self.disclosure or self.filings or self.reserved or self.cursor:
                raise ValueError("Invalid earlier issuer evidence")
            return self
        if (self.disclosure or self.adr_sha256 or tuple(sorted(set(self.reserved))) != self.reserved
                or "0000000000" in self.reserved):
            raise ValueError("Invalid filing history")
        Reviews(tuple(item.review for item in self.filings))
        if self.cursor and self.cursor not in {item.review.cik for item in self.filings}:
            raise ValueError("Invalid filing cursor")
        for item in self.filings:
            if item.review.cik not in self.reserved or item.fetched and (
                    not item.current(self.observed) or not self._linked(item.review)):
                raise ValueError("Invalid filing association")
        return self

    @cached_property
    def _index(self):
        anchors = dict(self.anchors)
        return {(_symbol(t), venue): cik for t, venue, cik in self.rows
                if cik == anchors.get(_symbol(t))}

    @cached_property
    def _symbols(self):
        return {_symbol(t) for t, _, _ in self.rows}

    def _linked(self, review):
        raw = {_symbol(t) for t, venue, cik in self.rows if cik == review.cik and venue == review.exchange}
        admitted = {s for (s, venue), cik in self._index.items() if cik == review.cik and venue == review.exchange}
        return (raw == admitted == set(review.symbols)
                and all("-" not in s or s.replace("-", "") not in self._symbols for s in raw))

    @cached_property
    def digest(self) -> str:
        return sha256(canonical_json(self.model_dump(mode="json"))).hexdigest()

    def valid_at(self, now: datetime) -> bool:
        return (self.version == "rc1.sec-issuer/2" and isinstance(now, datetime) and now.utcoffset() == timedelta(0)
                and timedelta(0) <= now - self.observed < MAX_AGE)

    @cached_property
    def partial(self) -> bool:
        present = {cik for _, _, cik in self.rows}
        confirmed = {item.review.cik for item in self.filings if item.fetched}
        return (self.version == "rc1.sec-issuer/1" or bool(set(self.reserved) & present - confirmed)
                or any(not item.fetched and not self._symbols.isdisjoint(item.review.symbols) for item in self.filings))

    def resolve(self, asset: figi.Identity, decision: figi.Decision, now: datetime) -> str:
        """Caller binds UUID, venue, symbol and classification to one retained inventory entry."""
        if (not self.valid_at(now) or not isinstance(asset, figi.Identity) or not asset.asset_id.int
                or not valid_paper_symbol(asset.ticker) or asset.exchange not in EXCHANGES
                or not isinstance(decision, figi.Decision) or decision.status != "eligible"
                or not figi._identifier(decision.composite) or not figi._identifier(decision.share_class)
                or decision.kind not in OPERATING | RECEIPTS or decision.broad != figi.TYPES[decision.kind]):
            raise _unresolved()
        symbol = _symbol(asset.ticker)
        venue = EXCHANGES[asset.exchange]
        cik = self._index.get((symbol, venue))
        if not cik:
            raise _unresolved()
        if decision.kind in RECEIPTS or cik in self.reserved or any(
                symbol in item.review.symbols for item in self.filings):
            if not any(item.current(now) and item.review.cik == cik and item.review.exchange == venue
                       and item.review.kind == decision.kind and symbol in item.review.symbols
                       for item in self.filings):
                raise _unresolved()
        return "SEC_CIK:" + cik


def restore(payload: dict, digest: str) -> Snapshot:
    try:
        value = Snapshot.model_validate(payload)
        if value.digest == digest and value.model_dump(mode="json") == payload:
            return value
    except (TypeError, ValueError, RecursionError):
        pass
    raise PlanningRefused("RC1_ISSUER_REFERENCE_INVALID", "Verify the recorded SEC observation and digest")


def _read(client, email, url, accept):
    request = Request(url, headers={"Accept": accept, "User-Agent": f"Stocker-RC1-issuer/1.0 ({email})"})
    try:
        with client.open(request, timeout=4) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError("Unexpected SEC response")
            raw = response.read(LIMIT + 1)
            if getattr(response, "length", None):
                raise HTTPException("Incomplete SEC response")
    except HTTPError as error:
        error.close()
        raise ValueError("SEC read failed") from None
    if len(raw) > LIMIT:
        raise ValueError("Oversized SEC response")
    return raw


def _rows(raw):
    data = json.loads(raw, object_pairs_hook=unique_keys)
    if (not isinstance(data, dict) or data.get("fields") != ["cik", "name", "ticker", "exchange"]
            or not isinstance(data.get("data"), list) or not 1 <= len(data["data"]) <= 30_000):
        raise ValueError("Invalid directory")
    for row in data["data"]:
        if (not isinstance(row, list) or len(row) != 4 or type(row[0]) is not int
                or not 0 < row[0] < 10**10 or not isinstance(row[1], str) or not isinstance(row[2], str)
                or row[3] is not None and not isinstance(row[3], str)):
            raise ValueError("Invalid association")
        yield row[2], row[3], f"{row[0]:010d}", _text(row[1])


def _now():
    return datetime.now(timezone.utc)


def refresh(email: str, prior: Snapshot | None = None, *, reviews=()) -> Snapshot:
    """Maintenance only. Never renew timestamps after a failed or skipped directory read."""
    try:
        if (not isinstance(email, str) or len(email) > 254 or not re.fullmatch(CONTACT, email)
                or ".." in email or ".@" in email):
            raise ValueError("Invalid contact")
        observed = _now()
        if prior is not None and observed <= prior.observed:
            raise ValueError("Issuer observation cannot move backwards")
        client = build_opener(ProxyHandler({}), RefuseRedirects())
        raw = _read(client, email, DIRECTORY, "application/json")
        directory = tuple(_rows(raw))
        rows = tuple(row[:3] for row in directory)
        reviews = Reviews(reviews).root
        reserved = set(prior.reserved if prior else ()) | {r.cik for r in reviews}
        if prior and prior.disclosure:
            reserved.add(prior.disclosure.split("/")[-3].zfill(10))
        fields = dict(observed=observed, source_sha256=sha256(raw).hexdigest(), adr_sha256=None,
                      rows=rows, anchors=_update(rows, prior.anchors if prior else ()), reserved=tuple(sorted(reserved)))
        snapshot = Snapshot(**fields)
        if not reviews:
            return snapshot
        earlier = {item.review.cik: item for item in prior.filings} if prior else {}
        offset = next((i + 1 for i, r in enumerate(reviews) if prior and r.cik == prior.cursor), 0)
        confirmed = {}
        cursor = None
        for review in reviews[offset:] + reviews[:offset]:
            cached = earlier.get(review.cik)
            fetched = None
            if (review.reviewed <= observed < review.reviewed + MAX_AGE and snapshot._linked(review)
                    and all(name == _text(review.issuer) for _, _, cik, name in directory if cik == review.cik)):
                if cached and cached.review == review and cached.current(observed):
                    fetched = cached.fetched
                elif cursor is None:
                    cursor = review.cik
                    try:
                        if review.confirms(_read(client, email, review.url, "text/html")):
                            fetched = observed
                    except (OSError, HTTPException, ValueError, RecursionError):
                        pass
            confirmed[review.cik] = Confirmation(review=review, fetched=fetched)
        return Snapshot(**fields, cursor=cursor, filings=tuple(confirmed[r.cik] for r in reviews))
    except (OSError, HTTPException, ValueError, RecursionError):
        raise PlanningRefused("RC1_ISSUER_SOURCE_UNAVAILABLE", "Check private SEC contact and source") from None
