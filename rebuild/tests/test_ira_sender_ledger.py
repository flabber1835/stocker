"""Exercise the single-use sender gate with independent disposable PostgreSQL sessions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import copy
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
import pytest

from aegis_sender import ledger


ACCOUNT, OTHER = UUID(int=71), UUID(int=72)
PIN, CLIENT = "a" * 64, "R512-" + "b" * 43
IDENTITY = ACCOUNT, PIN, CLIENT
WHEN = datetime(2027, 1, 4, 14, 33, 0, 123456, tzinfo=UTC)


@pytest.fixture
def sessions(disposable_database):
    with (psycopg.connect(disposable_database, autocommit=True) as writer,
          psycopg.connect(disposable_database, autocommit=True) as observer):
        for db in writer, observer:
            db.execute("SET lock_timeout = '2s'")
        ledger.initialize(writer, ACCOUNT, PIN)
        yield writer, observer


def _mark(db):
    return ledger.mark(db, *IDENTITY, marked_at=WHEN)


def _refuse(db, ticket, identity=IDENTITY):
    with pytest.raises(ValueError), ledger.handoff(db, *identity, ticket):
        pytest.fail("Unexpected handoff")


def _lookup_only(db):
    assert ledger.check_lookup(db, *IDENTITY) == WHEN
    with pytest.raises(ValueError):
        _mark(db)
    with pytest.raises(ValueError):
        ledger.mark(db, ACCOUNT, PIN, "another", marked_at=WHEN + timedelta(seconds=1))
    assert ledger.check_lookup(db, *IDENTITY) == WHEN


def test_disposable_only_single_binding_and_exact_inputs(disposable_database):
    fake = SimpleNamespace(autocommit=True, info=SimpleNamespace(
        transaction_status=TransactionStatus.IDLE, dbname="stocker_offline_test_" + "1"*31))
    with pytest.raises(ValueError):
        ledger.initialize(fake, ACCOUNT, PIN)
    with psycopg.connect(disposable_database) as db:
        with pytest.raises(ValueError):
            ledger.initialize(db, ACCOUNT, PIN)
        db.autocommit = True
        db.execute("CREATE TABLE public.unrelated (n int)")
        with db.transaction(), pytest.raises(ValueError):
            ledger.initialize(db, ACCOUNT, PIN)
        for account, pin in ((UUID(int=0), PIN), (ACCOUNT, PIN.upper()), (ACCOUNT, "0"*64), (ACCOUNT, PIN[:-1])):
            with pytest.raises(ValueError):
                ledger.initialize(db, account, pin)
        ledger.initialize(db, ACCOUNT, PIN)
        with pytest.raises(ValueError):
            ledger.initialize(db, OTHER, PIN)
        with pytest.raises(ValueError):
            ledger.check_lookup(db, *IDENTITY)
        with pytest.raises(ValueError):
            ledger.stop(db, OTHER)
        for stamp in WHEN.replace(tzinfo=None), WHEN.astimezone(timezone(timedelta(hours=1))):
            with pytest.raises(ValueError):
                ledger.mark(db, *IDENTITY, marked_at=stamp)
        for identity in ((OTHER, PIN, CLIENT), (ACCOUNT, "d"*64, CLIENT), (ACCOUNT, PIN, CLIENT+"x"),
                         (ACCOUNT, PIN, ""), (ACCOUNT, PIN, "bad id")):
            with pytest.raises(ValueError):
                ledger.mark(db, *identity, marked_at=WHEN)
        _mark(db)
        for identity in ((OTHER, PIN, CLIENT), (ACCOUNT, "d"*64, CLIENT), (ACCOUNT, PIN, "other")):
            with pytest.raises(ValueError):
                ledger.check_lookup(db, *identity)
        _lookup_only(db)


def test_ticket_follows_synchronous_commit_and_one_locked_verification(sessions, monkeypatch):
    writer, observer = sessions
    writer.execute("SET synchronous_commit = off")
    execute = psycopg.Connection.execute
    settings = []

    def record(db, sql, *args, **kwargs):
        if db is writer and isinstance(sql, str) and "UPDATE roth_sender.gate SET client" in sql:
            settings.append(execute(db, "SHOW synchronous_commit").fetchone())
        return execute(db, sql, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection, "execute", record)
        ticket = _mark(writer)
    assert settings == [("on",)] and writer.execute("SHOW synchronous_commit").fetchone() == ("off",)
    _lookup_only(observer)
    _refuse(writer, copy(ticket))
    with ledger.handoff(writer, *IDENTITY, ticket) as verify:
        assert observer.execute("SELECT pg_try_advisory_xact_lock(591,1)").fetchone() == (False,)
        verify()
        with pytest.raises(ValueError):
            verify()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            observer.execute("SELECT 1 FROM roth_sender.gate FOR UPDATE NOWAIT")
    assert observer.execute("SELECT pg_try_advisory_xact_lock(591,1)").fetchone() == (True,)
    _refuse(writer, ticket)
    ledger.stop(observer, ACCOUNT)
    _lookup_only(writer)


def test_only_one_competing_writer_receives_a_ticket(sessions):
    barrier = Barrier(2)

    def compete(db):
        barrier.wait(timeout=5)
        try:
            return _mark(db)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        tickets = list(pool.map(compete, sessions))
    winner, = [(db, ticket) for db, ticket in zip(sessions, tickets, strict=True) if ticket is not None]
    with ledger.handoff(winner[0], *IDENTITY, winner[1]) as verify:
        verify()
    for db in sessions:
        _lookup_only(db)


def test_stop_before_mark_never_creates_an_attempt(sessions):
    writer, observer = sessions
    ledger.stop(observer, ACCOUNT)
    with pytest.raises(ValueError):
        _mark(writer)
    with pytest.raises(ValueError):
        ledger.check_lookup(observer, *IDENTITY)
    with pytest.raises(ValueError):
        ledger.initialize(writer, ACCOUNT, PIN)
    assert observer.execute("SELECT stopped,client,marked_at FROM roth_sender.gate").fetchall() == [(True, None, None)]


@pytest.mark.parametrize("fault", ["stop", "contender", "connection", "identity", "unused"])
def test_failed_handoff_consumes_ticket_permanently(sessions, fault):
    writer, observer = sessions
    ticket = _mark(writer)
    if fault == "stop":
        ledger.stop(observer, ACCOUNT)
        _refuse(writer, ticket)
    elif fault == "contender":
        with observer.transaction():
            assert observer.execute("SELECT pg_try_advisory_xact_lock(591,1)").fetchone() == (True,)
            _refuse(writer, ticket)
    elif fault == "connection":
        _refuse(observer, ticket)
    elif fault == "identity":
        _refuse(writer, ticket, (ACCOUNT, PIN, "sibling"))
    else:
        with ledger.handoff(writer, *IDENTITY, ticket) as verify:
            pass
        with pytest.raises(ValueError):
            verify()
    _refuse(writer, ticket)
    _lookup_only(observer)


@pytest.mark.parametrize("fault", ["stop", "rewrite", "transaction"])
def test_final_check_detects_changes_after_handoff_entry(sessions, fault):
    writer, observer = sessions
    ticket = _mark(writer)
    with ledger.handoff(writer, *IDENTITY, ticket) as verify:
        if fault == "stop":
            ledger.stop(observer, ACCOUNT)
        elif fault == "rewrite":
            assert observer.execute("UPDATE roth_sender.gate SET client=client").rowcount == 1
        else:
            writer.execute("ROLLBACK")
            writer.execute("BEGIN")
            writer.execute("SELECT pg_current_xact_id()")
            assert writer.info.transaction_status == TransactionStatus.INTRANS
        with pytest.raises(ValueError):
            verify()
    _refuse(writer, ticket)
    _lookup_only(observer)


def test_in_flight_stop_vetoes_send_even_before_commit(sessions):
    writer, observer = sessions
    ticket = _mark(writer)
    entered = False
    with observer.transaction():
        assert observer.execute("UPDATE roth_sender.gate SET stopped=true").rowcount == 1
        with pytest.raises(psycopg.errors.LockNotAvailable), ledger.handoff(writer, *IDENTITY, ticket) as verify:
            entered = True
            verify()
            pytest.fail("The final check passed while the stop was pending")
    assert entered
    _refuse(writer, ticket)
    _lookup_only(observer)


@pytest.mark.parametrize("loss", ["commit_ack", "connection", "reply"])
def test_uncertain_outcome_after_commit_survives_reconnection(sessions, disposable_database, monkeypatch, loss):
    writer, observer = sessions
    transaction = ledger._transaction

    @contextmanager
    def lose_acknowledgement(db, account):
        with transaction(db, account):
            yield
        raise TimeoutError

    if loss == "commit_ack":
        with monkeypatch.context() as patch:
            patch.setattr(ledger, "_transaction", lose_acknowledgement)
            with pytest.raises(TimeoutError):
                _mark(writer)
    else:
        ticket = _mark(writer)
        if loss == "reply":
            with pytest.raises(TimeoutError), ledger.handoff(writer, *IDENTITY, ticket) as verify:
                verify()
                assert ledger.check_lookup(observer, *IDENTITY) == WHEN
                raise TimeoutError
    writer.close()
    with psycopg.connect(disposable_database, autocommit=True) as restarted:
        if loss != "commit_ack":
            _refuse(restarted, ticket)
        _lookup_only(restarted)


def _unexpected(prior):
    pytest.fail("Unexpected access to an observation")


def test_observation_requires_the_exact_committed_marker(sessions):
    writer, observer = sessions
    with pytest.raises(ValueError):
        ledger.record(writer, *IDENTITY, WHEN, _unexpected)
    _mark(writer)
    for args in ((OTHER, PIN, CLIENT, WHEN), (ACCOUNT, "d"*64, CLIENT, WHEN), (ACCOUNT, PIN, "other", WHEN),
                 (*IDENTITY, WHEN + timedelta(microseconds=1)), (*IDENTITY, WHEN.replace(tzinfo=None)),
                 (*IDENTITY, WHEN.astimezone(timezone(timedelta(hours=1))))):
        with pytest.raises(ValueError):
            ledger.record(observer, *args, _unexpected)
    _lookup_only(observer)


def test_observation_serializes_validation_and_survives_stop_and_restart(sessions, disposable_database):
    writer, observer = sessions
    ticket = _mark(writer)
    writer.execute("SET synchronous_commit = off")

    def first(prior):
        assert prior is None
        assert writer.execute("SHOW synchronous_commit").fetchone() == ("on",)
        with pytest.raises(ValueError):
            ledger.record(writer, *IDENTITY, WHEN, _unexpected)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            ledger.record(observer, *IDENTITY, WHEN, _unexpected)
        return b"first\x00"

    assert ledger.record(writer, *IDENTITY, WHEN, first) == b"first\x00"
    _refuse(writer, ticket)
    writer.close()
    ledger.stop(observer, ACCOUNT)
    with psycopg.connect(disposable_database, autocommit=True) as restarted:
        assert ledger.record(restarted, *IDENTITY, WHEN, lambda prior: prior + b"next") == b"first\x00next"
    assert observer.execute("SELECT stopped, observation FROM roth_sender.gate").fetchall() == [(True, b"first\x00next")]
    _lookup_only(observer)


def test_failed_observation_preserves_prior_bytes_and_marker(sessions):
    writer, observer = sessions
    _mark(writer)
    first = b"x" * 65536
    assert ledger.record(writer, *IDENTITY, WHEN, lambda prior: first) == first

    def advance(prior):
        assert prior == first
        if fault == "reject":
            raise RuntimeError
        if fault == "rewrite":
            writer.execute("UPDATE roth_sender.gate SET observation=NULL")
        elif fault == "transaction":
            writer.execute("ROLLBACK")
            writer.execute("BEGIN")
            writer.execute("SELECT pg_current_xact_id()")
        elif fault == "async":
            writer.execute("SET LOCAL synchronous_commit = off")
        else:
            return fault
        return b"unverified"

    for fault in ("reject", "rewrite", "transaction", "async", None, bytearray(b"bad"), b"", first + b"x"):
        with pytest.raises(RuntimeError if fault == "reject" else ValueError):
            ledger.record(writer, *IDENTITY, WHEN, advance)
        assert observer.execute("SELECT observation FROM roth_sender.gate").fetchall() == [(first,)]
    _lookup_only(observer)
