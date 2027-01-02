"""First opening through the disarmed, checkpoint-bound sender. No network."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import psycopg
import pytest

from aegis_ira import broker, dispatch, execution as ex, order_wire, pacing
from aegis_sender import opening
from test_ira_defensive import Defensive
from test_ira_paired_dispatch import paired, READ_COST, MS, rotation
from test_ira_paired_faults import _veto
from test_ira_reentry_reads import _body
from test_ira_restart_lookup import interrupt, poll
from test_ira_stage_checkpoint import _ready


def _install(r, *, approval=None):
    # Preserve a separate pin. Recreate the rest of the sender at every step.
    r.approval = opening.seal(r.binding, r.plan, r.source) if approval is None else approval

    def advance(end):
        r.sampled = False

        def clock():
            return r.now if r.sampled else r.now - 1400 * MS

        return opening.step(r.db, r.binding, r.source, r.approval, r.peer, r.reader, clock, send_before=end,
                            eligible=r.permit)

    r.step = advance


@pytest.mark.parametrize("stocks", [19, 20])
def test_first_basket_from_anchor_through_reconnect_and_fenced_restore(paired, monkeypatch, stocks,
                                                                      disposable_database):
    r = paired
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES[:stocks])
    data, _ = rotation.mandate.model(date(2026, 12, 31), r.binding.first, 100, "a", "b")
    if stocks == 20:
        data["portfolio"]["book"]["cash"] = "0"
    r.prior_orders, r.prior_posts, r.offset, r.partials = [], [], 0, {}
    Defensive.prepare(r, data, None)
    r.qty = r.sold = D(0)
    r.charges = {"CAT": D(0), "SEC": D(0)}
    r.peer = order_wire.SimulatedOrders(r.binding.account, r.exchange, daily=True)
    r.now += timedelta(minutes=3)
    r.pacer = pacing.Pacer(r.plan.close, r.plan.opening, restart_at=r.now)
    group = r.claim()
    assert len(group) == stocks + 1 and group[-1].symbol == "BIL"
    assert r.plan.exposure == D(".55")
    _install(r)
    r.now += timedelta(seconds=7)
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        for index, cmd in enumerate(group):
            if index == 10:
                r.db.close()
                r.db = fresh
            r.now = max(r.now, r.earliest - rotation.READ) + 500 * MS
            r.post(cmd, r.fill(cmd), None)
        r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
        assert r.step(r.cutoff) == "confirmed"
        assert list(r.orders) == [broker.client_id(cmd) for cmd in group]
        assert r.calls.count("POST") == len(group) == len(r.positions)
        assert r.sweeps == len(group) + 1
        assert r.cash == r.power and r.cash + sum(r.positions.values()) * 100 + sum(r.charges.values()) == r.binding.capital
        assert r.step(r.cutoff) == "recheck"
        anchor = r.source
        with r.publish() as cold:
            assert ex.capture(cold, r.binding) == ex.capture(fresh, r.binding)
            assert ex.previous(cold, r.binding) == r.plan
            assert all(ex.status(cold, r.binding, cmd) == "filled" for cmd in group)
            with pytest.raises(ValueError):
                dispatch.lookup_pending(cold, r.binding, r.peer, lambda: r.now)
            assert r.source.expected.tip.prior == anchor.expected.digest
        assert r.calls.count("POST") == len(group)


@pytest.fixture
def started(paired):
    r = paired
    r.load(0)
    first, second, *_ = r.claim()
    _install(r)
    r.post(first, r.fill(first), None)
    _ready(r, second)
    return r


@pytest.mark.parametrize("fault", ["approval", "number", "archive", "market", "account", "binding", "revised"])
def test_new_pin_cannot_replace_approved_original(started, fault):
    r = started
    if fault == "approval":
        r.approval = "0" * 64
    elif fault == "number":
        r.source = replace(r.source, number="98765432101")
    elif fault == "archive":
        r.source.objects.data[r.source.expected.digest] += b"!"
    elif fault == "market":
        r.source = replace(r.source, market=r.market.model_copy(update={"shared_sha256": "f"*64}))
    elif fault == "account":
        r.peer = replace(r.peer, account=r.bill)
    elif fault == "binding":
        r.approval = opening.seal(r.binding.model_copy(update={"stock_return": None}), r.plan, r.source)
    else:
        lines = list(r.plan.lines)
        lines[-1] = lines[-1].model_copy(update={"buy": lines[-1].buy - D(".01")})
        r.approval = opening.seal(r.binding, r.plan.model_copy(update={"lines": tuple(lines)}), r.source)
    before = list(r.calls)
    assert r.step(r.cutoff) == "held"
    assert ex.halted(r.db, r.binding) == "checkpoint" and r.calls == before
    assert ex.status(r.db, r.binding, r.command) == "ready"


@pytest.mark.parametrize("change", ["pending_transfer_in", "pending_transfer_out", "planned"])
def test_transfer_between_purchases(started, change):
    def transfer(pair):
        if change == "planned":
            return replace(pair, transfer_planned=True)
        for batch in pair.first, pair.second:
            del _body(batch, "account")[change]
        return pair

    _veto(started, transfer, "transfer_review" if change == "planned" else "transfer_unknown")


@pytest.mark.parametrize("invalid", ["missing", "naive"])
def test_sender_needs_explicit_utc_reservation(started, invalid):
    r = started
    before = list(r.calls)
    end = None if invalid == "missing" else r.cutoff.replace(tzinfo=None)
    assert r.step(end) == "held" and r.calls == before
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert r.step(r.cutoff) == "held" and r.calls == before
    assert ex.status(r.db, r.binding, r.command) == "ready"


def test_sender_contention_and_operator_stop(started, disposable_database):
    r = started
    before = list(r.calls)
    with psycopg.connect(disposable_database, autocommit=True) as other:
        with ex._writer(other, r.binding) as owned:
            assert owned and r.step(r.cutoff) == "busy"
        ex.halt(other, r.binding)
    assert r.step(r.cutoff) == "held" and ex.halted(r.db, r.binding) == "manual"
    assert r.calls == before


def test_no_second_delivery_after_lost_response_or_archive(started, disposable_database):
    r = started
    row = interrupt(r)
    assert r.calls.count("POST") == 2
    r.db.close()
    r.source.pins.anchor = None
    with psycopg.connect(disposable_database, autocommit=True) as other:
        r.db = other
        r.calls.clear()
        assert r.step(r.cutoff) == "held"
        assert ex.halted(other, r.binding) == "checkpoint"
        key = broker.client_id(r.command)
        assert r.orders.pop(key) is row and poll(r) == "unknown"
        r.orders[key] = row
        assert poll(r) == "pending" and r.calls == ["GET", "GET"]
        assert ex.halted(other, r.binding) == "checkpoint"


def test_changed_bytes_after_preparation_never_reach_exchange(started, monkeypatch):
    r = started
    encode = order_wire._request
    changes = []

    def mutate(cmd, method):
        raw = encode(cmd, method)
        if method == "POST" and cmd == r.command and ex._delivery(r.db, cmd).attempted:
            changes.append(True)
            return raw + b" "
        return raw

    monkeypatch.setattr(order_wire, "_request", mutate)
    assert r.step(r.cutoff) == "unknown" and changes == [True]
    assert ex.halted(r.db, r.binding) == "lost_receipt"
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    # With the faulty encoder still installed, preparation itself now disagrees with the pin.
    assert r.step(r.cutoff) == "held" and changes == [True, True]
    assert poll(r) == "unknown"
    monkeypatch.setattr(order_wire, "_request", encode)
    assert r.step(r.cutoff) == "unknown" and ex.halted(r.db, r.binding) == "lost_receipt"
    assert r.calls.count("POST") == 1


@pytest.mark.parametrize("fault", ["pin", "confirmation", "stale", "reservation"])
def test_loss_during_final_comparison_prevents_confirmation(paired, monkeypatch, fault):
    r = paired
    r.load(0, ("0",))
    bill, = r.claim()
    _install(r)
    r.post(bill, r.fill(bill), None)
    r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
    confirm = ex._confirm
    inserted = []
    end = r.now + 300 * MS if fault == "reservation" else r.cutoff

    def lose(*args):
        confirm(*args)
        inserted.extend(r.db.execute("SELECT stage FROM roth_execution.confirmed").fetchall())
        if fault == "pin":
            r.source.pins.anchor = None
        elif fault == "confirmation":
            r.db.execute("UPDATE roth_execution.confirmed SET proof=%s", ("a" * 64,))
        elif fault == "reservation":
            r.now = end
        else:
            r.now += timedelta(seconds=1)

    monkeypatch.setattr(ex, "_confirm", lose)
    assert r.step(end) == "held" and inserted == [("buy",)]
    expected = "stage_evidence" if fault in ("stale", "reservation") else "checkpoint"
    assert ex.halted(r.db, r.binding) == expected
    assert r.db.execute("SELECT count(*) FROM roth_execution.confirmed").fetchone() == (0,)
    assert ex.status(r.db, r.binding, bill) == "filled" and r.calls.count("POST") == 1
