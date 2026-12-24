"""Synthetic calendar and publication tests. No database or market connections."""

from datetime import UTC, datetime, timedelta
import gzip
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock

import reader


DAY = datetime(2026, 12, 24, tzinfo=UTC)
CLOSE = DAY.replace(hour=18)
OPEN = (DAY + timedelta(days=4)).replace(hour=14, minute=30)
DATES = [str((DAY - timedelta(days=i)).date()) for i in reversed(range(61))]


def calendar():
    cal = Mock()
    cal.date_to_session.side_effect = lambda d, direction: OPEN.replace(hour=0, minute=0) if d == OPEN.date() else DAY
    cal.previous_session.return_value = DAY
    cal.next_session.return_value = OPEN.replace(hour=0, minute=0)
    cal.session_open.return_value = OPEN
    cal.session_close.side_effect = lambda d: CLOSE if d == DAY else OPEN.replace(hour=21)
    cal.sessions_window.side_effect = lambda d, n: [d - timedelta(days=i) for i in reversed(range(-n))]
    return cal


def publication(mutate=lambda s: None):
    bars = [dict(session=d, raw_close="20", signal_close=100+i) for i, d in enumerate(DATES)]
    series = {k: dict(asset=dict(ticker=k), bars=list(bars)) for k in ("AA", "BB", "CC")}
    series["AA"]["permanent_id"] = "private-identifier"
    mutate(series)
    panel = dict(series=series, spy=dict.fromkeys(DATES, 10), bill="canary")
    data = gzip.compress(json.dumps(panel).encode())
    digest = sha256(f"{DATES[-1]}|False|canary".encode()+data).digest()
    held = [dict(security_id="private-identifier", shares=2, exit_reason="review", prior_exposure="canary"),
            dict(security_id="BB", shares=1)]
    obs = dict(session=DATES[-1], shadow_nav=1000., shadow_drawdown=-.12, stops20=2,
               green_breadth=.1, damaged_breadth=.4, recent_r20=.02, recent_r40=.03,
               shadow_r5=.01, shadow_r10=.02, shadow_r20=.03, shadow_r40=-.05,
               target_core_exposure="canary", decision="canary", account="canary")
    return (False, "canary", digest, data, held, [dict(security_id="CC", intended="50")],
            {"private-identifier": "AA", "BB": "BB", "CC": "CC"}, "1000", obs)


class TestReader(unittest.TestCase):
    def test_blind_export_and_independent_shadow_weights(self):
        result = reader.collect(CLOSE + timedelta(minutes=15), calendar(), lambda *_: publication())
        serialized = json.dumps(result)
        for label in ("canary", "private-identifier", "shares", "shadow_nav", "exposure", "account", "decision"):
            self.assertNotIn(label, serialized)
        self.assertEqual(result["session"], DATES[-1])
        self.assertEqual(result["previous"], DATES[-2])
        self.assertEqual(len(result["recent_sessions"]), 65)
        self.assertEqual(result["open_utc"], OPEN.isoformat())
        data = result["snapshot"]
        self.assertEqual(data["wealth_core"]["drawdown_pct"], -12)
        self.assertEqual(data["holdings"][0]["weight_pct"], 4)
        self.assertTrue(data["holdings"][0]["exit"])
        self.assertEqual(data["entries"][0]["intended_weight_pct"], 5)
        self.assertEqual(data["entries"][0]["return_60d_pct"], 60)
        self.assertEqual(data["correlations_60d"], [dict(pair=["AA", "BB"], r=1)])
        self.assertEqual(data["planned_correlations_60d"], [dict(pair=["BB", "CC"], r=1)])

    def test_early_close_delay_and_expiry(self):
        for moment in (CLOSE, CLOSE + timedelta(seconds=899), OPEN, OPEN + timedelta(hours=1)):
            result = reader.collect(moment, calendar(), self.fail)
            self.assertIsNone(result["snapshot"])
        fetch = Mock(return_value=None)
        result = reader.collect(OPEN - timedelta(seconds=1), calendar(), fetch)
        self.assertIsNone(result["snapshot"])
        fetch.assert_called_once_with(DAY.date(), OPEN.date())

    def test_gap_never_splices_returns(self):
        row = publication(lambda series: series["AA"]["bars"].__setitem__(-15, None))
        result = reader.snapshot(row, DATES)
        self.assertIsNone(result["holdings"][0]["return_20d_pct"])
        self.assertGreater(result["holdings"][0]["return_5d_pct"], 0)
        self.assertEqual(result["correlations_60d"], [])

    def test_inconsistent_evidence_refused(self):
        bad = list(publication())
        bad[2] = bytes(32)
        for row in (bad, publication(lambda s: s["AA"]["asset"].update(ticker="ZZ")),
                    publication(lambda s: s["BB"]["bars"][-5].update(session="2026-12-28")),
                    publication(lambda s: s.pop("CC")),
                    publication(lambda s: s["CC"]["bars"].__setitem__(-1, None))):
            with self.assertRaises((ValueError, KeyError)):
                reader.snapshot(row, DATES)


if __name__ == "__main__":
    unittest.main()
