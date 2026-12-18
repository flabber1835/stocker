"""Independent, market-wide SEC filing alerts for the offline RC1 rehearsal."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPException
import json
import re
import time
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

from .alpaca_paper import RefuseRedirects
from .planning import PlanningRefused, session_input
from .json_fields import unique_keys

PHRASES = ("warrant dividend", "distribution of warrants", "distribution of rights",
           "spin-off dividend", "special dividend")
FORMS = ("8-K", "6-K")
SEARCH = "https://efts.sec.gov/LATEST/search-index?"
LIMIT = 4_000_000


def unavailable():
    return PlanningRefused("RC1_INDEPENDENT_SOURCE_INCOMPLETE", "Check the independent source response")


class PublicData:
    """GET only, without the authenticated broker client or any redirect."""

    def __init__(self):
        self._http = build_opener(RefuseRedirects)
        self._next = 0.

    def read(self, url: str) -> dict:
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next = time.monotonic() + .35
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "Stocker-RC1/1.0"})
        try:
            with self._http.open(request, timeout=20) as response:
                raw = response.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise unavailable()
            data = json.loads(raw, object_pairs_hook=unique_keys, parse_float=Decimal)
        except (OSError, HTTPException, ValueError, RecursionError):
            raise unavailable() from None
        if not isinstance(data, dict) or "error" in data:
            raise unavailable()
        return data


@dataclass(frozen=True)
class Notice:
    cik: str
    accession: str
    filed: date
    phrases: tuple[str, ...]


def _cik(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9]{10}", value)) and int(value) > 0


def _results(source, phrase, start, end):
    params = dict(q=f'"{phrase}"', forms=",".join(FORMS), dateRange="custom", startdt=start, enddt=end)
    envelope = source.read(SEARCH + urlencode(params, quote_via=quote))
    filters = [{"terms": {"root_forms": list(FORMS)}},
               {"range": {"file_date": {"gte": start, "lte": end}}}]
    query = dict(must=[{"match_phrase": {"doc_text": phrase}}], must_not=[], should=[], filter=filters)
    shards, hits = envelope["_shards"], envelope["hits"]
    rows = hits["hits"]
    if (envelope["timed_out"] is not False or envelope["query"]["query"] != {"bool": query}
            or envelope["query"]["from"] != 0 or shards["failed"] != 0
            or not 0 < shards["successful"] == shards["total"] or not isinstance(rows, list)
            or hits["total"] != {"relation": "eq", "value": len(rows)}):
        raise unavailable()
    return rows


def scan(source: PublicData, session: date, issuers: set[str]) -> tuple[Notice, ...]:
    if not issuers:
        return ()
    if not all(_cik(cik) for cik in issuers):
        raise PlanningRefused("RC1_ISSUER_INVALID", "Require dated ten-digit SEC issuer identifiers")
    first, last = session - timedelta(days=31), session - timedelta(days=1)
    grouped = defaultdict(set)
    dates = {}
    try:
        for phrase in PHRASES:
            seen = set()
            for hit in _results(source, phrase, str(first), str(last)):
                row = hit["_source"]
                ciks, accession = row["ciks"], row["adsh"]
                when = session_input(row["file_date"])
                if (not isinstance(ciks, list) or not ciks or not all(_cik(c) for c in ciks)
                        or not re.fullmatch("[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                        or not hit["_id"].startswith(accession + ":") or hit["_id"] in seen
                        or not first <= when <= last or dates.setdefault(accession, when) != when
                        or row["form"] not in ("8-K", "8-K/A", "6-K", "6-K/A")):
                    raise unavailable()
                seen.add(hit["_id"])
                for cik in issuers.intersection(ciks):
                    grouped[cik, accession].add(phrase)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise unavailable() from None
    return tuple(Notice(c, a, dates[a], tuple(sorted(matches)))
                 for (c, a), matches in sorted(grouped.items()))
