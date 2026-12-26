"""Capture public directory leads. Never use a capture before its retrieval time."""
import argparse
import gzip
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from uuid import uuid4

from .directories import _NY, _listings
from .submissions import _Direct


_URLS = {
    "nasdaq": "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt",
    "sec": "https://www.sec.gov/files/company_tickers_exchange.json",
}
_LIMIT = 8_000_000


def _validate(source, raw, retrieved):
    if source == "nasdaq":
        trailer = raw.rstrip().splitlines()[-1].decode()
        local = datetime.strptime(trailer, "File Creation Time: %m%d%Y%H:%M|||||").replace(tzinfo=_NY)
        if local.utcoffset() != local.replace(fold=1).utcoffset() or local > retrieved:
            raise ValueError("Uncertain directory timestamp")
        rows = list(_listings(gzip.compress(raw, compresslevel=0), "", local))
        if len({row[1] for row in rows}) != len(rows):
            raise ValueError("Duplicate Nasdaq symbol")
        created = local.astimezone(UTC).isoformat()
    else:
        doc = json.loads(raw)
        rows = doc["data"]
        if doc["fields"] != ["cik", "name", "ticker", "exchange"] or not isinstance(rows, list):
            raise ValueError("Invalid SEC schema")
        for cik, name, symbol, venue in rows:
            if (type(cik) is not int or cik <= 0 or not isinstance(symbol, str) or not symbol
                    or not isinstance(name, str) or not name or venue is not None and not isinstance(venue, str)):
                raise ValueError("Invalid SEC record")
        created = None
    if len({row[1 if source == "nasdaq" else 2] for row in rows}) < 5000:
        raise ValueError("Insufficient symbol coverage")
    return dict(rows=len(rows), created_utc=created)


def _save(path, raw):
    """Publish complete bytes without replacing even a concurrent writer's file."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        try:
            # Unlike POSIX, rename on Windows fails if the destination exists.
            publish = os.rename if os.name == "nt" else os.link
            publish(tmp.name, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise ValueError("Conflicting content at immutable path")


def collect(root: Path, *, nasdaq_only: bool = False) -> dict:
    if not root.is_absolute():
        raise ValueError("Expected absolute capture directory")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    opener = build_opener(_Direct)
    records, errors = {}, {}
    for source, url in _URLS.items():
        if nasdaq_only and source != "nasdaq":
            continue
        try:
            request = Request(url, headers={"User-Agent": "Testudo Research public directories/1.0"})
            with opener.open(request, timeout=20) as response:
                if response.status != 200 or response.url != url:
                    raise ValueError("Unexpected HTTP response")
                raw = response.read(_LIMIT + 1)
            retrieved = datetime.now(UTC)
            if not raw or len(raw) > _LIMIT:
                raise ValueError("Invalid payload size")
            details = _validate(source, raw, retrieved)
            sha = hashlib.sha256(raw).hexdigest()
            _save(root / sha, raw)
            records[source] = dict(url=url, sha256=sha, retrieved_utc=retrieved.isoformat(), **details)
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, RecursionError) as exc:
            if isinstance(exc, HTTPError):
                exc.close()
            errors[source] = dict(error=type(exc).__name__, status=getattr(exc, "code", None))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    report = dict(scope="LEADS ONLY", records=records, errors=errors)
    _save(root / f"{stamp}-{uuid4().hex}.json", json.dumps(report, sort_keys=True).encode())
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--nasdaq-only", action="store_true", help="Skip all SEC requests")
    os.umask(0o077)
    args = parser.parse_args()
    result = collect(args.output, nasdaq_only=args.nasdaq_only)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(bool(result["errors"])))
