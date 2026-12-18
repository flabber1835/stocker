from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import execution, figi_cache, postgres, rc1_collect, rc1_compare, rc1_handover as handover
from stocker_batch import rc1_prices, rc1_project, rc1_report, rc1_restart, rc1_targets, sentinel_checkpoints
from stocker_batch import v3_cycle, v3_feed, v3_posting
from stocker_batch.planning import PlanningRefused
from test_figi_cache import YES
from test_rc1_cold_start import cold, environment, offline
from test_rc1_formation import CASH, DAYS, panel
from test_v3_feed import feed, listing
from test_v3_history import initialize

DAY = DAYS[-1]
OPEN = DAY + timedelta(days=1)
SIM = UUID(int=900)


@pytest.fixture
def database(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        rc1_collect.initialize(db)
        figi_cache.initialize(db)
        yield db


def prepare(environment, monkeypatch, *, crash=0):
    root, *_, reader = environment
    data = replace(panel(crash=crash), bill=D("91.53"))
    reader.return_value = data
    summary = cold.run(root, DAY, CASH)
    offline(monkeypatch)
    return root, data, summary["sha256"]


def directory(plan):
    return {sid: listing(OPEN, asset_id=UUID(sid), ticker=ticker, issuer_id="SID:" + sid,
                         cusip=ticker.zfill(9)) for sid, ticker in plan["action_tickers"].items()}


def account(plan):
    assets = {v: UUID(k) for k, v in plan["action_tickers"].items()} | {"BIL": UUID(int=999)}
    return rc1_targets.Account(account=UUID(int=901), session=str(OPEN), cash=str(CASH),
                               prior_equity=str(CASH), assets=assets, balances={},
                               quotes={t: "100" for t in assets})


def test_verified_cli_publishes_once_and_recovers_first_open(
        database, disposable_database, environment, monkeypatch, capsys):
    db, dsn = database, disposable_database
    root, data, expected = prepare(environment, monkeypatch)
    doc = json.loads((root / cold.REPORT).read_bytes())
    monkeypatch.setenv("STOCKER_PLANNING_DSN", dsn)
    args = [str(DAY), str(root), str(SIM), "--cash", str(CASH), "--sha256", expected]
    with pytest.raises(PlanningRefused):
        handover.publish(db, root, DAY, CASH + 1, SIM, expected)
    assert handover.main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["exposure"] == "1"
    saved = rc1_project.project(db, DAY, SIM, CASH)
    plan = saved["plan"]
    assert saved["plan_digest"] == summary["plan_digest"]
    assert plan["shadow_book"] == doc["book"] and plan["measurement_state"] == doc["measurements"]
    report = rc1_report.report(dsn, DAY)
    assert report["previous"] == report["exposure"] == "1"
    assert len(report["holdings"]) == 20 and D(report["simulator_equity"]) == CASH
    assert report["shadow_nav"] != report["simulator_equity"]
    assert not figi_cache.read(db, DAY)
    assert not db.execute("SELECT 1 FROM stocker_sim.positions").fetchone()
    assert not db.execute(f"SELECT 1 FROM {execution.INTENTS}").fetchone()
    proposed = rc1_targets.propose(db, DAY, account(plan))["legs"]
    assert len(proposed) == 20 and all("notional" in leg for leg in proposed)
    key, digest = saved["request_id"], saved["plan_digest"]

    def run():
        return execution.run_simulated_open(dsn, OPEN, v3_digest=digest)

    assert run()["status"] == "blocked"  # no independent review yet
    listings = directory(plan)
    with pytest.raises(PlanningRefused):
        v3_posting.prepare(db, feed(), OPEN, key, digest, listings, expected_account=SIM)
    review = v3_feed.DistributionReview(session=str(OPEN), reference="fixture", listings=listings,
                                       ordinary={}, unresolved=())
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO stocker_sim.positions VALUES ('BIL', 1)")
        with pytest.raises(PlanningRefused):
            v3_posting.prepare(db, feed(), OPEN, key, digest, listings, expected_account=SIM, distributions=review)
    v3_posting.prepare(db, feed(), OPEN, key, digest, listings, expected_account=SIM, distributions=review)
    db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)",
                            [(s,) for s in plan["action_tickers"]])
    db.execute("UPDATE stocker_sim.cash SET balance=balance+1")
    assert run()["status"] == "blocked"
    db.execute("UPDATE stocker_sim.cash SET balance=balance-1")
    buy = execution.buy_by_notional

    def interrupt(*args):
        buy(*args)
        if db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (9,):
            raise RuntimeError("lost confirmation")

    with monkeypatch.context() as fault:
        fault.setattr(execution, "buy_by_notional", interrupt)
        with pytest.raises(RuntimeError, match="lost confirmation"):
            run()
    unknown = f"SELECT count(*) FROM {execution.INTENTS} WHERE result->>'status'='unknown'"
    assert db.execute(unknown).fetchone() == (1,)
    receipt = run()
    assert receipt["status"] == "reconciled"
    balance = db.execute("SELECT balance FROM stocker_sim.cash").fetchone()
    assert balance == (CASH - sum(D(o["notional"]) for o in proposed),)
    assert handover.main(args) == 0 and json.loads(capsys.readouterr().out) == summary
    assert run() == receipt
    assert db.execute(unknown).fetchone() == (0,)
    assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == balance
    assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
    tail, formation = rc1_restart._checkpoints(db, ())
    assert tail == OPEN and len(formation) == 127

    entries, quotes = {}, {}
    for stock in data.stocks.values():
        entries[stock.asset.asset_id] = figi_cache.Entry(stock.asset, OPEN, YES, OPEN)
        bar = stock.bars[-1].model_copy(update={"session": OPEN})
        quotes[stock.asset.ticker] = rc1_prices.Quotes(bars=(bar,), raw_open="100", signal_open="100")
    quotes["BIL"] = quotes["A1"]
    monkeypatch.setattr(figi_cache, "read", lambda conn, day: figi_cache.Catalog(OPEN, entries) if day == OPEN else None)
    prices = rc1_prices.Prices((OPEN,), quotes, {DAY: 100., OPEN: 101.})
    rc1_collect.collect(dsn, root, OPEN, datetime(2026, 12, 17, tzinfo=timezone.utc),
                        captured=(prices, Mock(groups={})))
    following = rc1_project.project(db, OPEN, SIM)
    assert "formation" not in following["plan"]
    assert following["plan"]["action_parent"] == key
    with psycopg.connect(dsn) as reader:
        origin, daily = rc1_compare._days(reader, (DAY, OPEN))
    assert origin["signals"] == doc["trail"][-1]["observation"]
    assert origin["measurements"] == doc["measurements"] and origin["panel"] == plan["formation"]["capture"]
    assert daily["measurements"] == following["plan"]["measurement_state"]
    assert len(rc1_restart._checkpoints(db, formation)[1]) == 128
    # Only the final formation checkpoint has a matching publication.
    with db.transaction(force_rollback=True):
        assert db.execute(f"UPDATE {sentinel_checkpoints.TABLE} SET payload=payload WHERE previous_id IS NULL "
                          "RETURNING session").fetchone()[0] < DAY
        with pytest.raises(PlanningRefused) as changed:
            rc1_restart._checkpoints(db, formation)
        assert changed.value.reason == "RC1_RESTART_CONFLICT"
    assert rc1_report.report(dsn, OPEN)["status"] == "observed"
    assert handover.main(args) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "RC1_HANDOVER_CONFLICT"


def test_conflicts_rollback_and_reduced_exposure(database, environment, monkeypatch):
    db = database
    root, _, expected = prepare(environment, monkeypatch, crash=6)
    calculated = cold._calculate(root, DAY, CASH, verify=True, evidence=None)
    monkeypatch.setattr(cold, "_calculate", Mock(return_value=calculated))

    def publish(account=SIM, digest=expected):
        return handover.publish(db, root, DAY, CASH, account, digest)

    with pytest.raises(PlanningRefused):
        publish(digest="0" * 64)
    with db.transaction(force_rollback=True):
        db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (UUID(int=12),))
        with pytest.raises(PlanningRefused) as error:
            publish()
        assert error.value.reason == "SENTINEL_OFFLINE_REQUIRED"
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO stocker_sim.cash(balance) VALUES (1)")
        with pytest.raises(PlanningRefused):
            publish()
    with monkeypatch.context() as fault:
        fault.setattr(v3_cycle, "approved", Mock(side_effect=RuntimeError("interrupted")))
        with pytest.raises(RuntimeError, match="interrupted"):
            publish()
    assert not rc1_collect.latest(db) and not db.execute("SELECT 1 FROM stocker_sim.cash").fetchone()
    assert not db.execute(f"SELECT 1 FROM {sentinel_checkpoints.TABLE}").fetchone()
    saved = publish()
    assert D(saved["exposure"]) < 1
    with db.transaction(force_rollback=True):
        db.execute("UPDATE stocker_sim.cash SET balance=balance-1")
        with pytest.raises(PlanningRefused):
            publish()
    with pytest.raises(PlanningRefused):
        publish(UUID(int=3))
    with db.transaction(force_rollback=True):
        db.execute("UPDATE stocker_rebuild.rc1_panel SET payload='bad'")
        with pytest.raises(PlanningRefused):
            publish()
    plan = rc1_project.project(db, DAY, SIM, CASH)["plan"]
    a = account(plan)
    legs = rc1_targets.propose(db, DAY, a)["legs"]
    assert D(legs[-1]["notional"]) == CASH * (1 - D(saved["exposure"]))
    assert legs[-1]["symbol"] == "BIL"
    for changed in (dict(balances={"BIL": D(1)}), dict(prior_equity=CASH + 1),
                    dict(prior_equity=CASH + 1, cash=CASH + 1)):
        with pytest.raises(PlanningRefused):
            rc1_targets.propose(db, DAY, a.model_copy(update=changed))
    db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+1")
    with pytest.raises(PlanningRefused):
        publish()
