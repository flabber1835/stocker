"""Offline rotation vetoes before the first and each subsequent sale."""

from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, dispatch, execution as ex, guard, pacing
from aegis_ira.guard_exercise import sample
from test_ira_execution import BINDING, NOW, Fixture


TICK = timedelta(microseconds=1)


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        yield conn


def observed_at(reading, when):
    rows = tuple(row.model_copy(update=dict(observed=when)) for row in reading.inventory)
    return reading.model_copy(update=dict(observed=when, inventory=rows))


def permission(plan, binding, now):
    return dispatch.Permission(account=plan.account, mandate=binding.mandate, plan_hash=guard.fingerprint(plan),
                               observed=now, allowed=True)


def restored_stop(db, binding, disposable_databases, reason="proceeds_review"):
    assert ex.halted(db, binding) == reason
    archive = ex.capture(db, binding)
    with psycopg.connect(disposable_databases(), autocommit=True) as restored:
        ex.initialize(restored, binding)
        assert ex.restore(restored, binding, archive, sha256(archive).hexdigest()) == {
            "restored": True, "held": True, "trading": False,
        }
        assert ex.halted(restored, binding) == reason
        assert ex.capture(restored, binding) == archive


@pytest.mark.parametrize("reuse", [True, False], ids=["expected-proceeds", "settled-only"])
def test_first_sale_needs_room_for_the_entire_group(disposable_database, disposable_databases, reuse):
    plan, before, start = sample("sale")
    binding = BINDING.model_copy(update=dict(reuse_posted=reuse))
    # Both cases cover the two gross budgets but miss the one-cent group reserve.
    cash = D(0) if reuse else D("10000")
    bill = plan.lines[-1].model_copy(update=dict(raw_close=D(100)))
    plan = plan.model_copy(update=dict(lines=(*plan.lines[:-1], bill), cash=cash, power=cash,
                                       settled=cash, reuse_posted=reuse))
    before = before.model_copy(update=dict(cash=cash, power=cash, settled=cash, plan_hash=guard.fingerprint(plan)))
    assert guard.evaluate(plan, before, start).reason == "funding"
    eligible = permission(plan, binding, start) if reuse else None
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, binding)
        assert dispatch.begin(db, binding, plan, before, start, eligible=eligible) is None
        assert not db.execute("SELECT 1 FROM roth_execution.openings").fetchone()
        assert not db.execute("SELECT 1 FROM roth_execution.delivery").fetchone()
        restored_stop(db, binding, disposable_databases)


def first_exit(db, price, unsettled, exposure):
    plan, before, start = sample("sale")
    aaa, bbb, bill = plan.lines
    lines = (aaa.model_copy(update=dict(start=D(100), sell=D(100), buy=D(0), raw_close=D("50.003"))),
             bbb.model_copy(update=dict(buy=plan.capital * exposure)),
             bill.model_copy(update=dict(raw_close=D("50.003"))))
    plan = plan.model_copy(update=dict(lines=lines, cash=unsettled, power=unsettled, exposure=exposure))
    holdings = tuple(q.model_copy(update=dict(position=line.start)) for q, line in zip(before.inventory, lines))
    before = before.model_copy(update=dict(inventory=holdings, plan_hash=guard.fingerprint(plan),
                                           cash=unsettled, power=unsettled))
    assert guard.evaluate(plan, before, start).stage == "sell"

    def fill(order):
        if order["symbol"] == "AAA":
            order.update(filled_avg_price=price, filled_at=start.isoformat())
        else:
            order.update(id=str(UUID(int=9802)))

    peer = Fixture(failure=fill)
    first, second = dispatch.begin(db, BINDING, plan, before, start, eligible=permission(plan, BINDING, start))
    assert (first.symbol, second.symbol) == ("AAA", "BIL")
    assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: before, lambda: start,
                         eligible=lambda: permission(plan, BINDING, start)) == "filled"
    sale = guard.Sale(asset=aaa.asset, broker=UUID(int=9801), quantity=D(100),
                      gross=D(price) * 100, fee=D("0.20"), filled=start)
    net = sale.gross - sale.fee
    current = tuple(q.model_copy(update=dict(position=D(0) if q.asset == aaa.asset else q.position,
                                              observed=NOW)) for q in holdings)
    balance = unsettled + net
    after = before.model_copy(update=dict(cash=balance, power=balance, observed=NOW, inventory=current, sales=(sale,)))
    peer.status = "accepted"
    return plan, after, second, peer


@pytest.mark.parametrize(("price", "unsettled", "exposure", "can_continue"), [
    pytest.param("49.9900", D(0), D(1), False, id="slippage"),
    pytest.param("49.9989", D(0), D(1), False, id="short-one-cent-after-fee"),
    # The first isolates funding with sufficient NAV. The second isolates exposure with sufficient cash.
    pytest.param("49.9989", D(1), D(1), False, id="unsettled-cash-cannot-bridge-gap"),
    pytest.param("49.9989", D(0), D(".9"), False, id="sale-loss-reduces-exposure-ceiling"),
    pytest.param("49.9990", D(0), D(1), True, id="exact-net-boundary"),
    pytest.param("50.0100", D(0), D(1), True, id="favorable-fill"),
])
def test_next_sale_replaces_earlier_estimate_with_posted_net(
        db, disposable_databases, price, unsettled, exposure, can_continue):
    plan, after, second, peer = first_exit(db, price, unsettled, exposure)
    net = after.sales[0].gross - after.sales[0].fee
    assert (net + D("5000.30") >= D("10000")) is can_continue
    result = dispatch.step(db, BINDING, plan, peer.adapter, lambda: after, lambda: NOW,
                           eligible=lambda: permission(plan, BINDING, NOW))
    if can_continue:
        assert result == "pending" and ex.halted(db, BINDING) is None
        assert peer.calls == ["GET", "POST", "GET", "POST"]
    else:
        assert result == "held" and ex.status(db, BINDING, second) == "ready"
        assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: after, lambda: NOW,
                             eligible=lambda: permission(plan, BINDING, NOW)) == "held"
        assert peer.calls.count("POST") == 1
        restored_stop(db, BINDING, disposable_databases)


@pytest.mark.parametrize(("seconds_left", "allowed", "reason"), [
    (1, True, "rotation_capacity"),  # Original late sale, despite fresh evidence and permission.
    (109, True, "rotation_capacity"),
    (109, False, "proceeds_review"),
])
def test_late_rotation_creates_no_claim(db, disposable_databases, seconds_left, allowed, reason):
    plan, before, _ = sample("sale")
    end = guard.opening_window(plan.close, plan.opening)[1]
    when = end - timedelta(seconds=seconds_left)
    reading = observed_at(before, when)
    assert guard.evaluate(plan, reading, when).stage == "sell"
    eligible = permission(plan, BINDING, when) if allowed else None
    assert dispatch.begin(db, BINDING, plan, reading, when, eligible=eligible) is None
    assert not db.execute("SELECT 1 FROM roth_execution.openings").fetchone()
    assert not db.execute("SELECT 1 FROM roth_execution.delivery").fetchone()
    restored_stop(db, BINDING, disposable_databases, reason)


def test_last_microsecond_allows_sale_and_late_lookup_under_hold(db, disposable_databases):
    plan, before, _ = sample("sale")
    end = guard.opening_window(plan.close, plan.opening)[1]
    # A full quiet minute plus seven groups at claim, six once the claim has committed.
    claim = end - timedelta(seconds=109)
    cutoff = end - timedelta(seconds=102)
    assert pacing.rotation_cutoff(plan) == claim
    assert pacing.rotation_cutoff(plan, remaining_sales=1) == cutoff
    when = claim - TICK
    sale, = dispatch.begin(db, BINDING, plan, observed_at(before, when), when,
                           eligible=permission(plan, BINDING, when))
    when = cutoff - TICK
    peer = Fixture(status="accepted")
    assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: observed_at(before, when), lambda: when,
                         eligible=lambda: permission(plan, BINDING, when)) == "pending"
    assert ex.halted(db, BINDING) is None
    ex.halt(db, BINDING)
    peer.first.update(status="filled", filled_qty="100", filled_avg_price="100.003",
                      filled_at=(end - TICK).isoformat())
    for expected in ("filled", "held"):
        assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: pytest.fail("lookup only"),
                             lambda: end + TICK, eligible=lambda: pytest.fail("no permission needed"),
                             send_before=cutoff) == expected
    assert ex.status(db, BINDING, sale) == "filled"
    assert peer.calls == ["GET", "POST", "GET"]
    restored_stop(db, BINDING, disposable_databases, "manual")


@pytest.mark.parametrize(("phase", "reason"), [
    ("permission", "proceeds_review"),
    ("marker", "rotation_capacity"),
    ("committed", "rotation_capacity"),
    ("caller_committed", "stage_evidence"),
    ("encoding", "rotation_capacity"),
    ("caller", "stage_evidence"),
    ("freshness", "stage_evidence"),
])
def test_expiry_before_sale_preserves_possible_delivery(db, disposable_databases, monkeypatch, phase, reason):
    plan, before, start = sample("sale")
    sale, = dispatch.begin(db, BINDING, plan, before, start, eligible=permission(plan, BINDING, start))
    end = guard.opening_window(plan.close, plan.opening)[1]
    cutoff = end - timedelta(seconds=102)
    deadline = cutoff - timedelta(seconds=1) if phase in ("caller", "caller_committed") else end
    marked = phase not in ("marker", "permission")
    when = min(cutoff, deadline) - (TICK if marked else timedelta(0))
    if phase == "freshness":
        when -= guard.EVIDENCE_AGE
    reading = observed_at(before, when)
    peer = Fixture(status="accepted")
    original = broker.payload
    encoded = False

    def encode(intent):
        nonlocal encoded
        body = original(intent)
        encoded = True
        return body

    # An expiry at encoding must be detected by the final handoff, after both validations.
    def clock():
        if encoded or (phase in ("committed", "caller_committed") and ex._delivery(db, sale).attempted):
            return min(cutoff, deadline)
        return when

    eligible = None if phase == "permission" else lambda: permission(plan, BINDING, when)
    with monkeypatch.context() as patch:
        patch.setattr(broker, "payload", encode)
        assert dispatch.step(db, BINDING, plan, peer.adapter, lambda: reading, clock,
                             eligible=eligible, send_before=deadline) == "held"
    assert encoded == (phase in ("encoding", "caller", "freshness"))
    assert ex.status(db, BINDING, sale) == ("unknown" if marked else "ready")
    assert ex._delivery(db, sale).attempted_at == (when if marked else None)
    assert peer.calls == ["GET"]
    restored_stop(db, BINDING, disposable_databases, reason)
    result = dispatch.step(db, BINDING, plan, peer.adapter, lambda: pytest.fail("no new sale"),
                           lambda: end + TICK, eligible=lambda: pytest.fail("no permission needed"))
    assert result == ("unknown" if marked else "held")
    assert peer.calls == (["GET", "GET"] if marked else ["GET"])
    assert ex.halted(db, BINDING) == reason


@pytest.mark.parametrize("early", [True, False], ids=["last-microsecond", "too-late"])
def test_remaining_sale_only_counts_unfilled_suffix(db, disposable_databases, early):
    plan, after, second, peer = first_exit(db, "50.0100", D(0), D(1))
    end = guard.opening_window(plan.close, plan.opening)[1]
    # One remaining sale, confirmation, a new claim, one replacement and confirmation.
    cutoff = end - timedelta(seconds=95)
    assert pacing.rotation_cutoff(plan, remaining_sales=1) == cutoff
    when = cutoff - TICK if early else cutoff
    result = dispatch.step(db, BINDING, plan, peer.adapter, lambda: observed_at(after, when), lambda: when,
                           eligible=lambda: permission(plan, BINDING, when))
    if early:
        assert result == "pending" and ex.halted(db, BINDING) is None
        assert peer.calls == ["GET", "POST", "GET", "POST"]
    else:
        assert result == "held" and ex.status(db, BINDING, second) == "ready"
        assert peer.calls == ["GET", "POST", "GET"]
        restored_stop(db, BINDING, disposable_databases, "rotation_capacity")
