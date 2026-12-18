"""A fresh observation alone cannot establish that yesterday's book is intact."""

from contextlib import contextmanager
from uuid import UUID

import pytest

from stocker_batch import paper_coordination as coord, rc1_approval, rc1_paper_check
from stocker_batch import rc1_preview, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import MANDATE, TODAY, continuation


@pytest.mark.parametrize("stage", ["approve", "open", "verify"])
def test_missing_quiet_approval_cannot_reset_the_baseline(journal, monkeypatch, stage):
    client, _ = continuation(journal, monkeypatch, quiet=True)
    saved = rc1_paper_check._read("planning", OPEN, None)
    account = rc1_approval.rc1_targets.Account.model_validate(saved["proposal"]["account"])
    digest = saved["request_id"]

    def advance():
        if stage == "approve":
            return rc1_approval.approve(journal, client, "planning", OPEN, account, digest)
        return rc1_supervised.run(journal, client, stage, TODAY, digest, "planning")

    if stage != "approve":
        assert rc1_approval.approve(journal, client, "planning", OPEN, account, digest)["status"] == "approved"
    if stage == "verify":
        assert rc1_supervised.run(journal, client, "open", TODAY, digest, "planning")["status"] == "verified"
    with journal.transaction(force_rollback=True):
        assert journal.execute(f"DELETE FROM {coord.APPROVALS} WHERE target_session=%s", (OPEN,)).rowcount == 1
        with pytest.raises(PaperReadBlocked, match="RC1_PLAN_CONFLICT"):
            advance()
    assert advance()["status"] == ("approved" if stage == "approve" else "verified")
    assert not client.accepted


@pytest.mark.parametrize("stage", ["approve", "open", "restart"])
@pytest.mark.parametrize("change", ["request_id", "plan_digest", "owner", "missing"])
def test_supervised_continuation_requires_the_approved_parent(journal, monkeypatch, stage, change):
    read = rc1_paper_check._read
    client, _ = continuation(journal, monkeypatch)
    saved = rc1_paper_check._read("planning", OPEN, None)
    account = rc1_approval.rc1_targets.Account.model_validate(saved["proposal"]["account"])
    digest = saved["request_id"]
    owner = MANDATE.shadow

    @contextmanager
    def published(dsn, *args, **kwargs):
        # The current decision is internally consistent. Its planning history
        # must also match the one used by the preceding verified PAPER opening.
        with rc1_paper_check._planning_connection(dsn) as db:
            db.read_only = True
            yield db, ("c" * 64, "d" * 64, owner, "capture"), saved

    monkeypatch.setattr(rc1_paper_check, "_read", read)
    monkeypatch.setattr(rc1_paper_check, "publication", published)

    def approve():
        return rc1_approval.approve(journal, client, "planning", OPEN, account, digest)

    def dispatch():
        return rc1_supervised.run(journal, client, "open", TODAY, digest, "planning")

    if stage != "approve":
        assert approve()["status"] == "approved"
    if stage == "restart":
        client.interrupt = 3
        with pytest.raises(SystemExit):
            dispatch()
    with rc1_paper_check._planning_connection("planning") as db:
        if change == "owner":
            owner = UUID(int=91)
        elif change == "missing":
            db.execute("DELETE FROM stocker_rebuild.rc1_publication")
        else:
            db.execute(f"UPDATE stocker_rebuild.rc1_publication SET {change}=%s", ("f" * 64,))
    if stage == "restart":
        assert rc1_supervised.run(journal, client, "recover", TODAY, digest)["status"] == "reconciled"
    with pytest.raises(PaperReadBlocked, match="RC1_PREDECESSOR_MISMATCH"):
        approve() if stage == "approve" else dispatch()
    if stage == "approve":
        assert not coord.find_session_approval(journal, client.account_id, TODAY)
    assert len(client.accepted) == (3 if stage == "restart" else 2)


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
