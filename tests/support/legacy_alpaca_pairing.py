"""Exact matcher from local PAPER release 95ff5d48b for differential replay."""
from math import isfinite

from sentinel.feed.alpaca_observation import _day
from sentinel.feed.alpaca_transport import AlpacaTransportRefused


def bar_page_rows(page, *, symbols: set[str], sessions: set[str]):
    """Validate one complete price page without assuming symbol order."""
    if not isinstance(page, dict):
        raise AlpacaTransportRefused("bar page is not an object")
    rows = {}
    for symbol, records in page.items():
        if symbol not in symbols or not isinstance(records, list):
            raise AlpacaTransportRefused("bar page contains unexpected security")
        for record in records:
            if not isinstance(record, dict):
                raise AlpacaTransportRefused("bar record is not an object")
            day = _day(record.get("t"))
            if day not in sessions or (symbol, day) in rows:
                raise AlpacaTransportRefused("bar is outside axis or duplicated")
            for field in ("o", "c", "v"):
                value = record.get(field)
                if (not isinstance(value, (int, float)) or isinstance(value, bool)
                        or not isfinite(value) or (value <= 0 if field != "v" else value < 0)):
                    raise AlpacaTransportRefused("bar has invalid economic domains")
            rows[(symbol, day)] = {"open": record["o"], "close": record["c"],
                                   "volume": record["v"]}
    return rows


def paired_month(raw, adjusted, *, symbols: set[str], sessions: set[str]):
    """Preserve raw prices plus independent adjustment evidence per key."""
    left = bar_page_rows(raw, symbols=symbols, sessions=sessions)
    right = bar_page_rows(adjusted, symbols=symbols, sessions=sessions)
    absent = set(left) ^ set(right)
    rows = []
    for symbol, day in sorted(set(left) & set(right), key=lambda key: (key[1], key[0])):
        bar = left[(symbol, day)]
        rows.append({"ticker": symbol, "date": day, "open": bar["open"],
                     "close": bar["close"], "closeunadj": bar["close"],
                     "volume": bar["volume"], "adjusted_close": right[(symbol, day)]["close"]})
    return rows, absent
