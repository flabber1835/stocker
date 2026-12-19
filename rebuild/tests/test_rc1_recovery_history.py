"""Recovery can skip an unused approval only when there is no review."""

from datetime import timedelta

import pytest

from stocker_batch import paper_coordination as coord, postgres, rc1_account_basis, rc1_approval
from stocker_batch import rc1_preview, rc1_supervised, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def test_intervening_empty_review_is_not_an_unused_approval(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal, quiet=True)
    result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert result["status"] == "verified" and not client.accepted
    original = coord.find_session_approval(journal, client.account_id, OPEN)
    selected = rc1_approval.load(journal, client.account_id, OPEN, original.approval_id)
    proposal = selected.saved["proposal"]
    account = rc1_targets.Account.model_validate(proposal["account"])

    # The next approval expired with no receipt, claim, intent or verification.
    day = OPEN + timedelta(days=1)
    skipped = dict(proposal, session=str(day), account=dict(proposal["account"], session=str(day)))
    preview = rc1_preview._compile(skipped, bind_account=False)
    saved = rc1_preview.supervised(preview.saved, OPEN).saved
    assert postgres.save_result(journal, saved["request_id"], saved, target=day, payload=skipped) == saved
    key = coord.approve(journal, saved, client.account_id, day)
    assert key
    current = account.model_copy(update=dict(session=day + timedelta(days=1), recover_from=OPEN))
    assert rc1_account_basis._verified(journal, current)[0]["approval_id"] == original.approval_id

    changed = journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review='{{}}' WHERE approval_id=%s", (key,))
    assert changed.rowcount == 1
    assert not rc1_approval.pending(journal)
    with pytest.raises(PaperReadBlocked, match="RC1_RECOVERY_UNPROVEN"):
        rc1_account_basis._verified(journal, current)
