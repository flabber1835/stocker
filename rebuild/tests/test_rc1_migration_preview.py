"""Warmed 20-slot handover against a GET-only PAPER double."""

from decimal import Decimal
from hashlib import sha256
import json

import pytest

from stocker_batch import execution, postgres, rc1_migration, rc1_paper_inputs as inputs, rc1_preview, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_handover import CASH, DAY, OPEN, SIM, account, database, environment, handover, prepare
from test_rc1_admission import COMMON, reference
from test_rc1_paper_inputs import broker, market


def warm(db, environment, monkeypatch, *, aligned=False):
    root, panel, digest = prepare(environment, monkeypatch)
    panel.classifications.update({stock.asset.asset_id: COMMON for stock in panel.stocks.values()})
    handover.publish(db, root, DAY, CASH, SIM, digest)
    plan = inputs.v3_cycle.approved(db, OPEN, *db.execute(
        "SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication").fetchone())
    base = account(plan)
    target = rc1_targets.propose(db, DAY, base)["legs"]
    assets = dict(base.assets)
    first, second, *_ = [leg["symbol"] for leg in target]
    if aligned:
        positions = {leg["symbol"]: str(Decimal(leg["notional"])/100) for leg in target}
    else:
        old = next(s.asset for s in panel.stocks.values() if s.asset.ticker not in assets)
        assets[old.ticker] = old.asset_id
        positions = {first: "80.5", second: "1.25", old.ticker: "2.25", "BIL": "12"}
    cash = str(CASH - sum(Decimal(q)*100 for q in positions.values()))
    client, rows, opened = broker(monkeypatch, OPEN, assets, cash=cash, balances=positions)
    rows[f"/v2/account/activities?date={DAY}&page_size=100"] = []
    _, prices = market(monkeypatch, assets, opened)
    reference(monkeypatch, assets, opened)
    proof = rc1_migration.Inventory(
        mode="rehearsal", close=str(DAY), paper=client.account_id, shadow=SIM, bill=assets["BIL"],
        formation_sha256=digest, activity_sha256=sha256(postgres.canonical_json([])).hexdigest(),
        prior_equity=str(CASH), cash=cash,
        positions={s: dict(asset_id=assets[s], shares=q) for s, q in positions.items()})
    return client, rows, prices, target, proof


def test_rehearsal_reaches_same_target_without_submissions(
        database, disposable_database, environment, tmp_path, monkeypatch):
    client, rows, prices, target, proof = warm(database, environment, monkeypatch)
    dsn = disposable_database
    with pytest.raises(PaperReadBlocked, match="POSITION_DISCREPANCY"):
        inputs.build(dsn, DAY, client)
    current, digest = inputs.build(dsn, DAY, client, shadow_account=SIM, migration=proof)
    preview = inputs.check.review(dsn, DAY, current, client, digest)
    path = tmp_path / "operator.json"
    path.write_text(current.model_dump_json())
    report = inputs.check.run(dsn, DAY, path)
    assert report["status"] == "preview" and report["migration"] == "rehearsal" and report["preview_digest"] == digest
    with pytest.raises(PlanningRefused, match="rehearsal"):
        rc1_preview.supervised(preview, DAY)
    unknown = current.model_dump(mode="json")
    outside, = set(unknown["assets"]) - {leg["symbol"] for leg in target} - {"BIL"}
    unknown["assets"][outside] = str(SIM)
    unknown["migration"]["positions"][outside]["asset_id"] = str(SIM)
    with pytest.raises(PlanningRefused):
        inputs.check._read(dsn, DAY, rc1_targets.Account.model_validate(unknown))
    # Compare final dollars at the common opening price with the independent all-cash path.
    expected = {leg["symbol"]: Decimal(leg["notional"]) for leg in target}
    assert len(expected) == 20
    legs = {leg["symbol"]: leg for leg in report["legs"]}
    assert len(legs) == len(report["legs"]) == 22
    assert sum("shares" in leg for leg in legs.values()) == 3
    for symbol, leg in legs.items():
        before = current.balances.get(symbol, 0)
        assert Decimal(leg["starting_shares"]) == before
        if "shares" in leg:
            remaining = Decimal(leg["retain"])
            assert 0 <= remaining == before - Decimal(leg["shares"])
            # Sales retain nine-place shares. Cash-only buys floor dollars to cents.
            assert 0 <= remaining*100 - expected.get(symbol, 0) < Decimal(".01")
            if symbol not in expected:
                assert remaining == 0
        else:
            assert expected[symbol] == before*100 + Decimal(leg["notional"])
    assert report["funding"] == "posted-sales-v1"
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()
    assert not database.execute("SELECT 1 FROM stocker_sim.positions").fetchone()
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    prices["bars"]["BIL"][0]["o"] = Decimal(99)
    with pytest.raises(PaperReadBlocked, match="PRICES_CHANGED"):
        inputs.check.review(dsn, DAY, current, client, digest)
    prices["bars"]["BIL"][0]["o"] = Decimal(100)
    rows["/v2/positions"][0]["qty"] = "80.500000001"
    with pytest.raises(PaperReadBlocked, match="ACCOUNT_DISCREPANCY"):
        inputs.check.review(dsn, DAY, current, client, digest)
    with pytest.raises(PlanningRefused):
        inputs.build(dsn, DAY, client, migration=proof)
    rows["/v2/positions"][0]["qty"] = "80.5"
    rows["/v2/account"]["id"] = str(SIM)
    client.request.reset_mock()
    with pytest.raises(PaperReadBlocked):
        inputs.check.review(dsn, DAY, current, client, digest)
    assert [call.args[0] for call in client.request.call_args_list] == ["/v2/account"]
    print("rehearsal", len(legs), report["cash"], report["buys"], report["shortfall"])
