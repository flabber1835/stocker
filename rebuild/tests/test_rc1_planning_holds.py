"""Use two independent databases even when the approved digest has not changed."""

from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import disputes, execution, paper_open, postgres, rc1_approval, rc1_paper_check as check
from stocker_batch import rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, evidence, journal, preview
from test_rc1_supervised import setup


@pytest.fixture
def source_dsn(disposable_databases):
    return disposable_databases()


@pytest.fixture
def source(source_dsn):
    with psycopg.connect(source_dsn, autocommit=True) as db:
        postgres.initialize(db)
        execution.initialize(db)
        yield db


def hold(db):
    with db.transaction():
        disputes.record(db, OPEN, "a" * 64, "b" * 64, {})


def test_disputed_preview_cannot_be_read(source, source_dsn):
    hold(source)
    with pytest.raises(PaperReadBlocked, match="PLAN_DISPUTED"):
        check._read(source_dsn, CLOSE, evidence())


def test_hold_after_review_prevents_commit(source, source_dsn, journal, monkeypatch):
    account = evidence()
    saved = preview(account)

    def reviewed(*args):
        hold(source)
        return saved

    monkeypatch.setattr(check, "review", reviewed)
    with pytest.raises(PaperReadBlocked, match="PLAN_DISPUTED"):
        rc1_approval.approve(journal, Mock(account_id=account.account), source_dsn, CLOSE,
                             account, saved["request_id"])
    assert not journal.execute(f"SELECT 1 FROM {postgres.TABLE}").fetchone()


def test_new_dispute_between_legs_blocks_purchase(source, source_dsn, journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    previous = paper_open.planned_order_key

    def key(*args):
        if len(client.accepted) == 1:
            hold(source)
        return previous(*args)

    monkeypatch.setattr(paper_open, "planned_order_key", key)
    with pytest.raises(PaperReadBlocked, match="PLAN_DISPUTED"):
        rc1_supervised.run(journal, client, "open", OPEN, digest, source_dsn)
    assert len(client.accepted) == 1
    assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (1,)


def test_guard_spans_claim_and_lookup_survives_hold(source, source_dsn, journal, monkeypatch):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    original = paper_open.execute_exit

    def submit(*args, **kwargs):
        with source.transaction():
            assert not source.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", disputes.REVIEW_LOCK).fetchone()[0]
        return original(*args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(paper_open, "execute_exit", submit)
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, source_dsn)
    hold(source)
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    assert len(client.accepted) == 1
