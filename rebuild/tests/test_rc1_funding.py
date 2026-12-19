"""Use only the offline broker and disposable planning and order journals."""

from datetime import datetime, timezone
from decimal import Decimal as D
from uuid import UUID

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, paper_morning, rc1_approval, rc1_auto_open, rc1_funding
from stocker_batch import rc1_paper_check as check, rc1_preview, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_auto_open import NOW, TODAY
from test_rc1_handoff import Broker
from test_rc1_paper_state import planning, snapshot_reader
from test_rc1_targets import account, projection


def prepare(monkeypatch, journal, planning, *, adjustment="0", legacy=False):
    a = account(account=Broker.account_id, session=str(OPEN))
    plan = projection("0") | dict(close_session=str(CLOSE), target_session=str(OPEN), measurement_state={"live": False})
    monkeypatch.setattr(rc1_targets.v3_cycle, "approved", lambda *args: plan)
    monkeypatch.setattr(rc1_targets, "_identities", lambda *args, require_panel: {})
    proposal = rc1_targets.propose(planning, CLOSE, a)
    assert proposal["funding"] == rc1_funding.POLICY
    if legacy:
        del proposal["funding"]
    broker = Broker(OPEN, a.assets, price="99.99", interrupt=None)
    request = broker.request

    def place(path, **kwargs):
        response = request(path, **kwargs)
        if kwargs.get("order", {}).get("side") == "sell":
            broker.price = D(100)
            broker.cash += D(adjustment)
        return response

    monkeypatch.setattr(broker, "request", place)
    return approve(monkeypatch, journal, a, proposal, broker)


def approve(monkeypatch, journal, a, proposal, broker):
    from test_rc1_approval import historical_baseline
    historical_baseline(monkeypatch, a)
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(check, "_read", lambda *args: saved)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 9, 14, 32, tzinfo=timezone.utc))
    broker.held, broker.cash = a.balances.copy(), a.cash
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: broker.snapshot())
    digest = saved["request_id"]
    assert rc1_approval.approve(journal, broker, "planning", CLOSE, a, digest)["status"] == "approved"
    return broker, digest


@pytest.mark.parametrize("action", ["backup", "verify"])
def test_scaled_purchases_keep_fractional_costs_after_lookup(monkeypatch, journal, planning, action):
    a = account(account=Broker.account_id, session=str(OPEN), cash="0", balances={"A": "2", "N": "18"})
    legs = [dict(symbol="A", asset_id=str(a.assets["A"]), starting_shares="2", shares="2", retain="0"),
            dict(symbol="N", asset_id=str(a.assets["N"]), starting_shares="18", notional="200"),
            dict(symbol="BIL", asset_id=str(a.assets["BIL"]), starting_shares="0", notional="200")]
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs, funding=rc1_funding.POLICY)
    broker, digest = approve(monkeypatch, journal, a, proposal, Broker(OPEN, a.assets, price=100, interrupt=3))
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    _, first, second = broker.accepted.values()
    assert first["notional"] == second["notional"] == "100"
    snapshot = snapshot_reader(journal, planning, broker.account_id)
    assert snapshot().tables[execution.INTENTS].rows == 3

    # Both sources still show $100 posted before BIL. Only $99.996 was spendable.
    first["filled_avg_price"] = "100.004"
    journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"fill_price":"100.004"}}'
                        WHERE security_id='N'""")
    if action == "backup":
        with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
            snapshot()
    result = rc1_supervised.run(journal, broker, "recover", OPEN, digest)
    assert result["status"] == "reconciled" and result["cash_before"] == "100"
    assert broker.lookups == [second["client_order_id"]] and len(broker.accepted) == 3
    if action == "backup":
        with pytest.raises(ValueError, match="Inconsistent RC1 PAPER history"):
            snapshot()
    else:
        with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            rc1_supervised.run(journal, broker, "verify", OPEN, digest)


def test_sale_shortfall_crash_snapshot_and_next_opening(monkeypatch, journal, planning):
    broker, digest = prepare(monkeypatch, journal, planning)
    broker.interrupt = 2
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    sale, buy = broker.accepted.values()
    assert sale["qty"] == "16" and sale["filled_avg_price"] == "99.99"
    assert buy["notional"] == "1999.84" and broker.cash == 0
    snapshot = snapshot_reader(journal, planning, broker.account_id)
    assert snapshot().tables[execution.INTENTS].rows == 2
    for fault in (dict(notional="2000"), dict(approved_notional="1999.84"), dict(cash_before="2000")):
        with journal.transaction(force_rollback=True):
            journal.execute(f"UPDATE {execution.INTENTS} SET result=result || %s WHERE kind='paper_entry'",
                            (Jsonb(fault),))
            with pytest.raises(ValueError):
                snapshot()
            with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
                rc1_supervised.run(journal, broker, "recover", OPEN, digest)
    with monkeypatch.context() as mismatch:
        mismatch.setitem(buy, "filled_qty", "19.9985")  # one cent above the funded request
        assert rc1_supervised.run(journal, broker, "recover", OPEN, digest)["status"] == "unknown"
    assert rc1_supervised.run(journal, broker, "recover", OPEN, digest)["status"] == "reconciled"
    assert broker.lookups == [buy["client_order_id"]] * 2
    assert rc1_supervised.run(journal, broker, "verify", OPEN, digest)["status"] == "verified"
    assert snapshot().tables[execution.INTENTS].rows == 2

    history = broker.snapshot().activity
    monkeypatch.setattr(v3_broker, "activity_history", lambda c, d: ([], history) if d == OPEN else ([], ()))
    broker.session, broker.timestamp = TODAY, NOW.isoformat()
    mandate = rc1_auto_open.Mandate(broker.account_id, UUID(int=12), broker.assets["BIL"], TODAY, TODAY)
    with check._planning_connection("planning") as db:
        db.execute("CREATE TABLE stocker_rebuild.rc1_publication "
                   "(session date, account uuid, request_id text, plan_digest text)")
        db.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,%s)",
                   (CLOSE, mandate.shadow, "a" * 64, "b" * 64))
    assert rc1_auto_open._previous(journal, broker, "planning", mandate, TODAY, OPEN) == broker.snapshot()
    assert broker.held == {"BIL": D("19.9984")} and len(broker.accepted) == 2


@pytest.mark.parametrize("adjustment,legacy", [("0.01", False), ("-0.01", False), ("0", True)])
def test_unexplained_cash_or_exact_approval_never_resizes(monkeypatch, journal, planning, adjustment, legacy):
    broker, digest = prepare(monkeypatch, journal, planning, adjustment=adjustment, legacy=legacy)
    result = rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")
    assert result["status"] == "blocked"
    assert len(broker.accepted) == 1 and not broker.held


def test_zero_cent_cap_survives_review_but_cannot_authorize_the_blocked_batch():
    from stocker_batch import rc1_account_basis

    a = account(cash="0")
    legs = rc1_targets._size(projection(".55"), a)
    details = {leg["symbol"]: leg for leg in legs}
    details["N"]["notional"] = "0.01"
    proposal = dict(legs=legs, funding=rc1_funding.POLICY, account=a.model_dump(mode="json"), session=str(a.session))
    plan = rc1_preview._compile(proposal, bind_account=False)
    sale = dict(status="reconciled", broker_status="filled", security_id="A", asset_id=str(a.assets["A"]),
                filled_shares=details["A"]["shares"], remaining_shares=details["A"]["retain"], fill_price="20")
    all_buys = dict(unattempted={"one": "N", "two": "BIL"})
    with pytest.raises(PaperReadBlocked, match="INSUFFICIENT_CASH"):
        rc1_funding.funded_legs(plan, details, {"A": sale}, opening=True)
    result = rc1_funding.reviewed_caps(plan, details, {"A": sale}, all_buys)
    caps = rc1_account_basis._unfinished(proposal, all_buys, result)
    assert caps["N"] == "0" and 0 < D(caps["BIL"]) < D(details["BIL"]["notional"])
    for invalid in (None, dict(unattempted={"one": "N"}), all_buys | dict(unsent={"security_id": "N"}),
                    all_buys | dict(terminal={"security_id": "BIL"})):
        with pytest.raises(PaperReadBlocked):
            rc1_funding.reviewed_caps(plan, details, {"A": sale}, invalid)
    for bad in ({"A": sale, "BIL": result["BIL"]}, {"A": sale | {"status": "unknown"}}):
        with pytest.raises(PaperReadBlocked):
            rc1_funding.reviewed_caps(plan, details, bad, all_buys)


def test_mixed_batch_whole_cent_floors_and_insufficient_funds():
    a = account(cash="0")
    legs = rc1_targets._size(projection(".55"), a)
    proposal = dict(legs=legs, funding=rc1_funding.POLICY, account=a.model_dump(mode="json"), session=str(a.session))
    plan = rc1_preview._compile(proposal, bind_account=False)
    with pytest.raises(PlanningRefused):
        rc1_preview._compile(proposal | dict(funding="different"), bind_account=False)
    details = {leg["symbol"]: leg for leg in legs}
    sale = dict(status="reconciled", broker_status="filled", security_id="A", asset_id=str(a.assets["A"]),
                filled_shares=details["A"]["shares"], remaining_shares=details["A"]["retain"], fill_price="74.99")

    def terms(**change):
        return rc1_funding.funded_legs(plan, details, {"A": sale | change}, opening=True)

    assert terms(fill_price="300")["BIL"]["notional"] == details["BIL"]["notional"]
    for symbol in plan.plan.buys:
        budget = round(D(sale["filled_shares"]) * D(sale["fill_price"]), 2)
        assert budget < sum(plan.plan.buys.values())
        amount = plan.plan.buys[symbol] * budget / sum(plan.plan.buys.values())
        assert D(terms()[symbol]["notional"]) == amount.quantize(D(".01"), rounding="ROUND_DOWN")
    for fault in ({"status": "unknown"}, {"filled_shares": "0"}, {"fill_price": "0.00001"}):
        with pytest.raises(PaperReadBlocked):
            terms(**fault)
