from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import opening_watch
from stocker_batch import disputes, execution, paper_coordination, rc1_auto_open, rc1_supervised
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def test_verified_opening_needs_current_undisputed_evidence(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal, quiet=True)
    policy = rc1_auto_open.Mandate(client.account_id, UUID(int=77), client.assets["BIL"], OPEN, OPEN)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    now = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)

    def missing():
        return opening_watch.missing(journal, policy, [OPEN], now)

    for minute, expected in ((29, OPEN), (30, None), (59, None), (61, OPEN)):
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_verified_at=%s",
                        (now.replace(hour=14, minute=0) + timedelta(minutes=minute),))
        assert missing() == expected
    journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_verified_at=%s", (now,))
    assert missing() is None
    plan, = journal.execute(f"SELECT plan_request_id FROM {paper_coordination.APPROVALS}").fetchone()
    disputes.record(journal, OPEN, plan, "other", {})
    assert missing() == OPEN
    journal.execute(f"UPDATE {disputes.DISPUTES} SET decision='confirm-original', evidence='reviewed'")
    assert missing() is None
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET nonce=%s", (UUID(int=55),))
        with pytest.raises(opening_watch.rc1_approval.PaperReadBlocked):
            missing()
    disputes.record(journal, OPEN - timedelta(days=1), plan, "older", {})
    assert missing() == OPEN


def test_startup_rechecks_every_authorized_session_even_after_expiry():
    first, last = date(2026, 11, 25), date(2026, 11, 27)
    policy = rc1_auto_open.Mandate(UUID(int=1), UUID(int=2), UUID(int=3), first, last)

    def due(day, hour, minute):
        return opening_watch.due(policy, datetime(2026, 11, day, hour, minute, tzinfo=timezone.utc))

    assert due(24, 20, 0) == []
    assert due(25, 14, 44) == []
    assert due(25, 14, 45) == [first]
    assert due(26, 20, 0) == [first]
    assert due(27, 14, 32) == [first]
    assert due(30, 16, 0) == [first, last]


def test_monitor_requires_approval_verification_and_quiet_receipt(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal, quiet=True)
    policy = rc1_auto_open.Mandate(client.account_id, UUID(int=77), client.assets["BIL"], OPEN, OPEN)
    now = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    assert opening_watch.missing(journal, policy, [OPEN], now) == OPEN
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    assert not client.accepted
    journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_verified_at=%s", (now,))
    with journal.transaction(force_rollback=True):
        journal.execute("CREATE SCHEMA stocker_sim")
        with pytest.raises(ValueError):
            opening_watch.missing(journal, policy, [OPEN], now)
    with journal.transaction():
        journal.execute("SET TRANSACTION READ ONLY")
        assert opening_watch.missing(journal, policy, [OPEN], now) is None
        assert opening_watch.missing(journal, replace(policy, paper=UUID(int=2)), [OPEN], now) == OPEN
        with pytest.raises(ValueError):
            opening_watch.missing(journal, replace(policy, bill=UUID(int=3)), [OPEN], now)
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_review='{{}}'")
        assert opening_watch.missing(journal, policy, [OPEN], now) == OPEN
    journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    with pytest.raises(ValueError):
        opening_watch.missing(journal, policy, [OPEN], now)


def test_latest_verified_ordinary_opening_clears_restart_notice(monkeypatch):
    following = date(2026, 12, 10)
    policy = rc1_auto_open.Mandate(UUID(int=1), UUID(int=2), UUID(int=3), OPEN, following)
    db = Mock()
    mode = Mock()
    mode.fetchone.return_value = (False,)
    now = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
    prior = (OPEN, now - timedelta(days=1), "sales", "first", UUID(int=4), "first", {}, {})
    next_row = (following, now, "ordinary", "second", UUID(int=5), "second", {}, {})
    db.execute.side_effect = [mode, [prior], [], [], [], mode, [prior, next_row], [], [], []]

    def load(approval, owner, day, row):
        account = SimpleNamespace(session=day, assets={"BIL": policy.bill}, reduce_only=approval.approval_id == "sales")
        return SimpleNamespace(saved={"proposal": {"account": account}})

    monkeypatch.setattr(opening_watch.rc1_approval, "recheck", load)
    monkeypatch.setattr(opening_watch.rc1_targets.Account, "model_validate", staticmethod(lambda a: a))
    verify = Mock()
    monkeypatch.setattr(opening_watch.rc1_paper_state, "_opening", verify)
    assert opening_watch.missing(db, policy, [OPEN], now) == opening_watch.RestartRequired(OPEN)
    assert opening_watch.missing(db, policy, [OPEN, following], now) is None
    assert [c.args[3] for c in verify.call_args_list] == ["sales", "sales", "ordinary"]
    assert db.execute.call_count == 10

    # No per-day dispute, nonce or receipt queries. Posted-funding proofs are checked separately.
    now = datetime(2027, 5, 1, tzinfo=timezone.utc)
    days = list(opening_watch.closing_calendar(OPEN).sessions_window(OPEN, 65).date)
    calls = [mode]
    for start in range(0, len(days), 32):
        calls.extend([[(d, now, str(d), str(d), UUID(int=5), str(d), {}, {}) for d in days[start:start+32]],
                      [], [], []])
    db.reset_mock()
    db.execute.side_effect = calls
    assert opening_watch.missing(db, policy, days, now) is None
    assert db.execute.call_count == 13
