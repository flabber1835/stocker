"""One irreversible attempt in a disposable sender exercise. No connection factory."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from os import getpid
import re
from threading import Lock, get_ident
from uuid import UUID
from weakref import WeakKeyDictionary

from psycopg.pq import TransactionStatus


class _Ticket:
    __slots__ = ("__weakref__",)


@dataclass(frozen=True, repr=False)
class _Attempt:
    connection: object
    owner: tuple[int, int]
    identity: tuple[UUID, str, str]
    marked_at: datetime
    version: tuple[int, str, str]


# Only the exact object returned after commit can enter the handoff. Dropping it
# (including on process exit) leaves only the durable lookup path.
_tickets: WeakKeyDictionary[_Ticket, _Attempt] = WeakKeyDictionary()
_lock = Lock()


def _require(ok):
    if not ok:
        raise ValueError("Sender exercise blocked")


def _approval(approved):
    _require(type(approved) is str and re.fullmatch("[0-9a-f]{64}", approved) and int(approved, 16))


def _identity(approved, client):
    _approval(approved)
    _require(type(client) is str and re.fullmatch("[!-~]{1,48}", client))


def _stamp(marked_at):
    _require(type(marked_at) is datetime and marked_at.utcoffset() == timedelta(0))
    return marked_at.astimezone(UTC)


@contextmanager
def _transaction(db, account):
    _require(type(account) is UUID and account.int and db.autocommit is True
             and db.info.transaction_status == TransactionStatus.IDLE
             and re.fullmatch("stocker_offline_test_[a-f0-9]{32}", db.info.dbname))
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        db.execute("SET LOCAL synchronous_commit = on")
        db.execute("SET LOCAL search_path = pg_catalog")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        yield
    _require(db.info.transaction_status == TransactionStatus.IDLE)


def initialize(db, account: UUID, approved: str) -> None:
    _approval(approved)
    with _transaction(db, account):
        _require(db.execute("SELECT to_regnamespace('roth_sender') IS NULL").fetchone() == (True,))
        db.execute("CREATE SCHEMA roth_sender")
        db.execute("""
            CREATE TABLE roth_sender.gate (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                account uuid NOT NULL, approved text NOT NULL,
                client text, marked_at timestamptz,
                stopped boolean NOT NULL DEFAULT false,
                observation bytea,
                CHECK ((client IS NULL) = (marked_at IS NULL)),
                CHECK (observation IS NULL OR (client IS NOT NULL AND octet_length(observation) BETWEEN 1 AND 65536))
            )
        """)
        db.execute("INSERT INTO roth_sender.gate (account, approved) VALUES (%s, %s)", (account, approved))


def mark(db, account: UUID, approved: str, client: str, *, marked_at: datetime) -> _Ticket:
    """A losing writer or an uncertain commit never receives a ticket."""
    _identity(approved, client)
    marked_at = _stamp(marked_at)
    with _transaction(db, account):
        # READ COMMITTED rechecks the predicate after a competing update.
        rows = db.execute("""
            UPDATE roth_sender.gate SET client=%s, marked_at=%s
            WHERE account=%s AND approved=%s AND client IS NULL AND NOT stopped
            RETURNING tableoid, xmin::text, ctid::text
        """, (client, marked_at, account, approved)).fetchall()
        _require(len(rows) == 1)
        saved = _Attempt(db, (getpid(), db.info.backend_pid), (account, approved, client), marked_at, rows[0])
    ticket = _Ticket()
    with _lock:
        _tickets[ticket] = saved
    return ticket


def stop(db, account: UUID) -> None:
    with _transaction(db, account):
        _require(db.execute("UPDATE roth_sender.gate SET stopped=true WHERE account=%s", (account,)).rowcount == 1)


def check_lookup(db, account: UUID, approved: str, client: str) -> datetime:
    """The original lookup remains available after a stop or a lost handoff."""
    _identity(approved, client)
    with _transaction(db, account):
        rows = db.execute("""
            SELECT marked_at FROM roth_sender.gate
            WHERE account=%s AND approved=%s AND client=%s
        """, (account, approved, client)).fetchall()
        _require(len(rows) == 1 and type(rows[0][0]) is datetime)
        return rows[0][0]


def record(db, account: UUID, approved: str, client: str, marked_at: datetime,
           advance: Callable[[bytes | None], bytes]) -> bytes:
    """Compare and persist under the original marker, including while stopped."""
    _identity(approved, client)
    args = account, approved, client, _stamp(marked_at)
    with _transaction(db, account):
        owner = getpid(), db.info.backend_pid
        rows = db.execute("""
            SELECT observation, tableoid::text, xmin::text, ctid::text, pg_current_xact_id()::text
            FROM roth_sender.gate
            WHERE account=%s AND approved=%s AND client=%s AND marked_at=%s
            FOR UPDATE NOWAIT
        """, args).fetchall()
        _require(len(rows) == 1)
        prior, *version = rows[0]
        _require(prior is None or (type(prior) is bytes and 0 < len(prior) <= 65536))
        result = advance(prior)
        _require(type(result) is bytes and 0 < len(result) <= 65536)
        _require(owner == (getpid(), db.info.backend_pid) and db.info.transaction_status == TransactionStatus.INTRANS)
        # Reject a replaced transaction or a row rewritten inside the callback.
        saved = db.execute("""
            UPDATE roth_sender.gate SET observation=%s
            WHERE account=%s AND approved=%s AND client=%s AND marked_at=%s
              AND tableoid::text=%s AND xmin::text=%s AND ctid::text=%s
              AND pg_current_xact_id_if_assigned()::text=%s AND current_setting('synchronous_commit')='on'
            RETURNING observation
        """, (result, *args, *version)).fetchall()
        _require(saved == [(result,)])
    return result


@contextmanager
def handoff(db, account: UUID, approved: str, client: str, ticket: _Ticket) -> Iterator[Callable[[], None]]:
    """Consume even on failure. Call verify exactly once just before the simulated POST."""
    _require(type(ticket) is _Ticket)
    with _lock:
        saved = _tickets.pop(ticket, None)
    _identity(approved, client)
    _require(saved is not None and saved.connection is db and saved.owner == (getpid(), db.info.backend_pid)
             and type(account) is UUID and saved.identity == (account, approved, client))
    with _transaction(db, account):
        # There is one account per database. The transaction lock survives to
        # context exit, while a different connection can still set the stop.
        owned, xid = db.execute("SELECT pg_try_advisory_xact_lock(591, 1), pg_current_xact_id()::text").fetchone()
        _require(owned)
        query = """
            SELECT tableoid, xmin::text, ctid::text FROM roth_sender.gate
            WHERE account=%s AND approved=%s AND client=%s AND marked_at=%s AND NOT stopped
              AND pg_current_xact_id_if_assigned()::text=%s
        """
        args = account, approved, client, saved.marked_at, xid
        _require(db.execute(query, args).fetchall() == [saved.version])
        thread = get_ident()
        active = True

        def verify() -> None:
            nonlocal active
            with _lock:
                _require(active)
                active = False
            _require(thread == get_ident() and saved.owner == (getpid(), db.info.backend_pid)
                     and db.info.transaction_status == TransactionStatus.INTRANS)
            # Serialize the last check and the handoff against the stop. A
            # concurrent uncommitted update also vetoes the handoff.
            _require(db.execute(query + " FOR UPDATE NOWAIT", args).fetchall() == [saved.version])

        try:
            yield verify
        finally:
            active = False
