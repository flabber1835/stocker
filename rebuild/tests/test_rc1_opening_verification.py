"""The final independent observation must survive crashes, new sessions and lookups."""

from datetime import timedelta
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import paper_coordination, rc1_approval, rc1_operations, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def pending(db, client, disposable_database):
    page, ok = rc1_operations.render(disposable_database, OPEN + timedelta(days=1))
    assert not ok and "Pending account verification" in page and str(OPEN) in page
    assert str(client.account_id) not in page
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_VERIFICATION_REQUIRED"):
        rc1_approval._journal(db, client.account_id)


@pytest.mark.parametrize("quiet", [False, True])
def test_restart_after_last_receipt_cannot_skip_account_check(journal, monkeypatch, quiet, disposable_database):
    client, digest = setup(monkeypatch, journal, quiet=quiet)
    with monkeypatch.context() as crash:
        crash.setattr(rc1_supervised, "_verify", Mock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    with psycopg.connect(disposable_database, autocommit=True) as db:
        paper_coordination.initialize(db)
        pending(db, client, disposable_database)
        with monkeypatch.context() as blocked:
            blocked.setattr(rc1_approval.check, "review", Mock(side_effect=AssertionError))
            with pytest.raises(PaperReadBlocked, match="RC1_OPENING_VERIFICATION_REQUIRED"):
                rc1_approval.approve(db, client, None, OPEN, None, "bad")
        assert rc1_supervised.run(db, client, "verify", OPEN, digest)["status"] == "verified"
        assert rc1_operations.render(disposable_database, OPEN + timedelta(days=1))[1]
        assert rc1_approval._journal(db, client.account_id)
        client.cash += 1
        with pytest.raises(PaperReadBlocked):
            rc1_supervised.run(db, client, "verify", OPEN, digest)
        pending(db, client, disposable_database)
    assert len(client.accepted) == (0 if quiet else 2)


def test_last_lookup_does_not_complete_verification(journal, monkeypatch, disposable_database):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    pending(journal, client, disposable_database)
    assert rc1_supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    assert rc1_operations.render(disposable_database, OPEN)[1]


def test_other_unverified_opening_prevents_preapproved_dispatch(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    approval = paper_coordination.find_session_approval(journal, client.account_id, OPEN)
    remaining = Mock(return_value=[OPEN - timedelta(days=1)])
    monkeypatch.setattr(rc1_approval, "pending", remaining)
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_VERIFICATION_REQUIRED"):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    remaining.assert_called_once_with(journal, resume=approval.approval_id)
    assert not client.accepted


def test_delayed_evidence_is_visible_after_restart(journal, monkeypatch, disposable_database):
    client, digest = setup(monkeypatch, journal)
    stale = client.snapshot()
    with monkeypatch.context() as delayed:
        delayed.setattr(v3_broker, "observe", lambda *args, **kwargs: stale)
        assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "unknown"
    pending(journal, client, disposable_database)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    assert len(client.accepted) == 2
