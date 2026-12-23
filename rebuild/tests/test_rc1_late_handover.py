"""Boundary checks for an explicitly timed first PAPER handover."""

from datetime import date, timedelta
import json

import pytest

from stocker_batch import paper_morning, paper_orders, rc1_auto_open, rc1_paper_inputs, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_migration_inventory import BILL, DAY, PAPER, SIM, STOCK, inventory
from test_rc1_paper_inputs import broker


def test_short_session_and_wrong_day():
    day = date(2026, 12, 24)
    cal = closing_calendar(day)
    opened, closed = (f(day).to_pydatetime() for f in (cal.session_open, cal.session_close))
    quarter = timedelta(minutes=15)
    assert paper_orders.session_window(day) == (opened, opened + quarter)
    assert paper_orders.session_window(day, late_start=closed - 2 * quarter)[1] == closed - quarter
    for start in (opened, opened - timedelta(days=1), closed - 2 * quarter + timedelta(seconds=1)):
        with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
            paper_orders.session_window(day, late_start=start)


def test_both_clocks_bounded_and_no_change_to_automatic_or_ordinary_orders(monkeypatch):
    client, rows, opened = broker(monkeypatch, DAY, {"A": STOCK})
    start = opened + timedelta(hours=1)
    now = start
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    clock = rows["/v2/clock"]
    clock["timestamp"] = now.isoformat()
    for ordinary in (client, paper_orders.GuardedClient(client, lambda: None)):
        with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
            paper_orders.check_market_and_asset(ordinary, DAY, "A", str(STOCK))
        with pytest.raises(PaperReadBlocked, match="NOT_OPEN_FOR_SESSION"):
            rc1_paper_inputs._check_clock(ordinary, DAY, opened, resize=True)
    with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
        rc1_auto_open.window(rc1_auto_open.Mandate(PAPER, SIM, BILL, DAY, DAY))
    with pytest.raises(PaperReadBlocked, match="WINDOW_ELAPSED"):
        rc1_supervised._deadline(DAY)
    guarded = paper_orders.LateHandoverClient(client, lambda: None, start)
    assert paper_orders.check_market_and_asset(guarded, DAY, "A", str(STOCK)) > 0
    end = start + timedelta(minutes=15)
    now = end - timedelta(seconds=1)
    clock["timestamp"] = end.isoformat()
    with pytest.raises(PaperReadBlocked):
        paper_orders.check_market_and_asset(guarded, DAY, "A", str(STOCK))
    with pytest.raises(PaperReadBlocked):
        rc1_paper_inputs._check_clock(guarded, DAY, opened, resize=True, handover_read=True)
    clock["timestamp"] = now.isoformat()
    now = end
    with pytest.raises(PaperReadBlocked):
        paper_orders.check_market_and_asset(guarded, DAY, "A", str(STOCK))
    with pytest.raises(PaperReadBlocked):
        rc1_supervised._deadline(DAY, late_start=start)


def test_release_is_canonical_private_and_specific(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path / "captures"))
    path = tmp_path / "migration-release.json"
    digest = "a" * 64
    release = dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_LATE_V2", preview_digest=digest,
                   start_utc="2026-12-21T16:02:00Z")
    path.touch(mode=0o600)
    proof = inventory("handover")
    for change in (dict(extra=True), dict(start_utc=None), dict(start_utc="2026-12-21T16:02:00"),
                   dict(start_utc="2026-12-21T16:62:00Z"), dict(preview_digest="b" * 64)):
        path.write_text(json.dumps(release | change))
        with pytest.raises(PaperReadBlocked, match="NOT_RELEASED"):
            proof.released(digest)
    path.write_text(json.dumps(release))
    assert proof.released(digest).isoformat() == "2026-12-21T16:02:00+00:00"
    with pytest.raises(PaperReadBlocked):
        inventory().released(digest)
