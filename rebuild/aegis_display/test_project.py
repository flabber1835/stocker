"""Offline tests. No market data or credentials are required."""

from copy import deepcopy
import gzip
import importlib.util
import json
import os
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
    return dict(session=day, decision=dict(session=day, affected=1, gated=False, peer_active=False, warned=True),
                close=dict(session=day, helpers=marks, rates=True), rise_bp=75,
                ballot={str(k): k == first for k in range(first, first + 60)})


def boundary():
    return dict(days=[{}] * 16, helpers=helpers(), activity=[], positions={}, activityGap=None,
                gates=[False] * 20, risk=dict(peer=False, rates=False, warned=False), target=.55, exposure=.55)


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

    def test_shared_listing_preserves_per_slot_intent(self):
        lots = [dict(slot=i, security_id="1", exit_reason=None) for i in (8, 3)]
        book = dict(holdings=lots, entries=[], cooling=[])
        view = p.slots(book, {"1": dict(ticker="AAA")}, .55, .55, dict(order=["1", "1"], weights=[.65, .35]))
        self.assertEqual([view[i]["action"] for i in (8, 3)], ["TRIM", "ADD"])
        self.assertEqual(p.positions([[8, "1", "0.01"], [3, "1", "2.03"]]), ({"1": "2.04"}, {"1"}))
        for triple in ([8, "2", "1"], [20, "1", "2"], [True, "1", "3"], [2, "1", "-3"], [1, "1", "NaN"]):
            with self.assertRaises(ValueError):
                p.positions([[8, "1", "1"], triple])

    def test_conversion_keeps_projection_current_without_inferred_activity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "max-state"
            (work / "history").mkdir(parents=True)
            (work / "identity.json").write_bytes(p.encode(dict(seed=p.SEED, actions=p.ACTIONS, revision="a"*40)))
            parent = p.digest(p.encode([p.VERSION, p.FROZEN, p.SEED, p.ACTIONS]))
            baseline = dict(boundary(), positions={"gone": "5"})
            prior = None
            for i, (day, nxt) in enumerate([(p.FIRST, "2026-12-29"), ("2026-12-29", "2026-12-30")]):
                lots = [[3, "1", "2"], [8, "1", "3"], [7, "2", "1"]] if not i else [[8, "1", "3"], [7, "2", "1"]]
                holdings = [dict(slot=s, security_id=k, shares=q, exit_reason=None) for s, k, q in lots]
                book = dict(session=day, holdings=holdings, entries=[], cooling=[])
                assets = dict(a=dict(sid="1", ticker="ABC", scale=1), b=dict(sid="2", ticker="XYZ", scale=1))
                state = p.encode(dict(session=day, assets=assets, books={p.MAIN: dict(book=book)}))
                entry = row(day, helpers(), i)
                if i:
                    del entry["close"]["helpers"]["0"]
                entry.update(version=p.VERSION, previous=parent, checkpoint=p.digest(state), positions={p.MAIN: lots})
                entry["decision"].update(voters=60, exposure=.55, target=.55, next_open=nxt)
                (work / "history" / (day + ".json")).write_bytes(p.encode(entry))
                parent = p.digest(p.encode(entry))
                status = dict(profile=p.VERSION, session=day, next_open=nxt, days=i+1, target=.55, voters=60,
                              trading_enabled=False, lineage=parent)
                (work / "status.json").write_bytes(p.encode(status))
                (work / "latest.gz").write_bytes(parent.encode() + gzip.compress(state))
                warm, prior = p.projection(root, deepcopy(baseline), prior)
                cold, cursor = p.projection(root, deepcopy(baseline), None)
                self.assertEqual(cursor, prior)
                self.assertEqual(warm["slots"], cold["slots"])
                self.assertEqual(prior["positions"]["1"], "3" if i else "5")
                self.assertEqual(warm["activity"], [])
                self.assertEqual(warm["activityGap"], day)
                if not i:
                    incoming, _ = p.projection(root, boundary(), None)
                    self.assertEqual([r["symbol"] for r in incoming["activity"]], ["XYZ"])
                    self.assertEqual(incoming["activityGap"], day)
                bad = dict(prior, positions={"1": "7"})
                with self.assertRaises(ValueError):
                    p.projection(root, deepcopy(baseline), bad)

    def test_changes(self):
        changes = p.changes(p.FIRST, {"a": "1", "b": "0.000000001", "c": "2"},
                            {"a": "1.02", "c": "4"}, {"a": "AAA", "b": "BBB", "c": "CCC"}, {"c"})
        self.assertEqual([(r["side"], r["shares"]) for r in changes], [("BUY", "0.02"), ("SELL", "0.000000001")])

    def test_warning_components_and_peer_window(self):
        prior_gate = [True] + [False] * 19
        quiet = [False] * 20
        self.assertEqual(p.risk(True, False, True, prior_gate), dict(peer=True, rates=False, warned=True))
        self.assertEqual(p.risk(False, True, True, quiet), dict(peer=False, rates=True, warned=True))
        self.assertEqual(p.risk(False, False, False, quiet), dict(peer=False, rates=False, warned=False))
        for args in [(True, False, True, quiet), (False, True, False, quiet), (False, False, False, prior_gate),
                     (False, 1, True, quiet), (False, False, False, quiet[1:])]:
            with self.assertRaises(ValueError):
                p.risk(*args)

    def test_cold_catch_up_reports_missing_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "max-state"
            (work / "history").mkdir(parents=True)
            (work / "identity.json").write_bytes(p.encode(dict(seed=p.SEED, actions=p.ACTIONS, revision="a"*40)))
            parent = p.digest(p.encode([p.VERSION, p.FROZEN, p.SEED, p.ACTIONS]))
            assets = {"one": dict(sid="1", ticker="ABC", scale=1)}
            prior = None
            for i, (day, nxt) in enumerate([(p.FIRST, "2026-12-29"), ("2026-12-29", "2026-12-30")]):
                holdings = [] if i else [dict(slot=0, security_id="1", shares="2", exit_reason=None)]
                book = dict(session=day, holdings=holdings, entries=[], cooling=[])
                warnings = {"AEGIS_ACTION_REVIEW": ["2027-01-04 PRIVATE"]} if i else {}
                state = p.encode(dict(session=day, assets=assets, books={p.MAIN: dict(book=book)},
                                      input_warnings=warnings))
                entry = row(day, helpers(), i)
                if i:
                    del entry["close"]["helpers"]["0"]
                entry.update(version=p.VERSION, previous=parent, checkpoint=p.digest(state),
                             positions={p.MAIN: [] if i else [[0, "1", "2"]]})
                entry["decision"].update(voters=60, exposure=.55, target=.55, next_open=nxt)
                (work / "history" / (day + ".json")).write_bytes(p.encode(entry))
                parent = p.digest(p.encode(entry))
                status = dict(profile=p.VERSION, session=day, next_open=nxt, days=i+1, target=.55, voters=60,
                              trading_enabled=False, lineage=parent)
                (work / "status.json").write_bytes(p.encode(status))
                (work / "latest.gz").write_bytes(parent.encode() + gzip.compress(state))
                warm, prior = p.projection(root, boundary(), prior)
                self.assertFalse(warm["attention"])
                self.assertEqual(warm["reviews"], dict(actions=int(bool(warnings)), issuers=0, cusips=0, other=0))
                self.assertNotIn(b"PRIVATE", p.encode(warm))
                self.assertNotIn(b"AEGIS_ACTION_REVIEW", p.encode(warm))
            cold, cursor = p.projection(root, boundary(), None)
            for name in ("days", "slots", "risk", "session", "target"):
                self.assertEqual(warm[name], cold[name])
            self.assertEqual([r["side"] for r in warm["activity"]], ["SELL", "BUY"])
            self.assertIsNone(warm["activityGap"])
            self.assertEqual([r["side"] for r in cold["activity"]], ["BUY"])
            self.assertEqual(cold["activityGap"], day)
            self.assertEqual(p.projection(root, boundary(), cursor)[0]["activityGap"], day)

    def test_unknown_symbols_and_ambiguous_scales(self):
        for symbols, omit in [({}, ()), ({"1": "ABC"}, {"1"})]:
            args = (p.FIRST, {"1": "2"}, {"1": "4"}, symbols, omit, [], None)
            self.assertEqual(p.update_activity(*args), ([], p.FIRST))
        rows = [dict(day="2026-12-29")] * 60
        self.assertIsNone(p.update_activity("2026-12-30", {}, {}, {}, (), rows, p.FIRST)[1])

    def test_switch_fence_before_or_during_projection_preserves_last_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, cache, output = base / "research", base / "cache", base / "view"
            root.mkdir()
            fence = base / "max-switch.pending"
            fence.touch()
            output.write_bytes(b"previous")
            with patch.object(p, "frozen", return_value={}) as read:
                p.main(root, cache, output)
                read.assert_not_called()
                fence.unlink()

                def switching(*args):
                    fence.touch()
                    return {"attention": False}, {}

                with patch.object(p, "projection", side_effect=switching):
                    p.main(root, cache, output)
                read.assert_called_once_with(root)
            self.assertEqual(output.read_bytes(), b"previous")
            self.assertFalse(cache.exists())

    @unittest.skipUnless(os.name == "posix", "Linux installation lock")
    def test_busy_cold_switch_skips_read_even_before_marker(self):
        import fcntl
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with patch.object(p, "frozen") as read:
                    p.main(base / "research", base / "cache", base / "view")
                    read.assert_not_called()
                self.assertEqual(list(base.iterdir()), [])
            finally:
                os.close(fd)

    def test_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "max-state"
            (work / "history").mkdir(parents=True)
            (work / "identity.json").write_bytes(p.encode(dict(seed=p.SEED, actions=p.ACTIONS, revision="a"*40)))
            cache, output = root / "private", root / "public"
            baseline = dict(boundary(), positions={"1": "1"})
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
            # A v1 cursor cannot establish the date of a missing model change.
            legacy = p.encode(dict(frozen=p.FROZEN, baseline={}, cursor={}))
            cache.write_bytes(p.digest(legacy).encode() + legacy)
            with patch.object(p, "frozen", return_value=baseline) as rebuild:
                p.main(root, cache, output)
                rebuild.assert_called_once_with(root)
            (work / "ATTENTION").touch()
            p.main(root, cache, output)
            published = output.read_bytes()
            self.assertNotIn(b"hidden", published)
            self.assertTrue(json.loads(published)["attention"])
            self.assertEqual(json.loads(published)["risk"], dict(peer=False, rates=True, warned=True))
            self.assertNotIn("activityGap", json.loads(published))
            self.assertNotIn("activity", json.loads(published))
            self.assertIsNone(json.loads(published)["paper"])
            self.assertEqual(json.loads(published)["slots"][0]["action"], "TRIM")
            for field, invalid in [("previous", "0"*64), ("session", "2026-12-29")]:
                tip.write_bytes(p.encode(dict(entry, **{field: invalid})))
                with self.assertRaises(ValueError):
                    p.main(root, cache, output)
            for invalid in [dict(entry, rise_bp=74), dict(entry, decision=dict(entry["decision"], warned=False)),
                            dict(entry, decision=dict(entry["decision"], gated=True, peer_active=True))]:
                raw_invalid = p.encode(invalid)
                tip.write_bytes(raw_invalid)
                forged = p.digest(raw_invalid)
                (work / "status.json").write_bytes(p.encode(dict(status, lineage=forged)))
                (work / "latest.gz").write_bytes(forged.encode() + gzip.compress(state))
                with self.assertRaises(ValueError):
                    p.projection(root, deepcopy(baseline), None)
            (work / "status.json").write_bytes(p.encode(status))
            tip.write_bytes(raw)
            (work / "latest.gz").write_bytes(lineage.encode() + gzip.compress(b"{}"))
            with self.assertRaises(ValueError):
                p.main(root, cache, output)
            self.assertEqual(output.read_bytes(), published)


if __name__ == "__main__":
    unittest.main()
