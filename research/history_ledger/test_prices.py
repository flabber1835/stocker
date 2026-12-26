"""Exercise annual member integrity and exact-session boundaries."""

import gzip
import hashlib
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from research.history_ledger import archive, prices


class PriceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        self.db.execute("CREATE TABLE archive_session(day TEXT PRIMARY KEY)")
        self.days = ["2026-01-02", "2026-01-05"]
        self.db.executemany("INSERT INTO archive_session VALUES (?)", [(d,) for d in self.days])
        self.name = archive._PIT + "observations-2026.csv.gz"
        self.path = self.root / "Stocker-01.zip"

    def write(self, days):
        lines = [prices._HEADER]
        for i, day in enumerate(days):
            row = dict(session=day, security_id=str(i), ticker="A", raw_close="0.10000000000000001")
            lines.append(",".join(row.get(k, "") for k in prices._HEADER.split(",")))
        data = gzip.compress(("\r\n".join(lines) + "\r\n").encode(), mtime=0)
        with zipfile.ZipFile(self.path, "w") as part:
            part.writestr(self.name, data)
        return data

    def load(self, days):
        data = self.write(days)
        record = [self.name, len(data), hashlib.sha256(data).hexdigest()]
        manifest = gzip.compress(json.dumps({
            "count": 1, "parts": [{"file": self.path.name, "members": [record]}]
        }).encode())
        (self.root / "manifest.json.gz").write_bytes(manifest)
        self.sha = hashlib.sha256(manifest).hexdigest()
        self.db.execute("INSERT INTO source VALUES ('manifest.json.gz',?)", (self.sha,))
        prices.load(self.db, self.root, self.sha, 2026)

    def lookup(self, day):
        return prices.lookup(self.db, self.root, self.sha, day)

    def test_exact_session(self):
        self.load(self.days + self.days[1:])
        self.assertEqual(len(self.lookup(self.days[0])), 1)
        rows = self.lookup(self.days[1])
        self.assertEqual([r["security_id"] for r in rows], ["1", "2"])
        self.assertEqual(rows[1]["raw_close"], "0.10000000000000001")
        with self.assertRaises(KeyError):
            self.lookup("2026-01-03")

    def test_reordered_sessions(self):
        with self.assertRaisesRegex(ValueError, "differ from benchmark"):
            self.load(self.days[::-1])

    def test_gap(self):
        with self.assertRaisesRegex(ValueError, "differ from benchmark"):
            self.load(self.days[:1])

    def test_modified_source(self):
        self.load(self.days)
        with zipfile.ZipFile(self.path) as part:
            data = bytearray(part.read(self.name))
        data[4] ^= 1  # Change gzip timestamp, leaving both the size and CSV unchanged.
        with zipfile.ZipFile(self.path, "w") as part:
            part.writestr(self.name, data)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.lookup(self.days[0])

    def test_truncated_locator(self):
        self.load(self.days)
        self.db.execute("UPDATE price_session SET length_bytes=length_bytes-2")
        with self.assertRaisesRegex(ValueError, "truncated"):
            self.lookup(self.days[0])

    def test_mixed_manifest(self):
        self.load(self.days)
        self.db.execute("UPDATE source SET sha256='stale' WHERE name='manifest.json.gz'")
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            self.lookup(self.days[0])
