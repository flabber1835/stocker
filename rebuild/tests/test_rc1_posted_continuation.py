"""Exercise two consecutive openings with a synthetic broker and disposable journals."""

from contextlib import contextmanager
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import execution, paper_morning, postgres, rc1_approval, rc1_auto_open as auto
from stocker_batch import rc1_fractional_continuation, rc1_fractional_history, rc1_paper_check as check
from stocker_batch import rc1_paper_inputs as inputs, rc1_posted, rc1_preview, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_auto_open import NOW, TODAY
from test_rc1_funding import approve
from test_rc1_paper_state import planning, planning_dsn, snapshot_reader
from test_rc1_posted_open import CashBroker
from test_rc1_targets import account


def projection(close, opening, assets):
    tickers = {str(assets[name]): name for name in ("A", "N")}
    lots = [dict(slot=i, security_id=sid, issuer_id="SID:" + sid, shares="1", entry_signal="5",
                 age=int(close == OPEN), exit_reason="stop" if close == OPEN and name == "A" else None)
            for i, (sid, name) in enumerate(tickers.items())]
    book = dict(session=str(close), cash="100", formation_started=True, initialized=True, holdings=lots, entries=[])
    return dict(close_session=str(close), target_session=str(opening), shadow_book=book, shadow_nav="1000",
                action_tickers=tickers, target_core_exposure="0.55", prior_exposure=D("0.55"),
                resize_snapshot=None, measurement_state={"live": False})


def first_opening(journal, monkeypatch):
    a = account(account=CashBroker.account_id, session=str(OPEN), cash="11",
                balances={"A": "2", "N": "18", "BIL": "1"})
    owners = rc1_fractional_continuation.ownership(projection(CLOSE, OPEN, a.assets), a.assets)
    legs = [dict(symbol=s, asset_id=str(a.assets[s]), starting_shares=str(a.balances[s]), notional=amount)
            for s, amount in (("N", "30"), ("BIL", "50"))]
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs, funding=rc1_posted.POLICY,
                    ownership=owners, entry_slots={})
    with monkeypatch.context() as initial:
        broker, digest = approve(initial, journal, a, proposal, CashBroker(OPEN, a.assets, price=5))
        assert rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")["status"] == "verified"
    assert broker.cash == 1 and len(broker.accepted) == 1
    return broker


def publish(planning, mandate, broker, monkeypatch):
    key, digest = "c" * 64, "d" * 64
    postgres.save_result(planning, key, dict(status="projected"), target=TODAY, payload={})
    planning.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,2000,%s,%s)",
                     (OPEN, b"today", mandate.shadow, key, digest))

    @contextmanager
    def publication(*args, account=None):
        saved = rc1_preview._current(planning, OPEN, account)[0] if account else None
        yield planning, (key, digest, mandate.shadow, b"today".hex()), saved

    def identities(*args, prices=None, **kwargs):
        if prices is not None:
            prices.update(dict.fromkeys(broker.assets, D(5)))
        return {str(broker.assets[t]): str(broker.assets[t]) for t in ("A", "N")}

    monkeypatch.setattr(check, "publication", publication)
    monkeypatch.setattr(rc1_targets.v3_cycle, "approved", lambda *args: projection(OPEN, TODAY, broker.assets))
    monkeypatch.setattr(rc1_targets, "_identities", identities)


@pytest.mark.parametrize("fault", [None, "removed", "changed", "journal"])
def test_verified_carry_only(monkeypatch, journal, planning, fault):
    broker = first_opening(journal, monkeypatch)
    before = auto.coord.find_session_approval(journal, broker.account_id, OPEN)
    history = broker.snapshot().activity
    broker.session, broker.timestamp = TODAY, NOW.isoformat()
    monkeypatch.setattr(v3_broker, "activity_history", lambda c, d: ([], history) if d == OPEN else ([], ()))
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: broker.snapshot())
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    monkeypatch.setattr(inputs, "PaperClient", CashBroker)
    mandate = auto.Mandate(broker.account_id, UUID(int=12), broker.assets["BIL"], TODAY, TODAY)
    publish(planning, mandate, broker, monkeypatch)
    if fault == "journal":
        journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result - 'purchases' WHERE target_session=%s",
                        (OPEN,))

    def build(dsn, close, client, *, shadow_account, fractional_history):
        assert fault != "journal"
        assert fractional_history["approval_id"] == before.approval_id
        assert fractional_history["remaining"] == {"N": "19", "BIL": "50"}
        if fault == "removed":
            fractional_history = None
        if fault == "changed":
            fractional_history["remaining"]["N"] = "20"
        return inputs.build(dsn, close, client, shadow_account=shadow_account, fractional_history=fractional_history)

    def run():
        return auto.opening(journal, broker, planning_dsn(planning), mandate, lambda _: mandate, build)

    if fault:
        with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            run()
        assert not auto.coord.find_session_approval(journal, broker.account_id, TODAY)
        assert len(broker.accepted) == 1
        return
    assert run() == dict(status="verified", opening=str(TODAY), filled=2)
    assert run() == dict(status="existing")
    key = auto.coord.find_session_approval(journal, broker.account_id, TODAY).approval_id
    selected = rc1_approval.load(journal, broker.account_id, TODAY, key)
    assert selected.plan.buys == {"N": D(19), "BIL": D(50)}
    assert rc1_fractional_history.verified(journal, selected, key)["remaining"] == {"N": "8", "BIL": "50"}
    assert [(o["symbol"], o.get("notional")) for o in broker.accepted.values()] == [
        ("N", "10"), ("A", None), ("N", "10")]
    assert snapshot_reader(journal, planning, broker.account_id)().tables[execution.INTENTS].rows == 3
