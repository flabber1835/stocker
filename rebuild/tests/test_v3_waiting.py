"""Delayed payment changes simulator funding only."""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import execution, rc1_waiting, v3_actions, v3_cycle, v3_history
from stocker_batch.planning import PlanningRefused
from test_v3_history import formation, initialize, mark
from v3_cycle_case import encode, signals


def test_late_credit_waits_for_next_open_and_original_choice(disposable_database, monkeypatch):
    dsn = disposable_database
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        data = formation()
        securities = data["market"]["securities"]
        first = v3_cycle.project(db, encode(data))
        notice = v3_actions.TerminalNotice(security_id=first["plan"]["shadow_book"]["entries"][0]["security_id"])
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(n,) for n in securities])

        def morning(prior, events=()):
            day = date.fromisoformat(prior["plan"]["target_session"])
            mark(db, prior)
            v3_history.stage(db, prior["request_id"], day, events)
            return execution.run_simulated_open(dsn, day, v3_digest=prior["plan_digest"])

        def advance(prior, events=()):
            day = date.fromisoformat(prior["plan"]["target_session"])
            market = dict(session=day.isoformat(), securities=securities,
                          signals={s: "100" for s in securities}, events=[e.model_dump(mode="json") for e in events],
                          quotes={s: dict(raw_open="100", signal_open="100") for s in securities})
            return v3_cycle.project(db, encode(dict(
                source="historical", prior_request_id=prior["request_id"], prior_digest=prior["plan_digest"],
                market=market, signals=signals(day))))

        assert len(morning(first, (notice,))["orders"]) == 19
        second = advance(first, (notice,))
        entry, = second["plan"]["shadow_book"]["entries"]
        db.execute("UPDATE stocker_sim.cash SET balance=.003")
        wait = morning(second)
        assert wait["status"] == "no_trade" and wait["orders"] == []
        deferred, = wait["deferred"]
        assert deferred["security_id"] == entry["security_id"] and deferred["slot"] == entry["slot"]
        db.execute("UPDATE stocker_sim.cash SET balance=850")
        retry = execution.run_simulated_open(dsn, date(2026, 7, 22), v3_digest=second["plan_digest"])
        assert retry == wait
        with db.transaction(force_rollback=True):
            db.execute(f"UPDATE {execution.PREFLIGHT} SET result=result-'deferred' WHERE plan_request_id=%s",
                       (second["request_id"],))
            with pytest.raises(PlanningRefused):
                advance(second)
        third = advance(second)
        assert third["plan"]["deferred"] == [deferred]
        fill, = morning(third)["orders"]
        assert fill["security_id"] == entry["security_id"]
        assert fill["filled_notional"] == "850" and fill["intended"] == deferred["notional"]
        fourth = advance(third)
        assert "deferred" not in fourth["plan"]
        for prior, current in ((second, third), (third, fourth)):
            day = date.fromisoformat(current["plan"]["close_session"])
            key, digest = prior["request_id"], prior["plan_digest"]
            plan = v3_cycle.approved(db, day, key, digest)
            rc1_waiting.transition(db, day, key, digest, plan, current["plan"])
            with db.transaction(force_rollback=True):
                db.execute(f"UPDATE {execution.PREFLIGHT} SET result=result-'digest' WHERE plan_request_id=%s", (key,))
                with pytest.raises(PlanningRefused):
                    rc1_waiting.transition(db, day, key, digest, plan, current["plan"])
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)

        # A staged opening must block an earlier close even if its balances still agree.
        integrity = Mock(return_value=Decimal("50000"))
        monkeypatch.setattr(rc1_waiting.rc1_integrity, "verify_current", integrity)
        owner = UUID(int=20)
        latest = date.fromisoformat(fourth["plan"]["close_session"])
        rc1_waiting.verify(db, owner, latest, fourth["request_id"])
        with pytest.raises(PlanningRefused):
            rc1_waiting.verify(db, owner, date.fromisoformat(third["plan"]["close_session"]), third["request_id"])
        integrity.assert_called_once_with(db, owner, publication=(fourth["request_id"], latest))


def test_deferred_choice_cannot_create_a_duplicate_or_orphan_exit():
    from stocker_batch.wealth_v3 import Book
    lot = dict(slot=0, security_id="A", issuer_id="one", shares=2, entry_signal=100, exit_reason="stop")
    book = Book(session=date(2026, 7, 21), cash=0, initialized=True, formation_started=True, holdings=[lot])
    pending = dict(slot=0, security_id="A", notional="40")
    remaining, retry = v3_history.waiting(book, [pending], {})
    assert not remaining.holdings and not retry
    for bad in (dict(slot=1), dict(security_id="B")):
        with pytest.raises(PlanningRefused):
            v3_history.waiting(book, [pending | bad], {})
    with pytest.raises(PlanningRefused):
        v3_history.waiting(book, [pending], {"A": 1})
    assert v3_history.terminals(book, (v3_actions.TerminalNotice(security_id="A"),), [pending]) == ["A"]
