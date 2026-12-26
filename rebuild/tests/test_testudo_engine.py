"""Use the production approval, funding, order and verification paths with an offline broker."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stocker_batch import paper_coordination, paper_morning, rc1_approval, rc1_supervised, testudo_engine as engine
from stocker_batch import testudo_source as source, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_admission import reference
from test_rc1_approval import journal
from test_rc1_issuer_reference import COMMON, asset
from test_testudo_account import Offline
from test_testudo_execution import inputs


def setup(monkeypatch, details=None, *, collision=False):
    args = details or inputs(initial=True)
    a = args["account"]
    day = a.session
    broker = Offline(day, a.assets, price=100, interrupt=None)
    broker.account_id, broker.cash, broker.last_equity = a.account, a.cash, str(a.prior_equity)
    opened = datetime.fromisoformat(broker.timestamp).astimezone(timezone.utc)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: opened)
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: broker.snapshot())
    original = broker.request

    def respond(path, **kwargs):
        result = original(path, **kwargs)
        if path == "/v2/clock":
            result["next_close"] = engine.rc1_auto_open.closing_calendar(day).session_close(day).isoformat()
        return result

    monkeypatch.setattr(broker, "request", respond)
    reference(monkeypatch, a.assets, opened, collision=collision)
    instruments = {s: (asset(s, number=key.int), COMMON, a.price_session)
                   for s, key in a.assets.items() if s != "BIL"}
    pin = source.Source("shadow", "1"*64, "2"*64, "3"*64, a.account, a.assets["BIL"])
    close = source.Close(pin, "4"*64, "5"*64, args["snapshot"], args["market"], args["marks"],
                         instruments, args["shadow_nav"])
    monkeypatch.setattr(source, "locked", lambda *_: nullcontext(close))
    return broker, engine.Mandate(pin, "planning", day, day + timedelta(days=5))


def test_first_opening_and_repeat(journal, monkeypatch):
    broker, mandate = setup(monkeypatch)

    def run():
        return engine.opening(journal, broker, mandate, lambda _: mandate)
    assert run() == dict(status="verified", opening=str(mandate.first), filled=4)
    assert [row["symbol"] for row in broker.accepted.values()] == ["DDD", "AAA", "BBB", "BIL"]
    assert broker.cash == Decimal(3579)
    assert run() == dict(status="existing") and len(broker.accepted) == 4
    approval = paper_coordination.find_session_approval(journal, broker.account_id, broker.session)
    stored = rc1_approval.load(journal, broker.account_id, broker.session, approval.approval_id)
    proposal = stored.saved["proposal"]
    assert proposal["testudo_origin"] == mandate.source.origin
    assert proposal["valuation"]["capture"] == "5"*64
    assert proposal["request_id"] == mandate.source.tip
    assert not rc1_approval.pending(journal)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_EXECUTION_HELD"):
        rc1_supervised.run(journal, broker, "open", broker.session, stored.saved["preview_digest"], "planning")
    with source.locked(mandate.source, broker.session) as close:
        monkeypatch.setattr(source, "locked", lambda *_: nullcontext(replace(close, receipt="9"*64)))
    with pytest.raises(PaperReadBlocked, match="TESTUDO_EXECUTION_HELD"):
        run()
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fault", ["withdraw", "issuer", "account", "late", "source"])
def test_no_fallback_or_implicit_permission(journal, monkeypatch, fault):
    broker, mandate = setup(monkeypatch, collision=fault == "issuer")
    if fault == "late":
        mandate = replace(mandate, first=mandate.first - timedelta(days=1))
    if fault == "source":
        mandate = replace(mandate, source=replace(mandate.source, tip="0"*64))
    if fault == "account":
        broker.account_id = mandate.source.bill

    def approve(db):
        if fault == "withdraw" and paper_coordination.find_session_approval(db, broker.account_id, broker.session):
            return None
        return mandate

    with pytest.raises(PaperReadBlocked):
        engine.opening(journal, broker, mandate, approve)
    assert not broker.accepted


def test_revoke_after_first_claim_cannot_submit(journal, monkeypatch):
    broker, mandate = setup(monkeypatch)

    def authorize(db):
        if not db.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall():
            return mandate

    outcome = engine.opening(journal, broker, mandate, authorize)
    assert outcome["status"] == "blocked" and outcome["reason"] == "RC1_AUTOMATION_HELD"
    assert not broker.accepted
    assert not journal.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall()
    with pytest.raises(PaperReadBlocked):
        engine.opening(journal, broker, mandate, lambda _: mandate)


def test_cannot_reuse_projection_after_leaving_the_authorized_session(journal, monkeypatch):
    broker, mandate = setup(monkeypatch)
    observed = []
    execute = engine.rc1_auto_open.execute

    def capture(*args):
        observed.append(args[2])
        return execute(*args)

    monkeypatch.setattr(engine.rc1_auto_open, "execute", capture)
    assert engine.opening(journal, broker, mandate, lambda _: mandate)["status"] == "verified"
    route, = observed
    with pytest.raises(PaperReadBlocked, match="TESTUDO_EXECUTION_HELD"):
        route.read(route.close.market.session, route.verified.account, None)
