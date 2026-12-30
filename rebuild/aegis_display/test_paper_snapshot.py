"""Offline observer checks. No database, network, credential or host is needed."""

from contextlib import nullcontext
from datetime import date, datetime
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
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

    @unittest.skipUnless(importlib.util.find_spec("exchange_calendars"), "needs XNYS calendar")
    def test_extra_refresh_only_on_exchange_closures(self):
        for day, blocked in (("2026-12-29", True), ("2027-01-01", False), ("2027-01-02", False)):
            self.assertEqual(s.reserved(datetime.fromisoformat(day + "T14:37:00Z")), blocked)
            self.assertTrue(s.reserved(datetime.fromisoformat(day + "T14:42:00Z")))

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
        self.assertIn(b"09:07,37,57:00", units[timer.NAME + ".timer"])
        self.assertIn(b"Persistent=false", units[timer.NAME + ".timer"])
        for i in range(4):
            with self.assertRaises(ValueError):
                timer.units(*args[:i], "../", *args[i+1:])

    def test_observer_requests_database_and_waits_for_startup(self):
        units = timer.units("a"*40, "b"*40, "c"*64, "d"*64)
        service = units[timer.NAME + ".service"].decode()
        unit, command = service.split("[Service]")
        self.assertIn("ConditionPathExists=!%h/testudo/max-switch.pending", unit.splitlines())
        dependencies = [line for line in unit.splitlines() if line.startswith(("Wants=", "Requires=", "After="))]
        self.assertCountEqual(dependencies, ["Wants=stocker-rc1-db.service", "After=stocker-rc1-db.service"])
        self.assertNotIn("stocker-rc1-db", command)
        self.assertNotIn(b"stocker-rc1-db", units[timer.NAME + ".timer"])

    @unittest.skipUnless(os.name == "posix", "observer uses Linux directory locking")
    def test_database_unavailable_invalidates_previous_snapshot(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            output = base / "paper.json"
            output.write_bytes(b'{"previous":true}')
            with (patch.multiple(s, BASE=base, OUTPUT=output, FENCE=base / "switch.pending"),
                  patch.object(s, "now", return_value=NOW),
                  patch.object(s.os, "getuid", return_value=1002),
                  patch.object(s.os, "geteuid", return_value=1002),
                  patch.object(s, "collect", side_effect=ConnectionError("database unavailable"))):
                with self.assertRaises(ConnectionError):
                    s.run("a"*40, "b"*40, "c"*64)
            self.assertEqual(output.read_bytes(), b"{}")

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
            preview.reset_mock()
            exists.side_effect = lambda path: path == s.BASE / "max-incident.json"
            self.assertEqual(result(), ("blocked", []))
            preview.assert_not_called()
            exists.side_effect = None

            def incident_during_preview(*args):
                exists.side_effect = lambda path: path == s.BASE / "max-incident.json"
                return ["preview"]

            preview.side_effect = incident_during_preview
            self.assertEqual(result(), ("blocked", []))
            preview.assert_called_once()
            exists.side_effect = None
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

    @patch.object(s.os.path, "lexists", return_value=False)
    @patch.object(s.opening_report, "preview", return_value=["fresh"])
    def test_non_session_preview_requires_adjacent_opening(self, preview, exists):
        prior, day = date(2026, 12, 31), date(2027, 1, 4)
        mandate = NS(first=DAY, bill=UUID(int=90))
        settings = (mandate, {"STOCKER_RC1_DIRECTORY": "directory", "STOCKER_PLANNING_DSN": "collector"})
        status = dict(session=str(prior), next_open=str(day), lineage="verified", target=.55)
        host = Mock(timer=NS(WORK=Path("/tmp")))
        host._opening.return_value = None
        host.source.locked.return_value = nullcontext(NS(
            lineage="verified", reading=NS(session=prior, next_open=day, target=.55)))
        calendar = host.closing_calendar.return_value
        calendar.is_session.return_value = False
        calendar.previous_session.return_value.date.return_value = prior

        def plan():
            return s.plan(host, settings, None, None, "rev", "pin", status, strict=False)

        with patch.dict(os.environ, {}, clear=True), patch.object(s, "now") as clock:
            for n in (1, 2, 3):
                clock.return_value = datetime.fromisoformat(f"2027-01-0{n}T17:07:00Z")
                self.assertEqual(plan(), ("ready", ["fresh"]))
            self.assertEqual(preview.call_count, 3)
            calendar.is_session.return_value = True
            self.assertEqual(plan(), ("unavailable", []))
            calendar.is_session.return_value = False
            calendar.previous_session.return_value.date.return_value = DAY
            self.assertEqual(plan(), ("unavailable", []))
            self.assertEqual(preview.call_count, 3)
            self.assertNotIn("STOCKER_RC1_DIRECTORY", os.environ)


if __name__ == "__main__":
    unittest.main()
