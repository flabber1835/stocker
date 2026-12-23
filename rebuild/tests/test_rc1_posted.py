from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import Mock

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, postgres, rc1_posted as posted
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal


def group(db, *, sale=True, cash="1", amounts=None):
    buys = amounts or {"B": "30", "A": "4", "BIL": "50"}
    exits = {"OLD": D(2)} if sale else {}
    names = {sym: dict(asset_id=sym, security_id=sym) for sym in buys}
    account = dict(account="paper", cash=cash, assets={sym: sym for sym in buys})
    proposal = dict(account=account, funding=posted.POLICY, ownership=names,
                    entry_slots={"B": 0} if "B" in buys else {})
    plan = SimpleNamespace(target_session=OPEN, exits=exits, buys={k: D(v) for k, v in buys.items()})
    selected = SimpleNamespace(plan=plan, saved=dict(request_id="a" * 64, proposal=proposal))
    postgres.save_result(db, "a" * 64, selected.saved, target=OPEN, payload=proposal)
    legs = {name: dict(notional=value) for name, value in buys.items()}
    receipts = {}
    if sale:
        legs["OLD"] = dict(asset_id="old", retain="0", shares="2")
        receipts["OLD"] = dict(security_id="OLD", asset_id="old", filled_shares="2", remaining_shares="0",
                               status="reconciled", broker_status="filled", fill_price="5")
    return selected, "key", legs, receipts


def test_fresh_power_caps_and_replay_with_original_receipt(journal):
    args = group(journal)
    selected, key, legs, sales = args
    assert posted.funded(journal, *args) == legs
    read = Mock(return_value=D("10.50"))
    rows = posted.funded(journal, *args, read_power=read)
    assert rows["B"] == dict(notional="9.5", approved_notional="30", cash_before="11", group_limit="10.5")
    assert posted.sequence(selected, rows) == ["OLD", "B"]
    assert rows["A"]["notional"] == rows["BIL"]["notional"] == "0"
    assert posted.funded(journal, *args, read_power=read) == rows
    read.assert_called_once_with(D(11))
    sales["B"] = dict(rows["B"], status="unknown")
    assert posted.funded(journal, *args, lookup_symbol="B") == rows
    sales["B"].update(status="reconciled", filled_shares="1", fill_price="9.50")
    assert posted.funded(journal, *args) == rows
    sales["A"] = rows["A"]
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args)
    del sales["A"]
    sales["OLD"]["fill_price"] = "5.001"  # Equal cents, different sale.
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args)


@pytest.mark.parametrize("field", ["digest", "buying_power", "cash", "plan_approval_id", "purchases"])
def test_no_replacement_for_changed_funding_receipt(journal, field):
    args = group(journal, sale=False)
    read = Mock(return_value=D(1))
    assert not posted.sequence(args[0], posted.funded(journal, *args, read_power=read))
    journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result || %s", (Jsonb({field: "0"}),))
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args, read_power=read)
    read.assert_called_once()


def test_buy_only_group_skips_dust_and_preserves_surplus(journal):
    args = group(journal, sale=False, cash="1050", amounts={"B": "1.99", "A": "1000"})
    rows = posted.funded(journal, *args, read_power=lambda cash: cash)
    assert posted.sequence(args[0], rows) == ["A"]
    assert rows["A"] == dict(notional="999", approved_notional="1000", cash_before="1050", group_limit="1050")
    assert rows["B"]["notional"] == "0"
    args[-1]["A"] = dict(rows["A"], status="unknown")
    journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args, read_power=Mock(side_effect=AssertionError))


def test_invalid_predecessor_or_priority_cannot_fund(journal):
    args = group(journal)
    selected, key, legs, receipts = args
    read = Mock(side_effect=AssertionError)
    receipts["OLD"]["status"] = "unknown"
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args, read_power=read)
    proposal = selected.saved["proposal"]
    posted.validate(proposal, selected.plan.buys)
    for change in (dict(entry_slots={}), dict(entry_slots={"A": 0, "B": 0}), dict(ownership={})):
        with pytest.raises(PaperReadBlocked):
            posted.validate(proposal | change, selected.plan.buys)
    assert not journal.execute(f"SELECT FROM {execution.PREFLIGHT}").fetchall()


def test_funds_must_commit_before_purchase_and_partial_prefix_remains_readable(journal):
    args = group(journal, sale=False, cash="202", amounts={"B": "101", "A": "101"})
    with journal.transaction(), pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args, read_power=lambda cash: cash)
    rows = posted.funded(journal, *args, read_power=lambda cash: cash)
    receipts = args[-1]
    receipts["B"] = dict(rows["B"], status="reconciled", filled_shares="1", fill_price="100.004")
    with journal.transaction():
        prefix = posted.funded(journal, *args)
        assert prefix["A"]["notional"] == "100"
        assert prefix["A"]["group_limit"] == "100.996"
    receipts["A"] = dict(rows["A"], status="unknown")
    assert posted.funded(journal, *args, lookup_symbol="A") == prefix
    with pytest.raises(PaperReadBlocked):
        posted.funded(journal, *args)


def test_cent_left_in_cash_does_not_raise_group_limit(journal):
    args = group(journal, sale=False, cash="202", amounts={"B": "101", "A": "101"})
    rows = posted.funded(journal, *args, read_power=lambda cash: cash)
    args[-1]["B"] = dict(rows["B"], status="reconciled", filled_shares="1", fill_price="99.99")
    terms = posted.funded(journal, *args)
    assert terms["A"]["cash_before"] == "102.01"
    assert terms["A"]["group_limit"] == "101"
    assert terms["A"]["notional"] == "100"
