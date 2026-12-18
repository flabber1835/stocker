"""Read reviewed US depositary histories without issuing any portfolio effects."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from hashlib import sha256
import json
import re

from stocker_batch import postgres, rc1_evidence, rc1_formation_inputs as inputs
from stocker_batch.planning import PlanningRefused, session_input


@dataclass(frozen=True)
class History:
    body: bytes
    received: str
    approval: str  # Independent digest of the reviewed request and response.


@dataclass(frozen=True)
class Payment:
    work: str
    document: str
    sequence: int
    announced: date
    payable: date
    status: str
    gross: Fraction
    net: Fraction


def _require(ok):
    if not ok:
        raise ValueError("Unsupported depositary notice")


def _object(pairs):
    obj = postgres.unique_keys(pairs)
    _require(not {"error", "errors"} & obj.keys())
    return obj


def _date(value):
    _require(isinstance(value, str) and value.endswith("T00:00:00.000Z"))
    return session_input(value.removesuffix("T00:00:00.000Z"))


def _money(value):
    _require(type(value) in (int, Decimal))
    number = Decimal(value)
    _require(number.is_finite() and number >= 0 and number.adjusted() < 24
             and -21 <= number.as_tuple().exponent <= 23)
    return Fraction(number)


def _read(history, cusip):
    _require(rc1_evidence.valid_cusip(cusip) and type(history.body) is bytes
             and 0 < len(history.body) <= 4 * 1024 * 1024)
    received = datetime.fromisoformat(history.received)
    _require(received.tzinfo == timezone.utc and received.isoformat() == history.received
             and received <= inputs.now())
    url = f"https://adr.api.wsod.com/jpmadr-public/v1/dr/dividends/{cusip}?limit=250&offset=0&announcementFilter=full"
    scope = dict(policy="depositary-usd-1", url=url, received=history.received,
                 sha256=sha256(history.body).hexdigest())
    _require(sha256(postgres.canonical_json(scope)).hexdigest() == history.approval)
    root = json.loads(history.body, parse_float=Decimal, object_pairs_hook=_object,
                      parse_constant=lambda _: _require(False))
    _require(root.keys() == {"data"} and root["data"].keys() == {"items", "pagination"})
    rows = root["data"]["items"]
    page = root["data"]["pagination"]
    _require(type(rows) is list and 0 < len(rows) <= 250 and page["hasMore"] is False
             and page.keys() == {"hasMore", "limit", "offset", "currentItemCount", "totalItems"})
    for name, count in (("limit", 250), ("offset", 0), ("currentItemCount", len(rows)), ("totalItems", len(rows))):
        _require(type(page[name]) is int and page[name] == count)
    for i, row in enumerate(rows, 1):
        _require(type(row["sortOrder"]) is int and row["sortOrder"] == i)
        # Early entries can omit IDs or use empty links. A differently
        # formatted identifier must not evade a cross-date conflict.
        if "workId" in row:
            _require(re.fullmatch("[1-9][0-9]*", row["workId"]))
        _require(row["notices"].keys() <= {"pdf", "xbrl"})
        for link in row["notices"].values():
            _require(link == "" or (re.fullmatch("[0-9a-f]{32}", link) and int(link, 16)))
    return rows, received.date()


def _payment(row, record, cutoff):
    _require(row.keys() == {"workId", "sortOrder", "sequenceNo", "announcementDate", "recordDate",
                            "paymentDate", "ratio", "ratePerDr", "withHoldingAmount", "taxReclaimFee",
                            "dividendFee", "finalDivRatePerDr", "status", "notices", "underlying"})
    work, seq, document = row["workId"], row["sequenceNo"], row["notices"]["pdf"]
    _require(type(seq) is int and seq > 0 and document
             and re.fullmatch("[1-9][0-9]*:[1-9][0-9]*", row["ratio"]))
    announced, payable = _date(row["announcementDate"]), _date(row["paymentDate"])
    _require(record <= payable and announced <= min(cutoff, payable))
    local = row["underlying"]
    _require(local.keys() == {"currency", "currencyPerDr", "exchangeDate", "finalExchangeRate",
                              "recordDate", "paymentDate"})
    _require(re.fullmatch("[A-Z]{3}", local["currency"]) and _money(local["currencyPerDr"]) > 0
             and _money(local["finalExchangeRate"]) > 0 and _date(local["exchangeDate"]) <= announced
             and _date(local["recordDate"]) <= _date(local["paymentDate"]) <= payable)
    gross, net = _money(row["ratePerDr"]), _money(row["finalDivRatePerDr"])
    costs = sum(_money(row[name]) for name in ("withHoldingAmount", "taxReclaimFee", "dividendFee"))
    _require(gross >= net > 0 and gross == net + costs)
    return Payment(work, document, seq, announced, payable, row["status"], gross, net)


def payments(history: History, cusip: str, record: date) -> tuple[Payment, ...]:
    """Return each latest version, including non-final ones, for diagnostics."""
    try:
        rows, cutoff = _read(history, cusip)
        _require(type(record) is date and record <= cutoff)
        works, documents, ratios = {}, {}, set()
        for row in rows:
            if _date(row["recordDate"]) != record:
                continue
            p = _payment(row, record, cutoff)
            ratios.add(row["ratio"])
            _require(documents.setdefault(p.document, p.work) == p.work)
            works.setdefault(p.work, []).append(p)
        _require(len(ratios) == 1)
        for row in rows:
            if _date(row["recordDate"]) != record:
                _require(row.get("workId") not in works and row["notices"].get("pdf") not in documents)
        latest = []
        for work in sorted(works):
            chain = sorted(works[work], key=lambda p: p.sequence)
            _require(chain[0].status == "Initial")
            for old, new in zip(chain, chain[1:]):
                _require(old.sequence < new.sequence and old.announced <= new.announced
                         and old.document == new.document and old.payable == new.payable
                         and old.status != "Final" and new.status in ("Amended", "Final"))
            latest.append(chain[-1])
        return tuple(latest)
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError, RecursionError, InvalidOperation):
        raise PlanningRefused("ADR_HISTORY_UNPROVEN", "Check complete dated depositary notices") from None
