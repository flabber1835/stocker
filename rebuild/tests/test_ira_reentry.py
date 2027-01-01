"""Fresh account verification and interrupted finalization in disposable PostgreSQL."""
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from aegis_ira import acquisition as acq, broker, checkpoint, dispatch, execution as ex, guard, inventory
from aegis_ira import pacing, reentry, reentry_reads as reads, vault
from stocker_batch.planning import closing_calendar
from test_ira_acquisition import US
from test_ira_capital import formation, following
from test_ira_checkpoint import MARKET, Objects, Pins
from test_ira_dispatch import snapshot
from test_ira_execution import NOW, POSITIONS, Fixture
from test_ira_inventory import MS, NUMBER, read as template
from test_ira_reentry_orders import _component
from test_ira_reentry_reads import _body


BILL = guard.Asset(asset=UUID(int=103), symbol="BIL")


def observations(plan, orders, positions=POSITIONS, cash="2.10"):
    t = guard.opening_window(plan.close, plan.opening)[1]
    calendar = closing_calendar(plan.close)
    since = calendar.session_close(plan.close).to_pydatetime()
    held = [dict(template().positions[0], asset_id=str(a), symbol=s, qty=str(q), qty_available=str(q))
            for (a, s), q in positions.items()]
    assets = [dict(template().assets[0], id=str(line.asset), symbol=line.symbol) for line in plan.lines]
    fills = [_component(o, o["id"], o["filled_qty"], o["filled_avg_price"], D(0), o["filled_at"])
             for o in orders]

    def sample(start):
        initial = template()
        account = dict(initial.account, id=str(plan.account), cash=cash, buying_power=cash,
                       equity=str(D(cash) + 9998), long_market_value="9998")
        bodies = dict(configuration=initial.configuration, positions=held, orders=[],
                      activities=inventory.Page(None, fills), directory=assets)
        head = acq.Reply("account", start, start + 100*MS, account)
        rest = tuple(acq.Reply(k, head.received, start + 500*MS, deepcopy(v)) for k, v in bodies.items())
        return acq.Batch(since, (head, *rest)), reads.AllOrders(since, head.received, start + 450*MS,
                                                               deepcopy(orders))

    first, before = sample(t)
    second, after = sample(t + 600*MS)
    clock = acq.Reply("clock", t + 1200*MS, t + 1400*MS, dict(
        timestamp=(t + 1300*MS).isoformat(), is_open=True,
        next_open=calendar.session_open(calendar.next_session(plan.opening)).isoformat(),
        next_close=calendar.session_close(plan.opening).isoformat()))
    window = pacing.Window(t, t + 2000*MS, 1, len(assets), True, 15)
    return reads.Pair(first, second, before, after, clock, window, False)


def forbidden():
    pytest.fail("unexpected acquisition")


@pytest.fixture
def exercise(disposable_databases):
    binding, plan, evidence = formation()
    with ExitStack() as stack:
        def connect(dsn):
            return stack.enter_context(psycopg.connect(dsn, autocommit=True))

        def fresh(dsn=None):
            db = connect(dsn or disposable_databases())
            ex.initialize(db, binding)
            return db

        # psycopg redacts authentication from db.info.dsn. Keep the disposable
        # fixture's original connection string for the concurrent writer.
        primary = disposable_databases()
        db = fresh(primary)
        peer = Fixture()
        stores = dict(objects=Objects(), pins=Pins())

        def build(steps=2):
            dispatch.begin(db, binding, plan, evidence, NOW)
            for i in range(steps):
                def read():
                    return snapshot(i, plan_hash=evidence.plan_hash, approved_cap=binding.capital)
                assert dispatch.step(db, binding, plan, peer.adapter, read, lambda: NOW) == (
                    "filled" if i < 2 else "confirmed")
            x = SimpleNamespace(binding=binding, db=db, fresh=fresh, peer=peer, stores=stores,
                                plan=plan, evidence=evidence, other=lambda: connect(primary))
            pin(x, MARKET)
            x.pair = observations(plan, list(peer.orders.values()))
            return x
        yield build


def pin(x, market):
    x.cold = x.fresh()
    anchor = checkpoint.publish(x.db, x.cold, x.binding, market, expected=x.stores["pins"].latest(), **x.stores)
    x.source = reentry.Source(market, anchor, number=NUMBER, bill=BILL, **x.stores)


def run(x, *, restored=False, read=None, end=None, target=None):
    t = x.pair.window.start
    clock = iter((t, t + 1500*MS, end or t + 1700*MS)).__next__
    func = reentry.compare_restore if restored else reentry.reconcile
    return func(target or (x.cold if restored else x.db), x.binding, x.plan, x.source,
                read or (lambda: x.pair), clock)


def state(db):
    return db.execute("""SELECT halt,armed,(SELECT count(*) FROM roth_execution.confirmed)
                         FROM roth_execution.gate""").fetchone()


@pytest.mark.parametrize("steps", [2, 3])
def test_recovery_only_supplies_missing_confirmation_and_never_submits(exercise, steps):
    x = exercise(steps)
    assert x.peer.calls.count("POST") == 2
    old = ex.capture(x.db, x.binding)
    calls = x.peer.calls.copy()
    assert dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, forbidden,
                         lambda: x.pair.window.start) == "recheck"
    assert run(x, restored=True) == "matched_held"
    assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == old
    assert run(x, end=x.pair.window.end) == ("confirmed" if steps == 2 else "matched")
    assert ex.previous(x.db, x.binding) == x.plan and state(x.db) == (None, False, 1)
    assert (ex.capture(x.db, x.binding) == old) == (steps == 3)
    prior = x.source.expected
    pin(x, MARKET)
    assert (prior == x.source.expected) == (steps == 3)
    assert run(x) == "matched" and run(x, restored=True) == "matched_held"
    assert x.peer.calls == calls
    assert NUMBER not in repr(x.source)


@pytest.mark.parametrize("sale", [False, True], ids=["idle", "sell"])
def test_recovered_confirmation_must_reach_the_independent_checkpoint(exercise, sale):
    x = exercise(2)
    stale = x.source
    calls = x.peer.calls.copy()
    assert run(x) == "confirmed"
    assert state(x.cold) == (None, False, 0) and state(x.db) == (None, False, 1)
    image = ex.capture(x.db, x.binding)
    plan, evidence, stamp = following(x.plan, x.evidence, D("2.10"))
    if sale:
        first, second = plan.lines
        plan = plan.model_copy(update=dict(lines=(first.model_copy(update=dict(sell=first.start)), second)))
        evidence = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(plan)))
    assert guard.evaluate(plan, evidence, stamp).stage == ("sell" if sale else "idle")

    def refuse(source, db):
        with pytest.raises(ValueError):
            dispatch.begin_next(db, x.binding, plan, lambda: evidence, lambda: stamp, checkpoint_source=source)
        assert ex.capture(db, x.binding) == image and x.peer.calls == calls

    # Even the actual latest pin is insufficient if it predates confirmation.
    refuse(stale, x.db)
    refuse(None, x.db)
    pin(x, MARKET)
    assert x.source.expected != stale.expected and ex.capture(x.cold, x.binding) == image
    refuse(x.source, x.cold)
    refuse(stale, x.db)
    refuse(replace(x.source, market=MARKET.model_copy(update=dict(lineage="0" * 64))), x.db)
    corrupt = Objects()
    corrupt.put_if_absent(x.source.expected.digest, b"damaged")
    refuse(replace(x.source, objects=corrupt), x.db)
    commands = dispatch.begin_next(x.db, x.binding, plan, lambda: evidence, lambda: stamp,
                                   checkpoint_source=x.source)
    assert len(commands) == int(sale) and x.peer.calls == calls
    assert ex.capture(x.cold, x.binding) == image


def test_confirm_idle_after_an_invested_opening_without_reusing_yesterdays_orders(exercise):
    x = exercise(3)
    x.plan, ev, stamp = following(x.plan, x.evidence, D("2.10"))
    assert dispatch.begin_next(x.db, x.binding, x.plan, lambda: ev, lambda: stamp,
                               checkpoint_source=x.source) == ()
    x.pair = observations(x.plan, [])
    pin(x, vault.Market(close=x.plan.close, lineage=x.plan.lineage, shared_sha256="e"*64))
    assert dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, forbidden,
                         lambda: x.pair.window.start) == "recheck"
    assert run(x, restored=True) == "matched_held"
    assert run(x) == "confirmed"
    assert state(x.db) == (None, False, 2)
    assert dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, forbidden, lambda: stamp) == "confirmed"
    assert x.peer.calls.count("POST") == 2


@pytest.mark.parametrize("fault", ["cash", "power", "position", "fee", "foreign", "wrong_id", "canceled",
                                   "fill_id", "missing_fill", "transfer", "timeout", "stale_archive"])
def test_fresh_disagreement_stops_even_after_confirmation_and_survives_replay(exercise, fault):
    x = exercise(3)
    pair = x.pair
    old = ex.capture(x.db, x.binding)
    for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
        account = _body(batch, "account")
        rows = _body(batch, "activities").rows
        if fault == "cash":
            account.update(cash="2.09", equity="10000.09")
        elif fault == "power":
            account.update(buying_power="2.09")
        elif fault == "position":
            _body(batch, "positions")[0].update(qty="54.98", qty_available="54.98")
        elif fault == "fee":
            account.update(accrued_fees="0.01")
        elif fault == "foreign":
            rows[0].update(account_id=str(UUID(int=80)))
        elif fault == "wrong_id":
            sweep.rows[0].update(id=str(UUID(int=30)))
        elif fault == "canceled":
            sweep.rows.append(dict(sweep.rows[0], status="canceled", client_order_id="unexpected"))
        elif fault == "fill_id" and batch is pair.second:
            rows[0]["id"] += "_amended"
        elif fault == "missing_fill":
            rows.pop()
        elif fault == "transfer":
            account.update(pending_transfer_out="0.01")

    def verify():
        if fault == "timeout":
            raise TimeoutError("private")
        if fault == "stale_archive":
            x.stores["pins"].anchor = None
        return pair

    assert run(x, restored=True, read=verify) == "held"
    assert ex.capture(x.cold, x.binding) == old
    x.stores["pins"].anchor = x.source.expected
    assert run(x, read=verify) == "held"
    assert state(x.db) == ("reentry", False, 1)
    x.stores["pins"].anchor = x.source.expected
    pin(x, MARKET)
    assert state(x.cold) == ("reentry", False, 1)
    x.pair = observations(x.plan, list(x.peer.orders.values()))
    assert run(x) == run(x, restored=True) == "matched_held"
    assert state(x.db) == ("reentry", False, 1) and x.peer.calls.count("POST") == 2


@pytest.mark.parametrize("fault", ["pin", "object"])
def test_final_clock_pin_loss_rolls_back_tentative_confirmation(exercise, fault):
    x = exercise(2)
    t = x.pair.window.start
    ticks = iter((t, t + 1500*MS, t + 1700*MS))

    def clock():
        now = next(ticks)
        if now == t + 1700*MS:
            if fault == "pin":
                x.source.pins.anchor = None
            else:
                x.source.objects.data[x.source.expected.digest] = b"replaced"
        return now

    assert reentry.reconcile(x.db, x.binding, x.plan, x.source, lambda: x.pair, clock) == "held"
    assert state(x.db) == ("reentry", False, 0)


def test_expired_tentative_proof_is_rolled_back_before_durable_stop(exercise):
    x = exercise()
    assert run(x, end=x.pair.window.end + US) == "held"
    assert state(x.db) == ("reentry", False, 0)
    pin(x, MARKET)
    assert run(x) == "matched_held" and state(x.cold) == ("reentry", False, 0)


def test_one_writer_manual_stop_wins_during_read(exercise):
    x = exercise()
    other = x.other()
    with ex._writer(other, x.binding) as owned:
        assert owned and run(x, read=forbidden) == "busy"
    assert state(x.db) == (None, False, 0)

    def interrupt():
        ex.halt(other, x.binding)
        return x.pair

    assert run(x, read=interrupt) == "held"
    assert state(x.db) == ("manual", False, 0)
    pin(x, MARKET)
    assert run(x, restored=True) == run(x) == "matched_held"
    assert state(x.db) == state(x.cold) == ("manual", False, 0)


@pytest.mark.parametrize("steps", [0, 1])
def test_unattempted_sibling_is_not_a_terminal_session(exercise, steps):
    x = exercise(steps)
    calls = x.peer.calls.copy()
    assert run(x, read=forbidden, restored=True) == "held"
    assert run(x, read=forbidden) == "held"
    assert state(x.db) == ("reentry", False, 0)
    assert x.peer.calls == calls and calls.count("POST") == steps


def test_fence_is_mandatory_and_unmodified_even_if_account_matches(exercise):
    x = exercise()
    assert run(x, read=forbidden, target=x.db, restored=True) == "held"
    assert state(x.db) == (None, False, 0)
    with pytest.raises(ValueError):
        run(x, target=x.cold, read=forbidden)
    x.cold.execute("UPDATE roth_execution.fence SET digest=%s", ("b"*64,))
    assert run(x, restored=True, read=forbidden) == "held"
    assert state(x.cold) == (None, False, 0)


def test_replaced_object_between_snapshot_and_commit_is_a_stop(exercise):
    x = exercise()

    def corrupt():
        x.source.objects.data[x.source.expected.digest] = b"unreadable"
        return x.pair

    assert run(x, read=corrupt) == "held"
    assert state(x.db) == ("reentry", False, 0)


def test_discarded_market_or_checkpoint_cannot_be_used_to_compare(exercise):
    x = exercise()
    old = x.source
    assert run(x) == "confirmed"
    assert run(x, read=forbidden, target=x.db, restored=True) == "held"
    pin(x, MARKET)
    assert x.source.expected != old.expected
    current = x.source
    x.source = replace(current, market=MARKET.model_copy(update={"shared_sha256": "f"*64}))
    assert run(x, read=forbidden, restored=True) == "held"
    x.source = old
    assert run(x, read=forbidden) == "held"
    assert state(x.db) == ("reentry", False, 1)


@pytest.mark.parametrize("fault", ["clean", "lost_sale", "lost_fee", "premature"])
def test_two_stage_invested_rotation_needs_both_days_and_the_fee(exercise, fault):
    x = exercise(3)
    idle, previous, start = following(x.plan, x.evidence, D("2.10"))
    stock, bill = idle.lines
    lines = (stock.model_copy(update=dict(raw_close=D(100), sell=stock.start)),
             bill.model_copy(update=dict(raw_close=D(100), buy=D(5500))))
    plan = x.plan = idle.model_copy(update=dict(lines=lines, capital=D("10000.10"), exposure=D(0)))
    before = previous.model_copy(update=dict(plan_hash=guard.fingerprint(plan), approved_cap=plan.capital))
    permission = lambda: dispatch.Permission(account=plan.account, mandate=x.binding.mandate,
                                              plan_hash=before.plan_hash, observed=start, allowed=True)

    def fill(order):
        order.update(filled_at=start.isoformat())
        if order["side"] == "sell":
            order.update(filled_qty="54.99", filled_avg_price="100")
        else:
            order.update(id=str(UUID(int=9123)))

    peer = Fixture(failure=fill)

    def advance(evidence):
        return dispatch.step(x.db, x.binding, plan, peer.adapter, lambda: evidence, lambda: start,
                             eligible=permission)

    def claim(evidence):
        if evidence.sales:
            return dispatch.begin(x.db, x.binding, plan, evidence, start, eligible=permission())
        return dispatch.begin_next(x.db, x.binding, plan, lambda: evidence, lambda: start,
                                   checkpoint_source=x.source, eligible=permission)

    assert len(claim(before)) == 1 and advance(before) == "filled"
    sale = guard.Sale(asset=stock.asset, broker=UUID(int=9801), quantity=stock.start,
                      gross=D(5499), fee=D(".20"), filled=start)
    rows = before.inventory[0].model_copy(update=dict(position=D(0))), before.inventory[1]
    posted = before.model_copy(update=dict(inventory=rows, sales=(sale,), cash=D("5500.90"), power=D("5500.90")))
    assert advance(posted) == "confirmed"
    market = vault.Market(close=plan.close, lineage=plan.lineage, shared_sha256="d"*64)
    if fault == "premature":
        pin(x, market)
        x.pair = observations(plan, list(peer.orders.values()))
        assert run(x, read=forbidden, restored=True) == run(x, read=forbidden) == "held"
        assert state(x.db) == ("reentry", False, 2) and peer.calls.count("POST") == 1
        return
    assert len(claim(posted)) == 1 and advance(posted) == "filled"
    pin(x, market)
    x.pair = observations(plan, list(peer.orders.values()), {(bill.asset, bill.symbol): D("99.98")}, "1.90")
    for batch, sweep in ((x.pair.first, x.pair.first_orders), (x.pair.second, x.pair.second_orders)):
        if fault == "lost_sale":
            sweep.rows.pop(0)
        if fault != "lost_fee":
            _body(batch, "activities").rows.append(dict(
                id="charge::1", activity_type="FEE", status="executed", currency="USD",
                asset_id=str(stock.asset), symbol=stock.symbol, order_id=str(sale.broker),
                net_amount="-0.20", date=str(plan.opening), created_at=start.isoformat()))
    if fault == "clean":
        assert run(x, restored=True) == "matched_held" and run(x) == "confirmed"
        assert state(x.db) == (None, False, 3) and ex.previous(x.db, x.binding) == plan
        pin(x, market)
        assert run(x, restored=True) == "matched_held"
    else:
        assert run(x, restored=True) == run(x) == "held"
        assert state(x.db) == ("reentry", False, 2)
    assert peer.calls.count("POST") == 2


def test_precrash_witness_still_latest_cannot_erase_committed_attempt(exercise):
    x = exercise(1)
    prior = x.source.expected
    original = x.source.objects.get(prior.digest)
    first, last = ex.lookup(x.db, x.binding, x.plan)
    key = broker.client_id(last)

    def interrupt(order):
        assert order["client_order_id"] == key
        raise KeyboardInterrupt  # The peer accepted the order before the reply was recorded.

    x.peer.failure = interrupt
    reading = snapshot(1, plan_hash=x.evidence.plan_hash, approved_cap=x.binding.capital)
    with pytest.raises(KeyboardInterrupt):
        dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, lambda: reading, lambda: NOW)
    x.db.close()
    x.db = x.other()
    delivery = ex._delivery(x.db, last)
    assert delivery.attempted_at == NOW and delivery.client == key and delivery.seen is None
    assert ex.status(x.db, x.binding, last) == "unknown" and key in x.peer.orders

    # The independent pin is genuine, but predates the committed delivery marker.
    stale = x.fresh()
    assert x.source.pins.latest() == prior
    checkpoint.recover(stale, x.binding, MARKET, expected=prior, **x.stores)
    assert ex.status(stale, x.binding, last) == "ready"
    with pytest.raises(ValueError):
        dispatch.step(stale, x.binding, x.plan, x.peer.adapter, forbidden, lambda: NOW)

    def lookup(method, path, body):
        assert method == "GET" and path == "/v2/orders:by_client_order_id?client_order_id=" + key
        return x.peer(method, path, body)

    peer = broker.synthetic(x.binding.account, lookup)
    assert dispatch.step(x.db, x.binding, x.plan, peer, forbidden, lambda: NOW + 100 * MS) == "filled"
    assert state(x.db) == ("lost_receipt", False, 0)
    # Even with all fills known, reentry must reject the old witness before reading the account.
    x.pair = observations(x.plan, list(x.peer.orders.values()))
    assert run(x, read=forbidden) == "held"
    pin(x, MARKET)
    latest = x.source.expected
    assert latest.tip.prior == prior.digest and latest.tip.sequence == prior.tip.sequence + 1
    assert x.source.objects.get(prior.digest) == original
    assert run(x) == run(x, restored=True) == "matched_held"
    for db in (x.db, x.cold):
        assert ex.status(db, x.binding, first) == ex.status(db, x.binding, last) == "filled"
        assert ex._delivery(db, last).attempted_at == delivery.attempted_at
        assert state(db) == ("lost_receipt", False, 0)
    with pytest.raises(ValueError):
        checkpoint.recover(x.fresh(), x.binding, MARKET, expected=prior, **x.stores)
    assert x.peer.calls == ["GET", "POST", "GET", "POST", "GET"]


@pytest.mark.parametrize("lost", [True, False])
def test_invested_restore_with_uncertain_last_buy_never_retries_or_certifies(exercise, lost):
    x = exercise(1)
    first, last = ex.lookup(x.db, x.binding, x.plan)

    def timeout(_):
        raise TimeoutError

    if lost:
        x.peer.failure = timeout
    else:
        x.peer.status = "partially_filled"
    reading = snapshot(1, plan_hash=x.evidence.plan_hash, approved_cap=x.binding.capital)
    expected = "unknown" if lost else "partial"
    assert dispatch.step(x.db, x.binding, x.plan, x.peer.adapter, lambda: reading, lambda: NOW) == expected
    pin(x, MARKET)
    assert run(x, restored=True, read=forbidden) == run(x, read=forbidden) == "held"
    pin(x, MARKET)
    for db in (x.db, x.cold):
        assert ex.status(db, x.binding, first) == "filled" and ex.status(db, x.binding, last) == expected
        assert state(db) == ("lost_receipt" if lost else "reentry", False, 0)
    assert x.peer.calls.count("POST") == 2
