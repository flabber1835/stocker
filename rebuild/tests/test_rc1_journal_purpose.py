from datetime import timedelta
from unittest.mock import Mock

import pytest

from stocker_batch import paper_coordination as coord, paper_morning, paper_orders, rc1_approval, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


@pytest.mark.parametrize("offset", [-1, 1])
def test_other_dates_cannot_erase_a_success(journal, monkeypatch, offset):
    client, digest = setup(monkeypatch, journal)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"

    def stamp():
        return journal.execute(f"SELECT rc1_verified_at FROM {coord.APPROVALS}").fetchone()[0]

    before = stamp()
    now = paper_morning.utcnow() + timedelta(days=offset)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    with pytest.raises(PaperReadBlocked, match="RC1_VERIFICATION_DATE_INVALID"):
        rc1_supervised.run(journal, client, "verify", OPEN, digest)
    assert before and stamp() == before and not rc1_approval.pending(journal)


def test_supervised_approval_rejects_existing_generic_history(journal, monkeypatch):
    from stocker_batch import postgres
    client, _ = setup(monkeypatch, journal)
    postgres.save_result(journal, "b" * 64, dict(status="blocked"))
    with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_ALREADY_IN_USE"):
        rc1_approval._journal(journal, client.account_id)


def test_damaged_prior_plan_cannot_hide_a_current_unknown(journal, monkeypatch):
    from stocker_batch import postgres

    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    original, = client.accepted
    postgres.save_result(journal, "b" * 64, dict(status="rc1_supervised"), target=OPEN - timedelta(days=1),
                         payload={})
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    with pytest.raises(PaperReadBlocked, match="RC1_PLAN_CONFLICT"):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert client.lookups == [original] and list(client.accepted) == [original]


def test_generic_commands_never_enter_supervised_journal(journal, disposable_database, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    callback = Mock(return_value={"status": "entered"})

    def blocked():
        result = paper_orders.run_paper_session(disposable_database, callback)
        assert result == dict(status="blocked", reason="RC1_DEDICATED_JOURNAL")
        callback.assert_not_called()

    blocked()
    with monkeypatch.context() as failure:
        failure.setattr(rc1_supervised, "_verify", Mock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    blocked()
    assert rc1_supervised.run(journal, client, "verify", OPEN, digest)["status"] == "verified"
    blocked()
