"""The same offline sender owns later paired orders and no-order confirmations."""
from datetime import timedelta
from decimal import Decimal as D

import psycopg
import pytest

from aegis_ira import broker, dispatch, execution as ex, pacing
from aegis_sender import opening
import test_ira_daily_fees as daily
from test_ira_fixed_sale import fixed, TARGETS, RETAINED
from test_ira_paired_dispatch import MS, READ_COST, rotation
from test_ira_reentry_reads import _body
from test_ira_restart_lookup import interrupt, poll
from test_ira_sender_opening import _install
from test_ira_stage_checkpoint import _ready


def _claim(r, side):
    prior = r.source.expected if r.source else None
    group = r.claim()
    assert group is not None and all(c.side == side for c in group)
    if not group:
        assert side == "idle"
        with r.publish() as cold:
            assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding)
    if prior is None:
        _install(r)
    else:
        r.prior = prior
        _install(r, approval=opening.seal_next(r.binding, r.plan, r.source, previous=prior, side=side))
    return group


def _confirm(r):
    r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
    assert r.step(r.cutoff) == "confirmed"


def _stage(r, side, count):
    group = _claim(r, side)
    assert len(group) == count
    for cmd in group:
        r.post(cmd, r.fill(cmd), None)
    _confirm(r)
    return group


def _restore(r):
    with r.publish() as cold:
        assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding)
        assert ex.halted(cold, r.binding) == ex.halted(r.db, r.binding)
        assert cold.execute("SELECT COUNT(*) FROM roth_execution.fence").fetchone() == (1,)


def test_same_sender_for_formation_defense_return_and_idle(fixed, disposable_database):
    r = fixed
    targets = ("1", "0", "1", "1")
    r.load(0, targets)
    _stage(r, "buy", 20)
    r.db.close()
    for index in (1, 2):
        with psycopg.connect(disposable_database, autocommit=True) as seller:
            r.db = seller
            r.load(index, targets)
            sales = _stage(r, "sell", 20 if index == 1 else 1)
            assert {q.asset: q.size for q in sales} == {l.asset: l.sell for l in r.plan.lines if l.sell}
            sale_pin = r.approval
            available = r.cash
        with psycopg.connect(disposable_database, autocommit=True) as buyer:
            r.db = buyer
            buys = _stage(r, "buy", 1 if index == 1 else 20)
            assert sale_pin != r.approval
            assert sum(q.size for q in buys) <= available
            assert set(r.positions) == ({"BIL"} if index == 1 else rotation.STOCKS)
            assert r.cash == r.power >= 0 and ex.previous(r.db, r.binding) == r.plan
            assert ex.lookup(r.db, r.binding, r.plan) == (*sales, *buys)
            _restore(r)
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        r.db = fresh
        assert len(r.orders) == r.calls.count("POST") == 62
        before = r.calls.copy()
        r.load(3, targets)
        r.now = r.earliest
        _stage(r, "idle", 0)
        assert r.calls == before and ex.previous(fresh, r.binding) == r.plan
        assert ex.halted(fresh, r.binding) is None
        _restore(r)


@pytest.fixture
def sale(fixed):
    r = fixed
    r.load(0, TARGETS)
    _stage(r, "buy", 1)
    r.load(1, TARGETS)
    bill, = _claim(r, "sell")
    assert bill.symbol == "BIL"
    r.command = bill
    return r


def _sold(r):
    r.post(r.command, r.fill(r.command), None)
    _confirm(r)


def test_late_replacement_claim_preserves_only_the_sale(sale):
    r = sale
    _sold(r)
    r.now = r.cutoff - timedelta(seconds=100)
    assert r.claim() is None and ex.halted(r.db, r.binding) == "rotation_capacity"
    assert ex.lookup(r.db, r.binding, r.plan) == (r.command,)
    assert r.calls.count("POST") == 2
    _restore(r)


@pytest.mark.parametrize("filled,seconds", [(0, 100), (10, 80), (19, 100)])
def test_pause_charges_only_remaining_purchases(sale, filled, seconds):
    r = sale
    _sold(r)
    buys = _claim(r, "buy")
    assert len(buys) == 20
    for cmd in buys[:filled]:
        r.post(cmd, r.fill(cmd), None)
    r.now = r.cutoff - timedelta(seconds=seconds)
    _ready(r, buys[filled])
    posts = r.calls.count("POST")
    if filled == 19:
        assert r.step(r.cutoff) == "pending" and r.calls.count("POST") == posts + 1
        return
    assert r.cutoff - r.now < (19 - filled) * 10409 * MS
    assert r.step(r.cutoff) == "held" and r.calls.count("POST") == posts
    assert ex.halted(r.db, r.binding) == "rotation_capacity"
    assert ex.status(r.db, r.binding, buys[filled]) == "ready"
    _restore(r)


@pytest.mark.parametrize("after_marker", [False, True])
def test_replacement_deadline_at_attempt_and_handoff(sale, monkeypatch, after_marker):
    r = sale
    _sold(r)
    buys = _claim(r, "buy")
    r.command = buys[0]
    deadline = pacing.replacement_window(r.plan).handoff_before(len(buys))
    r.now = deadline - timedelta(microseconds=1) if after_marker else deadline
    elapsed = 0
    permit = r.permit

    def delay():
        nonlocal elapsed
        if ex._delivery(r.db, r.command).attempted:
            elapsed = 1  # Round one nanosecond up to the exclusive cutoff.
        return permit()

    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
    r.permit = delay
    assert r.step(r.cutoff) == "held"
    assert ex.halted(r.db, r.binding) == "rotation_capacity"
    assert ex.status(r.db, r.binding, r.command) == ("unknown" if after_marker else "ready")
    if after_marker:
        r.now = r.cutoff
        assert poll(r) == "unknown"
    assert r.calls.count("POST") == 2


def test_idle_approval_cannot_seal_a_sale(sale):
    r = sale
    with pytest.raises(ValueError):
        opening.seal_next(r.binding, r.plan, r.source, previous=r.prior, side="idle")
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert r.calls.count("POST") == 1


def test_posted_proceeds_determine_the_sealed_stock_basket(sale, monkeypatch):
    r = sale
    with monkeypatch.context() as patch:
        patch.setattr(daily, "PRICE", D(95))
        _sold(r)
    assert r.positions == {"BIL": RETAINED} and r.cash == D("65311.18")
    buys = _stage(r, "buy", 20)
    assert [q.size for q in buys] == [D("3264.56")] * 8 + [D("3264.55")] * 12
    assert r.cash == r.power == D("20.10")
    assert len(r.orders) == r.calls.count("POST") == 22
    assert not ex.halted(r.db, r.binding)
    _restore(r)


@pytest.mark.parametrize("fault", ["side", "older", "predecessor", "plan", "same_plan_sale_pin"])
def test_purchase_needs_an_independent_approval(sale, fault):
    r = sale
    earlier, sell_pin = r.prior, r.approval
    _sold(r)
    first, *_ = _claim(r, "buy")
    assert r.approval != sell_pin
    if fault == "same_plan_sale_pin":
        r.approval = sell_pin
        _ready(r, first)
        calls = r.calls.copy()
        assert r.step(r.cutoff) == "held" and r.calls == calls
        assert ex.halted(r.db, r.binding) == "checkpoint"
        return
    prior = earlier if fault == "older" else r.prior
    plan = r.plan
    if fault == "predecessor":
        r.source.objects.data[prior.digest] += b"x"
    if fault == "plan":
        plan = plan.model_copy(update={"lineage": "b" * 64})
        assert plan != r.plan
    with pytest.raises(ValueError):
        opening.seal_next(r.binding, plan, r.source, previous=prior, side="sell" if fault == "side" else "buy")
    assert ex.status(r.db, r.binding, first) == "ready"
    assert r.calls.count("POST") == 2


@pytest.mark.parametrize("phase", ["sell", "buy"])
@pytest.mark.parametrize("after_marker", [False, True])
def test_eligibility_is_fresh_before_each_individual_handoff(sale, phase, after_marker):
    r = sale
    if phase == "buy":
        _sold(r)
        first, *_ = _claim(r, "buy")
    else:
        first = r.command
    _ready(r, first)
    original, posts, checks = r.permit, r.calls.count("POST"), []

    def eligible():
        checks.append(ex._delivery(r.db, first).attempted)
        return original() if after_marker and not checks[-1] else None

    r.permit = eligible
    assert r.step(r.cutoff) == "held" and r.calls.count("POST") == posts
    assert checks == ([False, True] if after_marker else [False])
    assert ex.halted(r.db, r.binding) == "proceeds_review"
    assert ex.status(r.db, r.binding, first) == ("unknown" if after_marker else "ready")
    r.permit = original
    assert r.step(r.cutoff) == ("unknown" if after_marker else "held")
    assert r.calls.count("POST") == posts and ex.halted(r.db, r.binding) == "proceeds_review"


@pytest.mark.parametrize("change", ["transfer", "permission", "broker", "amount", "same-net", "time"])
def test_no_replacement_from_unproven_sales(sale, change, disposable_database):
    r = sale
    _sold(r)
    read, permit, original = r.evidence, r.permit, r.sales
    if change == "transfer":
        r.evidence = lambda: read().model_copy(update={"pending_transfer": True})
    elif change == "permission":
        r.permit = lambda: None
    else:
        posted, = r.sales
        delta = {
            "broker": {"broker": r.binding.account},
            "amount": {"gross": posted.gross + D(".01")},
            "same-net": {"gross": posted.gross + D(".01"), "fee": posted.fee + D(".01")},
            "time": {"filled": posted.filled + MS},
        }[change]
        r.sales = [posted.model_copy(update=delta)]
    assert r.claim() is None
    reason = "transfer_review" if change == "transfer" else "proceeds_review"
    r.db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        r.db = fresh
        r.evidence, r.permit, r.sales = read, permit, original
        assert ex.halted(fresh, r.binding) == reason
        with pytest.raises(ValueError):
            r.claim()
        assert ex.lookup(fresh, r.binding, r.plan) == (r.command,)
        assert r.calls.count("POST") == 2
        _restore(r)


def test_unknown_transfer_during_first_replacement(sale):
    r = sale
    _sold(r)
    first, *_ = _claim(r, "buy")
    _ready(r, first)
    original = r.fetch

    def fetch():
        pair, evidence = original()
        for batch in pair.first, pair.second:
            del _body(batch, "account")["pending_transfer_out"]
        return pair, evidence

    r.fetch = fetch
    assert r.step(r.cutoff) == "held" and ex.halted(r.db, r.binding) == "transfer_unknown"
    assert r.calls.count("POST") == 2 and ex.status(r.db, r.binding, first) == "ready"
    _restore(r)


def test_sale_without_replacement_does_not_require_proceeds_permission(fixed, monkeypatch):
    r = fixed
    targets = ("1", "1")
    r.load(0, targets)
    _stage(r, "buy", 20)
    model = rotation.mandate.model

    def exiting(*args):
        data, market = model(*args)
        first = data["portfolio"]["book"]["holdings"][0]
        first["exit_reason"] = "review"
        mark = data["marks"][first["security_id"]]
        data["assets"] = [a for a in data["assets"] if a["symbol"] != mark["symbol"]]
        return data, market

    monkeypatch.setattr(rotation.mandate, "model", exiting)
    r.load(1, targets)
    assert not any(q.buy for q in r.plan.lines)
    r.permit = lambda: None
    exit_order, = _stage(r, "sell", 1)
    assert exit_order.symbol not in r.positions and len(r.positions) == 19
    assert ex.previous(r.db, r.binding) == r.plan and r.calls.count("POST") == 21
    assert r.db.execute("SELECT stage FROM roth_execution.confirmed WHERE opening=%s",
                        (r.plan.opening,)).fetchall() == [("sell",)]
    _restore(r)


def test_lost_replacement_response_cannot_send_the_next_purchase(sale, disposable_database):
    r = sale
    _sold(r)
    first, second, *_ = _claim(r, "buy")
    _ready(r, first)
    row = interrupt(r)
    assert row is r.orders[broker.client_id(first)]
    r.db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        r.db = fresh
        r.source.pins.anchor = None
        before = len(r.calls)
        assert r.step(r.cutoff) == "held" and poll(r) == "pending"
        assert ex.halted(fresh, r.binding) == "checkpoint"
        assert r.calls[before:] == ["GET"] and r.calls.count("POST") == 3
        assert ex.status(fresh, r.binding, second) == "ready"


@pytest.mark.parametrize("phase", ["rotation", "buy", "idle"])
@pytest.mark.parametrize("fault", ["archive", "proof", "deadline"])
def test_every_confirmation_is_bound_to_its_own_checkpoint(sale, phase, fault, monkeypatch):
    r = sale
    if phase == "rotation":
        r.post(r.command, r.fill(r.command), None)
    else:
        _sold(r)
        buys = _claim(r, "buy")
        for cmd in buys:
            r.post(cmd, r.fill(cmd), None)
        if phase == "idle":
            _confirm(r)
            r.load(2, TARGETS)
            r.now = r.earliest
            assert not _claim(r, "idle")
    r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
    calls = r.calls.copy()
    confirm = ex._confirm
    inserted = []
    end = r.now + 300 * MS if fault == "deadline" else r.cutoff

    def lose(db, plan, stage, *args):
        confirm(db, plan, stage, *args)
        inserted.append(stage)
        if fault == "archive":
            r.source.pins.anchor = None
        elif fault == "proof":
            r.db.execute("UPDATE roth_execution.confirmed SET proof=%s WHERE opening=%s AND stage=%s",
                         ("a"*64, plan.opening, stage))
        else:
            r.now = end

    monkeypatch.setattr(ex, "_confirm", lose)
    assert r.step(end) == "held" and inserted == [phase]
    assert ex.halted(r.db, r.binding) == ("stage_evidence" if fault == "deadline" else "checkpoint")
    assert r.calls == calls
    assert r.db.execute("SELECT stage FROM roth_execution.confirmed WHERE opening=%s",
                        (r.plan.opening,)).fetchall() == ([("rotation",)] if phase == "buy" else [])
