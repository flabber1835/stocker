"""The account baseline must still explain every position and dollar."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import paper_morning, rc1_account_basis as basis, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def test_baseline_rejects_unknown_activity_and_mismatched_inventory(journal, monkeypatch, disposable_database):
    client, digest = setup(monkeypatch, journal)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    account = SimpleNamespace(account=client.account_id, session=OPEN + timedelta(days=2),
                              recover_from=OPEN, assets=client.assets.copy(), balances=client.held.copy(),
                              cash_review=None, cash=client.cash)
    observed = client.snapshot().activity
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 11, 14, 31, tzinfo=timezone.utc))
    monkeypatch.setenv("STOCKER_PAPER_DSN", disposable_database)
    history = {OPEN: observed}
    monkeypatch.setattr(v3_broker, "activity_history", lambda _, day: ([], history.get(day, ())))
    record = basis.read(account)
    assert record["exposure"] == "0.55" and record["session"] == str(OPEN)
    assert record["exits"] == {} and not record["no_fills"]
    with monkeypatch.context() as pending:
        from stocker_batch import rc1_approval
        pending.setattr(rc1_approval, "pending", lambda _: [OPEN + timedelta(days=1)])
        with pytest.raises(PaperReadBlocked):
            basis.read(account)
    proposal = dict(basis=record)
    basis.confirm(journal, account, proposal, client)
    for change in [dict(cash=account.cash + 1), dict(balances={}),
                   dict(assets=account.assets | {"BIL": UUID(int=90)}), dict(recover_from=OPEN - timedelta(days=1))]:
        with pytest.raises(PaperReadBlocked):
            basis.confirm(journal, SimpleNamespace(**(vars(account) | change)), proposal, client)
    with pytest.raises(PaperReadBlocked):
        basis.confirm(journal, account, dict(basis=record | {"exposure": "1"}), client)
    history[OPEN + timedelta(days=1)] = observed
    with pytest.raises(PaperReadBlocked):
        basis.confirm(journal, account, proposal, client)
    history.clear()
    with pytest.raises(PaperReadBlocked):
        basis.confirm(journal, account, proposal, client)


def test_only_unspent_amount_in_an_exceptional_buy_survives():
    proposal = dict(legs=[dict(symbol="A", notional="100"), dict(symbol="X", shares="2"),
                          dict(symbol="Y", notional="20")])
    terminal = dict(security_id="A", notional="80", filled_shares="0.5", fill_price="100")
    review = dict(terminal=terminal, unattempted={"one": "X", "two": "Y"})
    assert basis._unfinished(proposal, review) == {"A": "30", "Y": "20"}
    assert basis._unfinished(proposal, None) == {}
    assert basis._unfinished(proposal, review, {"A": {"notional": "80"}, "Y": {"notional": "16"}}) == {
        "A": "30", "Y": "16"}
    assert basis._unfinished(proposal, dict(unsent=dict(security_id="A", notional="35"),
                                            unattempted={})) == {"A": "35"}
    with pytest.raises(PaperReadBlocked):
        basis._unfinished(proposal, dict(unsent=dict(security_id="A", notional="101"), unattempted={}))
    terminal.update(filled_shares="1")
    with pytest.raises(PaperReadBlocked):
        basis._unfinished(proposal, review)
