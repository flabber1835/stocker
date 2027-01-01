"""Full replay must precede acquisition. The same disposable ledger must survive it."""
from contextlib import contextmanager

import psycopg

from aegis_ira import checkpoint, execution as ex, execution_recovery, recheck
from test_ira_quiet import case, record
from test_ira_reentry import exercise, forbidden, run, state
from test_ira_uncertain import _check, _last


@contextmanager
def _count(monkeypatch, x, *ledgers):
    replay = execution_recovery._capture
    events = []

    def capture(db, binding):
        data = replay(db, binding)
        events.append(db.db.info.dbname)
        return data

    def read():
        events.append("read")
        return x.pair

    with monkeypatch.context() as patch:
        patch.setattr(execution_recovery, "_capture", capture)
        yield read
    assert events[-1:] == ["read"]
    assert sorted(events[:-1]) == sorted(db.info.dbname for db in ledgers)


@contextmanager
def _change(x, other, sql):
    # A caught error or lock timeout must not satisfy a negative test.
    other.execute("SET lock_timeout = '1s'")
    changes = []

    def read():
        changes.append(other.execute(sql).rowcount)
        return x.pair

    yield read
    assert len(changes) == 1 and changes[0] != 0


def test_one_full_capture_before_each_probe_or_confirmation(exercise, monkeypatch):
    x = exercise(2)
    calls = x.peer.calls.copy()
    with _count(monkeypatch, x, x.cold) as read:
        assert run(x, restored=True, read=read) == "matched_held"
    with _count(monkeypatch, x, x.db) as read:
        assert run(x, read=read) == "confirmed"
    assert state(x.db) == (None, False, 1) and state(x.cold) == (None, False, 0)
    assert x.peer.calls == calls


def test_no_second_replay_to_record_a_quiet_day(case, monkeypatch):
    with _count(monkeypatch, case, case.db) as read:
        case.read.side_effect = read
        assert record(case) == "recorded"
    assert state(case.db) == (None, False, 2)


_REWRITE = """UPDATE roth_execution.history SET event=event
              WHERE sequence=(SELECT min(sequence) FROM roth_execution.history)"""


def test_rewrite_during_full_validation_prevents_even_the_read(exercise, monkeypatch):
    x = exercise()
    replay = execution_recovery._capture
    with _change(x, x.other(), _REWRITE) as change:
        def capture(db, binding):
            data = replay(db, binding)
            change()
            return data

        monkeypatch.setattr(execution_recovery, "_capture", capture)
        assert run(x, read=forbidden) == "held"
    assert state(x.db) == ("reentry", False, 0)


def test_quiet_day_rechecks_earlier_stage_even_if_latest_receipt_matches(case):
    with _change(case, case.other(), """
        UPDATE roth_execution.history SET event=jsonb_set(event, '{requests}', '[]'::jsonb)
        WHERE sequence=(SELECT min(sequence) FROM roth_execution.history)
    """) as read:
        case.read.side_effect = read
        assert record(case) == "held"
    assert state(case.db) == ("quiet", False, 1)
    assert case.db.execute("SELECT count(*) FROM roth_execution.openings").fetchone() == (1,)


def test_lost_reply_rechecks_both_databases_even_for_identical_rewrites(
        exercise, disposable_databases, monkeypatch):
    x = _last(exercise)
    calls = x.peer.calls.copy()
    dsn = disposable_databases()
    x.cold = x.fresh(dsn)
    checkpoint.recover(x.cold, x.binding, x.source.market, expected=x.source.expected, **x.stores)
    with _count(monkeypatch, x, x.db, x.cold) as read:
        assert _check(x, read=read) == "candidate_held"
    with _change(x, x.other(), _REWRITE) as read:
        assert _check(x, read=read) == "held"
    with psycopg.connect(dsn, autocommit=True) as other:
        with _change(x, other, "UPDATE roth_execution.fence SET digest=digest") as read:
            assert _check(x, read=read) == "held"
    # Rewrites invalidate only that transaction's witness, never the archived bytes.
    assert _check(x) == "candidate_held"
    assert state(x.db) == state(x.cold) == ("lost_receipt", False, 0)
    assert x.peer.calls == calls


def test_new_side_row_blocks_before_provisional_confirmation(exercise, monkeypatch):
    x = exercise()
    monkeypatch.setattr(ex, "_confirm", lambda *_: forbidden())
    with _change(x, x.other(), """
        INSERT INTO roth_execution.recoveries (proof,account,opening,body)
        SELECT repeat('f',64), account, opening, '{}'::jsonb FROM roth_execution.openings LIMIT 1
    """) as read:
        assert run(x, read=read) == "held"
    assert state(x.db) == ("reentry", False, 0)


def test_no_observation_for_a_truncated_database_image(exercise, monkeypatch):
    x = exercise()
    rows = recheck.snapshot(x.cold)
    monkeypatch.setattr(recheck, "_LIMIT", len(rows))
    assert run(x, restored=True) == "matched_held"
    monkeypatch.setattr(recheck, "_LIMIT", len(rows) - 1)
    assert run(x, restored=True, read=forbidden) == "held"
    assert state(x.cold) == (None, False, 0)


def test_unexpected_empty_relation_during_acquisition_and_missing_one_before_it(exercise):
    x = exercise()
    with _change(x, x.other(), "CREATE TABLE roth_execution.unexpected (id integer)") as read:
        assert run(x, read=read) == "held"
    assert state(x.db) == ("reentry", False, 0)
    x.cold.execute("ALTER TABLE roth_execution.clocks RENAME TO omitted")
    assert run(x, restored=True, read=forbidden) == "held"
    assert state(x.cold) == (None, False, 0)
