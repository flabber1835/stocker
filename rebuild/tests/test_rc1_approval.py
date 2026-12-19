from datetime import date
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import disputes, execution, paper_coordination as coord, paper_open, postgres
from stocker_batch import rc1_approval as approval, rc1_paper_check, rc1_preview, rc1_targets
from stocker_batch.alpaca_paper import PaperReadBlocked


CLOSE = date(2026, 12, 8)
OPEN = date(2026, 12, 9)


def planning_source(disposable_databases, monkeypatch):
    dsn = disposable_databases()
    with psycopg.connect(dsn, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
    connect = rc1_paper_check._planning_connection
    monkeypatch.setattr(rc1_paper_check, "_planning_connection",
                        lambda value: connect(dsn if value == "planning" else value))


@pytest.fixture
def journal(disposable_database, disposable_databases, monkeypatch):
    planning_source(disposable_databases, monkeypatch)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        coord.initialize(db)
        yield db


def historical_baseline(monkeypatch, expected):
    """Represent a specific pre-migration starting inventory in legacy receipt fixtures only."""
    original = approval.require_first_inventory
    pinned = expected.model_dump(mode="json")

    def check(actual):
        if actual.model_dump(mode="json") != pinned:
            original(actual)

    monkeypatch.setattr(approval, "require_first_inventory", check)


def evidence():
    return rc1_targets.Account(account=UUID(int=9), session=str(OPEN), prior_equity="200", cash="200",
                               assets={"BIL": UUID(int=1)}, balances={}, quotes={})


def preview(account, amount="100"):
    proposal = dict(session=str(OPEN), account=account.model_dump(mode="json"), exposure="0",
                    request_id="a" * 64, plan_digest="b" * 64,
                    legs=[dict(symbol="BIL", starting_shares="0", asset_id=str(account.assets["BIL"]),
                               notional=amount)])
    return rc1_preview._compile(proposal, bind_account=False).saved


def prepare(monkeypatch, db, *, amount="100"):
    account = evidence()
    client = Mock(account_id=account.account)
    saved = preview(account, amount)
    monkeypatch.setattr(rc1_paper_check, "_read", Mock(return_value=saved))
    monkeypatch.setattr(rc1_paper_check, "_observe", Mock())
    result = approval.approve(db, client, "planning", CLOSE, account, saved["request_id"])
    client.request.assert_not_called()
    return result


def test_exact_retry_and_separate_identity(monkeypatch, journal):
    result = prepare(monkeypatch, journal)
    assert result["status"] == "approved" and prepare(monkeypatch, journal) == result
    account = evidence()
    selected = approval.load(journal, account.account, OPEN, result["approval_id"])
    saved = selected.saved
    assert saved["request_id"] != saved["preview_digest"] == preview(account)["request_id"]
    assert saved["reviewed_close"] == str(CLOSE) and selected.rc1
    ordinary = paper_open.load_plan(journal, Mock(account_id=account.account), OPEN, saved["request_id"])
    assert ordinary["reason"] == "INVALID_SAVED_PLAN"
    assert not journal.execute(f"SELECT FROM {execution.INTENTS}").fetchall()
    assert not journal.execute(f"SELECT FROM {coord.CLAIMS}").fetchall()
    with pytest.raises(PaperReadBlocked, match="RC1_APPROVAL_MISMATCH"):
        approval.load(journal, account.account, OPEN, "wrong")
    with pytest.raises(PaperReadBlocked, match="RC1_APPROVAL_MISMATCH"):
        approval.load(journal, UUID(int=87), OPEN, result["approval_id"])
    assert prepare(monkeypatch, journal, amount="101")["reason"] == "PAPER_APPROVAL_CONFLICT"
    assert disputes.paper_held(journal, journal, OPEN)
    with pytest.raises(PaperReadBlocked, match="PLAN_DISPUTED"):
        prepare(monkeypatch, journal)


def test_cash_start_cannot_adopt_a_dedicated_binding_alone(monkeypatch, journal):
    with journal.transaction():
        assert coord.reserve_rc1(journal)
    with journal.transaction(force_rollback=True):
        journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (evidence().account,))
        with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_ALREADY_IN_USE"):
            prepare(monkeypatch, journal)
        for table in (coord.APPROVALS, postgres.TABLE, execution.INTENTS, coord.CLAIMS):
            assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    # Reserving the dedicated journal alone does not bind it to an account.
    assert prepare(monkeypatch, journal)["status"] == "approved"


def test_atomic_rollback(monkeypatch, journal):
    monkeypatch.setattr(coord, "approve", Mock(return_value=None))
    with pytest.raises(PaperReadBlocked, match="PAPER_APPROVAL_CONFLICT"):
        prepare(monkeypatch, journal)
    for table in (coord.APPROVALS, execution.PAPER_ACCOUNT, postgres.TABLE):
        assert journal.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)


@pytest.mark.parametrize("fault", ["plan", "frozen", "missing"])
def test_cannot_repair_or_replace_corrupt_record(monkeypatch, journal, fault):
    prepare(monkeypatch, journal)
    change = {"missing": f"DELETE FROM {postgres.TABLE}",
              "plan": f"UPDATE {postgres.TABLE} SET result=result-'plan'",
              "frozen": f"UPDATE {postgres.TABLE} SET frozen_input=frozen_input-'legs'"}[fault]
    journal.execute(change)
    with pytest.raises(PaperReadBlocked, match="RC1_APPROVAL_MISMATCH"):
        prepare(monkeypatch, journal)


def test_refuse_wrong_or_ambiguous_journal(monkeypatch, journal):
    journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (UUID(int=99),))
    with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_ACCOUNT_MISMATCH"):
        prepare(monkeypatch, journal)
    journal.execute(f"DELETE FROM {execution.PAPER_ACCOUNT}")
    key = "a" * 64
    postgres.save_result(journal, key, dict(status="blocked"))
    with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_ALREADY_IN_USE"):
        prepare(monkeypatch, journal)
    journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (evidence().account,))
    journal.execute(f"""INSERT INTO {execution.INTENTS}
        (client_order_id, plan_request_id, security_id, shares, result, kind)
        VALUES ('test', %s, 'BIL', 1, '{{"status":"unknown"}}', 'paper_exit')""", (key,))
    with pytest.raises(PaperReadBlocked, match="RC1_UNRESOLVED_INTENT"):
        prepare(monkeypatch, journal)
    journal.execute(f"DROP TABLE {coord.CLAIMS}, {coord.APPROVALS}")
    with pytest.raises(PaperReadBlocked, match="PAPER_JOURNAL_NOT_INITIALIZED"):
        prepare(monkeypatch, journal)


def test_refuse_preview_drift_and_unapproved_plan(monkeypatch, journal):
    account = evidence()
    original = preview(account)
    changed = dict(original, plan={})
    with pytest.raises(rc1_preview.PlanningRefused) as blocked:
        rc1_preview.supervised(changed, CLOSE)
    assert blocked.value.reason == "RC1_PREVIEW_MISMATCH"
    journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (account.account,))
    saved = rc1_preview.supervised(original, CLOSE).saved
    postgres.save_result(journal, saved["request_id"], saved, target=OPEN, payload=saved["proposal"])
    with pytest.raises(PaperReadBlocked, match="RC1_PLAN_CONFLICT"):
        prepare(monkeypatch, journal)
    assert not journal.execute(f"SELECT FROM {coord.APPROVALS}").fetchall()
