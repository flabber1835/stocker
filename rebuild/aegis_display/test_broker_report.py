"""Offline PAPER adapter tests with synthetic responses and no credentials."""

from datetime import date, datetime
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import UUID


spec = importlib.util.spec_from_file_location("broker_report", Path(__file__).with_name("broker_report.py"))
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

PAPER = UUID(int=1)
FIRST = date(2026, 12, 29)
NOW = datetime.fromisoformat("2026-12-30T20:10:00+00:00")
BEFORE = datetime.fromisoformat("2026-12-29T04:55:00+00:00")  # still Monday in New York
PATH = "/v2/account/activities/FILL?direction=desc&page_size=60"


def item(**changes):
    return dict(asset_id=str(UUID(int=2)), symbol="ZZTEST.A", asset_class="us_equity", side="long",
                qty="1.500000001", qty_available="1", market_value="35") | changes


def fill(**changes):
    return dict(id="exec-1", activity_type="FILL", order_id=str(UUID(int=3)), type="fill",
                transaction_time="2026-12-29T14:30:40.188211552Z", symbol="ZZTEST.A",
                qty="0.500000001", cum_qty="1.500000001", price="20.20", side="buy") | changes


class Client:
    def __init__(self, now=NOW):
        self.account_id = PAPER
        self.calls = []
        self.data = {
            "/v2/account": dict(id=str(PAPER), status="ACTIVE", currency="USD", account_number="private"),
            "/v2/clock": dict(timestamp=now.isoformat()),
            "/v2/positions": [],
            PATH: [],
        }

    def request(self, path):
        self.calls.append(path)
        return self.data[path]


class BrokerReport(unittest.TestCase):
    def setUp(self):
        self.mandate = SimpleNamespace(first=FIRST, paper=PAPER)

    def read(self, client, now=NOW):
        return report.account(client, self.mandate, now)

    def test_observe_flat_cold_start_even_before_first_open(self):
        client = Client(BEFORE)
        client.data[PATH] = [fill(transaction_time="2026-12-24T14:42:01Z")]
        self.assertEqual(self.read(client, BEFORE), dict(positions=[], fills=[]))
        self.assertEqual(client.calls, ["/v2/account", "/v2/clock", "/v2/positions", PATH])

    def test_prior_day_trading_or_positions_prevent_false_flat_start(self):
        for path, row in [(PATH, fill(transaction_time="2026-12-28T09:30:00-05:00")),
                          ("/v2/positions", item())]:
            client = Client(BEFORE)
            client.data[path] = [row]
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.read(client, BEFORE)

    def test_only_post_start_executions_use_individual_quantities_and_new_york_dates(self):
        client = Client()
        client.data["/v2/positions"] = [item(qty="1.250000001")]
        client.data[PATH] = [
            fill(id="exec-0", type="partial_fill", qty="1", cum_qty="1",
                 transaction_time="2026-12-29T09:30:37-05:00"),
            fill(),
            fill(id="exec-2", side="sell", qty="0.25", order_id=str(UUID(int=4)),
                 transaction_time="2026-12-30T20:00:00Z"),
            fill(id="exec-old", transaction_time="2026-12-29T04:59:59Z"),
        ]
        self.assertEqual(self.read(client), {
            "positions": [dict(symbol="ZZTEST.A", shares="1.250000001")],
            "fills": [
                dict(day="2026-12-30", symbol="ZZTEST.A", side="SELL", shares="0.25"),
                dict(day="2026-12-29", symbol="ZZTEST.A", side="BUY", shares="0.500000001"),
                dict(day="2026-12-29", symbol="ZZTEST.A", side="BUY", shares="1"),
            ],
        })

    def test_account_binding_before_reading_holdings(self):
        client = Client()
        client.account_id = UUID(int=5)
        with self.assertRaises(ValueError):
            self.read(client)
        self.assertEqual(client.calls, [])
        for bad in [dict(id=str(UUID(int=6))), dict(status="CLOSED"), dict(currency="EUR"), dict(id="private")]:
            client = Client()
            client.data["/v2/account"].update(bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^Invalid PAPER observation$"):
                self.read(client)
            self.assertEqual(client.calls, ["/v2/account"])

    def test_clock_bound_and_market_day(self):
        for now, clock in [(NOW, "2026-12-30T20:07:59Z"), (NOW, "2026-12-30T20:12:01Z"),
                           (NOW, "2026-12-30T20:10:00"),
                           (datetime.fromisoformat("2026-12-30T05:00:01+00:00"), "2026-12-30T04:59:59Z")]:
            client = Client(now)
            client.data["/v2/clock"]["timestamp"] = clock
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                self.read(client, now)
            self.assertEqual(client.calls, ["/v2/account", "/v2/clock"])

    def test_reject_malformed_or_incomplete_positions(self):
        cases = [None, {}, [{}], [item(), item(asset_id=str(UUID(int=5)))], [item(), item(symbol="ZZTEST.B")],
                 [item(side="short")], [item(qty="0")], [item(asset_id=str(UUID(int=0)))],
                 [item(asset_class="crypto")], [item(account_id=str(UUID(int=5)))],
                 [item(symbol="ZZ" + str(i), asset_id=str(UUID(int=i+1))) for i in range(33)]]
        for i, rows in enumerate(cases):
            client = Client()
            client.data["/v2/positions"] = rows
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.read(client)

    def test_full_page_is_valid_but_overflow_and_duplicates_are_not(self):
        client = Client()
        client.data[PATH] = [fill(id=f"exec-{i}") for i in range(60)]
        self.assertEqual(len(self.read(client)["fills"]), 60)
        client.data[PATH].append(fill(id="exec-60"))
        with self.assertRaises(ValueError):
            self.read(client)
        client.data[PATH] = [fill(), fill()]
        with self.assertRaises(ValueError):
            self.read(client)

    def test_invalid_execution_is_never_empty_history(self):
        for bad in [dict(id=""), dict(activity_type="DIV"), dict(type="new"), dict(side="sell_short"),
                    dict(transaction_time="2026-12-30T20:10:01Z"), dict(transaction_time="2026-12-29"),
                    dict(order_id=str(UUID(int=0))), dict(symbol="<script>"), dict(price="0"), dict(qty=None),
                    dict(qty="0.0"), dict(qty="-3"), dict(qty="1e3"), dict(qty="NaN"), dict(qty=1)]:
            client = Client()
            client.data[PATH] = [fill(**bad)]
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.read(client)


if __name__ == "__main__":
    unittest.main()
