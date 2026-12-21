"""Display source checks against disposable planning and PAPER journals only."""

from datetime import date, datetime, timedelta, timezone
import json
from uuid import UUID

import pytest

from deploy import mobile_sources as sources
from stocker_batch import execution, paper_coordination as coord, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import TODAY, continuation, unused_approval
from test_rc1_rehearsal_actions import rehearsal
from test_rc1_supervised import setup

PAPER = UUID(int=778)
NOW = datetime(2026, 12, 9, 16, tzinfo=timezone.utc)


@pytest.mark.parametrize("now, expected", [
    ("2026-03-06T14:29:59.999999", "2026-03-06T14:30:00"),
    ("2026-03-06T14:30:00", "2026-03-09T13:30:00"),
    ("2026-11-26T10:15:15", "2026-11-27T14:30:00"),
    ("2026-12-19T00:20:00", "2026-12-21T14:30:00"),
])
def test_countdown_tracks_exchange_open_across_holiday_dst_and_weekend(now, expected):
    assert sources.next_open(datetime.fromisoformat(now + "+00:00")) == expected + "+00:00"


def test_holiday_and_early_close_use_the_exchange_session():
    friday = date(2026, 11, 27)
    early_close = datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        sources._current(friday, early_close - timedelta(seconds=1), opening=False)
    sources._current(friday, early_close, opening=False)
    for opening in (True, False):
        sources._current(friday, early_close + timedelta(days=2), opening=opening)
        sources._current(date(2026, 11, 25), early_close - timedelta(days=1), opening=opening)
    next_deadline = datetime(2026, 11, 30, 14, 45, tzinfo=timezone.utc)
    sources._current(friday, next_deadline - timedelta(seconds=1), opening=True)
    with pytest.raises(sources.Stale):
        sources._current(friday, next_deadline, opening=True)


@pytest.mark.parametrize("quiet", [False, True])
def test_only_unused_superseded_approvals_can_be_skipped(monkeypatch, journal, quiet):
    unused_approval(journal, monkeypatch)
    client, run = continuation(journal, monkeypatch, quiet=quiet)
    assert run()["status"] == "verified"
    now = NOW + timedelta(days=1)
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s WHERE rc1_verified_at IS NOT NULL", (now,))
    rows = sources.fills(journal, client.account_id, now)
    assert [r["day"] for r in rows] == ([] if quiet else [str(TODAY)] * 2 + [str(OPEN)] * 2)
    # Even with a newer verified opening, an earlier attempt or no-trade receipt must block.
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=NULL WHERE target_session=%s", (OPEN,))
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_VERIFICATION_REQUIRED"):
        sources.fills(journal, client.account_id, now)


def test_twenty_slots_cover_entries_exits_and_the_last_cooling_session():
    snapshot = dict(holdings=[dict(slot=19, symbol="AX", shares="1e-9", exit_reason="stop")],
                    entries=[dict(slot=0, symbol="BX")])
    cooling = [dict(slot=12, security_id="a", age=0), dict(slot=15, security_id="b", age=20)]
    rows = sources._slots(snapshot, cooling)
    assert [row["number"] for row in rows] == list(range(1, 21))
    assert rows[0] == dict(number=1, symbol=None, shares=None, exit=False, entry="BX", cooldown=0)
    assert rows[-1] == dict(number=20, symbol="AX", shares="0.000000001", exit=True, entry=None, cooldown=0)
    assert rows[1] == dict(number=2, symbol=None, shares=None, exit=False, entry=None, cooldown=0)
    assert [row["cooldown"] for row in rows if row["cooldown"]] == [21, 1]
    for invalid in (None, cooling * 2, [dict(slot=0, security_id="x", age=4)],
                    [dict(slot=19, security_id="y")], [dict(slot=1, security_id="z", age=21)]):
        with pytest.raises(ValueError):
            sources._slots(snapshot, invalid)


def test_snapshot_reads_only_an_undisputed_current_published_plan(rehearsal, monkeypatch):
    r = rehearsal
    with r.db.transaction():
        r.db.execute("SET TRANSACTION READ ONLY")
        view = sources.plan(r.db, r.account, r.now())
        assert set(view) == {"close", "opening", "target", "previous", "slots"}
        assert view["previous"] == "1"
        assert view["target"] == "1" and len(view["slots"]) == 20
        decision = sources.rc1_report._decision
        with monkeypatch.context() as patch:
            previous = "0.55"
            patch.setattr(sources.rc1_report, "_decision", lambda *args: dict(decision(*args), previous=previous))
            assert sources.plan(r.db, r.account, r.now()) == dict(view, previous=previous)
            previous = "0.56"
            with pytest.raises(ValueError):
                sources.plan(r.db, r.account, r.now())
        assert all(row["symbol"] and row["shares"] and not row["cooldown"] for row in view["slots"])
        assert str(r.account) not in json.dumps(view)
        with pytest.raises(ValueError):
            sources.plan(r.db, PAPER, r.now())
        deadline = r.now() + timedelta(days=1, minutes=10)
        assert sources.plan(r.db, r.account, deadline - timedelta(seconds=1)) == view
        with pytest.raises(sources.Stale):
            sources.plan(r.db, r.account, deadline)
    r.db.execute("UPDATE stocker_rebuild.rc1_panel SET digest='other'")
    with pytest.raises(ValueError):
        sources.plan(r.db, r.account, r.now())


@pytest.mark.parametrize("quiet", [False, True])
def test_fills_are_stable_and_only_from_verified_openings(monkeypatch, journal, quiet):
    client, digest = setup(monkeypatch, journal, quiet=quiet)
    owner = client.account_id
    with pytest.raises(ValueError):
        sources.fills(journal, owner, NOW)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s", (NOW,))
    with journal.transaction():
        journal.execute("SET TRANSACTION READ ONLY")
        rows = sources.fills(journal, owner, NOW)
        assert rows == sources.fills(journal, owner, NOW)
        assert str(owner) not in json.dumps(rows)
        assert len(rows) == (0 if quiet else 2)
        assert len({r["id"] for r in rows}) == len(rows)
        for row in rows:
            assert set(row) == {"id", "symbol", "day", "shares", "side"} and len(row["id"]) == 64
            assert row["day"] == str(OPEN) and row["side"] in ("buy", "sell")
        with pytest.raises(sources.Stale):
            sources.fills(journal, owner, NOW + timedelta(days=1))
        with pytest.raises(PaperReadBlocked):
            sources.fills(journal, PAPER, NOW)
    if not quiet:
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"status":"unknown"}}'""")
        with pytest.raises(PaperReadBlocked):
            sources.fills(journal, owner, NOW)
