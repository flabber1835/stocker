"""Warmed 20-slot handover against a GET-only PAPER double."""

from dataclasses import replace
from decimal import Decimal, ROUND_DOWN
from hashlib import sha256
import json

import pytest
import test_rc1_handover

from stocker_batch import execution, postgres, rc1_migration, rc1_paper_inputs as inputs, rc1_preview, rc1_targets
from stocker_batch import rc1_collect, rc1_exit_marks
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import PlanningRefused
from test_rc1_formation import asset, figi
from test_rc1_handover import CASH, DAY, OPEN, SIM, account, database, environment, handover, prepare
from test_rc1_admission import COMMON, reference
from test_rc1_paper_inputs import broker, market


def warm(db, environment, monkeypatch, *, aligned=False, replacement=False, crash=0, collision=False, outside=False):
    root, panel, digest = prepare(environment, monkeypatch, crash=crash)
    panel.classifications.update({stock.asset.asset_id: COMMON for stock in panel.stocks.values()})
    if outside:
        inherited, = figi.inventory([asset("OLD", 123)])
        bar = next(iter(panel.stocks.values())).bars[-1]
        panel.exit_marks[inherited.asset_id] = rc1_exit_marks.ExitMark(asset=inherited, decision=COMMON, bar=bar)
    handover.publish(db, root, DAY, CASH, SIM, digest)
    plan = inputs.v3_cycle.approved(db, OPEN, *db.execute(
        "SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication").fetchone())
    closes = {stock.asset.ticker: stock.bars[-1].raw_close for stock in panel.stocks.values()}
    closes["BIL"] = panel.bill
    base = account(plan)
    base = base.model_copy(update={"quotes": {name: closes[name] for name in base.assets}})
    target = rc1_targets.propose(db, DAY, base)["legs"]
    assets = dict(base.assets)
    if aligned:
        positions = {leg["symbol"]: str((Decimal(leg["notional"]) / closes[leg["symbol"]]).quantize(
            Decimal("0.000000001"), rounding=ROUND_DOWN)) for leg in target}
        if collision:
            del positions[sorted(positions)[1]]
    elif replacement:
        old = {s.asset.ticker: s.asset.asset_id for s in panel.stocks.values() if s.asset.ticker not in assets}
        assert len(old) == 20
        assets.update(old)
        positions = dict.fromkeys(old, "9.125") | {"BIL": "12"}
    else:
        first, second, *_ = [leg["symbol"] for leg in target]
        old = next(s.asset for s in panel.stocks.values() if s.asset.ticker not in assets)
        if outside:
            old = inherited
            closes[old.ticker] = bar.raw_close
        assets[old.ticker] = old.asset_id
        positions = {first: "80.5", second: "1.25", old.ticker: "2.25", "BIL": "12"}
    cash = str(CASH - sum(Decimal(q) * closes[name] for name, q in positions.items()))
    client, rows, opened = broker(monkeypatch, OPEN, assets, cash=cash, balances=positions)
    rows[f"/v2/account/activities?date={DAY}&page_size=100"] = []
    fetch, _ = market(monkeypatch, assets, opened)
    fetch.side_effect = AssertionError("Migration cannot request an opening SIP bar")
    reference(monkeypatch, assets, opened, collision=collision)
    proof = rc1_migration.Inventory(
        mode="rehearsal", close=str(DAY), paper=client.account_id, shadow=SIM, bill=assets["BIL"],
        formation_sha256=digest, activity_sha256=sha256(postgres.canonical_json([])).hexdigest(),
        prior_equity=str(CASH), cash=cash,
        positions={s: dict(asset_id=assets[s], shares=q) for s, q in positions.items()})
    return client, rows, {s: closes[s] for s in assets}, target, proof


def test_fractional_closing_equity_survives_review_exactly(database, disposable_database, environment, monkeypatch):
    client, rows, _, _, proof = warm(database, environment, monkeypatch)
    dsn = disposable_database
    original, _ = inputs.build(dsn, DAY, client, migration=proof)
    first = inputs.check._read(dsn, DAY, original)
    value = "125000.12345678901"
    rows["/v2/account"]["last_equity"] = value
    proof = rc1_migration.Inventory.model_validate(proof.model_dump(mode="json") | {"prior_equity": value})
    current, digest = inputs.build(dsn, DAY, client, migration=proof)
    saved = rc1_targets.Account.model_validate_json(current.model_dump_json())
    assert saved.prior_equity == saved.migration.prior_equity == Decimal(value)
    reviewed = inputs.check.review(dsn, DAY, saved, client, digest)
    assert reviewed["request_id"] != first["request_id"]
    assert reviewed["proposal"]["legs"] == first["proposal"]["legs"]
    rows["/v2/account"]["last_equity"] = value + "0000001"
    with pytest.raises(PaperReadBlocked, match="RC1_EQUITY_DISCREPANCY"):
        inputs.check.review(dsn, DAY, saved, client, digest)
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()


def test_inherited_mark_prices_only_one_full_exit(database, disposable_database, environment, monkeypatch):
    client, _, closes, _, proof = warm(database, environment, monkeypatch, outside=True)
    dsn = disposable_database
    current, digest = inputs.build(dsn, DAY, client, shadow_account=SIM, migration=proof)
    preview = inputs.check.review(dsn, DAY, current, client, digest)
    proposal = preview["proposal"]
    uid = current.assets["OLD"]
    row = rc1_collect.latest(database)
    _, panel = rc1_collect.restore(database, row)
    assert uid not in panel.series and uid in panel.exit_marks and current.quotes == closes
    assert "OLD" not in proposal["ownership"] and "OLD" in proposal["issuer_admission"]["bindings"]
    sale, = [leg for leg in proposal["legs"] if leg["symbol"] == "OLD"]
    assert sale == dict(symbol="OLD", starting_shares="2.25", shares="2.25", retain="0", asset_id=str(uid))
    plan = inputs.v3_cycle.approved(database, OPEN, proposal["request_id"], proposal["plan_digest"])
    for legs in ([], [sale, sale], [sale | {"retain": "1", "shares": "1.25"}], [sale | {"notional": "10"}]):
        with pytest.raises(PlanningRefused, match="full exit"):
            proof.confirm_exits(plan, proposal | {"legs": legs})
    size = rc1_targets._fractional

    def partial(*args):
        result = size(*args)
        next(leg for leg in result["legs"] if leg["symbol"] == "OLD").update(shares="1.25", retain="1")
        return result

    with monkeypatch.context() as fault:
        fault.setattr(rc1_targets, "_fractional", partial)
        with pytest.raises(PlanningRefused, match="full exit"):
            inputs.check._read(dsn, DAY, current)
    for update in (dict(migration=None), dict(quotes=closes | {"OLD": Decimal("1")}),
                   dict(balances=current.balances | {"OLD": Decimal("2")})):
        with pytest.raises(PlanningRefused):
            inputs.check._read(dsn, DAY, current.model_copy(update=update))
    for migration, name in ((None, "OLD"), (proof, "WRONG"), (proof.model_copy(update={
            "formation_sha256": "f" * 64}), "OLD")):
        with pytest.raises(PlanningRefused):
            rc1_targets._identities(database, DAY, row[3], plan, require_panel=True, instruments={}, prices={},
                                    migration=migration, extra={uid: name})
    with pytest.raises(PlanningRefused, match="rehearsal"):
        rc1_preview.supervised(preview, DAY)
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()


@pytest.mark.parametrize("crash, exposure, counts", [(0, "1", (21, 20)), (1, "0.55", (20, 21)), (6, "0", (20, 1))])
def test_full_replacement_rehearses_in_dispatch_order(
        database, disposable_database, environment, monkeypatch, crash, exposure, counts):
    panel = test_rc1_handover.panel(crash=crash)
    first = next(iter(panel.stocks.values()))
    for index in range(31, 41):
        other, = figi.inventory([asset(f"Z{71-index}", index)])
        panel.stocks[str(other.asset_id)] = replace(first, asset=other)
    monkeypatch.setattr(test_rc1_handover, "panel", lambda **_: panel)
    client, _, closes, target, proof = warm(database, environment, monkeypatch, replacement=True, crash=crash)
    current, digest = inputs.build(disposable_database, DAY, client, shadow_account=SIM, migration=proof)
    preview = inputs.check.review(disposable_database, DAY, current, client, digest)
    legs = preview["proposal"]["legs"]
    sales = [leg["symbol"] for leg in legs if "shares" in leg]
    buys = [leg["symbol"] for leg in legs if "notional" in leg]
    print("replacement", preview["proposal"]["exposure"], len(sales), len(buys))
    assert preview["proposal"]["exposure"] == exposure and (len(sales), len(buys)) == counts
    assert len(current.balances) == 21 and len(current.assets) == 41
    assert current.quotes == closes
    assert [leg["symbol"] for leg in legs] == sorted(sales) + buys
    assert buys == [leg["symbol"] for leg in target]
    assert set(sales) == set(current.balances) - set(buys)
    intended = {leg["symbol"]: Decimal(leg["notional"]) for leg in target}
    for leg in legs:
        if "notional" in leg:
            name = leg["symbol"]
            expected = intended[name]
            if name == "BIL":
                # Current PAPER floors the sleeve to tradable shares before converting to dollars.
                units = (expected / closes[name]).quantize(Decimal(".000000001"), rounding=ROUND_DOWN)
                expected = (units * closes[name]).quantize(Decimal(".01"), rounding=ROUND_DOWN)
            assert Decimal(leg["notional"]) + Decimal(leg["starting_shares"]) * closes[name] == expected
    assert all(Decimal(leg["shares"]) == current.balances[leg["symbol"]] for leg in legs if "shares" in leg)
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()


def test_rehearsal_reaches_same_target_without_submissions(
        database, disposable_database, environment, tmp_path, monkeypatch):
    client, rows, closes, target, proof = warm(database, environment, monkeypatch)
    dsn = disposable_database
    with pytest.raises(PaperReadBlocked, match="POSITION_DISCREPANCY"):
        inputs.build(dsn, DAY, client)
    current, digest = inputs.build(dsn, DAY, client, shadow_account=SIM, migration=proof)
    preview = inputs.check.review(dsn, DAY, current, client, digest)
    assert current.quotes == closes
    capture, = database.execute("SELECT capture FROM stocker_rebuild.rc1_publication").fetchone()
    assert preview["proposal"]["valuation"] == dict(source="prior-close-v1", session=str(DAY), capture=capture.hex())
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
    # Compare dollars at the common prior close with the independent all-cash path.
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
            assert 0 <= remaining * closes[symbol] - expected.get(symbol, 0) < Decimal(".01")
            if symbol not in expected:
                assert remaining == 0
        else:
            assert expected[symbol] == before * closes[symbol] + Decimal(leg["notional"])
    assert report["funding"] == "fractional-posted-v2"
    assert not database.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()
    assert not database.execute("SELECT 1 FROM stocker_sim.positions").fetchone()
    assert all(not call.kwargs and len(call.args) == 1 for call in client.request.call_args_list)
    for name in ("BIL", outside, next(iter(expected))):
        wrong = current.model_copy(update={"quotes": closes | {name: closes[name] + Decimal("0.01")}})
        with pytest.raises(PlanningRefused):
            inputs.check._read(dsn, DAY, wrong)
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
