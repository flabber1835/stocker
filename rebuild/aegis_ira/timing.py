"""One held December 31 transport measurement. No private rows or trading evidence leave here."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime, parsedate_to_datetime
import json
import re
from time import monotonic_ns
import zlib

from . import evidence, observer
from .observer import _require


_DIRECTORY = "/v2/assets?status=active&asset_class=us_equity"
_MAX_BYTES = 9_999_999
_AUXILIARY = (observer._CONFIG, observer._POSITIONS, observer._ORDERS)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _Conflict(Exception):
    pass


class _Prepared(evidence._AccountReader):
    """One verified TLS handshake. Never fall back to the reader's lazy connection path."""

    def connect(self):
        _require(self._connection is None)
        self._connection = observer.HTTPSConnection(self._host, timeout=min(8, self.remaining()), context=self._tls)
        self._connection.auto_open = 0  # http.client must not reconnect on send.
        self._connection.connect()
        self.remaining()

    def socket(self):
        conn = self._connection
        _require(conn is not None and not conn.auto_open and conn.sock is not None and conn.sock.fileno() >= 0)
        return conn.sock

    def _get_json(self, path, limit):
        self.socket()
        return super()._get_json(path, limit)


def _directory(rows, targets):
    """Bind symbols in both directions, including ambiguous aliases on unrelated rows."""
    _require(type(rows) is list and len(targets) <= len(rows) <= 100_000)
    names, index = set(), {}
    selected = set(targets.values())
    for row in rows:
        _require(type(row) is dict and row["class"] == "us_equity" and row["status"] == "active")
        uid, symbol = row["id"], row["symbol"]
        _require(observer._uuid(uid) and row.get("asset_id", uid) == uid
                 and row.get("asset_class", row["class"]) == row["class"])
        _require(type(symbol) is str and re.fullmatch(r"[!-~]{1,64}", symbol)
                 and uid not in index and symbol.upper() not in names)
        if uid in targets or symbol.upper() in selected:
            _require(targets.get(uid) == symbol and row["tradable"] is True and row["fractionable"] is True)
        index[uid] = symbol
        names.add(symbol.upper())
    _require(targets.keys() <= index.keys())
    return index


def _batch(pool, readers, expected, targets, close, prior=None):
    account, directory, activity, *others = readers
    row = account.get(observer._ACCOUNT)
    verified = {"missing": -1, "obligations": "unknown"}
    previous = prior[0] if prior is not None else None
    try:
        cash, power = observer._account(row, expected, verified, expected_id=previous and previous["id"],
                                        prior=previous)
    except observer._Blocked as exc:
        if exc.args in (("identity",), ("subtype",)):
            raise _Conflict from None
        raise
    _require(verified["missing"] in (0, 2, 4, 6) and min(cash, power) >= Decimal("0.01")
             and abs(cash - power) <= 1 and row["id"] not in targets and expected not in targets.values())

    # Each connection has just one owner at a time. No auxiliary GET precedes the identity check.
    bulk = pool.submit(directory._get_json, _DIRECTORY, _MAX_BYTES)
    page = pool.submit(activity.activity, close)
    requests = {path: pool.submit(reader.get, path) for reader, path in zip(others, _AUXILIARY, strict=True)}
    replies = {observer._ACCOUNT: row, **{key: future.result() for key, future in requests.items()}}
    # Reuse the 5.15 snapshot checks on the finished responses without reissuing any request.
    snapshot = observer._snapshot(replies, expected, verified, prior)
    _require(not evidence._activities(page.result()))
    return snapshot, _directory(bulk.result(), targets)


def _clock(row, schedule, sent, expires):
    received = evidence._now()
    _require(type(row) is dict and sent <= received)
    stamp, opening, closing = (evidence._timestamp(row.get(k), "clock")
                               for k in ("timestamp", "next_open", "next_close"))
    _require(row.get("is_open") is True and schedule.start <= stamp < min(schedule.end, expires)
             and opening == schedule.later_open and closing == schedule.end)
    # A slow clock GET is itself a timing failure. Still report it if the broker time
    # is consistent with that request. Keep the normal receipt check for fast replies.
    lower = sent if received - sent > evidence._FRESH else received
    _require(lower - evidence._FRESH <= stamp <= received + evidence._FRESH)


def _tick(start, previous, expires):
    now, tick = evidence._now(), monotonic_ns()
    _require(previous[0] <= now < expires and previous[1] < tick < start[1] + 60_000_000_000)
    elapsed = timedelta(microseconds=(tick - start[1]) // 1000)
    _require(abs(now - start[0] - elapsed) <= evidence._FRESH)
    return now, tick


def _ms(begin, end):
    return (end[1] - begin[1] + 999_999) // 1_000_000


def _measure(provider, expected, model, stack):
    targets = observer._inputs(provider, expected, model)
    _require(model["close"] == "2026-12-30" and model["next"] == "2026-12-31")
    schedule = evidence._Schedule(model)
    evidence._marks(model, targets, schedule.day)
    pinned = deepcopy(model)
    expires = _EPOCH + timedelta(milliseconds=model["deadline"])
    cutoff = schedule.end - timedelta(minutes=2)
    start = evidence._now(), monotonic_ns()
    _require(schedule.start <= start[0] < cutoff and start[0] < expires <= start[0] + timedelta(seconds=65))
    readers = [stack.enter_context(_Prepared(provider, pinned["deadline"])) for _ in range(6)]
    pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(readers)))
    for handshake in [pool.submit(reader.connect) for reader in readers]:
        handshake.result()
    _require(len({id(reader.socket()) for reader in readers}) == len(readers) and model == pinned)
    data = _tick(start, start, expires)
    _require(data[0] < cutoff)
    snapshot, index = _batch(pool, readers, expected, targets, schedule.prior)
    first = _tick(start, data, expires)
    _, again = _batch(pool, readers, expected, targets, schedule.prior, snapshot)
    _require(index == again)
    second = _tick(start, first, expires)
    _clock(readers[0].clock(), schedule, second[0], expires)
    _require(model == pinned)
    finish = _tick(start, second, expires)
    read_ms = _ms(data, finish)
    return dict(calls=13, assets=len(targets), rows1=len(index), rows2=len(again),
                setup_ms=_ms(start, data), first_ms=_ms(data, first), second_ms=_ms(first, second),
                clock_ms=_ms(second, finish), read_ms=read_ms, total_ms=_ms(start, finish), passed=read_ms <= 2000)


def measure(provider: dict, expected: str, model: dict) -> dict:
    """Only a verified timing summary or a protective identity signal may cross the guest boundary."""
    conflict = False
    try:
        with ExitStack() as stack:
            try:
                return _measure(provider, expected, model, stack)
            except _Conflict:
                conflict = True  # A subsequent connection close error must not erase this signal.
    except Exception:
        pass
    if conflict:
        return {"conflict": True}
    raise ValueError("Roth timing observation blocked")


def _probe_headers(response, requested):
    """HTTPResponse joins repeated fields with commas. Accept only single, unambiguous values."""
    _require(response.status == 200 and not response.will_close)
    field = response.getheader
    date = field("Date")
    _require(type(date) is str and len(date) == 29)
    stamp = parsedate_to_datetime(date)
    _require(format_datetime(stamp, usegmt=True) == date)
    size, transfer = field("Content-Length"), field("Transfer-Encoding")
    coding = field("Content-Encoding", "identity").lower()
    _require(coding in ("identity", requested)
             and re.fullmatch(r"application/json(?:;[ \t]*charset=utf-8)?", field("Content-Type", ""), re.I | re.ASCII)
             and all(field(key) is None for key in (
                 "Link", "Location", "X-Next-Page-Token", "Next-Page-Token", "Content-Range", "Trailer",
                 "X-Next-Page", "X-Continuation-Token", "Continuation-Token")))
    if size is None:
        _require(transfer is not None and transfer.lower() == "chunked" and response.chunked)
    else:
        _require(transfer is None and not response.chunked and re.fullmatch(r"[1-9][0-9]{0,6}", size)
                 and int(size) <= _MAX_BYTES)
    return stamp, size, coding == "gzip"


def _probe_decode(raw, compressed, reader, targets):
    if compressed:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(raw, _MAX_BYTES + 1)
        _require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail)
    _require(0 < len(raw) <= _MAX_BYTES and reader._key.encode() not in raw and reader._secret.encode() not in raw)
    rows = json.loads(raw.decode("utf-8"), object_pairs_hook=observer._unique,
                      parse_float=Decimal, parse_constant=observer._invalid_number)
    # _directory verifies the entire selected UUID/symbol mapping against the same pinned targets.
    return len(_directory(rows, targets)), len(raw)


def _probe(provider, expected, model, stack):
    targets = observer._inputs(provider, expected, model)
    _require(model["close"] == "2026-12-31" and model["next"] == "2027-01-04")
    schedule = evidence._Schedule(model)
    evidence._marks(model, targets, schedule.day)
    pinned = deepcopy(model)
    deadline = _EPOCH + timedelta(milliseconds=pinned["deadline"])
    expires = min(deadline, datetime(2027, 1, 1, 8, tzinfo=UTC))
    start = evidence._now(), monotonic_ns()
    _require(datetime(2026, 12, 31, 21, 47, tzinfo=UTC) <= start[0] < expires
             and deadline <= start[0] + timedelta(seconds=65))
    limit_ns = (expires - start[0]) // timedelta(microseconds=1) * 1000
    marks = [start]

    def mark():
        _require(model == pinned and reader.socket() is sock)
        tick = _tick(start, marks[-1], expires)
        _require(tick[1] - start[1] < limit_ns)
        marks.append(tick)

    reader = stack.enter_context(_Prepared(provider, (expires - _EPOCH) // timedelta(milliseconds=1)))
    reader.connect()
    sock = reader.socket()
    mark()
    row = reader.get(observer._ACCOUNT)
    verified = {"missing": -1, "obligations": "unknown"}
    try:
        cash, power = observer._account(row, expected, verified)
    except observer._Blocked as exc:
        if exc.args in (("identity",), ("subtype",)):
            raise _Conflict from None
        raise
    _require(verified["missing"] in (0, 2, 4, 6) and min(cash, power) >= Decimal("0.01")
             and abs(cash - power) <= 1 and row["id"] not in targets and expected not in targets.values()
             and observer._decimal(row["long_market_value"]) == observer._decimal(row["short_market_value"]) == 0
             and observer._decimal(row["equity"]) == cash)
    mark()
    conn = reader._connection

    def fetch(requested):
        sock.settimeout(min(8, reader.remaining()))
        conn.request("GET", _DIRECTORY, headers={"APCA-API-KEY-ID": reader._key,
                                                 "APCA-API-SECRET-KEY": reader._secret,
                                                 "Accept-Encoding": requested})
        response = conn.getresponse()
        stamp, size, compressed = _probe_headers(response, requested)
        mark()
        _require(abs(marks[-1][0] - stamp) <= timedelta(seconds=30))
        sock.settimeout(min(8, reader.remaining()))
        body = response.read(_MAX_BYTES + 1)
        mark()
        _require(type(body) is bytes and response.isclosed() and 0 < len(body) <= _MAX_BYTES
                 and (size is None or len(body) == int(size))
                 and abs(marks[-1][0] - stamp) <= timedelta(seconds=30))
        count, decoded = _probe_decode(body, compressed, reader, targets)
        mark()
        return count, compressed, len(body), decoded

    first, _, bytes1, _ = fetch("identity")
    second, compressed, bytes2, decoded2 = fetch("gzip")
    _require(first == second)
    setup, account, h1, b1, v1, h2, b2, v2 = (_ms(a, b) for a, b in zip(marks, marks[1:]))
    return dict(calls=3, assets=len(targets), rows1=first, rows2=second, gzip=compressed,
                setup_ms=setup, account_ms=account, headers1_ms=h1, body1_ms=b1, validate1_ms=v1,
                headers2_ms=h2, body2_ms=b2, validate2_ms=v2, bytes1=bytes1, bytes2=bytes2,
                decoded2=decoded2, total_ms=_ms(start, marks[-1]))


def directory_probe(provider: dict, expected: str, model: dict) -> dict:
    """One held comparison, with no account identifiers or directory contents in the result."""
    conflict = False
    try:
        with ExitStack() as stack:
            try:
                return _probe(provider, expected, model, stack)
            except _Conflict:
                conflict = True
    except Exception:
        pass
    if conflict:
        return {"conflict": True}
    raise ValueError("Roth directory observation blocked")
