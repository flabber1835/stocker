"""Offline provenance, freshness, privacy and cold-start tests."""

from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("paper_view", Path(__file__).with_name("paper_view.py"))
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)

STAMP = "2026-12-29T03:40:00Z"
NOW = datetime.fromisoformat(STAMP)
OPEN = "2026-12-29"
BUY = dict(symbol="XYZ", amount="2.35", unit="USD", side="BUY", conditional=False)
FILL = dict(day=OPEN, shares="0.1", side="BUY", symbol="XYZ")


def fresh():
    return dict(first=OPEN, observed=STAMP, positions=[], fills=[],
                plan=dict(opening=OPEN, status="ready", orders=[BUY.copy()]))


class Validation(unittest.TestCase):
    def test_cold(self):
        data = fresh()
        view.validate(data, OPEN, NOW)
        for change in (dict(positions=[dict(symbol="XYZ", shares="1")]), dict(fills=[FILL]),
                       dict(unknown="private"), dict(observed="2026-12-29T03:40:31Z"),
                       dict(observed="2026-12-29T02:55:00Z"), dict(first="2026-12-30")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                view.validate(dict(data, **change), OPEN, NOW)

    def test_orders(self):
        data = fresh()
        plan = data["plan"]
        for change in (dict(status="blocked"), dict(opening="2026-12-30"), dict(orders=[BUY, BUY]),
                       dict(orders=[dict(BUY, amount="0")]), dict(orders=[dict(BUY, amount=None)]),
                       dict(orders=[dict(BUY, unit="SHARES")]), dict(orders=[dict(BUY, account="secret")]),
                       dict(orders=[dict(BUY, side="SELL", unit="SHARES", conditional=True)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                view.validate(dict(data, plan=dict(plan, **change)), OPEN, NOW)
        unknown = dict(BUY, conditional=True, amount=None)
        view.validate(dict(data, plan=dict(plan, orders=[unknown])), OPEN, NOW)

    def test_later(self):
        stamp = "2026-12-29T15:15:00Z"
        now = datetime.fromisoformat(stamp)
        p = dict(symbol="XYZ", shares="0.2")
        data = dict(fresh(), observed=stamp, fills=[FILL, FILL], positions=[p])
        view.validate(data, OPEN, now)
        for change in (dict(fills=[dict(FILL, day="2026-12-28")]), dict(fills=[dict(FILL, day="2026-12-30")]),
                       dict(fills=[FILL] * 61), dict(fills=[dict(FILL, shares="-1")]),
                       dict(positions=[p, p]), dict(positions=[dict(p, symbol="a?")])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                view.validate(dict(data, **change), OPEN, now)


@unittest.skipUnless(os.name == "posix", "Linux-only private observer")
class Binding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.dest = self.base / "display/paper.json"
        self.dest.parent.mkdir()
        self.paper = self.base / "paper-state"
        self.paper.mkdir()
        mandate = self.paper / "mandate.json"
        mandate.write_bytes(b"example")
        mandate.chmod(0o600)
        pin = sha256(mandate.read_bytes()).hexdigest()
        self.record = dict(lineage="abc", session="2026-12-28", target=.55, mandate=pin, data=fresh())
        self.model = dict(session="2026-12-28", target=.55, nextOpen=OPEN, attention=False)

    def read(self, now=NOW, **change):
        self.dest.write_text(json.dumps(dict(self.record, **change)))
        self.dest.chmod(0o600)
        return view.merge(self.base, self.model, "abc", now)

    def test_mismatch(self):
        self.assertEqual(self.read(), fresh())
        for change in (dict(session="2026-12-24"), dict(lineage="x"), dict(mandate="x"), dict(target=.45),
                       dict(data=None), dict(secret="sensitive")):
            with self.subTest(change=change):
                self.assertIsNone(self.read(**change))
        self.assertIsNone(self.read(now=NOW + timedelta(minutes=45)))
        self.dest.chmod(0o644)
        self.assertIsNone(view.merge(self.base, self.model, "abc", NOW))
        self.dest.unlink()
        self.assertIsNone(view.merge(self.base, self.model, "abc", NOW))

    def test_expiry_and_blocks(self):
        snapshot = deepcopy(self.record["data"])
        snapshot["observed"] = "2026-12-29T14:20:00Z"
        result = self.read(now=datetime.fromisoformat("2026-12-29T14:30:00Z"), data=snapshot)
        self.assertEqual(result["plan"], dict(status="past", opening=OPEN, orders=[]))
        hold = self.paper / "HOLD"
        hold.touch()
        self.assertEqual(self.read()["plan"], dict(status="blocked", opening=OPEN, orders=[]))
        hold.unlink()
        self.model["attention"] = True
        self.assertEqual(self.read()["plan"], dict(status="blocked", opening=OPEN, orders=[]))

    def test_incident_suppresses_cached_orders_but_preserves_observations(self):
        stamp = "2026-12-29T14:15:00Z"
        now = datetime.fromisoformat(stamp)
        data = dict(fresh(), observed=stamp, fills=[FILL], positions=[dict(symbol="XYZ", shares="0.1")])
        self.assertEqual(self.read(now, data=data), data)
        blocked = dict(data, plan=dict(status="blocked", opening=OPEN, orders=[]))
        marker = self.base / "max-incident.json"
        marker.symlink_to(self.base / "absent")
        self.assertEqual(view.merge(self.base, self.model, "abc", now), blocked)
        marker.unlink()
        marker.write_bytes(b"private details")
        self.assertEqual(view.merge(self.base, self.model, "abc", now), blocked)
        self.assertEqual(marker.read_bytes(), b"private details")


if __name__ == "__main__":
    unittest.main()
