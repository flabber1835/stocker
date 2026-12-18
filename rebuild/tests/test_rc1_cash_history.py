"""Historical cash reviews must agree across successive supervised sessions."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, paper_coordination as coord, paper_morning
from stocker_batch import rc1_approval, rc1_paper_check, rc1_preview, rc1_resolution
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, evidence, journal


CLAIM = dict(action=str(UUID(int=71)), symbol="BIL", payable=str(OPEN), gross="1.25", kind="dividend")
CREDIT = dict(claim=CLAIM, identifier="paid", reference="distribution notice", code="DIV", amount="1.25")
TAX = dict(CREDIT, identifier="tax", reference="tax notice", code="DIVFT", amount="-0.25")
OTHER = dict(CREDIT, identifier="another", claim=dict(CLAIM, action=str(UUID(int=72))))
NEXT = OPEN + timedelta(days=1)
VERIFIED = dict(status="verified", filled=0)


def quiet_review(db, monkeypatch, day, starting_cash, *, previous=None):
    """Save a real approval and quiet receipt. Only the provider responses are synthetic."""
    account = evidence().model_copy(update=dict(session=day, cash=Decimal(starting_cash)))
    proposal = dict(session=str(day), account=account.model_dump(mode="json"), exposure="0",
                    request_id="a" * 64, plan_digest="b" * 64, legs=[])
    preview = rc1_preview._compile(proposal, bind_account=False).saved
    digest = preview["request_id"]
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *args: preview)
    monkeypatch.setattr(rc1_paper_check, "_observe", lambda *args: None)
    client = Mock(account_id=account.account)
    if previous is not None:
        prior = day - timedelta(days=1)
        client.request.side_effect = {
            f"/v2/account/activities?date={prior}&page_size=100": [posting(previous, prior)]
        }.__getitem__
    client.account.return_value.id = account.account
    client.open_orders.return_value = []
    approved = rc1_approval.approve(db, client, "planning", day - timedelta(days=1), account, digest)
    key = approved["approval_id"]
    request_id = coord.find_approval(db, key).plan_request_id
    execution.record_preflight(db, day, request_id, dict(
        status="no_trade", target_session=str(day), plan_request_id=request_id,
        plan_approval_id=key, paper_account_id=str(account.account)))
    now = datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc) + timedelta(hours=14)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)

    def resolve(link):
        activity = posting(link, day)

        def read(path):
            if path == "/v2/clock":
                return dict(timestamp=now.isoformat())
            assert path == f"/v2/account/activities?date={day}&page_size=100"
            return [activity]

        client.request.side_effect = read
        fields = dict(session=str(day), reference=f"statement {day}", preview_digest=digest, positions=[],
                      cash=str(account.cash + Decimal(link["amount"])), cash_links=[link])
        return rc1_resolution.resolve(db, client, day, digest, fields)

    return resolve


def posting(link, day):
    return dict(id=link["identifier"], date=str(day), activity_type=link["code"],
                net_amount=link["amount"], symbol=link["claim"]["symbol"], currency="USD", status="executed")


@pytest.fixture
def second(journal, monkeypatch):
    assert quiet_review(journal, monkeypatch, OPEN, "200")(CREDIT) == VERIFIED
    return quiet_review(journal, monkeypatch, NEXT, "201.25", previous=CREDIT)


@pytest.mark.parametrize("conflict", [
    dict(CREDIT, identifier="second-payment"),
    dict(OTHER, identifier="paid"),
    dict(TAX, claim=dict(CLAIM, gross="1.26")),
])
def test_history_rejects_repeated_claim_or_activity_and_changed_terms(journal, second, conflict):
    with pytest.raises(PaperReadBlocked):
        second(conflict)
    assert rc1_approval.pending(journal) == [NEXT]
    assert second(OTHER) == VERIFIED


def test_linked_tax_can_post_once_on_a_later_session(journal, monkeypatch, second):
    assert second(TAX) == VERIFIED
    third = quiet_review(journal, monkeypatch, NEXT + timedelta(days=1), "201.00", previous=TAX)
    with pytest.raises(PaperReadBlocked):
        third(dict(TAX, identifier="another-tax", code="DIVNRA"))
    assert rc1_approval.pending(journal) == [NEXT + timedelta(days=1)]


def test_later_tax_can_use_confirmed_sale_proceeds(monkeypatch, journal):
    from dataclasses import replace
    from stocker_batch import paper_open, rc1_reconcile, v3_broker, v3_statement
    from test_rc1_progress import batch

    client, plan, key = batch(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        paper_open.execute_approved(journal, client, journal, OPEN, plan, key, planning_dsn="planning")
    assert paper_open.execute_approved(journal, client, journal, OPEN, plan, key,
                                       recovery_symbol="A", submission_deadline=0)["status"] == "reconciled"
    current = client.snapshot()
    assert current.cash == Decimal(1120)  # $400 starting cash plus the $720 sale
    claim = dict(CLAIM, account=current.account, gross="2000", payable=str(OPEN - timedelta(days=1)))
    prior = v3_statement.Link.model_validate(dict(CREDIT, amount="2000", claim=claim))
    debit = v3_statement.Link.model_validate(dict(TAX, amount="-500", claim=claim))
    tax = v3_broker.capture(OPEN, [dict(id="tax", date=str(OPEN), symbol="BIL", activity_type="DIVFT",
                                        net_amount="-500", status="executed", currency="USD")])
    closing = replace(current, cash=Decimal(620), activity=current.activity + tax)
    assert rc1_reconcile.progress(journal, plan, key, closing, cash_links=(debit,), reviewed_cash=(prior,)) == 1
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile.progress(journal, plan, key, replace(closing, cash=Decimal(621)),
                               cash_links=(debit,), reviewed_cash=(prior,))


def test_missing_whole_review_cannot_erase_previous_credit(journal, second):
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=NULL WHERE target_session=%s", (OPEN,))
    assert rc1_approval.pending(journal) == [OPEN, NEXT]
    with pytest.raises(PaperReadBlocked):
        second(dict(CREDIT, identifier="second-payment"))


@pytest.mark.parametrize("after_first_check", [False, True])
def test_missing_prior_proof_cannot_be_ignored_at_commit(journal, second, monkeypatch, after_first_check):
    def remove_proof():
        journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_review=rc1_review-'cash_proof' WHERE target_session=%s",
                        (OPEN,))

    if after_first_check:
        original = rc1_resolution._proof

        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            remove_proof()
            return result

        monkeypatch.setattr(rc1_resolution, "_proof", changed)
    else:
        remove_proof()
    with pytest.raises(PaperReadBlocked):
        second(OTHER)
    assert rc1_approval.pending(journal) == [OPEN, NEXT]
