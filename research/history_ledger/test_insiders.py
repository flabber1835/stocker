"""Small in-memory quarterly filings with no repository or network dependency."""

import hashlib
import io
import sqlite3
import subprocess
import unittest
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from research.history_ledger import insiders


def _quarter(rows: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", "ACCESSION_NUMBER\tFILING_DATE\tDOCUMENT_TYPE\t"
                   "ISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL\n" + rows)
    return buf.getvalue()


class InsiderTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        self.rev = "a" * 40
        self.first = _quarter("a\t2025-12-23\t4\t1\tFirst\tXX\nb\t2025-12-24\t3\t1\tFirst\t\n")
        self.second = _quarter("c\t2026-01-02\t5\t2\tSecond\tXX\n")

    def load(self, *archives):
        with patch.object(subprocess, "check_output", side_effect=archives) as git:
            insiders.load(self.db, Path.cwd(), self.rev, "2025Q4", "2026Q1")
        return [call.args[0][-1] for call in git.call_args_list]

    def test_observations_keep_provenance_and_exclude_same_day(self):
        self.assertEqual(self.load(self.first, self.second), [
            self.rev + ":sec-filings/2025q4_form345.zip", self.rev + ":sec-filings/2026q1_form345.zip"])
        self.assertEqual(self.db.execute("""SELECT sha256, member, source_row FROM insider
            JOIN source ON name=insider.source WHERE ticker=''""").fetchall(),
                         [(hashlib.sha256(self.first).hexdigest(), "SUBMISSION.tsv", 3)])
        earlier = list(insiders.prior(self.db, "xx", date(2026, 1, 2)))
        self.assertEqual(earlier, [("2025-12-23", "1", "a")])
        self.assertEqual(list(insiders.prior(self.db, "XX", date(2026, 1, 5))),
                         earlier + [("2026-01-02", "2", "c")])
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM source").fetchone(), (0,))

    def test_missing_or_wrong_quarter_refuses_completion(self):
        for invalid, error in [(subprocess.CalledProcessError(1, "git"), subprocess.CalledProcessError),
                               (self.first, ValueError), (_quarter(""), ValueError),
                               (_quarter("a\t2026-01-02\t4\t1\tFirst\tXX\n"), sqlite3.IntegrityError)]:
            with self.subTest(error=error), self.assertRaises(error), self.db:
                self.db.execute("BEGIN")
                self.load(self.first, invalid)
            self.assertEqual(self.db.execute("SELECT count(*) FROM source").fetchone(), (0,))

    def test_refuse_moving_revision_before_read(self):
        self.rev = "HEAD"
        with self.assertRaisesRegex(ValueError, "revision"):
            self.load()
