import sys
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import paper_orders
from stocker_batch.__main__ import main


def initialize(monkeypatch, dsn, mode):
    monkeypatch.setenv("STOCKER_PAPER_DSN" if mode == "init-paper-db" else "STOCKER_PLANNING_DSN", dsn)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", mode])
    return main()


@pytest.mark.parametrize("schema", ["empty", "simulator", "mixed", "paper"])
def test_only_dedicated_journal_reaches_handler(disposable_database, monkeypatch, schema):
    dsn = disposable_database
    if schema != "empty":
        assert initialize(monkeypatch, dsn, "init-db" if schema == "simulator" else "init-paper-db") == 0
    if schema == "mixed":
        with psycopg.connect(dsn) as db:
            db.execute("CREATE SCHEMA stocker_sim")
    monkeypatch.setattr(paper_orders, "client_from_environment", Mock(return_value=object()))
    callback = Mock(return_value={"status": "entered"})
    result = paper_orders.run_paper_session(dsn, callback)
    if schema == "paper":
        callback.assert_called_once()
        assert result["status"] == "entered"
    else:
        callback.assert_not_called()
        assert result["status"] == "blocked"


@pytest.mark.parametrize("mode, other", [("init-db", "init-paper-db"), ("init-paper-db", "init-db")])
def test_never_convert_a_journal(monkeypatch, disposable_database, mode, other):
    assert initialize(monkeypatch, disposable_database, mode) == 0
    assert initialize(monkeypatch, disposable_database, other) == 1
    assert initialize(monkeypatch, disposable_database, mode) == 0
