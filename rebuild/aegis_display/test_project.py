"""Offline tests. No market data or credentials are required."""

import gzip
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("project", Path(__file__).with_name("project.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def helpers():
    return {str(i): dict(index=i, count=61 if i < 60 else 59, nav=100, gaps=[0.] * 5)
            for i in range(61)}


def row(day, roster, first=0):
    marks = {k: dict(op=100, nav=100) for k in roster}
    marks[str(first)]["op"] = 97
    return dict(session=day, decision=dict(session=day, affected=1),
                close=dict(session=day, helpers=marks),
                ballot={str(k): k == first for k in range(first, first + 60)})


class ProjectionTest(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual([p.score([v]) for v in (-.020001, -.02, -.015001, -.015)], [-2001, -2000, -1501, -1500])
        with self.assertRaises(ValueError):
            p.frame(p.FIRST, list(enumerate([0] * 60)), 1)

    def test_rollover(self):
        roster = helpers()
        first, roster = p.advance(roster, p.BOUNDARY, row(p.FIRST, roster))
        self.assertEqual((first["first"], first["scores"][0]), (0, -3000))
        self.assertNotIn("0", roster)
        day = "2027-01-04"
        entry = row(day, roster, 1)
        entry["close"]["helpers"][day] = dict(op=50000, nav=50000)
        next_day, roster = p.advance(roster, "2026-12-31", entry)
        self.assertEqual(next_day["first"], 1)
        self.assertEqual(roster[day]["count"], 1)

    def test_swapped_votes(self):
        entry = row(p.FIRST, helpers())
        entry["ballot"].update({"0": False, "1": True})
        with self.assertRaises(ValueError):
            p.advance(helpers(), p.BOUNDARY, entry)

    def test_slots(self):
        book = dict(holdings=[dict(slot=0, security_id="1", exit_reason=None),
                              dict(slot=1, security_id="2", exit_reason="stop")],
                    entries=[dict(slot=2, security_id="3")], cooling=[dict(slot=3, age=5)])
        assets = {str(i): dict(ticker=t) for i, t in enumerate(["AAA", "BBB", "CCC"], 1)}
        for target, action in [(0, "TRIM"), (.55, "HOLD"), (.6501, "ADD")]:
            slots = p.slots(book, assets, target, .55)
            self.assertEqual([s["action"] for s in slots], [action, "CLOSE", "OPEN", "COOL"] + ["-"] * 16)
            self.assertEqual(slots[3]["cooldown"], 16)
        book["cooling"][0]["slot"] = 0
        with self.assertRaises(ValueError):
            p.slots(book, assets, .55, .55)

    def test_rebalance(self):
        assets = {"1": dict(ticker="AAA"), "2": dict(ticker="BBB")}
        book = dict(holdings=[dict(slot=8, security_id="1", exit_reason=None),
                              dict(slot=3, security_id="2", exit_reason=None)], entries=[], cooling=[])
        band = dict(order=["1", "2"], weights=[.65, .35])
        for target, actions in [(.55, ["TRIM", "ADD"]), (1, ["-", "-"]), (0, ["TRIM", "TRIM"])]:
            slots = p.slots(book, assets, target, .55, band)
            self.assertEqual([slots[i]["action"] for i in [8, 3]], actions)
        band["order"].reverse()
        with self.assertRaises(ValueError):
            p.slots(book, assets, .55, .55, band)

    def test_changes(self):
        changes = p.changes(p.FIRST, {"a": "1", "b": "0.000000001", "c": "2"},
                            {"a": "1.02", "c": "4"}, {"a": "AAA", "b": "BBB", "c": "CCC"}, {"c"})
        self.assertEqual([(r["side"], r["shares"]) for r in changes], [("BUY", "0.02"), ("SELL", "0.000000001")])

    def test_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "max-state"
            (work / "history").mkdir(parents=True)
            (work / "identity.json").write_bytes(p.encode(dict(seed=p.SEED, actions=p.ACTIONS, revision="a"*40)))
            cache, output = root / "private", root / "public"
            baseline = dict(days=[{}] * 16, helpers=helpers(), activity=[], positions={"1": "1"},
                            target=.55, exposure=.55)
            book = dict(session=p.FIRST, holdings=[dict(slot=0, security_id="1", shares="2", exit_reason=None)],
                        cooling=[], entries=[])
            state = p.encode(dict(session=p.FIRST, books={p.MAIN: dict(book=book)},
                                  assets={"hidden": dict(sid="1", ticker="ABC", scale=1)}))
            entry = row(p.FIRST, helpers())
            entry.update(version=p.VERSION, previous=p.digest(p.encode([p.VERSION, p.FROZEN, p.SEED, p.ACTIONS])),
                         checkpoint=p.digest(state), positions={p.MAIN: [[0, "1", "2"]]})
            entry["decision"].update(voters=60, exposure=.55, next_open="2026-12-29", target=.191)
            raw = p.encode(entry)
            lineage = p.digest(raw)
            tip = work / "history" / (p.FIRST + ".json")
            tip.write_bytes(raw)
            status = dict(session=p.FIRST, profile=p.VERSION, lineage=lineage, voters=60, trading_enabled=False,
                          next_open="2026-12-29", target=.191, days=1)
            (work / "status.json").write_bytes(p.encode(status))
            (work / "latest.gz").write_bytes(lineage.encode() + gzip.compress(state))
            with patch.object(p, "frozen", return_value=baseline):
                p.main(root, cache, output)
            (work / "ATTENTION").touch()
            p.main(root, cache, output)
            published = output.read_bytes()
            self.assertNotIn(b"hidden", published)
            self.assertTrue(json.loads(published)["attention"])
            self.assertEqual(json.loads(published)["slots"][0]["action"], "TRIM")
            for field, invalid in [("previous", "0"*64), ("session", "2026-12-29")]:
                tip.write_bytes(p.encode(dict(entry, **{field: invalid})))
                with self.assertRaises(ValueError):
                    p.main(root, cache, output)
            tip.write_bytes(raw)
            (work / "latest.gz").write_bytes(lineage.encode() + gzip.compress(b"{}"))
            with self.assertRaises(ValueError):
                p.main(root, cache, output)
            self.assertEqual(output.read_bytes(), published)


if __name__ == "__main__":
    unittest.main()
