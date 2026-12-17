"""Resolve only a complete statement with independently explained cash."""

from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import paper_coordination as coord, postgres, rc1_approval, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup


def interrupted(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    with monkeypatch.context() as crash:
        crash.setattr(rc1_supervised, "_verify", Mock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    rows, resolve = review(monkeypatch, journal, client, digest)
    return client, rows, resolve


def test_dividend_requires_separate_link_and_exact_closing_statement(journal, monkeypatch):
    client, rows, resolve = interrupted(journal, monkeypatch)
    claim = dict(action=str(UUID(int=71)), symbol="A", payable=str(OPEN), gross="1.25", kind="dividend")
    link = dict(claim=claim, identifier="paid", reference="distribution review", code="DIV", amount="1.25")
    paid = dict(id="paid", date=str(OPEN), symbol="A", activity_type="DIV", net_amount="1.25",
                currency="USD", status="executed")
    cash = "221.25"
    with pytest.raises(PaperReadBlocked):
        resolve(cash=cash, cash_links=[link])
    rows.append(paid)
    for changes in (
        dict(cash_links=[]), dict(cash_links=[link, link]), dict(cash="221.26"), dict(positions=[]),
        dict(cash_links=[dict(link, amount="1.24")]), dict(cash_links=[dict(link, identifier="other")]),
        dict(cash_links=[dict(link, reference="reviewed daily statement")]),
        dict(cash_links=[dict(link, claim=dict(claim, account=str(client.account_id)))]),
        dict(cash_links=[dict(link, claim=dict(claim, gross="1.26"))]),
    ):
        with pytest.raises(PaperReadBlocked):
            resolve(**(dict(cash=cash, cash_links=[link]) | changes))
    for change in (dict(status="pending"), dict(activity_type="FEE"), dict(net_amount="1.24")):
        rows[-1] = paid | change
        with pytest.raises(PaperReadBlocked):
            resolve(cash=cash, cash_links=[link])
    rows[-1] = paid
    assert rc1_approval.pending(journal) == [OPEN]
    assert resolve(cash=cash, cash_links=[link]) == dict(status="verified", filled=2)
    assert not rc1_approval.pending(journal)
    assert len(client.accepted) == 2


@pytest.mark.parametrize("exact_page", [False, True])
def test_full_activity_page_requires_a_confirmed_end(journal, monkeypatch, exact_page):
    client, rows, resolve = interrupted(journal, monkeypatch)
    sell, buy = rows
    # Split the 7.2 share sale across 99 or 100 executions.
    parts = 98 if exact_page else 99
    rows[:] = [dict(sell, id=str(i), qty="0.07") for i in range(parts)]
    rows.append(dict(sell, id="last-sale", qty="0.34" if exact_page else "0.27"))
    if exact_page:
        rows.append(buy)
    rows[-1]["id"] = "next/+?&"
    assert len(rows) == 100
    original = client.request
    path = f"/v2/account/activities?date={OPEN}&page_size=100"
    continuation = Mock()

    def read(url, **kwargs):
        if url.startswith(path + "&"):
            assert url == path + "&page_token=next%2F%2B%3F%26" and not kwargs
            return continuation()
        return original(url, **kwargs)

    monkeypatch.setattr(client, "request", read)
    for invalid in (None, rows, rows + [buy], [rows[0]], [dict(buy, transaction_time="2026-12-10T12:00:00Z")]):
        continuation.return_value = invalid
        with pytest.raises(PaperReadBlocked):
            resolve()
    if not exact_page:
        continuation.return_value = []
        with pytest.raises(PaperReadBlocked):
            resolve()
    assert rc1_approval.pending(journal) == [OPEN]
    continuation.reset_mock()
    continuation.return_value = tail = [] if exact_page else [buy]
    assert resolve() == dict(status="verified", filled=2)
    continuation.assert_called_once_with()
    digest, = journal.execute(f"SELECT rc1_review->>'activities' FROM {coord.APPROVALS}").fetchone()
    assert digest == sha256(postgres.canonical_json(rows + tail)).hexdigest()
