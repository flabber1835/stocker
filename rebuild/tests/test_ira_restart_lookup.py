"""Recovery can look up a simulated attempt without a plan. It has no new order path."""
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json

import psycopg
from psycopg.types.json import Jsonb
import pytest

from aegis_ira import broker, dispatch, execution as ex
from test_ira_paired_dispatch import paired
from test_ira_paired_faults import sibling
from test_ira_roundtrip import READ


def poll(r, *, peer=None, db=None):
    return dispatch.lookup_pending(db or r.db, r.binding, peer or r.peer, lambda: r.now)


def interrupt(r):
    def exchange(raw):
        result = r.exchange(raw)
        if raw.startswith(b"POST "):
            raise KeyboardInterrupt
        return result

    peer = r.peer
    r.peer = replace(peer, exchange=exchange)
    with pytest.raises(KeyboardInterrupt):
        r.step(r.cutoff)
    r.peer = peer
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    return r.orders[broker.client_id(r.command)]


def test_lookup_after_restart_uses_only_the_original_identity(sibling, disposable_database):
    r = sibling
    row = interrupt(r)
    key = broker.client_id(r.command)
    issue = ex._delivery(r.db, r.command).attempted_at
    r.db.close()
    r.calls.clear()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        r.db = fresh
        assert r.orders.pop(key) is row
        r.now = r.cutoff + READ
        reasons = []

        def absence(raw):
            with psycopg.connect(disposable_database, autocommit=True) as observer:
                observer.execute("SET lock_timeout = '500ms'")
                reasons.append(ex.halted(observer, r.binding))
            return r.exchange(raw)

        assert poll(r, peer=replace(r.peer, exchange=absence)) == "unknown"
        assert reasons == ["lost_receipt"]
        assert ex.halted(fresh, r.binding) == "lost_receipt"
        r.orders[key] = row
        assert poll(r) == "pending"
        qty = r.command.size / Decimal(100)
        for portion, state, result in ((qty / 2, "partially_filled", "pending"), (qty, "filled", "filled")):
            r.now += READ
            row.update(status=state, filled_qty=str(portion), filled_avg_price="100", filled_at=r.now.isoformat())
            assert poll(r) == result
        assert poll(r) == "held"
        assert r.calls == ["GET"] * 4
        assert ex.status(fresh, r.binding, r.command) == "filled"
        assert ex._delivery(fresh, r.command).attempted_at == issue
        assert ex.halted(fresh, r.binding) == "lost_receipt"
        assert ex.status(fresh, r.binding, ex.lookup(fresh, r.binding, r.plan)[2]) == "ready"
        assert fresh.execute("SELECT count(*) FROM roth_execution.confirmed").fetchone() == (0,)


def test_empty_unattempted_and_complete_need_no_lookup(paired):
    r = paired
    r.load(0, ("0",))
    assert poll(r) == "no_lookup"
    r.command, = r.claim()
    assert poll(r) == "no_lookup" and r.calls == []
    r.post(r.command, r.fill(r.command), None)
    before = r.calls.copy()
    assert poll(r) == "no_lookup" and r.calls == before
    assert ex.halted(r.db, r.binding) is None
    assert r.db.execute("SELECT count(*) FROM roth_execution.confirmed").fetchone() == (0,)


def test_stop_and_contender_while_a_posted_order_is_polled(sibling, disposable_database):
    r = sibling
    assert r.step(r.cutoff) == "pending"
    checks = []
    with psycopg.connect(disposable_database, autocommit=True) as other:
        other.execute("SET lock_timeout = '500ms'")

        def stopped(raw):
            checks.append(poll(r, db=other))
            ex.halt(other, r.binding)
            return r.exchange(raw)

        r.calls.clear()
        assert poll(r, peer=replace(r.peer, exchange=stopped)) == "pending"
        assert checks == ["busy"] and r.calls == ["GET"]
        assert ex.halted(r.db, r.binding) == "manual"


def test_lookup_rejects_fenced_and_wrong_peer(sibling):
    r = sibling
    interrupt(r)
    calls = r.calls.copy()
    with psycopg.connect(r.disposable_databases(), autocommit=True) as cold:
        data = ex.capture(r.db, r.binding)
        ex.initialize(cold, r.binding)
        ex.restore(cold, r.binding, data, sha256(data).hexdigest())
        with pytest.raises(ValueError):
            poll(r, db=cold)
    with pytest.raises(ValueError):
        poll(r, peer=replace(r.peer, daily=False))
    with pytest.raises(ValueError):
        poll(r, peer=replace(r.peer, account=r.command.asset))
    assert r.calls == calls


@pytest.mark.parametrize("fault", ["claim", "unrelated", "attempt", "during"])
def test_lookup_refuses_broken_history_before_or_during_lookup(sibling, fault):
    r = sibling
    assert r.step(r.cutoff) == "pending"
    r.calls.clear()

    def damage():
        if fault == "claim":
            return r.db.execute("DELETE FROM roth_execution.history WHERE event->>'kind'='stage'")
        if fault == "attempt":
            return r.db.execute("""
                UPDATE roth_execution.delivery SET attempted_at = attempted_at - interval '1 hour'
                WHERE request=%s
            """, (r.command.request,))
        return r.db.execute("UPDATE roth_execution.delivery SET attempted=true WHERE NOT attempted")

    def exchange(raw):
        if fault == "during":
            assert damage().rowcount > 0
        return r.exchange(raw)

    if fault != "during":
        assert damage().rowcount > 0
    with pytest.raises(ValueError):
        poll(r, peer=replace(r.peer, exchange=exchange))
    assert r.calls == (["GET"] if fault == "during" else [])
    assert ex.halted(r.db, r.binding) == "stage_integrity"


@pytest.mark.parametrize("fault", ["omitted", "wrong-request", "duplicate", "offset", "issued"])
def test_paired_capture_and_restart_require_the_same_complete_history(sibling, fault):
    r = sibling
    assert r.step(r.cutoff) == "pending"
    r.calls.clear()
    sequence, raw = r.db.execute("""
        SELECT sequence,event::text FROM roth_execution.history WHERE event->>'kind'='receipt'
    """).fetchone()
    receipt = json.loads(raw)
    if fault == "issued":
        assert r.db.execute("""
            UPDATE roth_execution.intents SET issued=issued+interval '1 microsecond' WHERE request=%s
        """, (r.command.request,)).rowcount == 1
    elif fault == "omitted":
        assert r.db.execute("DELETE FROM roth_execution.history WHERE sequence=%s", (sequence,)).rowcount == 1
    elif fault == "duplicate":
        r.db.execute("INSERT INTO roth_execution.history(account,event) VALUES (%s,%s)",
                     (r.binding.account, Jsonb(receipt)))
    else:
        if fault == "offset":
            shifted = r.last_fill.astimezone(timezone(timedelta(hours=1)))
            assert shifted == r.last_fill
            receipt["filled"] = shifted.isoformat()
        else:
            receipt["request"] = r.command.request
        assert r.db.execute("UPDATE roth_execution.history SET event=%s WHERE sequence=%s",
                            (Jsonb(receipt), sequence)).rowcount == 1
    with pytest.raises(ValueError):
        ex.capture(r.db, r.binding)
    with pytest.raises(ValueError):
        poll(r)
    assert not r.calls and ex.halted(r.db, r.binding) == "stage_integrity"


@pytest.mark.parametrize("status", ["canceled", "expired"])
def test_terminal_partial_cannot_be_retried_or_reclassified(sibling, status):
    r = sibling
    assert r.step(r.cutoff) == "pending"
    row = r.orders[broker.client_id(r.command)]
    r.now += READ
    row.update(status=status, filled_qty="1", filled_avg_price="100", filled_at=r.now.isoformat())
    r.calls.clear()
    assert poll(r) == "unknown" and ex.halted(r.db, r.binding) == "incomplete"
    assert poll(r) == "held" and r.calls == ["GET"]
    with psycopg.connect(r.disposable_databases(), autocommit=True) as cold:
        data = ex.capture(r.db, r.binding)
        ex.initialize(cold, r.binding)
        ex.restore(cold, r.binding, data, sha256(data).hexdigest())
        assert ex.capture(cold, r.binding) == data and ex.halted(cold, r.binding) == "incomplete"
        assert ex.status(cold, r.binding, r.command) == "unknown"
        assert ex._delivery(cold, r.command).seen.status == status
        assert ex.status(cold, r.binding, ex.lookup(cold, r.binding, r.plan)[2]) == "ready"
        with pytest.raises(ValueError):
            poll(r, db=cold)
    assert r.calls == ["GET"]


def test_lookup_checks_an_earlier_opening_issue_time(paired):
    r = paired
    targets = ("0", "0")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    r.now = r.earliest
    r.stage("idle", 0)
    assert poll(r) == "no_lookup"
    calls = r.calls.copy()
    assert r.db.execute("""
        UPDATE roth_execution.openings SET issued=issued+interval '1 microsecond' WHERE opening=%s
    """, (r.plan.close,)).rowcount == 1
    with pytest.raises(ValueError):
        ex.capture(r.db, r.binding)
    with pytest.raises(ValueError):
        poll(r)
    assert r.calls == calls and ex.halted(r.db, r.binding) == "stage_integrity"
