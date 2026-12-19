from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

from deploy import shadow_host as host
from stocker_batch import rc1_issuer_cache as cache
from test_rc1_issuer_cache import NOW, source
from test_rc1_issuer_reference import EMAIL, REVIEW, URL, reviewed_file


def test_capacity_respects_holidays_exclusive_expiry_and_order():
    now = datetime(2026, 11, 25, 19, tzinfo=timezone.utc)
    friday = datetime(2026, 11, 27, 17, 30, tzinfo=timezone.utc)
    monday = datetime(2026, 11, 30, 17, 30, tzinfo=timezone.utc)
    late = timedelta(minutes=5)
    assert cache._capacity_risk(now, [friday])
    assert not cache._capacity_risk(now, [monday + late, friday + late])
    assert cache._capacity_risk(now, [monday, friday + late])
    assert cache._capacity_risk(now, [now + timedelta(days=30)] * 64)


def test_reports_only_current_review_counts_and_preserves_expiry(tmp_path, source):
    assert cache.maintain(tmp_path, EMAIL, initialize=True) == "refreshed"
    original = (tmp_path / cache.NAME).read_bytes()
    assert cache.queue(tmp_path) == dict(confirmed=1, expired=0, expiring=1, future=0, pending=0,
                                         partial=False, capacity_risk=False)
    reviewed_file(tmp_path, REVIEW | dict(reviewed=NOW.isoformat()))
    assert cache.queue(tmp_path)["pending"] == 1
    reviewed_file(tmp_path, REVIEW | dict(reviewed=(NOW + timedelta(days=1)).isoformat()))
    assert cache.queue(tmp_path)["future"] == 1
    reviewed_file(tmp_path)
    source.now = datetime(2026, 10, 31, tzinfo=timezone.utc)
    assert cache.queue(tmp_path) == dict(confirmed=0, expired=1, expiring=0, future=0, pending=0,
                                         partial=False, capacity_risk=False)
    assert (tmp_path / cache.NAME).read_bytes() == original and len(source.reads) == 2


def test_queue_warning_and_failure_are_generic(tmp_path, source, capsys, monkeypatch):
    source.responses[URL] = TimeoutError(EMAIL)
    assert cache.maintain(tmp_path, EMAIL, initialize=True) == "partial"
    source.now = datetime(2026, 10, 30, 20, tzinfo=timezone.utc)
    host._issuer_counts(tmp_path)
    line = capsys.readouterr().out
    assert EMAIL not in line and URL not in line and REVIEW["cik"] not in line
    counts = json.loads(line)
    assert counts["capacity_risk"] and counts["pending"] == 1 and counts["partial"]
    monkeypatch.setattr(cache, "queue", Mock(side_effect=OSError(EMAIL)))
    host._issuer_counts(tmp_path)
    assert json.loads(capsys.readouterr().out) == {"job": "rc1-issuer-queue", "unavailable": True}
