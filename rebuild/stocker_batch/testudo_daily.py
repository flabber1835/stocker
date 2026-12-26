"""Daily continuation of an accepted, isolated research snapshot. Never an execution plan."""

import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from math import isfinite

from pydantic import ConfigDict, model_validator

from . import rc1_signals, sentinel_replay, testudo, wealth_v3
from .json_fields import unique_keys
from .planning import Contract, closing_calendar
from .ranking import MINIMUM_LEADERS


class Snapshot(Contract):
    model_config = ConfigDict(allow_inf_nan=False, strict=True)
    portfolio: testudo.Portfolio
    signals: rc1_signals.State
    peak: Decimal
    decision: sentinel_replay.Decision

    @model_validator(mode="after")
    def aligned(self):
        book, state, ck = self.portfolio.book, self.signals, self.decision.checkpoint
        target = Decimal("0.55") if ck.divergence or ck.owned_cap else Decimal(1)
        if ck.recovering:
            target = Decimal(0)
        cal = closing_calendar(book.session)
        dates = tuple(str(d) for d in cal.sessions_window(book.session, -4).date)
        if (state.session != book.session or ck.session != book.session
                or tuple(day.session for day in book.history) != dates
                or not 0 <= ck.healthy_leadership <= 8 or not 0 <= ck.positive_leadership <= 8
                or not 0 <= ck.owned_streak < (8 if ck.owned_cap else 5)
                or any(not 0 <= d <= 1 for d in ck.damage_history)
                or len(state.prices) != len(book.history[-1].order) or not isfinite(float(self.peak))
                or ck.closes != self.portfolio.elapsed + 1 or ck.stress.defensive and not ck.recovering
                or self.decision.target != target
                or self.decision.next_open != cal.next_session(book.session).date()
                or len(state.prices) < MINIMUM_LEADERS or len(state.navs) != min(ck.closes, 40)
                or len(state.stops) != min(ck.closes, 19) or float(self.peak) < max(state.navs)
                or any(key[2] != sid or not key[0] or date.fromisoformat(key[1]) > book.session
                       for sid, key in state.peers.items())
                or any(l.security_id not in state.peers for l in book.holdings)):
            raise ValueError("inconsistent Testudo snapshot")
        return self


class Tape(Contract):
    market: wealth_v3.Market
    window: rc1_signals.Window


def advance(prior: Snapshot, tape: Tape) -> Snapshot:
    market, window = tape.market, tape.window
    if market.miss is not None:
        raise ValueError("simulated missed fills are not market observations")
    result = testudo.advance(prior.portfolio, market, testudo.tracks(window))
    signals, state = rc1_signals.measure(result.day, market, window, prior.signals)
    peak = max(prior.peak, result.day.nav)
    observation = sentinel_replay.Observation.from_marks(signals, float(result.day.nav), float(peak))
    decision = sentinel_replay.advance(closing_calendar(market.session), prior.decision.checkpoint, observation)
    return Snapshot(portfolio=result.portfolio, signals=state, peak=peak, decision=decision)


@dataclass(frozen=True)
class Saved:
    key: str
    state: Snapshot


_TABLE = "testudo_research.closes"


def _lock(conn):
    conn.execute("SELECT pg_advisory_xact_lock(7833275104917)")
    if conn.execute("""
        SELECT to_regnamespace('stocker_rebuild') IS NOT NULL
            OR to_regnamespace('stocker_sim') IS NOT NULL
            OR current_setting('transaction_isolation') <> 'read committed'
    """).fetchone()[0]:
        raise ValueError("use a separate, read-committed research database")


def _digest(session, parent, inputs, payload):
    return sha256(b"testudo-daily/1\0" + session.isoformat().encode() + parent.encode() + sha256(inputs).digest() + payload).hexdigest()


def _insert(conn, parent, inputs, state):
    payload = state.model_dump_json().encode()
    key = _digest(state.signals.session, parent, inputs, payload)
    conn.execute(f"INSERT INTO {_TABLE} (session, key, parent, inputs, payload) VALUES (%s,%s,%s,%s,%s)",
                 (state.signals.session, key, parent, inputs, payload))
    return Saved(key, state)


def initialize(conn, snapshot: bytes, *, approved_sha256: str) -> Saved:
    """One explicit import into a new database. Reopening never bootstraps."""
    if sha256(snapshot).hexdigest() != approved_sha256:
        raise ValueError("unexpected Testudo starting state")
    json.loads(snapshot, object_pairs_hook=unique_keys)
    state = Snapshot.model_validate_json(snapshot)
    with conn.transaction():
        _lock(conn)
        conn.execute("CREATE SCHEMA testudo_research")
        conn.execute(f"""CREATE TABLE {_TABLE} (
            session date PRIMARY KEY, key text UNIQUE NOT NULL, parent text UNIQUE NOT NULL,
            inputs bytea NOT NULL, payload bytea NOT NULL)""")
        return _insert(conn, approved_sha256, b"", state)


def _latest(conn, origin, *, retry_input=True):
    # Match _digest without sending historical bytea values through a client cursor.
    tip = conn.execute(f"""
        WITH chain AS (
            SELECT session, key COLLATE "C" AS key, parent COLLATE "C" AS parent,
                   lag(key) OVER (ORDER BY session) AS previous,
                   octet_length(inputs) > 0 AS has_input,
                   session BETWEEN DATE '0001-01-01' AND DATE '9999-12-31'
                   AND key COLLATE "C" = encode(sha256(%s::bytea ||
                       convert_to(to_char(session, 'YYYY-MM-DD') || parent, 'UTF8') ||
                       sha256(inputs) || payload), 'hex') AS intact
            FROM {_TABLE}
        ), proof AS (
            SELECT max(session) AS latest, bool_and(intact AND CASE WHEN previous IS NULL
                       THEN key IS NOT DISTINCT FROM %s AND NOT has_input
                       ELSE parent = previous AND has_input END) AS valid
            FROM chain
        )
        SELECT session, key, parent, CASE WHEN valid AND %s THEN inputs END, CASE WHEN valid THEN payload END
        FROM proof JOIN {_TABLE} ON session=latest
    """, (b"testudo-daily/1\0", origin, retry_input)).fetchone()
    if tip is None:
        raise ValueError("empty Testudo journal")
    session, key, parent, inputs, payload = tip
    if payload is None:
        raise ValueError("broken Testudo journal")
    state = Snapshot.model_validate_json(payload)
    if state.signals.session != session:
        raise ValueError("wrong Testudo journal session")
    return Saved(key, state), parent, inputs


def resume(conn, *, origin: str) -> Saved:
    with conn.transaction():
        _lock(conn)
        return _latest(conn, origin, retry_input=False)[0]


@contextmanager
def writer(conn, *, origin: str):
    """Provide one verified predecessor and one chance to append under the same lock."""
    with conn.transaction():
        _lock(conn)
        conn.execute(f"LOCK TABLE {_TABLE} IN SHARE ROW EXCLUSIVE MODE")
        tip, parent, inputs = _latest(conn, origin)
        available = True

        def append_verified(tape: bytes, *, predecessor: str) -> Saved:
            nonlocal available
            if not available:
                raise ValueError("expired Testudo writer")
            available = False
            json.loads(tape, object_pairs_hook=unique_keys)
            item = Tape.model_validate_json(tape)
            if item.market.session == tip.state.signals.session:
                if predecessor != parent or tape != inputs:
                    raise ValueError("conflicting Testudo retry")
                return tip
            if predecessor != tip.key:
                raise ValueError("stale Testudo predecessor")
            return _insert(conn, tip.key, tape, advance(tip.state, item))

        try:
            # Snapshots contain nested mappings. Keep the verified copy private.
            yield Saved(tip.key, tip.state.model_copy(deep=True)), append_verified
        finally:
            available = False


def append(conn, tape: bytes, *, origin: str, predecessor: str) -> Saved:
    """One transaction per close. Retries require the same input and predecessor."""
    with writer(conn, origin=origin) as (_, append_verified):
        return append_verified(tape, predecessor=predecessor)
