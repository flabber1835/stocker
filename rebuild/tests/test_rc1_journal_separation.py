"""No mixed PAPER writes, including first use and rejected inputs."""

from datetime import date
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import disputes, execution, paper_coordination as coord, paper_open, paper_orders, postgres
from stocker_batch.__main__ import main
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_alpaca_paper import save_held_plan
from test_rc1_approval import OPEN, evidence, journal, prepare


def counts(db):
    tables = (postgres.TABLE, postgres.REJECTED_CAPTURES, disputes.DISPUTES, coord.APPROVALS, coord.CLAIMS,
              execution.PAPER_ACCOUNT, execution.INTENTS, execution.PREFLIGHT)
    return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables)


def command(monkeypatch, dsn, *args):
    with monkeypatch.context() as env:
        for name in ("STOCKER_PAPER_DSN", "STOCKER_PAPER_COORDINATOR_DSN", "STOCKER_PLANNING_DSN"):
            env.setenv(name, dsn)
        env.setattr(sys, "argv", ["stocker_batch", *args])
        return main()


@pytest.mark.parametrize("mode", ["reserved", "supervised", "legacy"])
def test_generic_commands_cannot_write_to_rc1(
        journal, disposable_database, disposable_databases, tmp_path, monkeypatch, capsys, mode):
    dedicated = disposable_database
    if mode == "reserved":
        assert command(monkeypatch, dedicated, "init-paper-db", "--rc1") == 0
        assert counts(journal) == (0,) * 8
    else:
        assert prepare(monkeypatch, journal)["status"] == "approved"
        if mode == "legacy":
            journal.execute(f"COMMENT ON TABLE {coord.APPROVALS} IS NULL")
    before = counts(journal)
    generic = disposable_databases()
    assert command(monkeypatch, generic, "init-paper-db") == 0
    saved = save_held_plan(generic, tmp_path, monkeypatch, capsys)
    day = date.fromisoformat(saved["plan"]["target_session"])
    client = Mock(account_id=evidence().account)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    result = paper_open.run_paper_approve(generic, dedicated, day, saved["request_id"])
    assert result["reason"] == "RC1_DEDICATED_JOURNAL"
    with psycopg.connect(generic, autocommit=True) as local:
        with local.transaction():
            disputes.record(local, OPEN, "original", "conflict", {})
        assert not disputes.forward_pending(local, dedicated)
    assert counts(journal) == before
    client.request.assert_not_called()

    missing = str(tmp_path / "absent")
    malformed = tmp_path / "invalid"
    malformed.write_bytes(b"{")
    valid = str(Path(__file__).with_name("fixtures") / "held-session.json")
    for args in (("plan-close", missing), ("plan-close", valid),
                 ("plan-alpaca-close", str(OPEN), missing, "--paper"),
                 ("plan-alpaca-close", str(OPEN), "--paper", "--ranking", missing),
                 ("plan-alpaca-close", str(OPEN), str(malformed), "--paper")):
        assert command(monkeypatch, dedicated, *args) == 1
        assert json.loads(capsys.readouterr().out)["reason"] == "RC1_DEDICATED_JOURNAL"
        assert counts(journal) == before
    assert prepare(monkeypatch, journal)["status"] == "approved"


@pytest.mark.parametrize("separate", [True, False])
def test_fresh_generic_pair_can_approve_but_cannot_be_reserved(
        disposable_databases, tmp_path, monkeypatch, capsys, separate):
    local = disposable_databases()
    shared = disposable_databases() if separate else local
    for dsn in {local, shared}:
        assert command(monkeypatch, dsn, "init-paper-db") == 0
    saved = save_held_plan(local, tmp_path, monkeypatch, capsys)
    day = date.fromisoformat(saved["plan"]["target_session"])
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: Mock(account_id=evidence().account))
    result = paper_open.run_paper_approve(local, shared, day, saved["request_id"])
    assert result["status"] == "approved"
    assert paper_open.run_paper_open(local, disposable_databases(), day, result["plan_approval_id"])[
        "reason"] == "PAPER_COORDINATOR_UNAVAILABLE"
    with monkeypatch.context() as outage:
        # Journal read succeeds, then coordinator purpose lookup fails before dispatch.
        outage.setattr(coord, "dedicated", Mock(side_effect=[False, psycopg.OperationalError()]))
        dispatch = Mock(side_effect=AssertionError("unexpected dispatch"))
        outage.setattr(paper_open, "execute_approved", dispatch)
        assert paper_open.run_paper_open(local, shared, day, result["plan_approval_id"])[
            "reason"] == "PAPER_COORDINATOR_UNAVAILABLE"
        dispatch.assert_not_called()
    assert command(monkeypatch, shared, "init-paper-db", "--rc1") == 1
    assert paper_open.run_paper_approve(local, shared, day, saved["request_id"]) == result


def test_bound_generic_and_orphan_approvals_block_new_supervision(journal, monkeypatch):
    account = evidence().account
    journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (account,))
    with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_ALREADY_IN_USE"):
        prepare(monkeypatch, journal)
    journal.execute(f"DELETE FROM {execution.PAPER_ACCOUNT}")
    prepare(monkeypatch, journal)
    coord.approve(journal, {"request_id": "other"}, account, date(2026, 12, 10))
    before = counts(journal)
    with pytest.raises(PaperReadBlocked, match="RC1_APPROVAL_MISMATCH"):
        prepare(monkeypatch, journal)
    assert counts(journal) == before


def test_reservation_does_not_overwrite_unrelated_comment(journal, disposable_database, monkeypatch):
    journal.execute(f"COMMENT ON TABLE {coord.APPROVALS} IS 'operator note'")
    assert command(monkeypatch, disposable_database, "init-paper-db", "--rc1") == 1
    assert journal.execute("SELECT obj_description(%s::regclass, 'pg_class')",
                           (coord.APPROVALS,)).fetchone() == ("operator note",)
    assert counts(journal) == (0,) * 8
