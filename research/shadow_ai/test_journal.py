"""Offline journal, schema and model boundary checks."""
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import forecast
import journal

DAY = "2026-12-23"
CLOSE = datetime(2026, 12, 23, 21, tzinfo=UTC)
CLOCK = CLOSE + timedelta(hours=1)
OPEN = datetime(2026, 12, 24, 14, 30, tzinfo=UTC)
PAYLOAD = dict(session=DAY, close_utc=CLOSE.isoformat(), open_utc=OPEN.isoformat(),
               recent_sessions=["2026-12-22", DAY], snapshot={"holdings": []})
ANSWER = dict(exposure_pct=62, confidence_pct=48, rationale="Illustrative test scenario only.",
              main_risk="Fictitious example.", sources=["https://example.org/report"])


def events(*items):
    return b"\n".join(map(forecast.encode, [
        {"type": "thread.started"}, {"type": "turn.started"},
        *[{"type": "item.completed", "item": {"type": kind, "text": json.dumps(ANSWER)}} for kind in items],
        {"type": "turn.completed"}]))


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name, "predictions")
        self.dir.mkdir()
        self.file = self.dir / (DAY + ".json")
        self.ask = Mock(return_value=ANSWER)

    def run_at(self, stamp=CLOCK, data=PAYLOAD):
        return journal.evaluate(self.dir, data, self.ask, lambda: stamp)

    def test_repeated_launch_one_vote_and_no_plan_metadata(self):
        self.run_at(data=dict(PAYLOAD, decision="forbidden", prior_exposure="hidden"))
        before = self.file.read_bytes()
        self.run_at()
        self.assertEqual(before, self.file.read_bytes())
        self.assertEqual(self.ask.call_count, 1)
        submitted = self.ask.call_args.args[0]
        self.assertEqual(set(submitted), {"session", "close_utc", "open_utc", "book", "cutoff_utc"})
        row = json.loads(before)
        self.assertEqual(row["input_sha256"], forecast.digest(submitted))
        self.assertEqual(row["forecast"], ANSWER)
        with self.assertRaises(FileExistsError):
            journal.save(self.file, {"overwrite": True})
        self.assertEqual(self.file.read_bytes(), before)

    def test_missing_late_and_preclose_never_predict(self):
        self.run_at(CLOSE - timedelta(minutes=1))
        self.run_at(data=dict(PAYLOAD, snapshot=None))
        self.assertEqual(self.run_at(OPEN)["state"], "missed")
        self.ask.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_expiry_during_forecast_or_commit(self):
        for stamps in ([CLOCK, OPEN], [CLOCK, CLOCK, OPEN]):
            with self.assertRaises(TimeoutError):
                journal.evaluate(self.dir, PAYLOAD, self.ask, Mock(side_effect=stamps))
            self.assertFalse(self.file.exists())

    def test_corruption_rejected_before_retry(self):
        self.run_at()
        self.file.write_bytes(self.file.read_bytes().replace(b'"exposure_pct": 62', b'"exposure_pct": 94'))
        with self.assertRaises(ValueError):
            self.run_at()
        self.assertEqual(self.ask.call_count, 1)

    def test_chain_and_skipped_session(self):
        self.run_at()
        row = json.loads(self.file.read_bytes())
        next_day = dict(session="2026-12-28", recent_sessions=[DAY, "2026-12-24", "2026-12-28"],
                        close_utc="2026-12-28T21:00:00+00:00", open_utc="2026-12-29T14:30:00+00:00",
                        snapshot={"holdings": []})
        outcome = self.run_at(CLOCK + timedelta(days=5), next_day)
        self.assertEqual(outcome["recent_gaps"], ["2026-12-24"])
        self.assertTrue((self.dir.parent / "missed" / "2026-12-24.json").is_file())
        self.assertEqual(json.loads((self.dir / "2026-12-28.json").read_bytes())["previous_sha256"],
                         row["sha256"])
        self.assertEqual(len(journal.read_chain(self.dir)[0]), 2)

    def test_deleted_tip_cannot_be_reforecast(self):
        self.run_at()
        self.file.unlink()
        with self.assertRaises(ValueError):
            self.run_at()
        self.assertEqual(self.ask.call_count, 1)

    def test_invalid_forecasts_leave_no_record(self):
        for change in (dict(exposure_pct=-1), dict(exposure_pct=101), dict(confidence_pct=1.5),
                       dict(confidence_pct=True), dict(orders=[]), dict(sources=[]),
                       dict(sources=["file:///private"]), dict(main_risk="")):
            self.ask.return_value = ANSWER | change
            with self.assertRaises(ValueError):
                self.run_at()
            self.assertFalse(self.file.exists())
        for pct in [0, 1, 55, 99, 100]:
            forecast.validate(ANSWER | dict(exposure_pct=pct))

    def test_reject_tool_use_and_missing_web_evidence(self):
        for tools in [("agent_message",), ("web_search", "command_execution", "agent_message"),
                      ("web_search", "mcp_tool_call", "agent_message"), ("web_search", "error")]:
            with self.assertRaises(ValueError):
                forecast.parse_events(events(*tools))

    def test_ephemeral_model_receives_only_the_snapshot(self):
        def fake(command, **kwargs):
            self.assertEqual(command[0], "cli")
            for flag in ("--ephemeral", "--ignore-user-config", "read-only", "never", "shell_tool",
                         "unified_exec", "apps", "multi_agent", "view_image"):
                self.assertIn(flag, command)
            self.assertEqual(list(kwargs["cwd"].iterdir()), [])
            self.assertNotIn("PRIVATE_TEST_VALUE", kwargs["env"])
            self.assertNotIn(b"forbidden", kwargs["input"])
            return subprocess.CompletedProcess(command, 0, events("web_search", "agent_message"))
        with patch.dict(os.environ, PRIVATE_TEST_VALUE="forbidden"), patch("subprocess.run", fake):
            self.assertEqual(forecast.predict("cli", {"holdings": []}), ANSWER)


if __name__ == "__main__":
    unittest.main()
