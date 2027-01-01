"""One net broker listing after a synthetic conversion of two shadow lots.

The synthetic projection is a trust boundary. Only the local PAPER ownership oracle
reads episodes. This fixture does not execute a corporate action or verify Shared.
"""

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_HALF_EVEN
from uuid import UUID

import psycopg
import pytest

from aegis_ira import execution as ex, guard, transition
from stocker_batch import rc1_fractional_continuation as paper, wealth_v3
from stocker_batch.postgres import canonical_json
import test_ira_mandate as mandate
from test_ira_roundtrip import Rotation, READ_COST, READ, POSTING, PRICE


def projection(index):
    day = mandate.FIRST + timedelta(days=index)
    close = day - timedelta(days=1) if index else date(2026, 12, 31)
    data, _ = mandate.model(close, day, 100, "ace"[index], "bdf"[index])
    book = data["portfolio"]["book"]
    first, = book["holdings"]
    first["age"] = 130 + index
    second = dict(first, slot=6, shares="20", age=50 + index)
    if index == 1:
        first["exit_reason"] = "review"
    book["holdings"] = [first, second] if index < 2 else [second]
    book["cash"] = "1000" if index < 2 else "2000"
    data.update(target="0.375", nav="4000")
    return data


def episodes(data):
    book = wealth_v3.Book.model_validate_json(canonical_json(data["portfolio"]["book"]))
    source = dict(shadow_book=book, close_session=data["close"], target_session=data["next"],
                  action_tickers={"A": "AAA"})
    assets = {m["symbol"]: UUID(m["asset_id"]) for m in data["marks"].values()}
    return paper.ownership(source, assets)["AAA"]["episodes"]


def begin_day(run, index):
    data = projection(index)
    previous = D("0.375") if index else None
    inv = run.prepare(data, previous)
    # The sale rounds $11,718.41666660 to $11,718.42. The next marked value
    # is $125,000.0033334, so its cent ceiling changes without another buy.
    assert run.plan.capital == (D("125000.01") if index == 2 else run.binding.capital)
    return data, inv


@pytest.fixture
def formed(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", ("A",))
    with psycopg.connect(disposable_database, autocommit=True) as db:
        run = Rotation(db, disposable_databases)
        data, _ = begin_day(run, 0)
        owners = episodes(data)
        assert [e["slot"] for e in owners] == [0, 6]
        assert [D(lot["shares"]) for lot in data["portfolio"]["book"]["holdings"]] == [10, 20]
        run.stage("buy", 2)
        assert run.positions == {"AAA": D("351.5525"), "BIL": D("781.24")}
        assert run.cash == D("11720.75") and ex.previous(db, run.binding) == run.plan
        yield run, owners


@pytest.mark.parametrize("drift", [False, True])
def test_single_net_sale_and_retained_quantity(formed, drift):
    run, owners = formed
    data, _ = begin_day(run, 1)
    assert episodes(data) == owners[1:]
    before = run.positions["AAA"]
    expected = D("117.184166666")  # One third of 351.5525, floored to nine decimal places.
    cmd, = run.claim()
    assert (cmd.symbol, cmd.side, cmd.size) == ("AAA", "sell", expected)
    sold = run.fill(cmd)
    gross = (sold * PRICE).quantize(D("0.01"), rounding=ROUND_HALF_EVEN)
    assert gross == D("11718.42")
    run.positions["AAA"] -= sold
    run.sales.append(guard.Sale(asset=cmd.asset, broker=run.order_id(cmd.asset), quantity=sold,
                                gross=gross, fee=D(0), filled=run.now))
    run.now += POSTING
    run.cash += gross
    run.power = run.cash
    assert run.cash == D("23439.17")
    assert run.positions == {"AAA": D("234.368333334"), "BIL": D("781.24")}
    assert len(run.orders) == run.calls.count("POST") == 3
    assert ex.lookup(run.db, run.binding, run.plan) == (cmd,)
    run.now = run.pacer.reserve(run.now, READ_COST, READ) + READ
    if drift:
        run.positions["AAA"] -= D("0.000000001")
        assert run.step(run.cutoff) == "held"
        assert ex.halted(run.db, run.binding) == "stage_evidence"
        assert run.calls.count("POST") == 3
        return
    assert run.step(run.cutoff) == "confirmed"
    assert ex.previous(run.db, run.binding) == run.plan
    next_data, _ = begin_day(run, 2)
    assert episodes(next_data) == owners[1:]
    assert run.plan.cash == D("23439.17")
    survivor, = (line for line in run.plan.lines if line.symbol == "AAA")
    assert survivor.asset == cmd.asset and survivor.start == before - expected
    assert all(line.sell == line.buy == 0 for line in run.plan.lines)
    run.stage("idle", 0)
    assert ex.previous(run.db, run.binding) == run.plan and ex.halted(run.db, run.binding) is None
    assert run.calls.count("POST") == 3


def test_ownership_scope_and_missing_evidence(formed):
    run, owners = formed
    data, inv = begin_day(run, 1)
    changed = deepcopy(data)
    changed["portfolio"]["book"]["holdings"][1]["issuer_id"] = "OTHER"
    with pytest.raises(ValueError):
        transition.bound(run.db, run.binding, changed, inv)
    missing = tuple(p for p in inv.positions if p.symbol != "AAA")
    with pytest.raises(ValueError):
        transition.bound(run.db, run.binding, data, inv.model_copy(update=dict(positions=missing)))

    # A substituted slot with unchanged asserted lineage has a different PAPER
    # episode, yet the same projected Roth plan. No tampering with Shared here.
    changed = deepcopy(data)
    changed["portfolio"]["book"]["holdings"][1]["slot"] = 7
    assert episodes(data) == owners[1:] and episodes(changed) != owners[1:]
    alternate = transition.bound(run.db, run.binding, changed, inv)
    assert alternate == run.plan and guard.fingerprint(alternate) == guard.fingerprint(run.plan)
    assert run.calls.count("POST") == 2
