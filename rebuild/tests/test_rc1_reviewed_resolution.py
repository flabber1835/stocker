from datetime import timedelta
import json
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, paper_buy, paper_coordination as coord, paper_morning, paper_open, paper_sell
from stocker_batch import paper_orders, rc1_approval, rc1_budget, rc1_manual, rc1_operations, rc1_supervised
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
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id=oid)
    claims = coord.SubmissionClaims(journal, receipt["plan_approval_id"])
    owner = claims.claim(oid)
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id=oid, unattempted=["BIL"])
    claims.release_unsent(oid, owner)
    with monkeypatch.context() as conflict:
        conflict.setattr("stocker_batch.paper_orders.lookup_order", lambda *args: {"id": "unexpected"})
        with pytest.raises(PaperReadBlocked):
            resolve(unsent_id=oid, unattempted=["BIL"])
    assert resolve(unsent_id=oid, unattempted=["BIL"]) == dict(status="resolved", filled=0)
    assert rc1_approval._journal(journal, client.account_id)
    assert journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchone()[0] == receipt
    assert rc1_operations.render(disposable_database, OPEN + timedelta(days=1))[1]
    assert not client.accepted
    claims.claim(oid)
    assert rc1_approval.pending(journal) == [OPEN]
    with pytest.raises(PaperReadBlocked):
        rc1_approval._journal(journal, client.account_id)


@pytest.mark.parametrize("side,damage", [
    ("sell", "shares=shares+1"),
    ("sell", "security_id='OTHER'"),
    ("sell", "kind='paper_entry'"),
    ("sell", "previous_order_id=client_order_id"),
    ("sell", "client_order_id='other-id'"),
    ("buy", "notional=notional+1"),
    ("buy", "kind='paper_exit'"),
    ("buy", "shares=notional, notional=NULL"),
])
def test_unsent_review_requires_exact_intent_columns(journal, monkeypatch, disposable_database, side, damage):
    client, digest = setup(monkeypatch, journal)
    sale = side == "sell"
    with monkeypatch.context() as late:
        late.setattr(paper_sell if sale else paper_buy, "past_deadline", Mock(side_effect=[False, False, True]))
        result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert result["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    oid, receipt = journal.execute(f"""
        SELECT client_order_id, result FROM {execution.INTENTS} WHERE result->>'status'='blocked'
    """).fetchone()
    _, resolve = review(monkeypatch, journal, client, digest)
    fields = dict(unsent_id=oid, unattempted=["BIL"] if sale else [])
    update = f"UPDATE {execution.INTENTS} SET {damage} WHERE client_order_id=%s RETURNING result"
    with journal.transaction(force_rollback=True):
        assert journal.execute(update, (oid,)).fetchone() == (receipt,)
        with pytest.raises(PaperReadBlocked):
            resolve(**fields)

    assert resolve(**fields) == dict(status="resolved", filled=int(not sale))
    assert not rc1_approval.pending(journal)
    assert rc1_approval._journal(journal, client.account_id)
    page, ok = rc1_operations.render(disposable_database, OPEN)
    assert ok and "REVIEWED UNSENT" in page

    assert journal.execute(update, (oid,)).fetchone() == (receipt,)
    assert rc1_approval.pending(journal) == [OPEN]
    with pytest.raises(PaperReadBlocked, match="RC1_UNRESOLVED_INTENT"):
        rc1_approval._journal(journal, client.account_id)
    page, ok = rc1_operations.render(disposable_database, OPEN + timedelta(days=1))
    assert not ok and "BLOCKED" in page and "REVIEWED UNSENT" not in page
    assert len(client.accepted) == int(not sale)


@pytest.mark.parametrize("side", ["sell", "buy"])
@pytest.mark.parametrize("failure", ["deadline", "lost_owner", "after_transport"])
def test_manual_final_deadline_only_releases_proven_unsent_orders(journal, monkeypatch, side, failure):
    client, digest = setup(monkeypatch, journal)
    sale = side == "sell"
    original = client.request

    def submit(broker, deadline, order, *, claim):
        assert broker is client and claim is not None
        if failure == "lost_owner":
            journal.execute(f"UPDATE {coord.CLAIMS} SET owner=gen_random_uuid() WHERE client_order_id=%s",
                            (order["client_order_id"],))
        return paper_orders.submit_order(broker, deadline if failure == "after_transport" else 0, order, claim=claim)

    def request(path, **kwargs):
        response = original(path, **kwargs)
        if kwargs.get("order", {}).get("side") == side:
            raise PaperReadBlocked("PAPER_MARKET_WINDOW_ELAPSED")
        return response

    monkeypatch.setattr(paper_sell if sale else paper_buy, "submit_order", submit)
    monkeypatch.setattr(client, "request", request)
    result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert len(client.accepted) == int(not sale) + int(failure == "after_transport")
    oid, receipt = journal.execute(f"""
        SELECT client_order_id, result FROM {execution.INTENTS} WHERE result->>'status'<>'reconciled'
    """).fetchone()
    claimed = journal.execute(f"SELECT 1 FROM {coord.CLAIMS} WHERE client_order_id=%s", (oid,)).fetchone()
    assert bool(claimed) == (failure != "deadline")
    if failure != "deadline":
        assert result["status"] == receipt["status"] == "unknown"
        assert rc1_approval.pending(journal) == [OPEN]
        return
    assert result["status"] == receipt["status"] == "blocked"
    assert receipt["reason"] == "PAPER_MARKET_WINDOW_ELAPSED"
    _, resolve = review(monkeypatch, journal, client, digest)
    assert resolve(unsent_id=oid, unattempted=["BIL"] if sale else []) == dict(status="resolved", filled=int(not sale))


@pytest.mark.parametrize("fault", ["owner", "receipt", "transport"])
def test_local_refusal_never_clears_uncertain_dispatch(journal, monkeypatch, fault):
    client, digest = setup(monkeypatch, journal)
    reason = "RC1_MIGRATION_NOT_RELEASED"
    original = client.request

    def request(path, **kwargs):
        response = original(path, **kwargs)
        if kwargs.get("order"):
            raise PaperReadBlocked(reason)  # Same message after the broker accepted the order.
        return response

    def guard():
        if fault == "transport" or not journal.execute(f"SELECT FROM {coord.CLAIMS}").fetchall():
            return
        if fault == "owner":
            journal.execute(f"UPDATE {coord.CLAIMS} SET owner=gen_random_uuid()")
        else:
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result || '{{\"broker_status\":\"accepted\"}}'")
        raise PaperReadBlocked(reason)

    monkeypatch.setattr(client, "request", request)
    with rc1_budget.limited(client):
        guarded = paper_orders.GuardedClient(client, guard)
        result = rc1_supervised.run(journal, guarded, "open", OPEN, digest, "planning")
    assert result["status"] == "unknown" and len(client.accepted) == int(fault == "transport")
    assert journal.execute(f"SELECT count(*) FROM {coord.CLAIMS}").fetchone() == (1,)
    receipt, = journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchone()
    assert receipt["status"] == "unknown" and receipt["reason"] == "RECONCILIATION_REQUIRED"
    assert journal.execute(f"SELECT FROM {execution.INTENTS} i WHERE {rc1_approval.UNSENT_INTENT}").fetchone() is None
    assert rc1_approval.pending(journal) == [OPEN]


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_interruption_before_claim_rolls_back_intent(journal, monkeypatch, side):
    client, digest = setup(monkeypatch, journal)
    claim = coord.SubmissionClaims.claim
    request = client.request
    prior = int(side == "buy")

    def interrupted(self, oid):
        if len(client.accepted) == prior:
            assert journal.execute(f"SELECT 1 FROM {execution.INTENTS} WHERE client_order_id=%s", (oid,)).fetchone()
            raise SystemExit
        return claim(self, oid)

    def observe(path, **kwargs):
        assert journal.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        if "order" in kwargs:
            oid = kwargs["order"]["client_order_id"]
            assert journal.execute(f"""
                SELECT i.result->>'status' FROM {execution.INTENTS} i JOIN {coord.CLAIMS} c USING (client_order_id)
                WHERE i.client_order_id=%s
            """, (oid,)).fetchone() == ("unknown",)
        return request(path, **kwargs)

    monkeypatch.setattr(client, "request", observe)
    with monkeypatch.context() as crash:
        crash.setattr(coord.SubmissionClaims, "claim", interrupted)
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert len(client.accepted) == prior
    for table in (execution.INTENTS, coord.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (prior,)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    assert len(client.accepted) == 2


@pytest.mark.parametrize("after_commit", [False, True])
def test_only_confirmed_claim_rollback_reports_blocked(journal, monkeypatch, after_commit):
    client, digest = setup(monkeypatch, journal)
    operation = "release_unsent" if after_commit else "claim"
    original = getattr(coord.SubmissionClaims, operation)

    def fail(self, *args):
        original(self, *args)
        raise coord.CoordinationUnavailable

    monkeypatch.setattr(coord.SubmissionClaims, operation, fail)
    if after_commit:
        monkeypatch.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, False, False, True]))
    result = rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert not client.accepted
    for table in (execution.INTENTS, coord.CLAIMS):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (int(after_commit),)
    if after_commit:
        assert result["status"] == "unknown" and result["reason"] == "PAPER_COORDINATOR_UNAVAILABLE"
        assert rc1_approval.pending(journal) == [OPEN]
    else:
        assert result["status"] == "blocked" and result["reason"] == "PAPER_CLAIM_ROLLED_BACK"
        assert not rc1_approval.pending(journal)


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_interruption_after_release_preserves_unknown_and_claim(journal, monkeypatch, side):
    client, digest = setup(monkeypatch, journal)
    release = coord.SubmissionClaims.release_unsent

    def interrupted(self, oid, owner):
        release(self, oid, owner)
        raise SystemExit

    with monkeypatch.context() as crash:
        crash.setattr(coord.SubmissionClaims, "release_unsent", interrupted)
        if side == "sell":
            crash.setattr(paper_sell, "past_deadline", Mock(side_effect=[False, False, False, True]))
        else:
            crash.setattr(paper_buy, "past_deadline", Mock(side_effect=[False, False, True]))
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    oid, = journal.execute(f"""
        SELECT i.client_order_id FROM {execution.INTENTS} i JOIN {coord.CLAIMS} c USING (client_order_id)
        WHERE i.result->>'status'='unknown'
    """).fetchone()
    assert oid not in client.accepted
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "unknown"
    with pytest.raises(PaperReadBlocked, match=execution.ORDER_PENDING):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    _, resolve = review(monkeypatch, journal, client, digest)
    with pytest.raises(PaperReadBlocked):
        resolve(unsent_id=oid, unattempted=["BIL"] if side == "sell" else [])
    with pytest.raises(PaperReadBlocked):
        resolve(unattempted=["A", "BIL"] if side == "sell" else ["BIL"])
    assert rc1_approval.pending(journal) == [OPEN]
    assert len(client.accepted) == int(side == "buy")


def test_review_exact_unattempted_suffix_after_recovered_sale(journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    sale = rc1_supervised.run(journal, client, "recover", OPEN, digest)
    assert sale["status"] == "reconciled"
    key = sale["plan_approval_id"]
    oid = paper_sell.exit_order_id(paper_sell.planned_order_key(client.account_id, OPEN, "buy:BIL"))
    claims = coord.SubmissionClaims(journal, key)
    with monkeypatch.context() as later:
        rows, resolve = review(later, journal, client, digest)
        for invalid in ([], ["A"], ["BIL", "BIL"], ["A", "BIL"]):
            with pytest.raises(PaperReadBlocked):
                resolve(unattempted=invalid)
        with pytest.raises(PaperReadBlocked):
            resolve(unattempted=["BIL"], cash="0")
        fill = rows.pop()
        with pytest.raises(PaperReadBlocked):
            resolve(unattempted=["BIL"])
        rows.append(fill)
        owner = claims.claim(oid)
        with pytest.raises(PaperReadBlocked):
            resolve(unattempted=["BIL"])
        claims.release_unsent(oid, owner)
        with monkeypatch.context() as conflict:
            lookup = Mock(return_value={"id": "unexpected"})
            conflict.setattr("stocker_batch.paper_orders.lookup_order", lookup)
            with pytest.raises(PaperReadBlocked):
                resolve(unattempted=["BIL"])
            lookup.assert_called_once_with(client, oid)
        assert rc1_approval.pending(journal) == [OPEN]
        assert resolve(unattempted=["BIL"]) == dict(status="resolved", filled=1)
    assert rc1_approval._journal(journal, client.account_id)
    review_data, = journal.execute(f"SELECT rc1_review FROM {coord.APPROVALS}").fetchone()
    assert review_data["unattempted"] == {oid: "BIL"}
    assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (1,)
    with pytest.raises(PaperReadBlocked):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    plan = rc1_approval.load(journal, client.account_id, OPEN, key)
    assert paper_open.execute_approved(journal, client, journal, OPEN, plan, key,
                                       planning_dsn="planning")["reason"] == "RC1_OPENING_CLOSED"
    assert len(client.accepted) == 1
    claims.claim(oid)
    assert rc1_approval.pending(journal) == [OPEN]
    with pytest.raises(PaperReadBlocked):
        rc1_approval._journal(journal, client.account_id)
