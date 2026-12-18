"""A fresh observation alone cannot establish that yesterday's book is intact."""

from uuid import UUID

import pytest

from stocker_batch import paper_coordination as coord, rc1_approval, rc1_paper_check
from stocker_batch import rc1_preview, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import TODAY, continuation


@pytest.mark.parametrize("change", ["cash", "shares", "asset", "bill", "history"])
def test_supervised_start_cannot_adopt_an_unexplained_change(journal, monkeypatch, change):
    broker, _ = continuation(journal, monkeypatch)
    if change == "cash":
        broker.cash += 1
    if change == "shares":
        broker.held["A"] += 2
    if change in ("asset", "bill"):
        broker.assets["BIL" if change == "bill" else "A"] = UUID(int=33)
    if change == "history":
        monkeypatch.setattr(v3_broker, "activity_history", lambda *_: ([], ()))
    # Today's private input and broker agree, including the unexplained change.
    account = rc1_approval.rc1_targets.Account(
        account=broker.account_id, session=str(TODAY), prior_equity="2000", cash=str(broker.cash),
        balances={s: str(q) for s, q in broker.held.items()}, assets=broker.assets, quotes={})
    proposal = dict(account=account.model_dump(mode="json"), legs=[], session=str(TODAY),
                    exposure="0.55", request_id="c"*64, plan_digest="d"*64)
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *_: saved)
    with pytest.raises(PaperReadBlocked):
        rc1_approval.approve(journal, broker, "planning", OPEN, account, saved["request_id"])
    assert not coord.find_session_approval(journal, broker.account_id, TODAY)
    assert len(broker.accepted) == 2


def test_changed_prior_statement_after_approval_stops_first_order(journal, monkeypatch):
    client, _ = continuation(journal, monkeypatch)
    saved = rc1_paper_check._read("planning", OPEN, None)
    account = rc1_approval.rc1_targets.Account.model_validate(saved["proposal"]["account"])
    digest = saved["request_id"]
    assert rc1_approval.approve(journal, client, "planning", OPEN, account, digest)["status"] == "approved"
    monkeypatch.setattr(v3_broker, "activity_history", lambda *_: ([], ()))
    with pytest.raises(PaperReadBlocked):
        rc1_supervised.run(journal, client, "open", TODAY, digest, "planning")
    assert len(client.accepted) == 2
