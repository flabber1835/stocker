"""Exchange and SEC receipt checks with synthetic, in-memory inputs."""
import gzip
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

from research.history_ledger import directories


class DirectoryTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        self.db.execute("BEGIN")
        self.files = {}
        directory = gzip.compress((
            directories._HEADER + "\r\nY|ABC|Alpha|Q|S|N|100|N|D||ABC|N\r\n"
            "File Creation Time: 1223202621:32|||||\r\n"
        ).encode())
        sha = self.store("evidence-nasdaq/2026-12-23.txt.gz", directory)
        self.first = ["2026-12-24", "2026-12-24T13:00:00-05:00", "2026-12-23",
                      "2026-12-23T21:32:00", "2026-12-23T23:22:19-05:00", "b" * 40, sha, True]
        self.sessions = [self.first]
        sec = {"fields": ["cik", "name", "ticker", "exchange"], "data": [[123, "Alpha", "ABC", None]]}
        captured = "20261224180001"
        file_sha = self.store(f"wayback/{captured}.json", json.dumps(sec).encode())
        url = f"https://web.archive.org/web/{captured}id_/https://www.sec.gov/files/company_tickers_exchange.json"
        self.receipts = [[captured, url, "", file_sha, []]]

    def store(self, name, payload):
        self.files[Path(name)] = payload
        return hashlib.sha256(payload).hexdigest()

    def import_files(self):
        ns = self.store("evidence-nasdaq/as-of.json", json.dumps(self.sessions).encode())
        ws = self.store("wayback/receipts.json", json.dumps(self.receipts).encode())
        with patch.object(Path, "read_bytes", lambda path: self.files[path]):
            directories.load(self.db, Path("."), ns, ws)

    def test_repeated_snapshot_and_later_sec_capture(self):
        self.sessions.append(["2026-12-28", "2026-12-28T16:00:00-05:00", *self.first[2:-1], False])
        self.import_files()
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT status FROM listing").fetchall(), [("D",)])
        self.assertEqual(self.db.execute("SELECT sum(fresh) FROM directory_session").fetchone(), (1,))
        close = self.db.execute("SELECT min(close_utc) FROM directory_session").fetchone()[0]
        self.assertEqual(close, "2026-12-24T18:00:00+00:00")
        self.assertGreater(self.db.execute("SELECT captured_utc FROM sec_identity").fetchone()[0], close)

    def test_after_early_close(self):
        self.first[4] = "2026-12-24T13:00:01-05:00"
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.import_files()

    def test_stale_mislabeled_fresh(self):
        self.sessions.append(["2026-12-28", "2026-12-28T16:00:00-05:00", *self.first[2:]])
        with self.assertRaisesRegex(ValueError, "freshness"):
            self.import_files()

    def test_mismatched_trailer(self):
        self.first[3] = "2026-12-23T21:33:00"
        with self.assertRaisesRegex(ValueError, "creation time"):
            self.import_files()

    def test_unpinned_payload(self):
        self.receipts[0][3] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Digest mismatch"):
            self.import_files()
