"""Small generated archive with the same formats as the offline inputs."""

import gzip
import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from research.history_ledger import archive


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db, self.review = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        for connection in (self.db, self.review):
            self.addCleanup(connection.close)
            connection.execute("BEGIN")
        self.db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        event = "2016-01-04,1,A,dividend,0.10000000000000001,,unobserved,,2016-01-01,citation,"
        self.csv = {
            "archive_session": "2016-01-04,SPY,1,1",
            "archive_metadata": "2016-01-04,1,A,X,strict,unknown,none,0,,X,none,2015-01-02,0",
            "archive_action": event + "\n" + event,
            "archive_terminal": "2016-01-04,1,A,MERGER,incomplete,,,,,,,ref,authority,",
            "archive_reference": "ref,evidence,link," + "b" * 64,
            "archive_repair": "A,123,2016-01-04,2016-01-06,ref",
        }
        self.intervals = [dict(security_id="1", ticker="A", classification="common",
                               first="2016-01-04", last="2016-01-05")]

    def make_archive(self, bad_digest=False):
        filename = "Stocker-01.zip"
        members = []
        with zipfile.ZipFile(self.root / filename, "w") as part:
            for table, (name, fields, _) in archive._FILES.items():
                data = (fields.replace(" ", ",") + "\n" + self.csv[table]).encode()
                if name.endswith(".gz"):
                    data = gzip.compress(data)
                part.writestr(name, data)
                members.append([name, len(data), hashlib.sha256(data).hexdigest()])
            data = gzip.compress(json.dumps({
                "schema": "economic-classification-intervals/1",
                "security_count": 1, "intervals": self.intervals,
            }).encode())
            part.writestr(archive._INTERVALS, data)
            members.append([archive._INTERVALS, len(data), hashlib.sha256(data).hexdigest()])
        if bad_digest:
            members[0][2] = "a" * 64
        raw = gzip.compress(json.dumps({
            "count": len(members), "parts": [{"file": filename, "members": members}],
        }).encode())
        (self.root / "manifest.json.gz").write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def test_preserve_events_and_separate_repairs(self):
        archive.load(self.db, self.review, self.root, self.make_archive())
        self.assertEqual(self.db.execute("SELECT count(*) FROM source").fetchone(), (8,))
        rows = self.db.execute(
            "SELECT source_row, vendor_value, canonical_value, known_by FROM archive_action ORDER BY 1"
        ).fetchall()
        self.assertEqual(rows, [(n, "0.10000000000000001", None, "2016-01-01") for n in (1, 2)])
        self.assertEqual(self.db.execute("SELECT security_type FROM archive_metadata").fetchone(),
                         ("unknown",))
        self.assertEqual(self.review.execute("SELECT filing_entity FROM archive_repair").fetchone(),
                         ("123",))
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_repair'").fetchone())
        self.assertTrue(self.db.in_transaction and self.review.in_transaction)

    def test_bad_manifest_pin(self):
        self.make_archive()
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            archive.load(self.db, self.review, self.root, "0" * 64)

    def test_wrong_member_hash_even_in_pinned_manifest(self):
        with self.assertRaisesRegex(ValueError, "member digest"):
            archive.load(self.db, self.review, self.root, self.make_archive(bad_digest=True))

    def test_inclusive_overlap(self):
        self.intervals.append(dict(self.intervals[0], first="2016-01-05", classification="non_common"))
        with self.assertRaisesRegex(ValueError, "overlapping"):
            archive.load(self.db, self.review, self.root, self.make_archive())

    def test_late_claim(self):
        self.csv["archive_action"] = self.csv["archive_action"].replace("2016-01-01", "2016-01-05")
        with self.assertRaises(sqlite3.IntegrityError):
            archive.load(self.db, self.review, self.root, self.make_archive())

    def test_unknown_claim_cannot_assert_eligibility(self):
        self.csv["archive_metadata"] = self.csv["archive_metadata"].replace(",0", ",1")
        with self.assertRaises(sqlite3.IntegrityError):
            archive.load(self.db, self.review, self.root, self.make_archive())

    def test_unreferenced_repair(self):
        self.csv["archive_repair"] += "-unknown"
        with self.assertRaisesRegex(ValueError, "missing correction"):
            archive.load(self.db, self.review, self.root, self.make_archive())
