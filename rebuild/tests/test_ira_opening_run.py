"""One complete held opening with synthetic inventory, order wire, clock and account activity."""
from contextlib import ExitStack
from datetime import UTC, date, timedelta
from decimal import Decimal as D
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import acquisition as acq, broker, checkpoint, directory, dispatch, execution as ex
from aegis_ira import guard, inventory, pacing, transition
from aegis_ira.guard_exercise import sample
from stocker_batch.postgres import canonical_json
from test_ira_checkpoint import Objects, Pins
from test_ira_inventory import ACCOUNT, MS, NUMBER, read
from test_ira_mandate import FIRST, START, model


CLOSE = date(2026, 12, 31)
SINCE = START - timedelta(days=4)
SPAN = 2000 * MS
CAPITAL = D(20000)


class Opening:
    """No real clock or provider. Count each simulated request as it starts."""

    def __init__(self, plan, model_assets, *, polls=1, duration=SPAN):
        self.plan = plan
        self.assets = tuple(guard.Asset(asset=UUID(a["id"]), symbol=a["symbol"]) for a in model_assets)
        self.planned = {line.asset: line.symbol for line in plan.lines}
        assert all(self.planned.get(a.asset, guard.BILL) == a.symbol for a in self.assets)
        self.windows = iter(pacing.schedule(plan, START, assets=len(self.assets), pages=1, bulk=True,
                                            duration=duration, fill_polls=polls))
        self.start = self.now = START
        self.events, self.fills, self.orders, self.positions = [], [], {}, {}
        self.expected = ()
        self.lookups = []
        self.settled = CAPITAL  # Independent synthetic proof, never derived from buying power.
        self.prior = None
        self.fault = None
        self.rejected = None

    def reserve(self):
        self.window = next(self.windows)
        assert self.now <= self.window.start
        self.now = self.start = self.window.start
        self.baseline = len(self.events)

    def complete(self):
        assert len(self.events) - self.baseline == self.window.calls
        assert self.now < self.window.end
        self.now = self.window.end

    def reply(self, kind, latency, value):
        self.events.append((self.now, kind))
        return acq.Reply(kind, self.now, self.now + latency * MS, value)

    def batch(self, *, second=False):
        # Independent inventory observations. Both directories also include an unrelated stock.
        template = read(self.now)
        cash = str(self.settled)
        account = dict(template.account, cash=cash, buying_power=cash,
                       long_market_value=str(CAPITAL - self.settled), equity=str(CAPITAL))
        if self.fault == "missing":
            del account["pending_transfer_out"]
        identity = self.reply("account", 100, account)
        self.now = identity.received
        assert identity.body["id"] == str(ACCOUNT) and identity.body["account_number"] == NUMBER
        assets = [dict(template.assets[0], id=str(a.asset), symbol=a.symbol) for a in self.assets]
        assets.append(dict(template.assets[0], id=str(UUID(int=500)), symbol="OTHER"))
        positions = [dict(template.positions[0], asset_id=str(uid), symbol=symbol, qty=str(q), qty_available=str(q))
                     for uid, (symbol, q) in self.positions.items()]
        if self.fault == "position" and second:
            positions.clear()
        if self.fault == "extra":
            bill = next(a for a in self.assets if a.symbol == guard.BILL)
            positions.append(dict(template.positions[0], asset_id=str(bill.asset), symbol=bill.symbol,
                                  qty="1", qty_available="1"))
        rows = [dict(row) for row in self.fills]
        if self.fault == "wrong_order":
            rows[-1]["order_id"] = str(UUID(int=9999))
        if self.fault == "split_gap":
            rows[-1]["cum_qty"] = str(D(rows[-1]["cum_qty"]) + D("0.000000001"))
        if self.fault == "split_price":
            rows[-1]["price"] = "99.990000001"
        if self.fault == "split_asset":
            del rows[-1]["asset_id"]
        if self.fault == "adjacent":
            before = guard.fill_time(rows[-1]["transaction_time"])[0] - timedelta(microseconds=1)
            rows[-1]["transaction_time"] = before.strftime("%Y-%m-%dT%H:%M:%S.%f999Z")
        replies = [self.reply(kind, 450, value) for kind, value in (
            ("configuration", template.configuration), ("orders", []),
            ("positions", positions), ("activities", inventory.Page(None, rows)), ("directory", assets))]
        assert all(reply.sent >= identity.received for reply in replies)
        self.now = max(reply.received for reply in replies)
        return acq.Batch(SINCE, (identity, *replies))

    def evidence(self):
        try:
            return self._read()
        except ValueError as exc:
            self.rejected = str(exc)
            raise

    def _read(self):
        self.now += 100 * MS
        left = self.batch()
        self.now += 50 * MS
        right = self.batch(second=True)
        self.now += 50 * MS
        clock = self.reply("clock", 100, dict(
            is_open=True, timestamp=(self.now + 50 * MS).isoformat(),
            next_open="2027-01-05T14:30:00Z", next_close="2027-01-04T21:00:00Z"))
        self.now = clock.received + 50 * MS
        assert self.now == self.start + 1450 * MS
        if self.fault == "late":
            self.now += 651 * MS
        snapshot = directory.acquire(left, right, clock, account=ACCOUNT, number=NUMBER, assets=self.assets,
                                     close=CLOSE, opening=FIRST, since=SINCE, now=self.now, prior=self.prior,
                                     transfer_planned=False, window=self.window)
        assert snapshot.observed == self.start + 100 * MS
        assert snapshot.settled is None and snapshot.trading is False
        # Match each posted fill to a known synthetic order, independently of position totals.
        inventory.verify_fills(snapshot, self.expected)
        latest = {a.key for a in snapshot.activities if self.expected and a.order == self.expected[-1].order}
        if (len(self.orders) != len(self.expected) or latest != set(snapshot.new_keys)
                or len(latest) != len(snapshot.new_keys)):
            raise ValueError("Unreconciled simulated fill")
        if snapshot.commitments != 0 or snapshot.transfers != "clear":
            raise ValueError("Unproven simulated funding")
        self.prior = snapshot
        owned = {p.asset: p.quantity for p in snapshot.positions}
        if not owned.keys() <= self.planned.keys():
            raise ValueError("Unexpected simulated holding")
        holdings = tuple(guard.Holding(asset=a.asset, symbol=a.symbol, observed=snapshot.observed,
                                       eligible_fractional_us_equity=True, position=owned.get(a.asset, D(0)))
                         for a in self.assets if a.asset in self.planned)
        base = sample("formation")[1]
        return base.model_copy(update=dict(account=snapshot.account, plan_hash=guard.fingerprint(self.plan),
                                          approved_cap=self.plan.capital, observed=snapshot.observed,
                                          lineage=self.plan.lineage, restored_lineage=self.plan.lineage,
                                          cash=snapshot.cash, power=snapshot.power, settled=self.settled,
                                          commitments=snapshot.commitments, open_orders=len(snapshot.orders),
                                          inventory=holdings))

    def wire(self, method, path, body):
        self.events.append((self.now, method))
        if method == "GET":
            assert path.startswith("/v2/orders:by_client_order_id?client_order_id=") and body is None
            self.lookups.append(path.split("=")[1])
            row = self.orders.get(self.lookups[-1])
            if row is None:
                return 404, b"{}"
            if row["filled_at"] is None:
                return 200, canonical_json(row)
            return 200, canonical_json(dict(row, filled_at=row["filled_at"].isoformat()))
        assert method == "POST" and path == "/v2/orders"
        request = json.loads(body)
        key = request["client_order_id"]
        assert key not in self.orders and request["side"] == "buy" and "qty" not in request
        asset = next(a.asset for a in self.assets if a.symbol == request["symbol"])
        assert asset not in self.positions
        request.update(id=str(UUID(int=1000 + asset.int)), asset_id=str(asset), asset_class="us_equity",
                       order_class="simple", status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
        self.orders[key] = request
        return 200, canonical_json(request)

    def confirm_fill(self, db, command):
        # The peer can change. Freeze the independently committed order before reading activities.
        delivery = ex._delivery(db, command)
        seen = delivery.seen
        assert delivery.attempted and seen.status == "filled" and seen.fee == 0 and command.side == "buy"
        # PostgreSQL returns timestamptz in the connection's time zone.
        assert delivery.attempted_at.utcoffset() is not None
        self.expected += (inventory.FilledOrder(
            order=seen.broker, asset=command.asset, symbol=command.symbol, side=command.side,
            client=broker.client_id(command), order_times=seen.order_times(),
            first_fill_by=seen.first_fill_by,
            quantity=seen.quantity, price=seen.price, gross=command.size,
            sent=delivery.attempted_at.astimezone(UTC),
            filled=seen.filled, offset_ns=seen.offset_ns,
        ),)

    def fill(self, command, *, split=False):
        self.now += 150 * MS
        order = self.orders[broker.client_id(command)]
        cost = D(order["notional"])
        assert 0 < cost == command.size <= self.settled
        self.settled -= cost
        quantity = cost / 100
        self.positions[command.asset] = (command.symbol, quantity)
        order.update(status="filled", filled_qty=str(quantity), filled_avg_price="100", filled_at=self.now)
        self.fills.append(dict(id="sim::" + order["id"], activity_type="FILL", order_id=order["id"],
                               asset_id=order["asset_id"], symbol=command.symbol, side="buy", type="fill",
                               qty=str(quantity), cum_qty=str(quantity), leaves_qty="0", price="100",
                               transaction_time=self.now.isoformat()))
        if split:
            # Two equal lots around the reported average. The newest execution arrives first.
            terminal = self.fills[-1]
            half = str(quantity / 2)
            terminal.update(qty=half, price="100.01")
            self.fills.append(dict(terminal, id=terminal["id"] + "-part", type="partial_fill",
                                   cum_qty=half, leaves_qty=half, price="99.99",
                                   transaction_time=(self.now - 10 * MS).isoformat()))
        self.now += 200 * MS


def prepare(db, binding, target, *, polls=1, duration=SPAN):
    data, market = model(CLOSE, FIRST, 100, "a", "b")
    data["target"] = target
    if target == "0":
        data["assets"] = data["assets"][-1:]
    cash = transition.Inventory(account=ACCOUNT, cash=CAPITAL, power=CAPITAL, settled=CAPITAL,
                                commitments=D(0), positions=(), previous_exposure=None,
                                as_of=CLOSE, reconciled=True)
    plan = transition.bound(db, binding, data, cash)
    return market, plan, Opening(plan, data["assets"], polls=polls, duration=duration)


def roundtrip(db, fresh, binding, market, stores, previous=None):
    saved = checkpoint.publish(db, fresh(), binding, market, expected=previous, **stores)
    restored = fresh()
    assert checkpoint.recover(restored, binding, market, expected=saved, **stores)["held"] is True
    assert ex.capture(restored, binding) == ex.capture(db, binding)
    assert ex.halted(restored, binding) == ex.halted(db, binding)
    with pytest.raises(ValueError):
        ex.halt(restored, binding)
    return saved, restored


@pytest.mark.parametrize("target,fault,polls", [
    ("0.55", None, 1), ("1", None, 1), ("0", None, 1), ("0.55", "late", 1), ("0.55", "position", 1),
    ("0.55", "wrong_order", 1), ("0.55", "adjacent", 1), ("0.55", "missing", 1), ("1", "extra", 1),
    ("0.55", "encoding", 1), ("0.55", "pacing", 1), ("0.55", None, 4),
    ("0.55", "split", 4), ("0.55", "split_gap", 1), ("0.55", "split_price", 1),
    ("0.55", "split_asset", 1), ("0.55", "split_swap", 1),
])
def test_full_formation_or_hold_before_second_order(disposable_databases, monkeypatch, target, fault, polls):
    split = fault in ("split", "split_gap", "split_price", "split_asset", "split_swap")
    if fault == "split":
        fault = None
    binding = ex.Binding(account=ACCOUNT, first=FIRST, capital=CAPITAL, compound=True,
                         mandate="f" * 64, reuse_posted=False)
    with ExitStack() as stack:
        def fresh():
            db = stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True))
            ex.initialize(db, binding)
            return db

        db = fresh()
        market, plan, run = prepare(db, binding, target, polls=polls, duration=SPAN + (polls - 1) * 1000 * MS)
        peer = broker.synthetic(ACCOUNT, run.wire)

        def step():
            return dispatch.step(db, binding, plan, peer, run.evidence, lambda: run.now,
                                 send_before=run.window.end)

        run.reserve()
        commands = dispatch.begin(db, binding, plan, run.evidence(), run.now)
        run.complete()
        size = {"0.55": 20, "1": 19, "0": 1}[target]
        assert len(commands) == size and (commands[-1].symbol == guard.BILL) == (target != "1")
        assert run.window.calls == 13
        for index, cmd in enumerate(commands):
            run.reserve()  # Lookup, create and poll. Read only after the pace delay.
            if index == 1 and fault in ("encoding", "pacing"):
                encode = broker.payload

                def slow_encode(command):
                    body = encode(command)
                    assert command == cmd
                    run.now += 550 * MS if fault == "pacing" else 650 * MS + timedelta(microseconds=1)
                    return body

                with monkeypatch.context() as patch:
                    patch.setattr(broker, "payload", slow_encode)
                    assert step() == "held"
                if fault == "pacing":
                    assert run.now == run.window.end < run.prior.observed + SPAN
                else:
                    assert run.now == run.prior.observed + SPAN + timedelta(microseconds=1)
                assert ex.halted(db, binding) == "stage_evidence" and ex.status(db, binding, cmd) == "unknown"
                assert len(run.orders) == 1 and len(run.events) == run.baseline + 14
                run.now = guard.opening_window(CLOSE, FIRST)[1]  # Reconciliation after the exclusive cutoff.
                assert step() == "unknown" and run.lookups[-1] == broker.client_id(cmd)
                assert run.events[run.baseline + 14:] == [(run.now, "GET")]
                assert ex.status(db, binding, cmd) == "unknown"
                assert ex.halted(db, binding) == "stage_evidence"
                break
            if index == 1 and fault:
                run.fault = fault
                if fault == "split_swap":
                    other = str(UUID(int=9999))
                    run.orders[broker.client_id(commands[0])]["id"] = other
                    for activity in run.fills:
                        activity["order_id"] = other
                assert step() == "held" and ex.halted(db, binding) == "stage_evidence"
                assert len(run.orders) == 1 and ex.status(db, binding, cmd) == "ready"
                assert len(run.events) == run.baseline + 14
                expected = {"wrong_order": "Unreconciled simulated fill", "extra": "Unexpected simulated holding",
                            "adjacent": "Unreconciled simulated fill",
                            "missing": "Unproven simulated funding"}
                assert run.rejected == ("Unreconciled simulated fill" if split else
                                        expected.get(fault, "Unverified Roth directory"))
                break
            assert step() == "pending"
            for _ in range(polls - 1):
                run.now += 900 * MS
                assert step() == "pending" and ex.halted(db, binding) is None
                assert run.lookups[-1] == broker.client_id(cmd)
                assert len(run.orders) == index + 1 and cmd.asset not in run.positions
            run.fill(cmd, split=split)
            if split and not fault:
                client = broker.client_id(cmd)
                for component in run.fills[-2:]:
                    component["client_order_id"] = client
                attempt = ex._delivery(db, cmd).attempted_at.astimezone(UTC)
                # Supply the time only at lookup, with two matched activity IDs.
                run.orders[client].update(account_id=str(binding.account), created_at=attempt.isoformat(),
                                          submitted_at=run.fills[-1]["transaction_time"])
            assert step() == "filled"
            run.confirm_fill(db, cmd)
            assert run.lookups[-1] == broker.client_id(cmd)
            run.complete()
        else:
            run.reserve()
            assert step() == "confirmed"
            run.complete()
            assert next(run.windows, None) is None
            assert ex.previous(db, binding) == plan and run.settled == {"0.55": 570, "1": 1019, "0": 1}[target]
            assert len(run.positions) == size and len(run.events) == 26 + (15 + polls) * size
            assert len(run.prior.activities) == len(run.fills) == size * (2 if split else 1)
            assert sum(q * 100 for _, q in run.positions.values()) + run.settled == CAPITAL
            assert run.now < START + timedelta(minutes=13)
            assert run.now > START + timedelta(minutes=3 if size > 1 else 1)
            for stamp, _ in run.events:
                assert sum(stamp - timedelta(minutes=1) < t <= stamp for t, _ in run.events) <= 150

        stores = dict(objects=Objects(), pins=Pins())
        _, restored = roundtrip(db, fresh, binding, market, stores)
        if fault in ("encoding", "pacing"):
            assert ex.status(restored, binding, commands[1]) == "unknown"
            assert ex.status(restored, binding, commands[2]) == "ready"
        if not fault:
            assert all(ex.status(restored, binding, cmd) == "filled" for cmd in commands)


@pytest.mark.parametrize("fault", [
    "account_id", "order_id", "submitted_at", "client_order_id", "first_execution", "late_partial",
])
def test_contradiction_on_first_buy_survives_cold_restore(disposable_databases, fault):
    binding = ex.Binding(account=ACCOUNT, first=FIRST, capital=CAPITAL, compound=True,
                         mandate="f" * 64, reuse_posted=False)
    with ExitStack() as stack:
        def fresh():
            db = stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True))
            ex.initialize(db, binding)
            return db

        db = fresh()
        market, plan, run = prepare(db, binding, "0.55", polls=2 if fault == "late_partial" else 1)
        peer = broker.synthetic(ACCOUNT, run.wire)

        def step():
            return dispatch.step(db, binding, plan, peer, run.evidence, lambda: run.now,
                                 send_before=run.window.end)

        run.reserve()
        commands = dispatch.begin(db, binding, plan, run.evidence(), run.now)
        run.complete()
        assert len(commands) == 20
        first, second = commands[:2]
        run.reserve()
        assert step() == "pending"
        run.fill(first, split=True)
        client = broker.client_id(first)
        order = run.orders[client]
        if fault in ("account_id", "order_id"):
            order[fault] = str(UUID(int=999999))
        elif fault == "submitted_at":
            order[fault] = (run.now + timedelta(days=2)).isoformat()
        elif fault == "first_execution":
            order["submitted_at"] = order["filled_at"].isoformat()  # After the first partial.
        elif fault == "late_partial":
            # The account later places the earliest component after a known partial.
            final = order.copy()
            order.update(status="partially_filled", filled_qty=run.fills[1]["qty"],
                         filled_avg_price=run.fills[1]["price"], filled_at=order["filled_at"] - 11 * MS)
            assert step() == "partial"
            order.update(final)
        else:
            run.fills[0]["client_order_id"] = client
            run.fills[1]["client_order_id"] = broker.client_id(second)

        if fault in ("first_execution", "client_order_id", "late_partial"):
            # A final fill is known, but the required activity check contradicts it.
            assert step() == "filled"
            run.confirm_fill(db, first)
            run.complete()
            run.reserve()
            assert step() == "held" and run.rejected == "Unreconciled simulated fill"
            state, reason = "filled", "stage_evidence"
        else:
            assert step() == "conflict"
            state, reason = "unknown", "invalid_order"
        assert ex.halted(db, binding) == reason and len(run.orders) == 1
        _, restored = roundtrip(db, fresh, binding, market, dict(objects=Objects(), pins=Pins()))
        assert ex.status(restored, binding, first) == state
        assert ex.status(restored, binding, second) == "ready"
        assert sum(kind == "POST" for _, kind in run.events) == 1


@pytest.mark.parametrize("loss", ["encoding", "final_clock"])
def test_lost_writer_before_handoff_allows_only_lookup(disposable_databases, monkeypatch, loss):
    binding = ex.Binding(account=ACCOUNT, first=FIRST, capital=CAPITAL, compound=True,
                         mandate="f" * 64, reuse_posted=False)
    with ExitStack() as stack:
        def connect(dsn):
            return stack.enter_context(psycopg.connect(dsn, autocommit=True))

        def fresh():
            conn = connect(disposable_databases())
            ex.initialize(conn, binding)
            return conn

        source = disposable_databases()
        writer, operator = connect(source), connect(source)
        ex.initialize(writer, binding)
        market, plan, run = prepare(writer, binding, "0.55")
        peer = broker.synthetic(ACCOUNT, run.wire)
        run.reserve()
        first, sibling = dispatch.begin(writer, binding, plan, run.evidence(), run.now)[:2]
        run.complete()
        run.reserve()
        encode = broker.payload
        samples = 0

        def lose_writer():
            # Release the writer's locks, then commit the stop before returning.
            writer.close()
            ex.halt(operator, binding)

        def payload(command):
            body = encode(command)
            if not writer.closed:  # A response decoder can also call payload.
                assert command == first and samples == 2
                if loss == "encoding":
                    lose_writer()
            return body

        def clock():
            nonlocal samples
            samples += 1
            if loss == "final_clock" and samples == 3:
                lose_writer()
            return run.now

        with monkeypatch.context() as patch:
            patch.setattr(broker, "payload", payload)
            with pytest.raises(psycopg.Error):
                dispatch.step(writer, binding, plan, peer, run.evidence, clock, send_before=run.window.end)
        assert writer.closed and not run.orders and all(kind != "POST" for _, kind in run.events)
        assert run.lookups == [broker.client_id(first)]

        restarted = connect(source)
        assert ex.halted(restarted, binding) == "manual"
        assert ex.status(restarted, binding, first) == "unknown"
        assert ex.status(restarted, binding, sibling) == "ready"
        count = len(run.events)
        run.now = guard.opening_window(CLOSE, FIRST)[1]
        assert dispatch.step(restarted, binding, plan, peer, lambda: pytest.fail("lookup only"),
                             lambda: run.now) == "unknown"
        assert run.events[count:] == [(run.now, "GET")] and run.lookups == [broker.client_id(first)] * 2
        assert ex.halted(restarted, binding) == "manual"
        _, restored = roundtrip(restarted, fresh, binding, market, dict(objects=Objects(), pins=Pins()))
        assert ex.status(restored, binding, first) == "unknown"
        assert ex.status(restored, binding, sibling) == "ready"


def test_dropped_tenth_response_reconnects_without_resubmission(disposable_databases):
    binding = ex.Binding(account=ACCOUNT, first=FIRST, capital=CAPITAL, compound=True,
                         mandate="f" * 64, reuse_posted=False)
    with ExitStack() as stack:
        def fresh():
            conn = stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True))
            ex.initialize(conn, binding)
            return conn

        source = disposable_databases()
        db = stack.enter_context(psycopg.connect(source, autocommit=True))
        ex.initialize(db, binding)
        market, plan, run = prepare(db, binding, "0.55")

        def wire(method, path, body):
            response = run.wire(method, path, body)
            if method == "POST" and len(run.orders) == 10:
                raise TimeoutError  # Accepted by the peer. No acknowledgment at the dispatcher.
            return response

        peer = broker.synthetic(ACCOUNT, wire)

        def step(conn):
            return dispatch.step(conn, binding, plan, peer, run.evidence, lambda: run.now,
                                 send_before=run.window.end)

        run.reserve()
        commands = dispatch.begin(db, binding, plan, run.evidence(), run.now)
        run.complete()
        for cmd in commands[:9]:
            run.reserve()
            assert step(db) == "pending"
            run.fill(cmd)
            assert step(db) == "filled"
            run.confirm_fill(db, cmd)
            run.complete()

        run.reserve()
        assert step(db) == "unknown" and ex.halted(db, binding) == "lost_receipt"
        lost, sibling = commands[9:11]
        assert len(run.orders) == 10 and broker.client_id(lost) in run.orders
        assert len(run.events) == run.baseline + run.window.calls - 1  # Last poll unused.
        count = len(run.events)
        stores = dict(objects=Objects(), pins=Pins())
        first, restored = roundtrip(db, fresh, binding, market, stores)
        assert ex.status(restored, binding, lost) == "unknown"
        assert ex.status(restored, binding, sibling) == "ready"
        with pytest.raises(ValueError):
            step(restored)

        db.close()
        db = stack.enter_context(psycopg.connect(source, autocommit=True))
        assert ex.halted(db, binding) == "lost_receipt"
        restart = run.window.end
        run.fill(lost)
        run.now = pacing.Pacer(CLOSE, FIRST, restart_at=restart).reserve(restart, 1, 100 * MS)
        assert run.now == restart + timedelta(minutes=1)
        assert step(db) == "filled" and run.lookups[-1] == broker.client_id(lost)
        assert step(db) == "held" and ex.halted(db, binding) == "lost_receipt"
        assert run.events[count:] == [(run.now, "GET")] and len(run.orders) == 10
        latest, recovered = roundtrip(db, fresh, binding, market, stores, first)
        assert latest.tip.prior == first.digest and latest.tip.sequence == first.tip.sequence + 1
        assert ex.status(recovered, binding, lost) == "filled"
        assert ex.status(recovered, binding, sibling) == "ready"
        with pytest.raises(ValueError):
            checkpoint.recover(fresh(), binding, market, expected=first, **stores)
