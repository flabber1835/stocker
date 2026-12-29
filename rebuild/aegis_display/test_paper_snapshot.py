"""Offline observer checks. No database, network, credential or host is needed."""

from contextlib import nullcontext
from datetime import date, datetime
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from uuid import UUID


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


s, timer = load("paper_snapshot"), load("paper_timer")
NOW = datetime.fromisoformat("2026-12-29T03:30:00Z")
DAY = date(2026, 12, 29)
ACCOUNT = UUID(int=42)


class Transport:
    def __init__(self, key, secret, account):
        self.get = Mock()

    def _request(self, path, **kwargs):
        self.get(path, **kwargs)


class Observer(unittest.TestCase):
    def test_get_only(self):
        broker = NS(PaperClient=Transport, PAPER_ORIGIN="https://paper-api.alpaca.markets",
                    PAPER_BINDINGS=["k", "s", "a"])
        market = dict(k="dummy", s="example", a=str(ACCOUNT))
        with self.assertRaises(ValueError):
            s.client_for(broker, market, UUID(int=43))
        client = s.client_for(broker, market, ACCOUNT)
        client._request(s.broker_report.FILL_PATH, order=None, allow_missing=False)
        client.get.assert_called_once_with(s.broker_report.FILL_PATH, order=None, allow_missing=False)
        client.get.reset_mock()
        for path, body in (("/v2/orders", {}), ("/v2/orders", {"qty": "1"}),
                           ("/v2/unknown", None), ("//other", None), ("/v2/positions/../orders", None)):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client._request(path, order=body, allow_missing=False)
        broker.PAPER_ORIGIN = "https://example.invalid"
        with self.assertRaises(ValueError):
            client._request("/v2/clock", order=None, allow_missing=False)
        client.get.assert_not_called()

    def test_read_only(self):
        db = Mock(info=NS(host="/test/socket", server_version=160002))
        state = Path("/test")
        db.info.host = str(state / "socket")
        row = ("paper", "rc1_paper", "on", True, "")
        db.execute.return_value.fetchone.return_value = row
        s.verify_db(db, state)
        for i, field in enumerate(("other", "role", "off", False, "exposed")):
            db.execute.return_value.fetchone.return_value = row[:i] + (field,) + row[i+1:]
            with self.assertRaises(ValueError):
                s.verify_db(db, state)

    def test_schedule(self):
        for clock, blocked in (("14:07", False), ("14:15", True), ("14:32", True), ("14:47", True),
                               ("14:57", False), ("15:05", True), ("15:17", False), ("13:43", True),
                               ("22:20", True), ("22:37", False), ("22:45", True), ("22:55", False)):
            self.assertEqual(s.reserved(datetime.fromisoformat("2026-12-29T" + clock + ":00Z")), blocked)
        args = ("a"*40, "b"*40, "c"*64, "d"*64)
        units = timer.units(*args)
        service = units[timer.NAME + ".service"].decode()
        self.assertIn("python -IB %h/testudo/display/" + args[0] + "/paper_snapshot.py " + " ".join(args[1:]), service)
        self.assertIn("ConditionUser=stocker-testudo", service)
        self.assertNotIn("EnvironmentFile", service)
        self.assertIn(b"Persistent=false", units[timer.NAME + ".timer"])
        for i in range(4):
            with self.assertRaises(ValueError):
                timer.units(*args[:i], "../", *args[i+1:])

    @patch.object(s, "now", return_value=NOW)
    @patch.object(s.os.path, "lexists", return_value=False)
    @patch.object(s.opening_report, "preview", return_value=["preview"])
    def test_plan_binding_and_failure(self, preview, exists, clock):
        mandate = NS(first=DAY, bill=UUID(int=90))
        reading = NS(session=date(2026, 12, 28), next_open=DAY, target=.55)
        close = NS(lineage="verified", reading=reading)
        settings = (mandate, {"STOCKER_RC1_DIRECTORY": "directory", "STOCKER_PLANNING_DSN": "collector"})
        host = Mock(timer=NS(WORK=Path("/tmp")))
        host._opening.return_value = DAY
        host.source.locked.return_value = nullcontext(close)
        status = dict(session="2026-12-28", next_open=str(DAY), lineage="verified", target=.55)

        def result():
            return s.plan(host, settings, None, None, "rev", "pin", status, strict=False)

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(result(), ("ready", ["preview"]))
            self.assertNotIn("STOCKER_RC1_DIRECTORY", os.environ)
            preview.side_effect = ValueError()
            self.assertEqual(result(), ("unavailable", []))
            self.assertNotIn("STOCKER_RC1_DIRECTORY", os.environ)
            preview.reset_mock()
            for key in status:
                if key != "next_open":
                    with patch.dict(status, {key: "other"}):
                        self.assertEqual(result(), ("unavailable", []))
            host._opening.return_value = None
            self.assertEqual(result(), ("pending", []))
            exists.return_value = True
            self.assertEqual(result(), ("blocked", []))
            clock.return_value = datetime.fromisoformat("2026-12-29T14:30:00Z")
            self.assertEqual(result(), ("past", []))
            preview.assert_not_called()


if __name__ == "__main__":
    unittest.main()
