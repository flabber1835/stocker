"""A dividend reported after a verified opening appends proof to the next approval."""

from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from stocker_batch import paper_coordination as coord, paper_morning, rc1_account_basis, rc1_approval
from stocker_batch import rc1_opening_cash, rc1_paper_check, rc1_preview, rc1_recovery_prices
from stocker_batch import rc1_resolution, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, evidence, journal
from test_rc1_cash_history import CREDIT, OTHER, VERIFIED, posting, quiet_review
from test_rc1_opening_cash import LINKS, NEXT, postings, reviewed
from test_rc1_supervised import setup


def prepare(journal, monkeypatch, *, gap=False, quiet=True, posted=OPEN):
    observe = rc1_paper_check._observe
    client, digest = setup(monkeypatch, journal, quiet=quiet)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    monkeypatch.setattr(rc1_paper_check, "_observe", observe)
    history = {OPEN: [json.loads(row.content) for row in client.snapshot().activity]}
    history.setdefault(posted, []).extend(postings(posted))

    def read(_, day):
        rows = history.get(day, [])
        return rows, v3_broker.capture(day, rows)

    monkeypatch.setattr(v3_broker, "activity_history", read)
    session = NEXT + timedelta(days=int(gap))
    now = paper_morning.utcnow() + (session - OPEN)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    client.session, client.timestamp = session, now.isoformat()
    before = client.cash
    client.cash += 1
    account = rc1_targets.Account(
        account=client.account_id, session=str(session), prior_equity="2000", cash=str(client.cash),
        balances={name: str(value) for name, value in client.held.items()}, assets=client.assets, quotes={},
        recover_from=str(OPEN) if gap else None,
        cash_review=dict(previous_cash=str(before), links=[dict(link, posted=str(posted)) for link in LINKS]))
    proposal = dict(account=account.model_dump(mode="json"), session=str(session), exposure="1",
                    request_id="c" * 64, plan_digest="d" * 64, legs=[])
    if gap:
        monkeypatch.setattr(rc1_recovery_prices, "verify", lambda *args: None)
        proposal["basis"] = rc1_account_basis.read(account)
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(rc1_paper_check, "_read", lambda *_: saved)
    digest = saved["request_id"]

    def approve():
        return rc1_approval.approve(journal, client, "planning", session - timedelta(days=1), account, digest)

    return client, account, history, approve, digest


@pytest.mark.parametrize("gap,quiet,posted", [(False, True, OPEN), (False, False, OPEN),
                                             (True, False, NEXT), (True, True, OPEN)])
def test_late_credit_once_preserves_old_verification(journal, disposable_database, monkeypatch, gap, quiet, posted):
    # Reconnect to the same disposable journal, including when CI requires authentication.
    monkeypatch.setenv("STOCKER_PAPER_DSN", disposable_database)
    client, account, history, approve, digest = prepare(journal, monkeypatch, gap=gap, quiet=quiet, posted=posted)
    sql = f"SELECT * FROM {coord.APPROVALS} WHERE target_session=%s"
    initial = journal.execute(sql, (OPEN,)).fetchone()
    key = approve()["approval_id"]
    selected = rc1_approval.load(journal, client.account_id, account.session, key)
    assert selected.saved["proposal"]["account"]["cash_review"]["links"][0]["posted"] == str(posted)
    assert rc1_supervised.run(journal, client, "open", account.session, digest, "planning")["status"] == "verified"
    assert rc1_resolution.closing(journal, selected, key) == (client.cash, client.held)
    assert len(client.accepted) == (0 if quiet else 2)
    assert journal.execute(sql, (OPEN,)).fetchone() == initial
    history[posted].pop()
    with pytest.raises(PaperReadBlocked):
        rc1_supervised.run(journal, client, "verify", account.session, digest)
    assert rc1_approval.pending(journal) == [account.session]


@pytest.mark.parametrize("fault", ["amount", "extra", "missing", "currency", "duplicate", "original"])
def test_late_proof_must_preserve_the_complete_old_history(journal, monkeypatch, fault):
    _, _, history, approve, _ = prepare(journal, monkeypatch, quiet=False)
    rows = history[OPEN]
    if fault == "amount":
        rows[-1]["net_amount"] = "-0.26"
    elif fault == "extra":
        rows.append(dict(rows[-1], id="unlinked"))
    elif fault == "missing":
        rows.pop()
    elif fault == "currency":
        rows[-2]["currency"] = "EUR"
    elif fault == "duplicate":
        rows.append(rows[-1])
    else:
        rows[0]["price"] = "99"
    with pytest.raises(PaperReadBlocked):
        approve()
    assert journal.execute(f"SELECT target_session FROM {coord.APPROVALS}").fetchall() == [(OPEN,)]


def test_late_claim_or_identifier_cannot_be_reused(journal, monkeypatch):
    client, account, _, approve, digest = prepare(journal, monkeypatch)
    approve()
    assert rc1_supervised.run(journal, client, "open", account.session, digest, "planning")["status"] == "verified"
    for links in (LINKS, [dict(link, identifier="new" + link["identifier"]) for link in LINKS],
                  [dict(link, claim=dict(link["claim"], action="00000000-0000-0000-0000-000000000099"))
                   for link in LINKS]):
        with pytest.raises(PaperReadBlocked):
            rc1_opening_cash.basis(journal, reviewed(client, NEXT + timedelta(days=1), "401", links))


def test_unused_approval_does_not_consume_a_late_posting(journal, monkeypatch):
    client, account, _, approve, _ = prepare(journal, monkeypatch)
    assert approve()["status"] == "approved"
    retry = account.model_copy(update=dict(session=NEXT + timedelta(days=1), recover_from=OPEN))
    rc1_opening_cash.basis(journal, retry)
    rc1_opening_cash.recheck(journal, retry, client)
    assert not rc1_approval.pending(journal)


def test_late_dividend_preserves_the_original_reviewed_digest(journal, monkeypatch):
    assert quiet_review(journal, monkeypatch, OPEN, "200")(CREDIT) == VERIFIED
    account = rc1_targets.Account.model_validate(evidence().model_dump(mode="json") | dict(
        session=str(NEXT), cash="202.50", cash_review=dict(previous_cash="201.25", links=[
            dict(OTHER, posted=str(OPEN), reference="f" * 64)])))
    client = Mock(account_id=account.account)
    rows = [posting(OTHER, OPEN), posting(CREDIT, OPEN)]
    client.request.return_value = rows
    rc1_opening_cash.basis(journal, account)
    rc1_opening_cash.recheck(journal, account, client)
    rows[-1]["reference"] = "changed"
    with pytest.raises(PaperReadBlocked):
        rc1_opening_cash.recheck(journal, account, client)
