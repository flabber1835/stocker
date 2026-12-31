"""One held observation. Only fixed Trading API reads and a closed, non-monetary result."""
from collections.abc import Callable
from decimal import Decimal, ROUND_DOWN
from email.utils import format_datetime, parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
import json
import re
import ssl
from time import monotonic, time_ns
from uuid import UUID


_ACCOUNT = "/v2/account"
_CONFIG = "/v2/account/configurations"
_POSITIONS = "/v2/positions"
_ORDERS = "/v2/orders?status=open&limit=500"
_ASSET = "/v2/assets/"
_LIMIT = 2 << 20
_RESTRICTIONS = ("account_blocked", "trading_blocked", "transfers_blocked", "trade_suspended_by_user",
                 "shorting_enabled")
_OBLIGATIONS = ("accrued_fees", "pending_transfer_in", "pending_transfer_out",
                "pending_reg_taf_fees", "intraday_adjustments")


class _Blocked(Exception):
    pass


def _require(ok, reason="response"):
    if not ok:
        raise _Blocked(reason)


def _uuid(value) -> bool:
    if type(value) is not str:
        return False
    try:
        uid = UUID(value)
    except ValueError:
        return False
    return bool(uid.int) and str(uid) == value


def _decimal(value) -> Decimal:
    _require(type(value) is str and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,12})?", value))
    return Decimal(value)


def _required(row, *names):
    _require(type(row) is dict)
    _require(all(row.get(k) is not None for k in names), "missing")


def _unique(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs))
    return fields


def _invalid_number(_):
    raise _Blocked("response")


def _inputs(provider, expected, model):
    _require(type(provider) is dict and provider.keys() == {"key", "secret"}
             and type(provider["key"]) is str and re.fullmatch(r"[A-Za-z0-9]{8,128}", provider["key"])
             and type(provider["secret"]) is str and re.fullmatch(r"[!-~]{8,256}", provider["secret"])
             and type(expected) is str and re.fullmatch(r"[A-Za-z0-9]{6,32}", expected)
             and type(model) is dict and type(model.get("deadline")) is int, "input")
    rows = model.get("assets")
    _require(type(rows) is list and 1 <= len(rows) <= 21, "input")
    assets = {}
    for row in rows:
        _require(type(row) is dict and row.keys() == {"id", "symbol"} and _uuid(row["id"])
                 and type(row["symbol"]) is str and re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}", row["symbol"])
                 and row["id"] not in assets and row["symbol"] not in assets.values(), "input")
        assets[row["id"]] = row["symbol"]
    _require("BIL" in assets.values(), "input")
    return assets


class _Reader:
    _host = "api.alpaca.markets"

    def __init__(self, provider, deadline):
        self._expires = deadline
        self._stop = monotonic() + 60
        self._key = provider["key"]
        self._secret = provider["secret"]
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._tls.load_default_certs()
        self._connection = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._close()

    def _close(self):
        connection, self._connection = self._connection, None
        if connection is not None:
            connection.close()

    def remaining(self):
        seconds = min(self._stop - monotonic(), (self._expires - time_ns() // 1_000_000) / 1000)
        _require(seconds > 0, "stale")
        return seconds

    def get(self, path):
        _require(path in (_ACCOUNT, _CONFIG, _POSITIONS, _ORDERS)
                 or (path.startswith(_ASSET) and _uuid(path[len(_ASSET):])), "input")
        return self._get_json(path, _LIMIT)

    def _get_json(self, path, limit):
        # No pipelining or retry. Unexpected connection loss aborts this run.
        timeout = min(8, self.remaining())
        if self._connection is None:
            self._connection = HTTPSConnection(self._host, timeout=timeout, context=self._tls)
        else:
            _require(self._connection.sock is not None, "transport")
            self._connection.sock.settimeout(timeout)
        conn = self._connection
        conn.request("GET", path, headers={"APCA-API-KEY-ID": self._key,
                                          "APCA-API-SECRET-KEY": self._secret})
        response = conn.getresponse()
        try:
            _require(response.status == 200, "transport")
            date = response.getheader("Date")
            _require(type(date) is str and len(date) == 29)
            stamp = parsedate_to_datetime(date)
            _require(format_datetime(stamp, usegmt=True) == date)
            size = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            _require(response.getheader("Content-Encoding", "identity").lower() == "identity"
                     and re.fullmatch(r"application/json(?:;\s*charset=utf-8)?",
                                      response.getheader("Content-Type", ""), re.I | re.ASCII)
                     and all(response.getheader(k) is None for k in (
                         "Link", "X-Next-Page-Token", "Next-Page-Token", "Content-Range", "Trailer",
                         "X-Next-Page", "X-Continuation-Token", "Continuation-Token"))
                     and ((size is None and transfer is not None and transfer.lower() == "chunked" and response.chunked)
                          or (transfer is None and size is not None and re.fullmatch(r"[1-9][0-9]{0,6}", size)
                              and int(size) <= limit)))
            body = response.read(limit + 1)
            _require(abs(time_ns() // 1_000_000 - int(stamp.timestamp()) * 1000) <= 30_000, "stale")
            _require(response.isclosed() and 0 < len(body) <= limit and (size is None or int(size) == len(body))
                     and self._key.encode() not in body and self._secret.encode() not in body)
        finally:
            if response.will_close:
                response.close()
                self._close()
        self.remaining()
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique,
                          parse_float=Decimal, parse_constant=_invalid_number)


def _account(row, expected, report, *, expected_id=None, prior=None):
    _required(row, "id", "account_number")
    _require(_uuid(row["id"]) and row["account_number"] == expected
             and (expected_id is None or row["id"] == expected_id), "identity")
    report["identity"] = True
    # Trading API need not return IRA metadata. Keep operator evidence distinct.
    subtypes = [row[k] for k in ("account_sub_type", "account_subtype", "ira_type") if k in row]
    _require(row.get("account_type", "ira") == "ira" and subtypes in ([], ["roth"]), "subtype")
    if prior is not None:
        _require(row == prior, "changed")
    report["roth"] = "broker" if row.get("account_type") == "ira" and subtypes else "owner"
    _required(row, "status", "currency", "multiplier", "cash", "buying_power", "long_market_value",
              "short_market_value", "equity", *_RESTRICTIONS)
    _require(row["status"] == "ACTIVE" and row["currency"] == "USD"
             and all(row[k] is False for k in _RESTRICTIONS) and _decimal(row["multiplier"]) == 1, "restriction")
    cash = _decimal(row["cash"])
    power = _decimal(row["buying_power"])
    if "missing" in report:  # The 5.11 diagnostics opt in. Earlier wire contracts stay unchanged.
        report["missing"] = sum(1 << bit for bit, name in enumerate(_OBLIGATIONS) if row.get(name) is None)
    items = [_decimal(row[k]) for k in _OBLIGATIONS if row.get(k) is not None]
    if any(items) or min(cash, power) < 0:
        report["obligations"] = "present"
        raise _Blocked("obligations")
    if len(items) == len(_OBLIGATIONS):
        report["obligations"] = "clear"
    return cash, power


def _snapshot(reader, expected, report, prior=None, *, permit_inventory=False):
    row = reader.get(_ACCOUNT)
    previous = None if prior is None else prior[0]
    cash, power = _account(row, expected, report, expected_id=previous and previous["id"], prior=previous)
    config = reader.get(_CONFIG)
    if prior is not None:
        _require(config == prior[1], "changed")
    _required(config, "fractional_trading", "suspend_trade", "max_margin_multiplier")
    _require(config["fractional_trading"] is True
             and config["suspend_trade"] is False and _decimal(config["max_margin_multiplier"]) == 1,
             "configuration")
    positions = reader.get(_POSITIONS)
    _require(type(positions) is list and all(type(p) is dict for p in positions))
    _require(len(positions) <= 100_000, "incomplete")
    report["positions"] = len(positions)
    orders = reader.get(_ORDERS)
    _require(type(orders) is list and all(type(o) is dict for o in orders))
    _require(len(orders) < 500, "incomplete")
    report["orders"] = len(orders)
    if permit_inventory and prior is not None:
        _require((positions, orders) == prior[3:], "changed")
    if not permit_inventory:
        _require(not positions, "positions")
        _require(not orders, "orders")
    if not positions:
        _require(_decimal(row["long_market_value"]) == _decimal(row["short_market_value"]) == 0
                 and _decimal(row["equity"]) == cash, "obligations")
    return row, config, min(cash, power).quantize(Decimal("0.01"), rounding=ROUND_DOWN), positions, orders


def _illustrate(model, capacity, rehearse):
    try:
        outcome = rehearse(model, capacity)
        if (type(outcome) is dict and outcome.keys() == {"funding", "equities", "sleeve"}
                and type(outcome["funding"]) is str and type(outcome["equities"]) is int
                and type(outcome["sleeve"]) is bool):
            if outcome["funding"] == "illustrated":
                _require(capacity > 0 and outcome["equities"] == len(model["assets"]) - 1
                         and (outcome["equities"] or outcome["sleeve"]), "funding")
                return outcome
            if (outcome["funding"] == ("insufficient" if capacity else "unfunded")
                    and not outcome["equities"] and not outcome["sleeve"]):
                return outcome
    except Exception:
        pass
    raise _Blocked("funding")


def observe(provider: dict, expected: str, model: dict, rehearse: Callable) -> dict:
    """Sequential snapshots can veto an illustration. They never establish a broker lock."""
    report = dict(result="blocked", reason="response", identity=False, roth="unknown", obligations="unknown",
                  positions=-1, orders=-1, assets=0, funding="unchecked", equities=0, sleeve=False)
    try:
        assets = _inputs(provider, expected, model)
        with _Reader(provider, model["deadline"]) as reader:
            initial = _snapshot(reader, expected, report)
            for uid, symbol in assets.items():
                asset = reader.get(_ASSET + uid)
                _required(asset, "id", "symbol", "class", "status", "tradable", "fractionable")
                _require(asset["id"] == uid and asset["symbol"] == symbol
                         and asset["class"] == "us_equity" and asset["status"] == "active"
                         and asset["tradable"] is True and asset["fractionable"] is True, "asset")
                report["assets"] += 1
            _snapshot(reader, expected, report, initial)
        reader.remaining()
        outcome = _illustrate(model, initial[2], rehearse)
        reader.remaining()
        report.update(outcome, result="observed", reason="none")
    except _Blocked as blocked:
        report["reason"] = blocked.args[0]
        if report["reason"] == "funding":
            report["funding"] = "model_blocked"
    except (HTTPException, OSError):
        report["reason"] = "transport"
    except Exception:
        # Never surface exception text, broker data or transport internals.
        report["reason"] = "response"
    return report
