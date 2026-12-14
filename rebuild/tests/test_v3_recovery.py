"""One isolated close, crashed opening, recovery and the next V3 close."""

from decimal import Decimal
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import disputes, execution, postgres, sentinel_checkpoints as journal
from stocker_batch import sentinel_replay, v3_cycle, wealth_v3
from stocker_batch.planning import PlanningRefused
from cli_helpers import crash_morning
from v3_cycle_case import OPEN, encode, fund, seed, signals


def following(result):
    return dict(
        source="synthetic", prior_request_id=result["request_id"], prior_digest=result["plan_digest"],
        signals=signals(OPEN),
        market=dict(session=OPEN.isoformat(), signals={"SNEX": "102", "NEW": "110"},
                    quotes={"NEW": dict(raw_open="100", signal_open="100")},
                    securities={"SNEX": dict(issuer_id="S", ticker="SNEX", raw_close="70"),
                                "NEW": dict(issuer_id="N", ticker="NEW", raw_close="110")}),
    )


def test_crashed_buy_reconciles_once_then_advances_shadow_at_modeled_price(disposable_database, monkeypatch):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        raw = encode(seed(db))
        first = v3_cycle.project(db, raw)
        fund(db)
        digest = first["plan_digest"]
        next_raw = encode(following(first))
        with monkeypatch.context() as guard:
            guard.setattr(wealth_v3, "advance", Mock(side_effect=AssertionError("premature advance")))
            for missing in (True, False):
                if not missing:
                    crash_morning(dsn, OPEN, "buy_by_notional", v3_digest=digest)
                    assert db.execute(f"SELECT result->>'status' FROM {execution.INTENTS}").fetchone() == ("unknown",)
                    assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (77,)
                with pytest.raises(PlanningRefused, match="Reconcile"):
                    v3_cycle.project(db, next_raw)
                assert v3_cycle.project(db, raw) == first
                assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (2,)

    monkeypatch.setattr(execution, "buy_by_notional", Mock(side_effect=AssertionError("duplicate submission")))
    lookup = Mock(wraps=execution.find_outcome)
    monkeypatch.setattr(execution, "find_outcome", lookup)
    result = execution.run_simulated_open(dsn, OPEN, v3_digest=digest)
    assert result["status"] == "reconciled" and result["filled_shares"] == "0.34375"
    assert execution.run_simulated_open(dsn, OPEN, v3_digest=digest) == result
    assert lookup.call_count == 1 and lookup.call_args.args[1] == "sim-" + first["request_id"]

    with psycopg.connect(dsn, autocommit=True) as db:
        second = v3_cycle.project(db, next_raw)
        plan = second["plan"]
        assert plan["target_session"] == "2026-07-22"
        book = wealth_v3.Book.model_validate(plan["shadow_book"])
        kept, bought = book.holdings
        assert (kept.shares, kept.age, kept.peak) == (Decimal("11.25"), 5, 105)
        assert (bought.security_id, bought.shares, bought.entry_signal) == ("NEW", Decimal(".499500499"), 100)
        assert not book.claims and book.cash == Decimal("212.5") - bought.shares * Decimal("100.10")
        assert Decimal(plan["shadow_nav"]) == book.cash + kept.shares * 70 + bought.shares * 110
        assert plan["shadow_peak_nav"] == "1250" and plan["target_core_exposure"] == "0.55"
        assert db.execute(f"SELECT previous_id FROM {journal.TABLE} WHERE session = %s", (OPEN,)).fetchone() == (
            first["plan"]["sentinel_checkpoint_id"],)
        for module, name in [(wealth_v3, "advance"), (sentinel_replay, "advance_verified"),
                             (execution, "require_reconciled_buy")]:
            monkeypatch.setattr(module, name, Mock(side_effect=AssertionError("repeated work")))
        assert v3_cycle.project(db, next_raw) == second
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (1,)
        assert db.execute("SELECT balance FROM stocker_sim.cash").fetchone() == (77,)


def test_wrong_prior_or_buy_evidence_cannot_advance(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        first = v3_cycle.project(db, encode(seed(db)))
        fund(db)
        data = following(first)
        execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"])
        monkeypatch.setattr(wealth_v3, "advance", Mock(side_effect=AssertionError("unverified opening")))
        for bad in ({"prior_request_id": "0" * 64}, {"prior_digest": "0" * 64},
                    {"prior": first["plan"]["shadow_book"]}):
            with pytest.raises(ValueError):
                v3_cycle.project(db, encode(data | bad))
        with db.transaction(force_rollback=True):
            disputes.record(db, OPEN, first["request_id"], "0" * 64, {})
            with pytest.raises(PlanningRefused, match="Reconcile"):
                v3_cycle.project(db, encode(data))
        for sql in (
            f"UPDATE {execution.INTENTS} SET result = result - 'filled_notional'",
            f"UPDATE {execution.INTENTS} SET result = result - 'target_session'",
            f"UPDATE {execution.INTENTS} SET notional = 27.49",
            f"UPDATE {execution.INTENTS} SET kind = 'paper_entry'",
            "UPDATE stocker_sim.fills SET shares = 0.1",
            "UPDATE stocker_sim.fills SET price = 81",
            "UPDATE stocker_sim.positions SET shares = 1 WHERE security_id = 'NEW'",
            "DELETE FROM stocker_sim.fills",
            "INSERT INTO stocker_sim.rejections (client_order_id, security_id, notional) "
            "SELECT client_order_id, security_id, notional FROM stocker_sim.fills",
        ):
            with db.transaction(force_rollback=True):
                db.execute(sql)
                with pytest.raises(PlanningRefused, match="Reconcile"):
                    v3_cycle.project(db, encode(data))
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (2,)
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (1,)


def test_conflicting_followup_cannot_replay_the_same_session(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        first = v3_cycle.project(db, encode(seed(db)))
        fund(db)
        execution.run_simulated_open(disposable_database, OPEN, v3_digest=first["plan_digest"])
        data = following(first)
        original = v3_cycle.project(db, encode(data))
        data["market"]["signals"]["SNEX"] = "103"
        monkeypatch.setattr(wealth_v3, "advance", Mock(side_effect=AssertionError("repeated close")))
        assert v3_cycle.project(db, encode(data))["reason"] == "SESSION_ALREADY_PLANNED"
        assert v3_cycle.project(db, encode(following(first))) == original


def test_different_broker_fills_leave_identical_books_and_checkpoints(disposable_databases):
    projections = []
    for price, expected_shares in [(80, "0.34375"), (110, "0.25")]:
        dsn = disposable_databases()
        with psycopg.connect(dsn, autocommit=True) as db:
            first = v3_cycle.project(db, encode(seed(db)))
            fund(db)
            db.execute("UPDATE stocker_sim.quotes SET price = %s WHERE security_id = 'NEW'", (price,))
            receipt = execution.run_simulated_open(dsn, OPEN, v3_digest=first["plan_digest"])
            assert receipt["filled_shares"] == expected_shares
            projections.append(v3_cycle.project(db, encode(following(first))))
    assert projections[0] == projections[1]
