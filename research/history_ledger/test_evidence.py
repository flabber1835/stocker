"""Chronology, reconstruction and atomicity regressions."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from research.history_ledger import build, evidence, review


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE price_session(day);
            INSERT INTO price_session VALUES ('2026-12-23');
            CREATE TABLE directory_session(day,close_utc,snapshot,fresh);
            INSERT INTO directory_session VALUES ('2026-12-24','2026-12-24T18:00:00+00:00','s',1);
            CREATE TABLE directory_snapshot(snapshot,created_utc);
            INSERT INTO directory_snapshot VALUES ('s','2026-12-24T15:00:00+00:00');
            CREATE TABLE listing(snapshot,ticker,name,venue,traded,etf,test,status);
            INSERT INTO listing VALUES ('s','X','Company','Q','Y','N','N','D');
            CREATE TABLE sec_capture(captured_utc);
            INSERT INTO sec_capture VALUES ('2026-12-24T17:00:00+00:00'),('2026-12-24T19:00:00+00:00');
            CREATE TABLE sec_identity(captured_utc,cik,ticker,name,venue);
            INSERT INTO sec_identity VALUES
                ('2026-12-24T17:00:00+00:00','1','X','First','Q'),
                ('2026-12-24T19:00:00+00:00','2','X','Other','Q');
            CREATE TABLE filing(cik,accession,form,accepted_utc,filed);
            INSERT INTO filing VALUES ('1','a','8-K','2026-12-24T17:50:00+00:00','2026-12-24'),
                                    ('1','b','8-K','2026-12-24T18:01:00+00:00','2026-12-24');
            CREATE TABLE archive_class(first,last,classification,security_id,ticker);
            INSERT INTO archive_class VALUES ('2026-01-01','2026-12-23','common','one','X'),
                ('2026-12-24','2027-01-05','common','two','X');
        """)
        self.closes = {"2026-12-23": "2026-12-23T21:00:00+00:00", "2026-12-24": "2026-12-24T18:00:00+00:00"}

    def test_early_close_and_reused_ticker(self):
        evidence.sessions(self.db, self.closes)
        obs = evidence.lookup(self.db, "2026-12-24", "X", "one")
        self.assertEqual(obs["provider_eligibility"], "UNVERIFIED")
        self.assertEqual(obs["archive_intervals"], [])
        self.assertEqual(obs["latest_indexed_filing"]["1"][0], "a")
        self.assertEqual([r[1] for r in obs["sec_matches"]], ["1"])
        self.assertEqual(obs["fresh_listing"][-1], "D")
        current = evidence.lookup(self.db, "2026-12-24", "X", "two")
        self.assertEqual(current["archive_intervals"], [("2026-12-24", "common")])
        with self.assertRaises(KeyError):
            evidence.lookup(self.db, "2026-12-25", "X")

    def test_wrong_close_or_missing_session(self):
        with self.assertRaises(ValueError):
            evidence.sessions(self.db, dict(self.closes, **{"2026-12-24": "2026-12-24T21:00:00+00:00"}))
        with self.assertRaises(ValueError):
            evidence.sessions(self.db, dict(self.closes, **{"2026-12-22": "2026-12-22T21:00:00+00:00"}))

    def test_initial_stale_observation(self):
        self.db.execute("UPDATE directory_snapshot SET created_utc='2026-12-23T20:59:00+00:00'")
        with self.assertRaisesRegex(ValueError, "Stale"):
            evidence.sessions(self.db, self.closes)
        self.db.execute("UPDATE directory_session SET fresh=0")
        evidence.sessions(self.db, self.closes)
        self.assertIsNone(evidence.lookup(self.db, "2026-12-24", "X")["fresh_listing"])

    def test_atomic_failure_keeps_previous_generation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        old = root / "published"
        old.mkdir()
        calendar = root / "calendar"
        calendar.write_text(json.dumps(self.closes))
        args = dict(archive_root=root, repository=root, study_root=root, cache=root, calendar=calendar,
                    pins=dict(calendar=hashlib.sha256(calendar.read_bytes()).hexdigest(), manifest="bad"))
        with self.assertRaises(FileExistsError):
            build.build(output=old, **args)
        with self.assertRaises(FileNotFoundError):
            build.build(output=root / "next", **args)
        self.assertEqual(set(root.iterdir()), {old, calendar})


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.days = ["2026-12-23"]
        self.data = [dict(date=self.days[0], base="100", wider="100")]
        self.summary = {name: dict(target_moves=[[self.days[0], t]], end=100, counts=dict(changed_target=int(t != 1)))
                        for name, t in (("base", 1), ("wider", 0.55))}
        self.baseline = {self.days[0]: dict(next_target="1", simulated_usd="100")}

    def load(self):
        study = dict(status="RECONSTRUCTION ONLY", authorized=False, sessions=1, summary=self.summary)
        review._paths(self.db, self.days, self.data, study, self.baseline, {"base": [], "wider": ["X"]})

    def test_same_wealth_changed_exposure(self):
        self.load()
        self.assertEqual(self.db.execute("SELECT count(DISTINCT target) FROM simulation").fetchone()[0], 2)

    def test_missing_base(self):
        del self.summary["base"]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.load()

    def test_wrong_differences(self):
        self.summary["wider"]["counts"]["changed_target"] = 0
        with self.assertRaisesRegex(ValueError, "summary"):
            self.load()
