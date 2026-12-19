"""Warmed 20-slot handover against a GET-only PAPER double."""

from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json

import pytest
import test_rc1_handover

from stocker_batch import execution, postgres, rc1_migration, rc1_paper_inputs as inputs, rc1_preview, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_formation import asset, figi
from test_rc1_handover import CASH, DAY, OPEN, SIM, account, database, environment, handover, prepare
from test_rc1_admission import COMMON, reference
from test_rc1_paper_inputs import broker, market


def warm(db, environment, monkeypatch, *, aligned=False, replacement=False, crash=0, collision=False):
    root, panel, digest = prepare(environment, monkeypatch, crash=crash)
    panel.classifications.update({stock.asset.asset_id: COMMON for stock in panel.stocks.values()})
    handover.publish(db, root, DAY, CASH, SIM, digest)
    plan = inputs.v3_cycle.approved(db, OPEN, *db.execute(
        "SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication").fetchone())
    base = account(plan)
    target = rc1_targets.propose(db, DAY, base)["legs"]
    assets = dict(base.assets)
    if aligned:
        positions = {leg["symbol"]: str(Decimal(leg["notional"])/100) for leg in target}
        if collision:
            del positions[sorted(positions)[1]]
    elif replacement:
        old = {s.asset.ticker: s.asset.asset_id for s in panel.stocks.values() if s.asset.ticker not in assets}
        assert len(old) == 20
        assets.update(old)
        positions = dict.fromkeys(old, "35.125") | {"BIL": "12"}
    else:
        first, second, *_ = [leg["symbol"] for leg in target]
        old = next(s.asset for s in panel.stocks.values() if s.asset.ticker not in assets)
        assets[old.ticker] = old.asset_id
        positions = {first: "80.5", second: "1.25", old.ticker: "2.25", "BIL": "12"}
    cash = str(CASH - sum(Decimal(q)*100 for q in positions.values()))
    client, rows, opened = broker(monkeypatch, OPEN, assets, cash=cash, balances=positions)
    rows[f"/v2/account/activities?date={DAY}&page_size=100"] = []
    _, prices = market(monkeypatch, assets, opened)
    reference(monkeypatch, assets, opened, collision=collision)
    proof = rc1_migration.Inventory(
        mode="rehearsal", close=str(DAY), paper=client.account_id, shadow=SIM, bill=assets["BIL"],
        formation_sha256=digest, activity_sha256=sha256(postgres.canonical_json([])).hexdigest(),
        prior_equity=str(CASH), cash=cash,
        positions={s: dict(asset_id=assets[s], shares=q) for s, q in positions.items()})
    return client, rows, prices, target, proof


@pytest.mark.parametrize("crash, exposure, counts", [(0, "1", (21, 20)), (1, "0.55", (20, 21)), (6, "0", (20, 1))])
def test_full_replacement_rehearses_in_dispatch_order(
        database, disposable_database, environment, monkeypatch, crash, exposure, counts):
    panel = test_rc1_handover.panel(crash=crash)
    first = next(iter(panel.stocks.values()))
    for index in range(31, 41):
        other, = figi.inventory([asset(f"Z{71-index}", index)])
        panel.stocks[str(other.asset_id)] = replace(first, asset=other)
    monkeypatch.setattr(test_rc1_handover, "panel", lambda **_: panel)
    client, _, _, target, proof = warm(database, environment, monkeypatch, replacement=True, crash=crash)
    current, digest = inputs.build(disposable_database, DAY, client, shadow_account=SIM, migration=proof)
    preview = inputs.check.review(disposable_database, DAY, current, client, digest)
    legs = preview["proposal"]["legs"]
    sales = [leg["symbol"] for leg in legs if "shares" in leg]
    buys = [leg["symbol"] for leg in legs if "notional" in leg]
    print("replacement", preview["proposal"]["exposure"], len(sales), len(buys))
    assert preview["proposal"]["exposure"] == exposure and (len(sales), len(buys)) == counts
    assert len(current.balances) == 21 and len(current.assets) == 41
    assert [leg["symbol"] for leg in legs] == sorted(sales) + buys
    assert buys == [leg["symbol"] for leg in target]
    assert set(sales) == set(current.balances) - set(buys)
    intended = {leg["symbol"]: Decimal(leg["notional"]) for leg in target}
    for leg in legs:
        if "notional" in leg:
            assert Decimal(leg["notional"]) + Decimal(leg["starting_shares"])*100 == intended[leg["symbol"]]
    assert all(Decimal(leg["shares"]) == current.balances[leg["symbol"]] for leg in legs if "shares" in leg)
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()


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
