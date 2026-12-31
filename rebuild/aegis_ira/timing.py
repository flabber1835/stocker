"""One held December 31 transport measurement. No private rows or trading evidence leave here."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import re
from time import monotonic_ns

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
