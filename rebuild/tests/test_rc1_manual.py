from datetime import datetime, timezone
import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import execution, paper_coordination, paper_morning, paper_orders, postgres
from stocker_batch import rc1_manual as manual, rc1_paper_check as check, v3_broker
from test_rc1_approval import CLOSE, OPEN, evidence, planning_source, preview
from test_rc1_handoff import Broker


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setenv("STOCKER_PAPER_DSN", "paper")
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", "paper")
    monkeypatch.setenv("STOCKER_PLANNING_DSN", "planning")
    # Simulate the terminal locally without patching pytest's capture streams.
    streams = Mock()
    for stream in (streams.stdin, streams.stdout, streams.stderr):
        stream.isatty.return_value = True
    monkeypatch.setattr(manual, "sys", streams)
    monkeypatch.setattr("builtins.input", lambda prompt: "OPEN " + "a" * 64)


@pytest.mark.parametrize("fault", ["stdin", "stdout", "stderr", "action", "short", "coordinator",
                                    "shared", "missing", "file", "identity", "duplicate"])
def test_refusals_precede_account_access(terminal, monkeypatch, tmp_path, fault):
    connect = Mock(side_effect=AssertionError)
    monkeypatch.setattr(paper_orders, "run_paper_session", connect)
    if fault in {"stdin", "stdout", "stderr"}:
        monkeypatch.setattr(getattr(manual.sys, fault), "isatty", lambda: False)
    if fault in {"short", "action"}:
        monkeypatch.setattr("builtins.input", lambda _: "OPEN ab" if fault == "short" else "VERIFY " + "a" * 64)
    if fault == "coordinator":
        monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", "unrelated")
    if fault in {"shared", "missing"}:
        monkeypatch.setenv("STOCKER_PLANNING_DSN", "paper" if fault == "shared" else "")
    action, path = "open", None
    if fault in {"identity", "duplicate", "file"}:
        path = tmp_path / "review.json"
        path.write_text('{"account":null}' if fault == "identity" else '{"cash":"1","cash":"2"}')
        if fault != "file":
            action = "approve"
            monkeypatch.setattr("builtins.input", lambda _: "APPROVE " + "a" * 64)
    assert manual.run(action, OPEN, path)["status"] == "blocked"
    connect.assert_not_called()


def test_transport_failure_and_outputs_are_private(terminal, monkeypatch):
    run = Mock(side_effect=RuntimeError("private payload"))
    monkeypatch.setattr(paper_orders, "run_paper_session", run)
    assert manual.run("open", OPEN) == dict(status="unknown", reason="RC1_REVIEW_REQUIRED")
    run.assert_called_once()
    assert manual._report(dict(status="unknown", reason="raw data", orders=["private"],
                               approval_id="hidden", cash="900")) == {"status": "unknown"}


def test_end_to_end_operator_steps(terminal, disposable_database, monkeypatch, tmp_path, capsys, disposable_databases):
    planning_source(disposable_databases, monkeypatch)
    for name in ("STOCKER_PAPER_DSN", "STOCKER_PAPER_COORDINATOR_DSN"):
        monkeypatch.setenv(name, disposable_database)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)
    account = evidence()
    saved = preview(account)
    digest = saved["request_id"]
    path = tmp_path / "review.json"
    path.write_text(account.model_dump_json(exclude={"account"}))
    broker = Broker(OPEN, account.assets, price=100, interrupt=1)
    broker.account_id, broker.cash = account.account, account.cash
    original = broker.account

    def equity(*args):
        if args == (check.Equity,):
            return check.Equity(id=broker.account_id, currency="USD", last_equity="200", cash=str(broker.cash),
                                trading_blocked=False, account_blocked=False)
        return original(*args)

    monkeypatch.setattr(broker, "account", equity)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: broker)
    monkeypatch.setattr(check, "_read", lambda *a: saved)
    monkeypatch.setattr(v3_broker, "observe", lambda *a: broker.snapshot())
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime(2026, 12, 9, 14, 31, tzinfo=timezone.utc))

    def invoke(action, *, expected=0, selection=digest):
        monkeypatch.setattr("builtins.input", lambda _: action.upper() + " " + selection)
        args = [action, str(CLOSE), str(path)] if action == "approve" else [action, str(OPEN)]
        assert manual.main(args) == expected
        output = capsys.readouterr().out
        assert str(account.account) not in output and digest not in output and "approval_id" not in output
        return json.loads(output)

    assert invoke("open", expected=1)["reason"] == "PAPER_APPROVAL_NOT_FOUND"
    assert invoke("approve") == {"status": "approved"}
    assert invoke("open", expected=1, selection="0" * 64)["reason"] == "RC1_PREVIEW_DIGEST_MISMATCH"
    broker.account_id = UUID(int=5)
    assert invoke("open", expected=1)["status"] == "blocked"
    assert not broker.accepted
    broker.account_id = account.account
    with pytest.raises(SystemExit, match="74"):
        invoke("open")
    assert invoke("recover") == {"status": "reconciled"}
    assert invoke("verify") == {"status": "verified", "filled": 1}
    assert len(broker.accepted) == 1 and broker.lookups == list(broker.accepted)
