"""Replay synthetic fractional opening evidence across the two disposable journals."""

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import UUID

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, paper_coordination as coord, postgres
from stocker_batch import rc1_alignment, rc1_collect, rc1_daily, rc1_operations, rc1_posted, rc1_preview
from stocker_batch.paper_sell import exit_order_id, planned_order_key
from test_rc1_alignment import captured_prices, sample
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_paper_state import planning, planning_dsn, snapshot_reader


def test_skipped_increase_preserves_the_previous_permitted_shares():
    first = sample(permitted="80", cash="920", held={"A": D(".79")})
    _, prior = rc1_alignment.measure(first, None)
    later = sample(before={"A": ".79"}, held=first.balances, cash="920", earlier="920", buys="20", permitted="0")
    later.proposal["legs"][0]["starting_shares"] = ".79"
    later.permitted["A"]["starting_shares"] = ".79"
    result, _ = rc1_alignment.measure(later, prior)
    assert result["stocks"]["usd"] == dict(intended="99", permitted="80", achieved="79")
    assert result["positions"][0]["reason"] == "funding limit"
    interrupted = replace(later, permitted={}, before_funding=True)
    assert rc1_alignment.measure(interrupted, prior)[0]["positions"][0]["reason"] == "funding not recorded"


def approved(db, cash):
    account = sample(price="85", before={"A": "1"}, earlier=cash).account.model_copy(update={"price_session": CLOSE})
    owners = {name: dict(security_id=name, asset_id=str(uid))
              for name, uid in account.assets.items()}
    legs = {name: dict(symbol=name, asset_id=owners[name]["asset_id"], starting_shares=start, notional=amount)
            for name, start, amount in (("A", "1", "1.99"), ("BIL", "0", "50"))}
    proposal = dict(account=account.model_dump(mode="json"), request_id="a" * 64, plan_digest="b" * 64,
                    session=str(OPEN), exposure="0.55", funding=rc1_posted.POLICY, ownership=owners,
                    valuation=dict(source="prior-close-v1", session=str(CLOSE), capture=b"capture".hex()),
                    entry_slots={}, legs=list(legs.values()))
    selected = rc1_preview.supervised(rc1_preview._compile(proposal, bind_account=False).saved, CLOSE)
    with db.transaction():
        assert coord.reserve_rc1(db)
        db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (account.account,))
        postgres.save_result(db, selected.saved["request_id"], selected.saved, target=OPEN, payload=proposal)
        approval = coord.approve(db, selected.saved, account.account, OPEN)
    return account, selected, approval, legs


def test_reviewed_zero_decision_still_requires_its_proof(journal, disposable_database):
    from stocker_batch import rc1_resolution

    account, selected, approval, legs = approved(journal, "1")
    rc1_posted.funded(journal, selected, approval, legs, {}, read_power=lambda amount: amount)
    proof = rc1_resolution._cash_proof(account.account, OPEN, approval, (), "a" * 64, "b" * 64)
    review = dict(unsent=None, unattempted={}, statement="a" * 64, activities="b" * 64, cash_proof=proof)
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=now(), rc1_review=%s, rc1_cash_digest=%s",
                    (Jsonb(review), proof["digest"]))
    assert rc1_operations.render(disposable_database, OPEN)[1]
    journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    assert not rc1_operations.render(disposable_database, OPEN)[1]


def test_a_fully_affordable_order_only_reserves_one_dollar():
    opening = sample(buys="100", permitted="99")
    opening.permitted["A"]["group_limit"] = "100"
    assert rc1_alignment.measure(opening, None)[0]["positions"][0]["reason"] == "order reserve"


@pytest.mark.parametrize("cash,principal", [("1", "0"), ("40", "39")])
def test_zero_or_one_purchase_in_backup_operations_and_alignment(
        journal, planning, disposable_database, monkeypatch, cash, principal):
    account, selected, approval, legs = approved(journal, cash)
    snapshot = snapshot_reader(journal, planning, account.account)
    key = selected.saved["request_id"]
    assert snapshot()  # An approval without any attempts does not need a receipt yet.
    terms = rc1_posted.funded(journal, selected, approval, legs, {}, read_power=lambda amount: amount)
    assert terms["A"]["notional"] == "0" and terms["BIL"]["notional"] == principal
    assert snapshot()
    if principal != "0":
        # One of two funded. Filtering before constructing the ID would lose the suffix.
        oid = exit_order_id(planned_order_key(account.account, OPEN, "buy:BIL"))
        order = dict(security_id="BIL", asset_id=str(account.assets["BIL"]), starting_shares="0",
                     target_session=str(OPEN), client_order_id=oid, plan_request_id=key, plan_approval_id=approval,
                     approved_notional="50", notional=principal, cash_before=cash)
        journal.execute(f"INSERT INTO {coord.CLAIMS} VALUES (%s,%s,%s)", (oid, approval, UUID(int=10)))
        execution.save_intent(journal, order, shares=None, notional=D(principal), kind="paper_entry")
        assert snapshot()  # The unknown order must remain recoverable.
        with journal.transaction(force_rollback=True):
            journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
            with pytest.raises(ValueError):
                snapshot()
        execution.finish(journal, order | dict(status="reconciled", broker_status="filled",
                                               broker_order_id=str(UUID(int=33)), filled_at=f"{OPEN}T14:32:00Z",
                                               filled_shares="0.39", fill_price="100"))
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=now()")
    assert snapshot()
    page, ok = rc1_operations.render(disposable_database, OPEN)
    assert ok and f"FUNDING · {int(principal != '0')} of 2 purchases funded" in page
    assert approval not in page and str(account.account) not in page

    monkeypatch.setattr(rc1_alignment.v3_cycle, "approved", lambda *args: dict(
        source="historical", action_account=str(UUID(int=12)), action_tickers={"asset": "A"},
        shadow_book=dict(holdings=[]), close_session=str(CLOSE), target_core_exposure="0.55", resize_snapshot=None))
    planning.execute("""INSERT INTO stocker_rebuild.rc1_rehearsal
                        (session, account, review, request_id, plan_digest, quotes) VALUES (%s,%s,%s,%s,%s,%s)""",
                     (OPEN, UUID(int=12), b"review", "a" * 64, "b" * 64, Jsonb({"asset": "100", "BIL": "100"})))
    captured_prices(monkeypatch, planning)
    eligible = {account.assets["A"]: SimpleNamespace(asset=SimpleNamespace(ticker="A"))}
    monkeypatch.setattr(rc1_collect, "inventory", lambda *args: (None, eligible))
    read = rc1_daily.verify_day
    monkeypatch.setattr(rc1_daily, "verify_day", lambda *a, **kw: (read(*a, **kw)[0], SimpleNamespace(groups={})))

    def alignment():
        return rc1_alignment.report(disposable_database, planning_dsn(planning), OPEN, OPEN)

    measured, = alignment()["sessions"]
    assert measured["status"] == "gap", measured
    stock, bill, _ = measured["positions"]
    assert stock["reason"] == bill["reason"] == "funding limit"
    assert stock["usd"] == dict(intended="101.99", permitted="100", achieved="100")
    assert bill["usd"] == dict(intended="50", permitted=principal, achieved=principal)
    for damage in ("changed", "missing"):
        if damage == "changed":
            journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result || %s", (Jsonb({"buying_power": "0"}),))
        else:
            journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
        with pytest.raises(ValueError):
            snapshot()
        assert not rc1_operations.render(disposable_database, OPEN)[1]
        assert alignment()["status"] == "incomplete"
