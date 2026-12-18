from dataclasses import replace
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import opening_watch
from stocker_batch import execution, paper_coordination, rc1_auto_open, rc1_supervised
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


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
    assert opening_watch.missing(journal, policy, [OPEN]) == OPEN
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    assert not client.accepted
    with journal.transaction(force_rollback=True):
        journal.execute("CREATE SCHEMA stocker_sim")
        with pytest.raises(ValueError):
            opening_watch.missing(journal, policy, [OPEN])
    with journal.transaction():
        journal.execute("SET TRANSACTION READ ONLY")
        assert opening_watch.missing(journal, policy, [OPEN]) is None
        assert opening_watch.missing(journal, replace(policy, paper=UUID(int=2)), [OPEN]) == OPEN
        with pytest.raises(ValueError):
            opening_watch.missing(journal, replace(policy, bill=UUID(int=3)), [OPEN])
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_review='{{}}'")
        assert opening_watch.missing(journal, policy, [OPEN]) == OPEN
    journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    with pytest.raises(ValueError):
        opening_watch.missing(journal, policy, [OPEN])


def test_latest_verified_ordinary_opening_clears_restart_notice(monkeypatch):
    following = date(2026, 12, 10)
    policy = rc1_auto_open.Mandate(UUID(int=1), UUID(int=2), UUID(int=3), OPEN, following)
    db = Mock()
    mode = Mock()
    mode.fetchone.return_value = (False,)
    db.execute.side_effect = [mode, [(OPEN, "sales")], mode, [(OPEN, "sales"), (following, "ordinary")]]
    def load(db, owner, day, key):
        account = SimpleNamespace(session=day, assets={"BIL": policy.bill}, reduce_only=key == "sales")
        return SimpleNamespace(saved={"proposal": {"account": account}})

    monkeypatch.setattr(opening_watch.rc1_approval, "load", load)
    monkeypatch.setattr(opening_watch.rc1_targets.Account, "model_validate", staticmethod(lambda a: a))
    verify = Mock()
    monkeypatch.setattr(opening_watch.rc1_paper_state, "_opening", verify)
    assert opening_watch.missing(db, policy, [OPEN]) == opening_watch.RestartRequired(OPEN)
    assert opening_watch.missing(db, policy, [OPEN, following]) is None
    assert [c.args[3] for c in verify.call_args_list] == ["sales", "sales", "ordinary"]
