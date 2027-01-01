"""A burst on one synthetic order can consume slack without losing its receipts."""

from datetime import timedelta
import json

import psycopg
import pytest

from aegis_ira import broker, checkpoint, dispatch, execution as ex, guard_recovery, pacing
from stocker_batch.postgres import canonical_json
from test_ira_roundtrip import account, invested, POSTING, PRICE, READ, READ_COST, STOCKS


FORMATION = 1 + 20 * 5 + 150
POLL = timedelta(milliseconds=250)


def _fill(run, cmd, parts=8, *, halt=False):
    """Reserve a lookup, submission, each cumulative update and one duplicate poll."""
    run.command = cmd
    start = run.pacer.reserve(max(run.now, run.earliest - READ), READ_COST + 2 + parts + 1,
                              READ + (parts + 1) * POLL + POSTING)
    run.now = start + READ
    end = run.now + (parts + 1) * POLL + POSTING
    before = len(run.calls)
    assert run.step(end) == "pending"
    row = run.orders[broker.client_id(cmd)]
    quantity = cmd.size if cmd.side == "sell" else cmd.size / PRICE
    for i in range(1, parts + 1):
        run.now += POLL
        row.update(status="filled" if i == parts else "partially_filled",
                   filled_qty=format(quantity * i / parts, "f"), filled_avg_price="100",
                   filled_at=run.now.isoformat())
        assert run.step(end) == ("filled" if i == parts else "partial")
        if i == parts - 1:
            if halt:
                ex.halt(run.db, run.binding)
            run.now += POLL
            assert run.step(end) == "partial"
    assert run.calls[before:] == ["GET", "POST"] + ["GET"] * (parts + 1)
    run.earliest = run.now + timedelta(milliseconds=10409)
    run.last_fill = run.now
    run.count += 1
    run.post(cmd, quantity, None)
    assert run.now == end


def _restore(run, count, reason):
    image = ex.capture(run.db, run.binding)
    previous = run.source.expected if run.source else None
    with psycopg.connect(run.disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, run.binding)
        anchor = checkpoint.publish(run.db, cold, run.binding, run.market, expected=previous, **run.stores)
    assert anchor.tip.events == count and anchor == run.stores["pins"].latest()
    with psycopg.connect(run.disposable_databases(), autocommit=True) as restored:
        ex.initialize(restored, run.binding)
        result = checkpoint.recover(restored, run.binding, run.market, expected=anchor, **run.stores)
        assert result == {"restored": True, "held": True, "trading": False}
        assert ex.halted(restored, run.binding) == reason
        assert ex.capture(restored, run.binding) == image
        if reason is None:
            assert ex.previous(restored, run.binding) == run.plan


def _blocked(run, prior, *, manual=False):
    commands = run.claim()
    assert len(commands) == 20
    _fill(run, commands[0], halt=manual)
    calls = run.calls.copy()
    run.command = commands[1]
    start = run.pacer.reserve(max(run.now, run.earliest - READ), READ_COST + 2, READ + POLL)
    run.now = start + READ
    assert run.step(run.now + POLL) == "held"
    reason = "manual" if manual else "recovery_capacity"
    assert run.calls == calls and ex.halted(run.db, run.binding) == reason
    image = json.loads(ex.capture(run.db, run.binding))
    assert {d["request"] for d in image["delivery"] if not d["attempted"]} == {c.request for c in commands[1:]}
    receipts = image["history"]["history"][prior + 1:]
    assert [item["outcome"] for item in receipts] == ["partial"] * 7 + ["filled"]
    assert all(item["request"] == commands[0].request for item in receipts)
    _restore(run, prior + 9, reason)


def test_compound_burst_holds_before_the_next_order_and_restores(account, monkeypatch):
    account.opening(0)
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", FORMATION)
    _blocked(account, 0)


def test_manual_stop_allows_pending_lookups_and_survives_recovery(account, monkeypatch):
    account.opening(0)
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", FORMATION)
    _blocked(account, 0, manual=True)


@pytest.mark.parametrize("reply", ["filled", "lost", "crash"])
def test_compound_stop_commits_during_post_and_survives_recovery(account, disposable_database, reply):
    run = account
    run.opening(0)
    first, sibling, *_ = run.claim()
    run.command = first
    quantity = first.size / PRICE
    run.now = run.pacer.reserve(run.earliest - READ, READ_COST + 2, READ + POLL) + READ
    attempt = run.now
    checks = []

    with (psycopg.connect(disposable_database, autocommit=True) as operator,
          psycopg.connect(disposable_database, autocommit=True) as observer):
        for db in (operator, observer):
            db.execute("SET lock_timeout = '200ms'")

        def stalled(method, path, body):
            result = run.wire(method, path, body)
            if method != "POST":
                return result
            # The peer has accepted the order. Its response is still outstanding.
            try:
                ex.halt(operator, run.binding)
                checks.append(ex.halted(observer, run.binding))
                ex.halt(observer, run.binding, "second_stop")
                checks.append(ex.halted(operator, run.binding))
                checks.append(dispatch.step(observer, run.binding, run.plan, run.peer, run.evidence, lambda: run.now))
            except psycopg.errors.LockNotAvailable:
                pytest.fail("The in-flight POST blocked the operator")
            run.now += POLL
            row = run.orders[broker.client_id(first)]
            row.update(status="filled", filled_qty=format(quantity, "f"), filled_avg_price="100",
                       filled_at=run.now.isoformat())
            if reply == "crash":
                raise KeyboardInterrupt
            if reply == "lost":
                raise TimeoutError
            return 200, canonical_json(row)

        run.peer = broker.synthetic(run.binding.account, stalled)
        if reply == "crash":
            with pytest.raises(KeyboardInterrupt):
                run.step(attempt + POLL)
        else:
            assert run.step(attempt + POLL) == ("filled" if reply == "filled" else "unknown")
    assert checks == ["manual", "manual", "busy"]
    assert run.calls == ["GET", "POST"]
    run.post(first, quantity, None)

    with psycopg.connect(disposable_database, autocommit=True) as restarted:
        run.db = restarted
        run.peer = broker.synthetic(run.binding.account, run.wire)
        assert ex.halted(restarted, run.binding) == "manual"
        assert ex._delivery(restarted, first).attempted_at == attempt
        if reply != "filled":
            assert ex.status(restarted, run.binding, first) == "unknown"
            run.pacer = pacing.Pacer(run.plan.close, run.plan.opening, restart_at=run.now)
            run.now = run.pacer.reserve(run.now, 1, POLL) + POLL
            assert run.step(run.cutoff) == "filled"
        assert ex.status(restarted, run.binding, first) == "filled"
        run.command = sibling
        assert run.step(run.cutoff) == "held"
        assert ex.status(restarted, run.binding, sibling) == "ready"
        assert run.calls == ["GET", "POST"] + (["GET"] if reply != "filled" else [])
        _restore(run, 2, "manual")


def test_remaining_sales_must_still_reserve_the_bill_purchase(invested, monkeypatch):
    invested.opening(1)
    assert invested.source.expected.tip.events == 41
    # Dropping the replacement stage and its five receipts would incorrectly allow sale two.
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", 41 + 2 + 21 * 5 + 150)
    _blocked(invested, 41)


def test_last_order_may_consume_slack_then_confirm_and_restore(account, monkeypatch):
    run = account
    run.opening(0)
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", FORMATION)
    group = run.claim()
    assert len(group) == 20
    for cmd in group[:-1]:
        _fill(run, cmd, parts=5)
    _fill(run, group[-1])
    run.now = run.pacer.reserve(run.now, READ_COST, READ) + READ
    assert run.step(run.cutoff) == "confirmed"
    run.confirmed(STOCKS, 20)
    assert run.calls.count("POST") == 20
    _restore(run, 1 + 19 * 5 + 8, None)
