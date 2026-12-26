"""Exercise the SEC collector and importer entirely offline."""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from research.history_ledger import submissions as sec


def _rows(day, number):
    return dict(accessionNumber=[f"0000000001-15-{number:06d}"], form=["10-K"], filingDate=[day],
                acceptanceDateTime=[day + "T20:50:00Z"], primaryDocument=["a.htm"])


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SubmissionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE source(name TEXT PRIMARY KEY, sha256 TEXT NOT NULL)")
        self.pages = self.root / "pages"
        self.recent = self.root / "index.json"
        self.index = self.pages / "index.json"
        self.file = dict(name="CIK0000000001-submissions-001.json",
                         filingFrom="2015-01-01", filingTo="2015-01-01", filingCount=1)
        self.files = [self.file]
        self.root_doc = dict(cik="0000000001", filings=dict(recent=_rows("2024-03-01", 2), files=self.files))
        self.payloads = {sec._url("1"): self.root_doc, sec._url("1", self.file): _rows("2015-01-01", 1)}
        self.enterContext(patch.object(sec.time, "sleep"))
        self.opener = self.enterContext(patch.object(sec, "build_opener")).return_value
        self.opener.open.side_effect = self.open

    def open(self, req, timeout):
        payload = self.payloads[req.full_url]
        if isinstance(payload, int):
            raise HTTPError(req.full_url, payload, "unavailable", {}, None)
        out = io.BytesIO(json.dumps(payload).encode())
        out.status, out.url = 200, req.full_url
        return out

    def test_resume_legacy_sealed_roots_and_keep_pages_separate(self):
        url = sec._url("1", self.file)
        page = self.payloads[url]
        self.payloads[url] = 404
        self.assertEqual(sec.collect(self.root, {"1"}), {self.file["name"]: 404})
        before = _sha(self.recent)
        self.assertFalse(self.index.exists())
        self.payloads[url] = page
        self.assertFalse(sec.collect(self.root, {"1"}))
        self.assertFalse(sec.collect(self.root, {"1"}))
        self.assertEqual(self.opener.open.call_count, 3)
        self.assertEqual(_sha(self.recent), before)
        sec.load(self.db, self.root, before, _sha(self.index))
        self.assertEqual(self.db.execute("SELECT filed FROM filing ORDER BY filed").fetchall(),
                         [("2015-01-01",), ("2024-03-01",)])

    def test_skip_nonoverlap_and_root_only_compatibility(self):
        self.files.append(dict(self.file, name="CIK0000000001-submissions-002.json",
                               filingFrom="2022-02-02", filingTo="2022-02-02"))
        self.assertFalse(sec.collect(self.root, {"1"}, "2015-01-02", "2022-02-01"))
        self.assertEqual(self.opener.open.call_count, 1)
        sec.load(self.db, self.root, _sha(self.recent))
        self.assertEqual(self.db.execute("SELECT count(*) FROM filing").fetchone(), (1,))

    def test_no_offsite_or_cross_issuer_request(self):
        self.file["name"] = "CIK0000000002-submissions-001.json"
        with self.assertRaisesRegex(ValueError, "page name"):
            sec.collect(self.root, {"1"})
        self.assertEqual(self.opener.open.call_count, 1)
        with self.assertRaises(ValueError):
            sec._url("1", dict(name="https://invalid.example/"))

    def test_reject_wrong_page_count(self):
        self.file["filingCount"] = 2
        with self.assertRaisesRegex(ValueError, "pinned index"):
            sec.collect(self.root, {"1"})
        self.assertFalse(self.index.exists())

    def test_refusal_stops_and_unsealed_batches_remain_unpublished(self):
        self.payloads[sec._url("1")] = 429
        with self.assertRaises(HTTPError):
            sec.collect(self.root, {"1", "2"})
        self.assertEqual(self.opener.open.call_count, 1)
        self.assertFalse(self.recent.exists())

    def test_no_digest_replacement_and_no_partial_page_import(self):
        blob = self.root / hashlib.sha256(json.dumps(self.root_doc).encode()).hexdigest()
        blob.write_bytes(b"conflict")
        with self.assertRaisesRegex(ValueError, "immutable"):
            sec.collect(self.root, {"1"})
        self.assertEqual(blob.read_bytes(), b"conflict")

    def test_missing_page_detected_even_if_re_pinned(self):
        sec.collect(self.root, {"1"})
        batch = json.loads(self.index.read_bytes())
        batch["pages"] = {}
        self.index.write_text(json.dumps(batch))
        with self.assertRaisesRegex(ValueError, "coverage"):
            sec.load(self.db, self.root, _sha(self.recent), _sha(self.index))
