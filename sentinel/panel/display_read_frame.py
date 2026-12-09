"""One native, read-only snapshot for database-only composition readers."""
from contextlib import contextmanager

from psycopg import Connection, IsolationLevel
from psycopg.pq import TransactionStatus


class FrameLost(RuntimeError):
    """A source left the shared read transaction or the connection failed."""


class ReadFrame:
    def __init__(self, connection, timeout_ms, error_text):
        self.connection = connection
        self.timeout_ms = timeout_ms
        self.error_text = error_text

    def _require(self, conn):
        if (conn is not self.connection or conn.info.transaction_status != TransactionStatus.INTRANS
                or conn.read_only is not True
                or conn.isolation_level != IsolationLevel.REPEATABLE_READ):
            raise FrameLost('display read frame left its owning snapshot')

    def recover(self):
        conn = self.connection
        if conn.info.transaction_status == TransactionStatus.INERROR:
            try:
                conn.execute('ROLLBACK TO SAVEPOINT panel_display_facts')
            except Exception as exc:
                raise FrameLost('display read frame recovery failed') from exc
        self._require(conn)

    def read(self, conn, fn, timeout_ms, *, default=None):
        self._require(conn)
        if timeout_ms != self.timeout_ms:
            raise FrameLost('display fact requires a different statement timeout')
        try:
            value = fn(conn)
        except Exception as exc:
            self.recover()
            return default, self.error_text(exc)
        self._require(conn)
        return value, None


@contextmanager
def own(conn, *, timeout_ms, error_text):
    if not isinstance(conn, Connection):
        conn.close()
        yield None
        return
    try:
        from sentinel.panel import catalog_proof
        from sentinel.panel.read_projection import _transaction_marker

        if conn.info.transaction_status != TransactionStatus.IDLE:
            raise FrameLost('display read frame requires a fresh connection')
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        conn.read_only = True
        conn.execute(f'SET LOCAL statement_timeout = {int(timeout_ms)}')
        marker = _transaction_marker(conn)
        conn.execute('SAVEPOINT panel_display_facts')
        frame = ReadFrame(conn, timeout_ms, error_text)
        with catalog_proof.read_frame(conn):
            yield frame
        frame.recover()
        if _transaction_marker(conn) != marker:
            raise FrameLost('display read frame transaction or context changed')
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
