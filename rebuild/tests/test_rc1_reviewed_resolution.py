from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from stocker_batch import execution, paper_coordination as coord, paper_morning, paper_sell
from stocker_batch import rc1_approval, rc1_manual, rc1_operations, rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_supervised import setup


def review(monkeypatch, db, client, digest):
    now = paper_morning.utcnow() + timedelta(days=1)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    original = client.request
    snapshot = client.snapshot()
    rows = [json.loads(row.content) for row in snapshot.activity]

    def read(path, **kwargs):
        assert "order" not in kwargs
        if path.startswith("/v2/account/activities?"):
            assert f"date={OPEN}" in path
            return rows
        if path == "/v2/clock":
            return dict(timestamp=now.isoformat())
        return original(path, **kwargs)

    monkeypatch.setattr(client, "request", read)
    fields = dict(session=str(OPEN), reference="reviewed daily statement", preview_digest=digest,
                  cash=str(client.cash), positions=[dict(symbol=p.symbol, qty=str(p.shares), side=p.side, asset_id=str(p.asset_id))
                                                   for p in client.positions()])

    def resolve(**changes):
        return rc1_manual._step(db, client, "resolve", OPEN, digest, None, fields | changes)

    return rows, resolve


def test_past_statement_cannot_hide_shorts_in_matching_quantities(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    with monkeypatch.context() as crash:
        crash.setattr(rc1_supervised, "_verify", Mock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    _, resolve = review(monkeypatch, journal, client, digest)
    positions = [dict(symbol=p.symbol, qty=str(p.shares), side=p.side, asset_id=str(p.asset_id))
                 for p in client.positions()]
    first, second = positions
    for change in (dict(side="short"), dict(qty="0"), dict(qty="-1"),
                   dict(asset_id=second["asset_id"]), dict(symbol=second["symbol"])):
        with pytest.raises(PaperReadBlocked):
            resolve(positions=[first | change, second])
        assert rc1_approval.pending(journal) == [OPEN]
    assert resolve(positions=positions) == dict(status="verified", filled=2)
    assert not rc1_approval.pending(journal)
    assert len(client.accepted) == 2


def test_past_statement_requires_exact_activities_and_balances(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    with monkeypatch.context() as crash:
        crash.setattr(rc1_supervised, "_verify", Mock(side_effect=SystemExit))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    rows, resolve = review(monkeypatch, journal, client, digest)
    for invalid in (dict(cash="0"), dict(positions=[]), dict(reference=" "), dict(preview_digest="b"*64)):
        with pytest.raises(PaperReadBlocked):
            resolve(**invalid)
    last = rows.pop()
    with pytest.raises(PaperReadBlocked):
        resolve()
    rows.append(last)
    assert rc1_approval.pending(journal) == [OPEN]
    assert resolve() == dict(status="verified", filled=2)
    assert not rc1_approval.pending(journal)
    assert rc1_approval._journal(journal, client.account_id)
    assert len(client.accepted) == 2


def test_uncertain_never_expires_by_review(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    rows, resolve = review(monkeypatch, journal, client, digest)
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id=next(iter(client.accepted)))
    assert rc1_approval.pending(journal) == [OPEN]


def test_exact_uncalled_deadline_intent_has_an_auditable_resolution(journal, monkeypatch, disposable_database):
    client, digest = setup(monkeypatch, journal)
    with monkeypatch.context() as late:
        late.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, False, True]))
        result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert result["reason"] == "PAPER_MARKET_WINDOW_ELAPSED" and not client.accepted
    oid, receipt = journal.execute(f"SELECT client_order_id, result FROM {execution.INTENTS}").fetchone()
    assert receipt["status"] == "blocked"
    page, ok = rc1_operations.render(disposable_database, OPEN + timedelta(days=1))
    assert not ok and "BLOCKED" in page
    _, resolve = review(monkeypatch, journal, client, digest)
    with pytest.raises(PaperReadBlocked):
        resolve()
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id="wrong")
    claims = coord.SubmissionClaims(journal, receipt["plan_approval_id"])
    owner = claims.claim(oid)
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id=oid)
    claims.release_unsent(oid, owner)
    with monkeypatch.context() as conflict:
        conflict.setattr("stocker_batch.paper_orders.lookup_order", lambda *args: {"id": "unexpected"})
        with pytest.raises(PaperReadBlocked):
            resolve(unsent_id=oid)
    assert resolve(unsent_id=oid) == dict(status="resolved", filled=0)
    assert rc1_approval._journal(journal, client.account_id)
    assert journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchone()[0] == receipt
    assert rc1_operations.render(disposable_database, OPEN + timedelta(days=1))[1]
    assert not client.accepted
    claims.claim(oid)
    assert rc1_approval.pending(journal) == [OPEN]
    with pytest.raises(PaperReadBlocked):
        rc1_approval._journal(journal, client.account_id)
