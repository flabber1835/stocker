"""Forward collection tests. All requests are intercepted in memory."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research.history_ledger import capture
from research.history_ledger.directories import _HEADER


class CaptureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.nasdaq = capture._URLS["nasdaq"]
        self.sec = capture._URLS["sec"]
        self.payloads = {
            self.nasdaq: (_HEADER + "\n" + "".join(
                f"Y|S{i}|Alpha|Q|S|N|100|N|D||S{i}|N\n" for i in range(5000)
            ) + "File Creation Time: 0723202521:32|||||\n").encode(),
            self.sec: json.dumps({
                "fields": ["cik", "name", "ticker", "exchange"],
                "data": [[i + 1, "Alpha", f"S{i}", None] for i in range(5000)]
            }).encode(),
        }
        self.status = {}
        self.opener = self.enterContext(patch.object(capture, "build_opener"))
        self.opener.return_value.open.side_effect = self.respond

    def respond(self, request, timeout):
        url = request.full_url
        response = io.BytesIO(self.payloads[url])
        response.status = self.status.get(url, 200)
        response.url = url
        return response

    def test_nasdaq_only_never_contacts_sec(self):
        report = capture.collect(self.root, nasdaq_only=True)
        self.assertFalse(report["errors"])
        self.assertEqual(set(report["records"]), {"nasdaq"})
        self.opener.return_value.open.assert_called_once()
        self.assertEqual(self.opener.return_value.open.call_args.args[0].full_url, self.nasdaq)

    def test_unchanged_capture_preserves_both_receipts(self):
        for _ in range(2):
            report = capture.collect(self.root)
            self.assertEqual(report["scope"], "LEADS ONLY")
            self.assertFalse(report["errors"])
            for record in report["records"].values():
                self.assertEqual(record["sha256"], hashlib.sha256(self.payloads[record["url"]]).hexdigest())
                self.assertTrue(record["retrieved_utc"].endswith("+00:00"))
            self.assertEqual(report["records"]["nasdaq"]["created_utc"], "2025-07-24T01:32:00+00:00")
        self.assertEqual(len(list(self.root.glob("*.json"))), 2)
        self.assertEqual(len(list(self.root.iterdir())), 4)
        self.assertEqual(self.opener.return_value.open.call_count, 4)
        self.opener.assert_called_with(capture._Direct)

    def test_truncated_directory_and_redirect_preserve_prior_files(self):
        capture.collect(self.root)
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        rows = self.payloads[self.nasdaq].splitlines()
        self.payloads[self.nasdaq] = b"\n".join([rows[0], rows[1], rows[-1]])
        self.status[self.sec] = 302
        report = capture.collect(self.root)
        self.assertEqual(set(report["errors"]), {"sec", "nasdaq"})
        self.assertFalse(report["records"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertEqual(self.opener.return_value.open.call_count, 4)

    def test_reject_oversize_and_partial_failure(self):
        self.payloads[self.sec] += b" " * capture._LIMIT
        report = capture.collect(self.root)
        self.assertEqual(set(report["errors"]), {"sec"})
        self.assertEqual(set(report["records"]), {"nasdaq"})

    def test_never_replace_conflicting_bytes(self):
        sha = hashlib.sha256(self.payloads[self.sec]).hexdigest()
        (self.root / sha).write_bytes(b"conflict")
        self.assertIn("sec", capture.collect(self.root)["errors"])
        self.assertEqual((self.root / sha).read_bytes(), b"conflict")
