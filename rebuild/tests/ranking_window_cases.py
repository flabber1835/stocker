"""Consecutive windows from the retained production acceptance test's price recipe."""

from decimal import Decimal
from pathlib import Path

from exchange_calendars import get_calendar

END = "2026-09-30"
SOURCE_CASE = "tests/sentinel/test_current_window_production.py::ready"
CASE = Path(__file__)


def windows():
    days = get_calendar("XNYS").sessions_window(END, -132).strftime("%Y-%m-%d").tolist()
    symbols = ["AAA", "BBB", *(f"S{i:03}" for i in range(3, 26))]
    prices = {}
    for number, symbol in enumerate(symbols, 1):
        closes = [Decimal(50) + index * Decimal("0.2") + number * Decimal("0.03") for index in range(len(days))]
        # Negative freshness on this session must still leave a durable order.
        closes[129] = closes[108] - Decimal("0.1")
        prices[symbol] = [
            {"session": day, "raw_close": str(close * 2), "signal_close": float(close),
             "volume": 1 if symbol == "S025" and index == 126 else 1_000_000}
            for index, (day, close) in enumerate(zip(days, closes))
        ]

    # Retained diagnostic prices from tests/sentinel/fixtures/current_window_go_20260930.json.
    probe = [
        {"session": f"2026-09-{day}", "raw_close": close, "signal_close": float(close), "volume": volume}
        for day, close, volume in ((23, "10.02", 68000), (24, "9.85", 665000), (25, "9.85", 409000),
                                   (28, "9.85", 24200), (29, "9.86", 312000))
    ]
    for index in range(125, len(days)):
        session = days[index]
        first = max(0, index - 126)
        listings = {
            symbol: {
                "ticker": symbol, "issuer_id": "ISSUER-HELD" if symbol == "S025" else symbol,
                "category": "Domestic Common Stock Primary Class", "first_session": days[0],
                "cooling_down": index == 130 and symbol == "S024",
                "bars": prices[symbol][first:index + 1],
            }
            for symbol in symbols
        }
        listings["HELD"] = {
            "ticker": "HELD", "issuer_id": "ISSUER-HELD", "category": "ETF",
            "first_session": days[0],
            "bars": [{"session": session, "raw_close": "100", "signal_close": 100, "volume": 1_000_000}],
        }
        listings["6400999"] = {
            "ticker": "FJDI", "issuer_id": "FJDI|FJDIU", "category": "Domestic Common Stock Primary Class",
            "first_session": "2026-08-04", "last_session": "2026-09-29",
            "bars": [bar for bar in probe if bar["session"] <= session],
        }
        yield {"schema": "stocker.v5-ranking-window/1", "session": session, "securities": listings,
               "held_issuers": {"HELD": "ISSUER-HELD"}}, days[index-4:index]
