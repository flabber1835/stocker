"""Fixed market-data requests with independent credentials and no account binding."""

from http.client import HTTPException, HTTPSConnection
import re
from time import monotonic, sleep
from urllib.parse import parse_qsl
from uuid import UUID

from deploy import aegis_context as context, aegis_supplement as extra
from stocker_batch import aegis_exchange as exchange, alpaca_data, rc1_actions, rc1_evidence
from stocker_batch.aegis_books import require


_DIRECTORY = "api.alpaca.markets"
_INVENTORY = "/v2/assets?status=active&asset_class=us_equity"
_MAPPING = "api.openfigi.com"
_BARS = "/v2/stocks/bars"


def _identity(value):
    try:
        parsed = UUID(value)
        return bool(parsed.int and str(parsed) == value)
    except ValueError:
        return False


def _complete_listing(response, size):
    for field in ("Content-Range", "Link", "Next-Page-Token", "X-Next-Page-Token",
                  "X-Next-Page", "X-Continuation-Token", "Continuation-Token"):
        require(response.getheader(field, None) is None)
    length = response.getheader("Content-Length", None)
    transfer = response.getheader("Transfer-Encoding", None)
    # HTTPResponse.read consumes the final chunk or raises IncompleteRead.
    require((transfer is None and length == str(size)) or
            (length is None and transfer and transfer.lower() == "chunked" and response.chunked))


def _data(path):
    route, sep, query = path.partition("?")
    require(sep and route in (_BARS, rc1_actions.PATH))
    pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=12)
    values = dict(pairs)
    require(len(pairs) == len(values) and all(values.values()))
    if route == _BARS:
        mandatory = {"symbols", "timeframe", "start", "end", "feed", "asof", "limit", "adjustment"}
        require(mandatory <= values.keys() <= mandatory | {"page_token", "currency"}
                and values["feed"] == "sip" and values["timeframe"] == "1Day"
                and values["asof"] == "-" and values["adjustment"] in ("raw", "split", "all", "dividend"))
    else:
        mandatory = {"start", "end", "data_quality", "limit"}
        require(mandatory <= values.keys() <= mandatory | {"page_token"} and values["data_quality"] == "all")


def _public(host, path):
    if host == exchange.HOST:
        require(path == exchange.FEED or re.fullmatch(r"/TraderNews\.aspx\?id=ECA[0-9]{4}-[0-9]{1,5}", path))
    else:
        require(host == context._UST and re.fullmatch(
            r"/resource-center/data-chart-center/interest-rates/daily-treasury-rates\.csv/([0-9]{4})/all"
            r"\?type=daily_treasury_yield_curve&field_tdr_date_value=\1&page&_format=csv", path))


class MarketProvider:
    """Explicit market access only. Never use the personal profile or a configured proxy."""

    def __init__(self, key_id: str, secret: str):
        require(all(type(value) is str and re.fullmatch(r"[!-~]{1,4096}", value) for value in (key_id, secret)))
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        self._next = {}

    def _request(self, host, path, *, mapping=None):
        require(0 < len(path) <= 16384 and re.fullmatch(r"[!-~]+", path) and "#" not in path and "\\" not in path)
        headers, limit = {}, context._LIMIT
        if mapping is not None:
            require(host == _MAPPING and path == "/v3/mapping" and type(mapping) is bytes
                    and 0 < len(mapping) <= 65536)
            headers = {"Content-Type": "application/json"}
            limit = 4_000_000
        elif host == extra.DATA:
            _data(path)
            headers, limit = self._headers, alpaca_data.MAX_RESPONSE_BYTES
        elif host == _DIRECTORY:
            code = path.removeprefix(extra.ASSET)
            require(path == _INVENTORY or path.startswith(extra.ASSET)
                    and (rc1_evidence.valid_cusip(code) or _identity(code)))
            headers = self._headers
            if path == _INVENTORY:
                limit = alpaca_data.MAX_RESPONSE_BYTES
        else:
            _public(host, path)

        if headers:
            delay = self._next.get(host, 0) - monotonic()
            if delay > 0:
                sleep(delay)
            self._next[host] = monotonic() + (2.5 if mapping is not None else 0.32)
        connection = HTTPSConnection(host, timeout=12)
        try:
            connection.request("POST" if mapping is not None else "GET", path, body=mapping, headers=headers)
            response = connection.getresponse()
            require(response.status == 200 and response.getheader("Content-Encoding", "identity") == "identity")
            raw = response.read(limit + 1)
            require(0 < len(raw) <= limit and not response.length
                    and all(value.encode() not in raw for value in self._headers.values()))
            if host == _DIRECTORY:
                _complete_listing(response, len(raw))
            return raw
        except (HTTPException, OSError, ValueError):
            raise context.SourceUnavailable("Market source unavailable") from None
        finally:
            connection.close()

    def listings(self) -> bytes:
        return self._request(_DIRECTORY, _INVENTORY)

    def listing(self, cusip: str) -> bytes:
        require(rc1_evidence.valid_cusip(cusip))
        return self._request(_DIRECTORY, extra.ASSET + cusip)

    def retirement(self, asset_id: UUID) -> bytes:
        require(isinstance(asset_id, UUID) and asset_id.int)
        return self._request(_DIRECTORY, extra.ASSET + str(asset_id))

    def mapping(self, payload: bytes) -> bytes:
        return self._request(_MAPPING, "/v3/mapping", mapping=payload)

    def market(self, path: str) -> bytes:
        return self._request(extra.DATA, path)

    def public(self, host: str, path: str) -> bytes:
        _public(host, path)
        return self._request(host, path)
