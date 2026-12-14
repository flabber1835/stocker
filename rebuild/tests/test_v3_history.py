"""Research starts before formation with no artificial Sentinel observation."""

from decimal import Decimal as D
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, postgres, simulator, sentinel_checkpoints as journal, v3_batch, v3_cycle, v3_history
from stocker_batch.planning import PlanningRefused
from v3_cycle_case import CLOSE, OPEN, PRIOR, encode, signals
from cli_helpers import crash_morning
from sentinel_cases import reading


def initialize(db):
    for module in (postgres, execution, simulator, journal):
        module.initialize(db)


def origin():
    return dict(source="historical", checkpoint_id="origin", prior_peak="50000",
                prior=dict(session=PRIOR.isoformat(), cash="50000", formation_started=False, initialized=False),
                market=dict(session=CLOSE.isoformat(), securities={}), signals=signals(CLOSE))


def test_first_close_has_one_observation_and_requires_reconciled_matching_source(disposable_database):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        data = origin()
        first = v3_cycle.project(db, encode(data))
        v3_history.stage(db, first["request_id"], OPEN, ())
        assert v3_cycle.project(db, encode(data)) == first
        assert first["plan"]["target_core_exposure"] == "1"
        assert db.execute(f"SELECT session, previous_id FROM {journal.TABLE}").fetchall() == [(CLOSE, None)]
        next_day = dict(source="historical", prior_request_id=first["request_id"], prior_digest=first["plan_digest"],
                        market=dict(session=OPEN.isoformat(), securities={}), signals=signals(OPEN))
        with pytest.raises(PlanningRefused, match="quiet"):
            v3_cycle.project(db, encode(next_day))
        assert execution.run_simulated_open(dsn, OPEN, v3_digest=first["plan_digest"])["status"] == "no_trade"
        with pytest.raises(PlanningRefused, match="source"):
            v3_cycle.project(db, encode(next_day | {"source": "synthetic"}))
        second = v3_cycle.project(db, encode(next_day))
        assert second["plan"]["source"] == "historical"
        assert db.execute(f"SELECT previous_id FROM {journal.TABLE} WHERE session = %s", (OPEN,)).fetchone() == (
            first["plan"]["sentinel_checkpoint_id"],)


def test_origin_cannot_reset_ownership_peak_or_history(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        data = origin()
        for change in (dict(source="synthetic"), dict(prior_peak="55000"), dict(checkpoint_id="a" * 64),
                       dict(prior=data["prior"] | dict(formation_started=True, initialized=True))):
            with pytest.raises(ValueError):
                v3_cycle.project(db, encode(data | change))
        journal.replay_close(db, reading(PRIOR), previous_id=None)
        with pytest.raises(PlanningRefused, match="empty Sentinel"):
            v3_cycle.project(db, encode(data))
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (0,)


def mark(db, result, equity="50000"):
    db.execute("INSERT INTO stocker_sim.closing_equity VALUES (%s,%s,%s)",
               (result["request_id"], result["plan"]["close_session"], equity))


def formation():
    data = origin()
    data["market"]["securities"] = {
        f"N{i:02d}": dict(issuer_id=str(i), ticker=f"N{i:02d}", raw_close="100",
                          signals=dict(momentum=1, recent=0, volatility=1, score=i)) for i in range(25)
    }
    return data


def test_historical_formation_preserves_cash_dust_and_recovers_once(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        data = formation()
        first = v3_cycle.project(db, encode(data))
        mark(db, first)
        v3_history.stage(db, first["request_id"], OPEN, ())
        digest = first["plan_digest"]
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        names = [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        assert len(names) == 20
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,97)", [(n,) for n in names[:-1]])
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)["reason"] == "V3_PRICE_MISSING"
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        db.execute("INSERT INTO stocker_sim.quotes VALUES (%s,97)", (names[-1],))
        crash_morning(disposable_database, OPEN, "buy_by_notional", v3_digest=digest)
        submit = Mock(wraps=execution.buy_by_notional)
        monkeypatch.setattr(execution, "buy_by_notional", submit)
        result = execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest)
        assert result["status"] == "reconciled"
        qty = D("25.773195876")
        cost = qty * 97
        assert cost < 2500 < cost + D("0.000000097")
        for order in result["orders"]:
            assert order["budget"] == "2500" and D(order["filled_notional"]) == cost
            assert D(order["filled_shares"]) == qty
        db.execute("UPDATE stocker_sim.quotes SET price = 100")
        assert execution.run_simulated_open(disposable_database, OPEN, v3_digest=digest) == result
        assert submit.call_count == 19
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (50000 - cost * 20,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)


def test_historical_admission_caps_each_remaining_budget_and_never_resizes_on_retry(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        data = formation()
        first = v3_cycle.project(db, encode(data))
        mark(db, first)
        v3_history.stage(db, first["request_id"], OPEN, ())
        names = [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(n,) for n in names])
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (47500.009)")

        def morning():
            return execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"])

        assert morning()["reason"] == "INSUFFICIENT_CASH"
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (0,)
        db.execute("UPDATE stocker_sim.cash SET balance = 48803.829")
        result = morning()
        assert result["status"] == "reconciled" and len(result["orders"]) == 20
        order = result["orders"][-1]
        assert (order["security_id"], order["intended"], order["budget"]) == (names[-1], "2500", "1303.82")
        assert order["filled_notional"] == "1303.82" and order["filled_shares"] == "13.0382"
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (D(".009"),)
        db.execute("UPDATE stocker_sim.cash SET balance = 1200")
        assert morning() == result
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (1200,)


def test_historical_sale_proceeds_fund_only_the_original_choice():
    orders = [{"security_id": "A", "shares": "2.5"}, {"security_id": "B", "notional": "100"}]
    _, buy = v3_batch._historical(orders, {"A": D("23"), "B": D("50")}, cash=D("1.455"))
    assert (buy["security_id"], buy["intended"], buy["budget"], buy["notional"]) == ("B", "100", "58.95", "58.95")


def test_merged_slots_require_account_quantities_and_recover_one_partial_exit(disposable_database):
    from datetime import date

    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        data = formation()
        first = v3_cycle.project(db, encode(data))
        mark(db, first)
        v3_history.stage(db, first["request_id"], OPEN, ())
        entries = first["plan"]["shadow_book"]["entries"]
        names = [e["security_id"] for e in entries]
        original, converted = names[:2]
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,80)", [(n,) for n in names])
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        assert execution.run_simulated_open(dsn, OPEN, v3_digest=first["plan_digest"])["status"] == "reconciled"

        def advance(prior, **changes):
            day = date.fromisoformat(prior["plan"]["target_session"])
            market = dict(session=day.isoformat(), securities=data["market"]["securities"],
                          signals={sid: "100" for sid in names}, quotes=quotes)
            return v3_cycle.project(db, encode(dict(
                source="historical", prior_request_id=prior["request_id"], prior_digest=prior["plan_digest"],
                market=market | changes, signals=signals(day))))

        quotes = {sid: dict(raw_open="100", signal_open="100") for sid in names}
        second = advance(first, signals={s: "200" if s == original else "100" for s in names})
        assert execution.run_simulated_open(dsn, date(2026, 7, 22), v3_digest=second["plan_digest"])["status"] == "no_trade"
        third = advance(second, events=[dict(kind="conversion", security_id=converted, delivered=original,
                                            issuer_id=entries[0]["issuer_id"], ratio="1", source_scale="1",
                                            rounding="half_up")])
        # Account started with 31.25 shares per name. The modeled book used a different open.
        db.execute("UPDATE stocker_sim.positions SET shares = 0 WHERE security_id = %s", (converted,))
        db.execute("UPDATE stocker_sim.positions SET shares = 62.25 WHERE security_id = %s", (original,))
        day = date(2026, 7, 23)
        key, digest = third["request_id"], third["plan_digest"]

        v3_history.stage(db, key, day, ())

        def run():
            return execution.run_simulated_open(dsn, day, v3_digest=digest)

        assert run()["reason"] == "V3_MIXED_LOTS"
        db.execute("INSERT INTO stocker_sim.opening_lots VALUES (%s,%s,0,31.25),(%s,%s,1,30)",
                   (key, original, key, original))
        assert run()["reason"] == "V3_MIXED_LOTS"
        db.execute("UPDATE stocker_sim.opening_lots SET shares = 31 WHERE slot = 1")
        db.execute("UPDATE stocker_sim.opening_lots SET slot = 4 WHERE slot = 1")
        assert run()["reason"] == "V3_MIXED_LOTS"
        db.execute("UPDATE stocker_sim.opening_lots SET slot = 1 WHERE slot = 4")
        assert db.execute(f"SELECT count(*) FROM {execution.INTENTS} WHERE plan_request_id=%s", (key,)).fetchone() == (0,)
        crash_morning(dsn, day, "sell_to_position", v3_digest=digest)
        db.execute("DELETE FROM stocker_sim.opening_lots")
        result = run()
        sale, = result["orders"]
        assert (sale["filled_shares"], sale["remaining_shares"]) == ("31.25", "31")
        assert run() == result and db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (2500,)
        fourth = advance(third)
        assert [h["slot"] for h in fourth["plan"]["shadow_book"]["holdings"] if h["security_id"] == original] == [1]


def test_formation_uses_only_the_matching_prior_account_mark(disposable_database):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        first = v3_cycle.project(db, encode(formation()))
        v3_history.stage(db, first["request_id"], OPEN, ())
        names = [e["security_id"] for e in first["plan"]["shadow_book"]["entries"]]
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(n,) for n in names])
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (150000)")

        def run():
            return execution.run_simulated_open(dsn, OPEN, v3_digest=first["plan_digest"])

        for key, session in [("b" * 64, CLOSE), (first["request_id"], OPEN)]:
            with db.transaction(force_rollback=True):
                db.execute("INSERT INTO stocker_sim.closing_equity VALUES (%s,%s,125000)", (key, session))
                assert run()["reason"] == "V3_MARK_MISSING"
                assert not db.execute("SELECT 1 FROM stocker_sim.fills").fetchone()
        mark(db, first, "125000.19")
        receipt = run()
        assert len(receipt["orders"]) == 20
        assert all(o["filled_notional"] == o["intended"] == "6250" for o in receipt["orders"])
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (25000,)
        db.execute("DELETE FROM stocker_sim.closing_equity")
        assert run() == receipt
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
