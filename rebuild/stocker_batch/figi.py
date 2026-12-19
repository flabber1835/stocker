"""Classify active US listings with the OpenFIGI v3 mapping service."""

import json
import os
import re
import time
from http.client import HTTPException
from typing import Literal
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from uuid import UUID

from .alpaca_paper import RefuseRedirects, parse_nonzero_uuid
from .paper_orders import valid_paper_symbol
from .planning import Contract, PlanningRefused
from .postgres import canonical_json, unique_keys
from .ranking import Name

POLICY = "rc1-us-equity-v1"
TYPES = {
    "Common Stock": "Common Stock", "Royalty Trst": "Common Stock",
    "ADR": "Depositary Receipt", "GDR": "Depositary Receipt", "NY Reg Shrs": "Depositary Receipt",
    "MLP": "Partnership Shares", "Ltd Part": "Partnership Shares",
    "REIT": "REIT", "Closed-End Fund": "Mutual Fund",
}


class Identity(Contract):
    asset_id: UUID
    ticker: Name
    exchange: Name

    def query(self):
        return dict(idType="TICKER", idValue=self.ticker.replace(".", "/"), exchCode="US",
                    marketSecDes="Equity", includeUnlistedEquities=False)


class Decision(Contract):
    status: Literal["eligible", "excluded", "unresolved"]
    composite: str | None = None
    share_class: str | None = None
    kind: str | None = None
    broad: str | None = None


def inventory(rows: list[dict]) -> tuple[Identity, ...]:
    assets, symbols, selected = set(), set(), []
    if not isinstance(rows, list):
        raise PlanningRefused("RC1_INVENTORY_INVALID", "Expected an Alpaca asset list")
    for row in rows:
        if not isinstance(row, dict):
            raise PlanningRefused("RC1_INVENTORY_INVALID", "Missing asset record")
        identifier = parse_nonzero_uuid(row.get("id"))
        symbol, exchange = row.get("symbol"), row.get("exchange")
        if (not identifier or identifier in assets or not isinstance(symbol, str) or not symbol
                or symbol in symbols or not isinstance(exchange, str) or not exchange.strip()
                or not row.get("class") or not row.get("status")):
            raise PlanningRefused("RC1_INVENTORY_INVALID", "Duplicate or incomplete listing identity")
        assets.add(identifier)
        symbols.add(symbol)
        if row["class"] == "us_equity" and row["status"] == "active" and exchange != "OTC":
            if not valid_paper_symbol(symbol):
                raise PlanningRefused("RC1_INVENTORY_INVALID", "Unsupported ticker")
            selected.append(Identity(asset_id=identifier, ticker=symbol, exchange=exchange))
    if not selected:
        raise PlanningRefused("RC1_INVENTORY_EMPTY", "Expected a nonempty active market")
    return tuple(sorted(selected, key=lambda item: item.ticker))


def unavailable():
    return PlanningRefused("RC1_FIGI_UNAVAILABLE", "Retry the incomplete OpenFIGI batch")


def invalid_response():
    return PlanningRefused("RC1_FIGI_RESPONSE_INVALID", "Review the OpenFIGI batch response")


def _identifier(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Z0-9]{12}", value) is not None


def decide(asset: Identity, result: dict) -> Decision:
    if not isinstance(result, dict) or "error" in result:
        raise invalid_response()
    rows = result.get("data")
    unresolved = Decision(status="unresolved")
    if "warning" in result:
        if rows is not None or not isinstance(result["warning"], str) or not result["warning"].strip():
            raise invalid_response()
        return unresolved
    if not isinstance(rows, list) or not rows:
        raise invalid_response()
    unique = set()
    for row in rows:
        if not isinstance(row, dict):
            raise invalid_response()
        key = tuple(row.get(field) for field in ("compositeFIGI", "shareClassFIGI", "securityType", "securityType2"))
        composite, share, kind, broad = key
        warrant = (kind, broad) == ("Equity WRT", "Warrant")
        if (row.get("ticker") != asset.ticker.replace(".", "/") or row.get("marketSector") != "Equity"
                or row.get("exchCode") != "US" or not _identifier(composite)
                or not (_identifier(share) or (warrant and share is None))
                or not all(isinstance(v, str) and v.strip() for v in (kind, broad))):
            return unresolved
        unique.add(key)
    if len(unique) != 1:
        return unresolved
    (composite, share, kind, broad), = unique
    eligible = share is not None and TYPES.get(kind) == broad
    return Decision(status="eligible" if eligible else "excluded", composite=composite,
                    share_class=share, kind=kind, broad=broad)


class Mapper:
    def __init__(self):
        self._key = os.getenv("OPENFIGI_API_KEY", "").strip()
        self.batch_size = 100 if self._key else 10
        self._delay = 0.31 if self._key else 2.5
        self._next = 0.0
        self._http = build_opener(RefuseRedirects)

    def lookup(self, batch: tuple[Identity, ...]) -> tuple[Decision, ...]:
        if not 1 <= len(batch) <= self.batch_size:
            raise ValueError("OpenFIGI batch size outside limits")
        request = Request("https://api.openfigi.com/v3/mapping", data=canonical_json([a.query() for a in batch]),
                          headers={"Content-Type": "application/json"})
        if self._key:
            request.add_unredirected_header("X-OPENFIGI-APIKEY", self._key)
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = time.monotonic() + self._delay
        try:
            with self._http.open(request, timeout=20) as response:
                body = response.read(4_000_001)
                if len(body) > 4_000_000:
                    raise invalid_response()
                if getattr(response, "length", None):
                    raise HTTPException("Incomplete OpenFIGI response")
            rows = json.loads(body, object_pairs_hook=unique_keys)
        except HTTPError as err:
            if err.code in (401, 403):
                raise PlanningRefused("RC1_FIGI_ACCESS_DENIED", "Check OpenFIGI batch access") from None
            if err.code in (408, 429) or 500 <= err.code < 600:
                raise unavailable() from None
            raise invalid_response() from None
        except (OSError, HTTPException):
            raise unavailable() from None
        except (ValueError, RecursionError):
            raise invalid_response() from None
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise invalid_response()
        return tuple(decide(asset, row) for asset, row in zip(batch, rows, strict=True))
