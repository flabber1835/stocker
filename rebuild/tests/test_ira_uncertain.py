"""The last simulated order exists at the peer but its response never reached the journal."""
from copy import deepcopy
from dataclasses import replace
from uuid import UUID

import pytest

from aegis_ira import checkpoint, dispatch, execution as ex, uncertain
from test_ira_acquisition import US
from test_ira_checkpoint import MARKET
from test_ira_dispatch import snapshot
from test_ira_execution import NOW
from test_ira_inventory import MS
from test_ira_reentry import exercise, forbidden, observations, pin, run, state
from test_ira_reentry_orders import _component
from test_ira_reentry_reads import _body


SENT = NOW + 100 * MS


def _last(exercise, *, partial=False):
    x = exercise(1)
    x.old = x.source

    def accept(order):
        order.update(account_id=str(x.binding.account), created_at=SENT.isoformat(),
                     submitted_at=SENT.isoformat(), filled_at=(SENT + 30 * MS).isoformat())
        if not partial:
            raise TimeoutError("lost after accepting the hypothetical order")

    x.peer.failure = accept
    if partial:
        x.peer.status = "partially_filled"
    reading = snapshot(1, plan_hash=x.evidence.plan_hash, approved_cap=x.binding.capital)
    # Distinguish the durable possible-delivery marker from the later physical handoff.
    ticks = iter((NOW, NOW, SENT, SENT + 40 * MS))
    assert dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, lambda: reading, ticks.__next__) == (
        "partial" if partial else "unknown")
    if partial:
        ex.halt(x.db, x.binding, "lost_receipt")
    pin(x, MARKET)
    x.pair = observations(x.plan, list(x.peer.orders.values()))
    return x


def _check(x, *, pair=None, read=None, source=None, active=None, restored=None, end=None):
    start = x.pair.window.start
    ticks = iter((start, start + 1500 * MS, end or start + 1700 * MS))
    return uncertain.compare_restore(active or x.db, restored or x.cold, x.binding, x.plan,
                                     source or x.source, read or (lambda: pair or x.pair), ticks.__next__)


def _unchanged(x, before):
    first, last = ex.lookup(x.db, x.binding, x.plan)
    for db in (x.db, x.cold):
        assert state(db) == ("lost_receipt", False, 0)
        assert ex.capture(db, x.binding) == before
        assert ex.status(db, x.binding, first) == "filled"
        assert ex.status(db, x.binding, last) == "unknown"
        with pytest.raises(ValueError):
            ex.previous(db, x.binding)
    assert x.cold.execute("SELECT account,digest FROM roth_execution.fence").fetchall() == [
        (x.binding.account, x.source.expected.tip.journal)]
    assert x.peer.calls == ["GET", "POST", "GET", "POST"]


def test_complete_candidate_on_an_independent_restore_stays_unknown(exercise):
    x = _last(exercise)
    before = ex.capture(x.db, x.binding)
    x.cold = x.fresh()
    checkpoint.recover(x.cold, x.binding, MARKET, expected=x.source.expected, **x.stores)
    saved = deepcopy(x.pair)
    store = x.source.objects.data.copy(), x.source.pins.latest(), x.source.pins.calls
    assert run(x, restored=True, read=forbidden) == "held"
    assert _check(x, end=x.pair.window.end) == _check(x) == "candidate_held"
    assert saved == x.pair
    assert store == (x.source.objects.data, x.source.pins.latest(), x.source.pins.calls)
    assert run(x, restored=True, read=forbidden) == "held"
    _unchanged(x, before)


def test_comparison_checks_both_independent_sweeps_and_account_facts(exercise):
    x = _last(exercise)
    before = ex.capture(x.db, x.binding)
    for which in ("first_orders", "second_orders"):
        for fault in ("missing", "extra", "different"):
            pair = deepcopy(x.pair)
            rows = getattr(pair, which).rows
            if fault == "missing":
                rows.pop()
            elif fault == "extra":
                rows.append(rows[1].copy())
            else:
                rows[1]["submitted_at"] = (SENT + US).isoformat()
            assert _check(x, pair=pair) == "held", (which, fault)
    assert _check(x, pair=replace(x.pair, second_orders=replace(
        x.pair.second_orders, rows=x.pair.first_orders.rows))) == "held"
    for fault in ("cash", "power", "position", "transfer", "fee", "missing", "prior", "activity"):
        pair = deepcopy(x.pair)
        for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
            account = _body(batch, "account")
            rows = _body(batch, "activities").rows
            if fault == "cash":
                account.update(cash="2.11")
            elif fault == "power":
                account.update(buying_power="2.09")
            elif fault == "position":
                _body(batch, "positions")[1].update(qty="44.98", qty_available="44.98")
            elif fault == "transfer":
                account.update(pending_transfer_out="0.01")
            elif fault == "fee":
                rows.append(dict(id="fee::1", activity_type="FEE", status="executed", currency="USD",
                                 date=str(x.plan.opening), order_id=sweep.rows[1]["id"], net_amount="-0.01"))
            elif fault == "missing":
                rows.pop()
            elif fault == "prior":
                # Matching substitutions in both histories and both activity pages are still wrong.
                sweep.rows[0]["id"] = rows[0]["order_id"] = str(UUID(int=9876))
            elif fault == "activity":
                rows[1]["price"] = "100.0000001"
        assert _check(x, pair=pair) == "held", fault
    _unchanged(x, before)


def test_activity_cannot_predate_execution_or_contradict_the_completed_order(exercise):
    x = _last(exercise)
    before = ex.capture(x.db, x.binding)
    for batch in x.pair.first, x.pair.second:
        for row in _body(batch, "activities").rows:
            row.update(status="executed", order_status="filled", created_at=row["transaction_time"])
    assert _check(x) == "candidate_held"
    for index in (0, 1):
        for change in (dict(status="canceled"), dict(order_status="canceled"),
                       dict(created_at="2026-12-31T14:34:59.999999999Z"),
                       dict(created_at=(x.pair.window.start + US).isoformat())):
            altered = deepcopy(x.pair)
            for batch in altered.first, altered.second:
                _body(batch, "activities").rows[index].update(change)
            assert _check(x, pair=altered) == "held", (index, change)
    for batch in x.pair.first, x.pair.second:
        _body(batch, "activities").rows[1].update(created_at="2026-12-31T14:35:00.129999999Z")
    assert _check(x) == "held"
    _unchanged(x, before)


def test_final_clock_cannot_substitute_the_checkpoint(exercise):
    x = _last(exercise)
    t = x.pair.window.start
    values = iter((t, t + 1500 * MS, t + 1700 * MS))

    def clock():
        now = next(values)
        if now == t + 1700 * MS:
            x.source.pins.anchor = None
        return now

    def read():
        for connection in x.db, x.cold:
            assert connection.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return x.pair

    assert uncertain.compare_restore(x.db, x.cold, x.binding, x.plan, x.source, read, clock) == "held"
    assert x.source.pins.anchor is None


def test_identity_time_and_economics_of_the_hypothetical_order(exercise):
    x = _last(exercise)
    before = ex.capture(x.db, x.binding)
    for change in (dict(account_id=None), dict(account_id=str(UUID(int=2))), dict(client_order_id="other"),
                   dict(created_at=None), dict(submitted_at=None), dict(status="partially_filled"),
                   dict(status="canceled"), dict(canceled_at=SENT.isoformat()), dict(notional="4500"),
                   dict(id=x.peer.first["id"]), dict(filled_at=None),
                   dict(created_at="2026-12-31T14:35:00.099999999Z"),
                   dict(submitted_at=(SENT - US).isoformat()),
                   dict(filled_avg_price="100.000000001")):
        pair = deepcopy(x.pair)
        for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
            order = sweep.rows[1]
            order.update(change)
            if change.get("account_id", True) is None:
                order.pop("account_id")
            _body(batch, "activities").rows[1].update(price=order["filled_avg_price"], order_id=order["id"])
        assert _check(x, pair=pair) == "held", change
    # The first execution may precede neither the handoff nor either order timestamp.
    pair = deepcopy(x.pair)
    for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
        order = sweep.rows[1]
        _body(batch, "activities").rows[1:] = [
            _component(order, "one", "1.99", "100", 43, SENT.isoformat()),
            _component(order, "two", "43", "100", 0, order["filled_at"]),
        ]
    assert _check(x, pair=pair) == "candidate_held"
    for sweep in pair.first_orders, pair.second_orders:
        sweep.rows[1]["created_at"] = (SENT + US).isoformat()
    assert _check(x, pair=pair) == "held"
    _unchanged(x, before)


def test_stale_or_replaced_evidence_cannot_produce_a_candidate(exercise):
    x = _last(exercise)
    before = ex.capture(x.db, x.binding)
    assert _check(x, source=x.old, read=forbidden) == "held"
    wrong = MARKET.model_copy(update={"shared_sha256": "f" * 64})
    assert _check(x, source=replace(x.source, market=wrong), read=forbidden) == "held"
    assert _check(x, active=x.cold, restored=x.db, read=forbidden) == "held"
    assert _check(x, restored=x.db, read=forbidden) == "held"
    assert _check(x, end=x.pair.window.end + US) == "held"
    assert _check(x, end=x.pair.clock.received) == "held"

    def fail():
        raise TimeoutError("private account details must stay inside the exercise")

    def discard():
        x.source.pins.anchor = None
        return x.pair

    assert _check(x, read=fail) == "held"
    assert _check(x, read=discard) == "held"
    assert _check(x, read=forbidden) == "held"
    x.source.pins.anchor = x.source.expected
    _unchanged(x, before)


def test_source_and_cold_ledger_must_both_still_match_at_return(exercise):
    x = _last(exercise)
    other = x.other()
    other.execute("SET lock_timeout = '1s'")

    def changed():
        other.execute("UPDATE roth_execution.gate SET halt='manual'")
        return x.pair

    assert _check(x, read=changed) == "held"
    assert state(x.db) == ("manual", False, 0)
    assert state(x.cold) == ("lost_receipt", False, 0)
    assert _check(x, read=forbidden) == "held"


@pytest.mark.parametrize("mode", ("unattempted", "partial", "terminal"))
def test_out_of_scope_intents_are_held_before_acquisition(exercise, mode):
    if mode == "partial":
        x = _last(exercise, partial=True)
    else:
        x = exercise(1 if mode == "unattempted" else 2)
        ex.halt(x.db, x.binding, "lost_receipt")
        pin(x, MARKET)
    before = ex.capture(x.cold, x.binding)
    calls = x.peer.calls.copy()
    assert _check(x, read=forbidden) == "held"
    assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == before
    assert x.peer.calls == calls
