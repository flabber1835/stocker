"""Use only the postings proven before a supervised opening."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from stocker_batch import execution, paper_morning, rc1_approval, rc1_opening_cash, rc1_paper_check
from stocker_batch import rc1_preview, rc1_resolution, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_cash_history import CREDIT, TAX
from test_rc1_supervised import setup


NEXT = OPEN + timedelta(days=1)
LINKS = [dict(CREDIT, reference="1" * 64), dict(TAX, reference="2" * 64)]


def postings(day):
    return [dict(id=link["identifier"], date=str(day), activity_type=link["code"], currency="USD",
                 status="executed", symbol=link["claim"]["symbol"], net_amount=link["amount"]) for link in LINKS]


def reviewed(client, session=NEXT, before="400", links=LINKS):
    return rc1_targets.Account(account=client.account_id, session=str(session), prior_equity="2000",
                               cash=str(Decimal(before) + 1), balances={"A": "16"}, assets=client.assets, quotes={},
                               cash_review=dict(previous_cash=before, links=links))


def test_preopening_review_is_bound_and_never_posts_twice(journal, monkeypatch):
    observe = rc1_paper_check._observe
    client, digest = setup(monkeypatch, journal, quiet=True)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    monkeypatch.setattr(rc1_paper_check, "_observe", observe)
    account = reviewed(client)
    ordinary = account.model_copy(update={"cash_review": None})
    assert "cash_review" not in ordinary.model_dump(mode="json")
    now = paper_morning.utcnow() + timedelta(days=1)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    client.cash = account.cash
    client.session = NEXT
    monkeypatch.setattr(v3_broker, "activity_history", lambda *_: ([], ()))
    rows = postings(NEXT)
    monkeypatch.setattr(v3_broker, "observe", lambda *_, **kwargs: replace(
        client.snapshot(), activity=v3_broker.capture(NEXT, rows)))
    with pytest.raises(PaperReadBlocked):
        observe(ordinary, client)
    proposal = dict(account=account.model_dump(mode="json"), session=str(NEXT), exposure="1",
                    request_id="c" * 64, plan_digest="d" * 64, legs=[])
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *_: saved)
    digest = saved["request_id"]

    def approve():
        return rc1_approval.approve(journal, client, "planning", OPEN, account, digest)

    with journal.transaction(force_rollback=True):
        journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
        with pytest.raises(PaperReadBlocked):
            approve()
    for changed in (reviewed(client, before="401"), account.model_copy(update={"balances": {}})):
        with pytest.raises(PaperReadBlocked):
            rc1_opening_cash.basis(journal, changed)
    key = approve()["approval_id"]
    selected = rc1_approval.load(journal, client.account_id, NEXT, key)
    rows.pop()
    with pytest.raises(PaperReadBlocked):
        rc1_supervised.run(journal, client, "open", NEXT, digest, "planning")
    rows[:] = postings(NEXT)
    assert rc1_supervised.run(journal, client, "open", NEXT, digest, "planning")["status"] == "verified"
    assert rc1_resolution.closing(journal, selected, key) == (Decimal(401), {"A": Decimal(16)})
    assert not client.accepted
    # Neither a new ID for the same action nor the same ID for a new action is sufficient.
    for links in (LINKS, [dict(CREDIT, identifier="again", reference="3" * 64)],
                  [dict(CREDIT, claim=dict(CREDIT["claim"], action="00000000-0000-0000-0000-000000000099"),
                        reference="4" * 64)]):
        with pytest.raises(PaperReadBlocked):
            rc1_opening_cash.basis(journal, reviewed(client, NEXT + timedelta(days=1), "401", links))


@pytest.mark.parametrize("change", [dict(status="pending"), dict(activity_type="FEE"), dict(currency="EUR"),
                                    dict(symbol="other"), dict(net_amount="1.23"), dict(id="unrelated")])
def test_opening_requires_exact_executed_cash(monkeypatch, journal, change):
    client, _ = setup(monkeypatch, journal, quiet=True)
    account = reviewed(client)
    rows = postings(NEXT)
    assert len(rc1_opening_cash.confirm(account, v3_broker.capture(NEXT, rows))) == 2
    rows[0].update(change)
    with pytest.raises(PaperReadBlocked):
        rc1_opening_cash.confirm(account, v3_broker.capture(NEXT, rows))
