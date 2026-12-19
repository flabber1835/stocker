"""Only the new private file may change during preparation."""

import json
import stat
from uuid import uuid4

import psycopg

from stocker_batch import execution, paper_coordination, paper_orders, postgres
from stocker_batch import rc1_migration_input as prepare
from test_rc1_migration_preview import DAY, OPEN, database, environment, inputs, warm


def test_prepare_private_observation(database, disposable_database, disposable_databases,
                                     environment, tmp_path, monkeypatch, capsys):
    planning, journal = disposable_database, disposable_databases()
    with psycopg.connect(journal, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)
    client, _, _, _, proof = warm(database, environment, monkeypatch)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: client)
    monkeypatch.setattr(inputs.check, "_client", lambda: client)
    monkeypatch.setenv("STOCKER_PAPER_DSN", journal)
    monkeypatch.setenv("STOCKER_PLANNING_DSN", planning)
    monkeypatch.delenv("STOCKER_PAPER_COORDINATOR_DSN", raising=False)
    tmp_path.chmod(0o700)
    statement, output = tmp_path / "closing.json", tmp_path / "opening.json"
    blocked = dict(status="blocked", reason="RC1_MIGRATION_INPUT_UNAVAILABLE")
    assert prepare.run(statement, output) == blocked
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", journal)
    assert prepare.run(statement, output) == blocked
    statement.write_text(proof.model_dump_json())
    statement.chmod(0o644)
    assert prepare.run(statement, output) == blocked
    statement.chmod(0o600)
    tmp_path.chmod(0o755)
    assert prepare.run(statement, output) == blocked
    tmp_path.chmod(0o700)
    statement.write_text(proof.model_copy(update={"paper": uuid4()}).model_dump_json())
    assert prepare.main([str(statement), str(output)]) == 1
    assert json.loads(capsys.readouterr().out) == blocked
    assert not client.request.called and not output.exists()
    statement.write_text(proof.model_dump_json())
    with psycopg.connect(journal) as db:
        db.execute("SELECT pg_advisory_lock(%s, %s)", paper_orders.ACCOUNT_LOCK)
        assert prepare.run(statement, output) == blocked
    assert not client.request.called and not output.exists()

    assert prepare.main([str(statement), str(output)]) == 0
    raw = output.read_bytes()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600 and output.stat().st_nlink == 1
    fields = json.loads(raw)
    assert "account" not in fields and inputs.check.read_account(fields, client).migration == proof
    report = inputs.check.run(planning, DAY, output, observe=True)
    assert report["status"] == "preview" and len(report["legs"]) == 22
    assert json.loads(capsys.readouterr().out) == dict(
        status="prepared", mode="rehearsal", opening=str(OPEN), preview_digest=report["preview_digest"])
    assert prepare.run(statement, output) == blocked and output.read_bytes() == raw
    assert statement.read_text() == proof.model_dump_json()
    assert all(not c.kwargs and len(c.args) == 1 for c in client.request.call_args_list)
    with psycopg.connect(journal) as db:
        for table in (execution.INTENTS, execution.PREFLIGHT, execution.PAPER_ACCOUNT,
                      paper_coordination.APPROVALS, paper_coordination.CLAIMS, postgres.TABLE):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        db.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (uuid4(),))
    client.request.reset_mock()
    other = tmp_path / "second.json"
    assert prepare.run(statement, other) == blocked
    assert not client.request.called and not other.exists()
