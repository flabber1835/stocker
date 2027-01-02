"""Verify refusal before handoff and lookup-only reconciliation after a possible delivery."""
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import replace
from datetime import timedelta
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, dispatch, execution as ex, order_wire
from aegis_sender import connection, opening, portfolio
from stocker_batch.postgres import canonical_json
from test_ira_order_wire import response
from test_ira_paired_dispatch import paired
from test_ira_portfolio_transport import server
from test_ira_stage_checkpoint import _ready


@pytest.fixture
def prepared(paired):
    r = paired
    r.load(0)
    r.group = r.claim()
    r.approval = portfolio.seal(r.binding, r.plan, r.source)
    _ready(r, r.group[0])

    def advance():
        r.sampled = False

        def clock():
            return r.now if r.sampled else r.now - timedelta(milliseconds=1400)

        return portfolio.step(r.db, r.binding, r.source, r.approval, r.reader, clock,
                              send_before=r.cutoff, eligible=r.permit)

    r.advance = advance
    return r


def test_order_reply_with_absence_proof_is_a_durable_incident(prepared, monkeypatch):
    r = prepared
    streams = server(r, monkeypatch)
    original = r.exchange

    def conflict(raw):
        absent = original(raw)
        assert type(absent) is order_wire.Absent
        cmd = r.command
        order = dict(id=str(r.order_id(cmd.asset)), asset_id=str(cmd.asset), asset_class="us_equity",
                     order_class="simple", status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
        order.update(json.loads(broker.payload(cmd)))
        streams[-1].reply = response(canonical_json(order))
        return absent

    r.exchange = conflict
    result = r.advance()
    assert r.calls == ["GET"] and len(streams) == 1 and streams[0].closed
    assert result == "conflict" and ex.halted(r.db, r.binding) == "invalid_order"
    r.exchange = original
    assert r.advance() == "held" and r.calls == ["GET"]


def test_prepared_stream_cannot_authorize_itself(prepared, monkeypatch):
    r = prepared
    streams = server(r, monkeypatch)
    frame = portfolio._frame(r.command, "POST")
    with ExitStack() as stack:
        _, exchange = portfolio._prepare(stack, frame, r.approval)
        with pytest.raises(ValueError):
            exchange(*frame.args)
    assert len(streams) == 1 and not streams[0].writes and not r.calls


def test_without_memory_client_no_account_or_order_is_touched(prepared):
    r = prepared
    assert r.advance() == "unavailable" and r.calls == [] and r.sweeps == 0
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert portfolio.lookup_pending(r.db, r.binding, lambda: r.now) == "no_lookup"


@pytest.mark.parametrize("change", ["old", "packet", "approval", "checkpoint"])
def test_changed_stage_cannot_open_stream(prepared, monkeypatch, change):
    r = prepared
    streams = server(r, monkeypatch)
    if change == "old":
        r.approval = opening.seal(r.binding, r.plan, r.source)
    elif change == "packet":
        encode = connection._packet
        monkeypatch.setattr(connection, "_packet", lambda *args: encode(*args) + b" ")
    elif change == "approval":
        r.approval = "a" * 64
    else:
        r.source.pins.anchor = None
    assert r.advance() == "held" and not streams and not r.calls
    assert ex.halted(r.db, r.binding) == "checkpoint" and ex.status(r.db, r.binding, r.command) == "ready"


@pytest.mark.parametrize("fault", ["404", "timeout", "empty", "wrong_account", "wrong_client", "setup"])
def test_preflight_unknown_never_submits(prepared, monkeypatch, fault):
    r = prepared
    streams = server(r, monkeypatch)
    original = r.exchange
    reached = []

    def uncertain(raw):
        absent = original(raw)
        assert type(absent) is order_wire.Absent
        reached.append(True)
        if fault == "404":
            return order_wire.Reply(response(b"{}").replace(b"200 OK", b"404 Not Found"))
        if fault == "timeout":
            streams[-1].fault = "lost"
        if fault == "empty":
            return order_wire.Reply(b"")
        if fault == "wrong_account":
            return replace(absent, account=UUID(int=72))
        if fault == "wrong_client":
            return replace(absent, client=broker.client_id(r.group[1]))
        if fault == "setup":
            monkeypatch.setattr(connection._Client, "connect", lambda self: (_ for _ in ()).throw(OSError()))
        return absent

    r.exchange = uncertain
    result = r.advance()
    assert reached == [True] and result == "unavailable" and r.sweeps == 0 and not r.orders
    assert r.calls == ["GET"] and all(s.closed for s in streams)
    assert ex.status(r.db, r.binding, r.command) == "ready"


@pytest.mark.parametrize("fault", ["stop", "transfer", "sweep", "archive"])
def test_late_refusal_closes_unwritten_post(prepared, monkeypatch, disposable_database, fault):
    from test_ira_reentry_reads import _body

    r = prepared
    streams = server(r, monkeypatch)
    fetch = r.fetch
    observed = []

    def changed():
        pair, proof = fetch()
        assert len(streams) == 2 and streams[0].closed and not streams[1].closed
        if fault == "stop":
            with psycopg.connect(disposable_database, autocommit=True) as db:
                ex.halt(db, r.binding)
        elif fault == "transfer":
            for batch in pair.first, pair.second:
                del _body(batch, "account")["pending_transfer_out"]
        elif fault == "sweep":
            for sweep in pair.first_orders, pair.second_orders:
                sweep.rows.append(dict(client_order_id=broker.client_id(r.command), status="rejected"))
        else:
            r.source.pins.anchor = None
        observed.append(True)
        return pair, proof

    r.fetch = changed
    with psycopg.connect(disposable_database, autocommit=True) as other:
        with ex._writer(other, r.binding) as owned:
            assert owned and r.advance() == "busy" and not streams
    assert r.advance() == "held" and observed == [True] and r.calls == ["GET"]
    assert all(s.closed for s in streams) and not streams[1].writes
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert ex.halted(r.db, r.binding) == {
        "stop": "manual", "transfer": "transfer_unknown", "sweep": "stage_evidence", "archive": "checkpoint"
    }[fault]


@pytest.mark.parametrize("when", ["before", "after", "lost"])
def test_only_lookup_survives_uncertainty_and_restart(prepared, monkeypatch, disposable_database, when):
    r = prepared
    streams = server(r, monkeypatch)
    original = r.exchange
    writes = []

    def cut(raw):
        if raw.startswith(b"POST "):
            writes.append(raw)
            if when == "before":
                raise KeyboardInterrupt
            original(raw)
            if when == "after":
                raise KeyboardInterrupt
            raise TimeoutError
        return original(raw)

    r.exchange = cut
    if when == "lost":
        assert r.advance() == "unknown"
    else:
        with pytest.raises(KeyboardInterrupt):
            r.advance()
    assert len(writes) == 1 and all(s.closed for s in streams)
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert ex.status(r.db, r.binding, r.group[1]) == "ready"
    key = broker.client_id(r.command)
    accepted = r.orders.pop(key, None)
    assert (accepted is None) == (when == "before")
    r.db.close()
    r.source.pins.anchor = None
    r.now = r.cutoff + timedelta(seconds=10)
    r.exchange = lambda raw: order_wire.Reply(response(b"{}").replace(b"200 OK", b"404 Not Found"))
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r.db = db
        assert portfolio.lookup_pending(db, r.binding, lambda: r.now) == "unknown"
        assert ex.halted(db, r.binding) == "lost_receipt"
        r.exchange = original
        assert portfolio.lookup_pending(db, r.binding, lambda: r.now) == "unknown"
        if accepted is not None:
            r.orders[key] = accepted
            assert portfolio.lookup_pending(db, r.binding, lambda: r.now) == "pending"
        assert ex.halted(db, r.binding) == "lost_receipt"
        assert ex.status(db, r.binding, r.group[1]) == "ready"
        assert r.advance() == "held"
    assert all(s.closed and s.writes[0].startswith(b"GET ") for s in streams[2:])
    assert len(streams) >= 4 and sum(s.writes[0].startswith(b"POST ") for s in streams) == 1


def test_raw_exchange_requires_an_active_consumable_dispatch_context(prepared):
    r = prepared
    saved = []

    def callback(raw):
        saved.append(copy_context())
        return order_wire.Absent(r.command.account, broker.client_id(r.command))

    peer = order_wire.SimulatedOrders(r.command.account, callback, daily=True)
    with pytest.raises(ValueError):
        dispatch._take_exchange(callback)
    assert dispatch._exchange(r.command, peer, probe=True) is None
    with pytest.raises(ValueError):
        saved[0].run(dispatch._take_exchange, callback)

    def once(raw):
        with pytest.raises(ValueError):
            dispatch._take_exchange(callback)
        assert dispatch._take_exchange(once) == (r.command, "GET", True)
        with pytest.raises(ValueError):
            dispatch._take_exchange(once)
        return callback(raw)

    assert dispatch._exchange(r.command, replace(peer, exchange=once), probe=True) is None


@pytest.mark.parametrize("fault", ["skipped", "expired", "exit"])
def test_missing_final_proof_after_marker_cannot_post(prepared, monkeypatch, fault):
    r = prepared
    streams = server(r, monkeypatch)
    entered = []
    original = dispatch._Handoff.__call__

    def veto(handoff):
        entered.append(handoff.command)
        if fault == "expired":
            r.now = r.cutoff
            original(handoff)
        if fault == "exit":
            raise KeyboardInterrupt

    monkeypatch.setattr(dispatch._Handoff, "__call__", veto)
    if fault == "exit":
        with pytest.raises(KeyboardInterrupt):
            r.advance()
    else:
        assert r.advance() == ("unknown" if fault == "skipped" else "held")
    assert entered == [r.command] and r.calls == ["GET"]
    assert len(streams) == 2 and streams[1].closed and streams[1].writes == []
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert portfolio.lookup_pending(r.db, r.binding, lambda: r.now) == "unknown"
    assert r.calls == ["GET", "GET"] and not r.orders


def test_unconfirmed_post_with_simulated_absence_cannot_release_sibling(prepared, monkeypatch):
    r = prepared
    streams = server(r, monkeypatch)
    exchange = r.exchange

    def wrong(raw):
        result = exchange(raw)
        if raw.startswith(b"POST "):
            return order_wire.Absent(r.binding.account, broker.client_id(r.command))
        return result

    r.exchange = wrong
    assert r.advance() == "conflict"
    assert ex.halted(r.db, r.binding) == "invalid_order"
    assert len(streams) == 2 and all(s.closed for s in streams)
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert ex.status(r.db, r.binding, r.group[1]) == "ready"
    assert r.calls == ["GET", "POST"]


@pytest.mark.parametrize("fault", ["close", "partial_read", "missing_eof"])
def test_preexisting_order_survives_stream_failure(prepared, monkeypatch, fault):
    r = prepared
    streams = server(r, monkeypatch)
    original = r.exchange
    r.wire("POST", "/v2/orders", broker.payload(r.command))
    r.calls.clear()

    def failure(raw):
        answer = original(raw)
        assert type(answer) is order_wire.Reply
        stream = streams[-1]
        if fault == "close":
            stream.fault = "close"
        else:
            receive = stream.recv

            def read(n):
                if not stream.reply or (fault == "partial_read" and len(stream.reply) < len(answer.http)):
                    stream.fault = fault
                    raise TimeoutError
                return receive(n)

            stream.recv = read
        return answer

    r.exchange = failure
    outcome = r.advance()
    assert r.calls == ["GET"] and streams[0].fault == fault
    assert outcome == "conflict" and ex.halted(r.db, r.binding) == "invalid_order"
    assert ex.status(r.db, r.binding, r.command) == "ready"
