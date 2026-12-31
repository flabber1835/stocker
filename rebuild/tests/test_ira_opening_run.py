"""One complete held opening with synthetic inventory, order wire, clock and account activity."""
from contextlib import ExitStack
from datetime import date, timedelta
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

    def __init__(self, plan, model_assets):
        self.plan = plan
        self.assets = tuple(guard.Asset(asset=UUID(a["id"]), symbol=a["symbol"]) for a in model_assets)
        self.planned = {line.asset: line.symbol for line in plan.lines}
        assert all(self.planned.get(a.asset, guard.BILL) == a.symbol for a in self.assets)
        self.windows = iter(pacing.schedule(plan, START, assets=len(self.assets), pages=1, bulk=True, duration=SPAN))
        self.start = self.now = START
        self.events, self.fills, self.orders, self.positions = [], [], {}, {}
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

    def reply(self, kind, sent, latency, value):
        self.events.append((sent, kind))
        return acq.Reply(kind, sent, sent + latency * MS, value)

    def batch(self, offset):
        sent = self.start + offset * MS
        # Independent inventory observations. Both directories also include an unrelated stock.
        template = read(sent)
        cash = str(self.settled)
        account = dict(template.account, cash=cash, buying_power=cash,
                       long_market_value=str(CAPITAL - self.settled), equity=str(CAPITAL))
        if self.fault == "missing":
            del account["pending_transfer_out"]
        assets = [dict(template.assets[0], id=str(a.asset), symbol=a.symbol) for a in self.assets]
        assets.append(dict(template.assets[0], id=str(UUID(int=500)), symbol="OTHER"))
        positions = [dict(template.positions[0], asset_id=str(uid), symbol=symbol, qty=str(q), qty_available=str(q))
                     for uid, (symbol, q) in self.positions.items()]
        if self.fault == "position" and offset > 100:
            positions.clear()
        if self.fault == "extra":
            bill = next(a for a in self.assets if a.symbol == guard.BILL)
            positions.append(dict(template.positions[0], asset_id=str(bill.asset), symbol=bill.symbol,
                                  qty="1", qty_available="1"))
        rows = [dict(row) for row in self.fills]
        if self.fault == "wrong_order":
            rows[-1]["order_id"] = str(UUID(int=9999))
        if self.fault == "adjacent":
            before = guard.fill_time(rows[-1]["transaction_time"])[0] - timedelta(microseconds=1)
            rows[-1]["transaction_time"] = before.strftime("%Y-%m-%dT%H:%M:%S.%f999Z")
        replies = [self.reply(kind, sent, 450, value) for kind, value in (
            ("account", account), ("configuration", template.configuration), ("orders", []),
            ("positions", positions), ("activities", inventory.Page(None, rows)), ("directory", assets))]
        return acq.Batch(SINCE, tuple(replies))

    def evidence(self):
        try:
            return self._read()
        except ValueError as exc:
            self.rejected = str(exc)
            raise

    def _read(self):
        left, right = self.batch(100), self.batch(600)
        clock = self.reply("clock", self.start + 1100 * MS, 100, dict(
            is_open=True, timestamp=(self.start + 1150 * MS).isoformat(),
            next_open="2027-01-05T14:30:00Z", next_close="2027-01-04T21:00:00Z"))
        self.now = self.start + (2101 if self.fault == "late" else 1250) * MS
        snapshot = directory.acquire(left, right, clock, account=ACCOUNT, number=NUMBER, assets=self.assets,
                                     close=CLOSE, opening=FIRST, since=SINCE, now=self.now, prior=self.prior,
                                     transfer_planned=False, window=self.window)
        assert snapshot.observed == self.start + 100 * MS
        assert snapshot.settled is None and snapshot.trading is False
        # Match each posted fill to a known synthetic order, independently of position totals.
        actual = [(a.order, a.asset, a.symbol, a.quantity, a.price, a.instant) for a in snapshot.activities
                  if type(a) is inventory.Fill and a.side == "buy" and a.event == "fill"
                  and a.cumulative == a.quantity and not a.leaves]
        expected = [(UUID(o["id"]), UUID(o["asset_id"]), o["symbol"], D(o["filled_qty"]),
                     D(o["filled_avg_price"]), (o["filled_at"], 0)) for o in self.orders.values()]
        if len(actual) != len(snapshot.activities) or sorted(actual) != sorted(expected):
            raise ValueError("Unreconciled simulated fill")
        if snapshot.commitments != 0 or snapshot.transfers != "clear":
            raise ValueError("Unproven simulated funding")
        assert len(snapshot.new_activities) == int(bool(self.orders))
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
            row = self.orders.get(path.split("=")[1])
            if row is None:
                return 404, b"{}"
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

    def fill(self, command):
        self.now = self.start + 1600 * MS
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
        self.now = self.start + 1800 * MS


@pytest.mark.parametrize("target,fault", [
    ("0.55", None), ("1", None), ("0", None), ("0.55", "late"), ("0.55", "position"),
    ("0.55", "wrong_order"), ("0.55", "adjacent"), ("0.55", "missing"), ("1", "extra"),
])
def test_full_formation_or_hold_before_second_order(disposable_databases, target, fault):
    binding = ex.Binding(account=ACCOUNT, first=FIRST, capital=CAPITAL, compound=True,
                         mandate="f" * 64, reuse_posted=False)
    with ExitStack() as stack:
        def fresh():
            db = stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True))
            ex.initialize(db, binding)
            return db

        db = fresh()
        data, market = model(CLOSE, FIRST, 100, "a", "b")
        data["target"] = target
        if target == "0":
            data["assets"] = data["assets"][-1:]
        cash = transition.Inventory(account=ACCOUNT, cash=CAPITAL, power=CAPITAL, settled=CAPITAL,
                                    commitments=D(0), positions=(), previous_exposure=None,
                                    as_of=CLOSE, reconciled=True)
        plan = transition.bound(db, binding, data, cash)
        run = Opening(plan, data["assets"])
        peer = broker.synthetic(ACCOUNT, run.wire)

        def step():
            return dispatch.step(db, binding, plan, peer, run.evidence, lambda: run.now)

        run.reserve()
        commands = dispatch.begin(db, binding, plan, run.evidence(), run.now)
        run.complete()
        size = {"0.55": 20, "1": 19, "0": 1}[target]
        assert len(commands) == size and (commands[-1].symbol == guard.BILL) == (target != "1")
        assert run.window.calls == 13
        for index, cmd in enumerate(commands):
            run.reserve()  # Lookup, create and poll. Read only after the pace delay.
            if index == 1 and fault:
                run.fault = fault
                assert step() == "held" and ex.halted(db, binding) == "stage_evidence"
                assert len(run.orders) == 1 and ex.status(db, binding, cmd) == "ready"
                assert len(run.events) == run.baseline + 14
                expected = {"wrong_order": "Unreconciled simulated fill", "extra": "Unexpected simulated holding",
                            "adjacent": "Unreconciled simulated fill",
                            "missing": "Unproven simulated funding"}
                assert run.rejected == expected.get(fault, "Unverified Roth directory")
                break
            assert step() == "pending"
            run.fill(cmd)
            assert step() == "filled"
            run.complete()
        else:
            run.reserve()
            assert step() == "confirmed"
            run.complete()
            assert next(run.windows, None) is None
            assert ex.previous(db, binding) == plan and run.settled == {"0.55": 570, "1": 1019, "0": 1}[target]
            assert len(run.positions) == size and len(run.events) == 26 + 16 * size
            assert run.now < START + timedelta(minutes=13)
            assert run.now > START + timedelta(minutes=3 if size > 1 else 1)
            for stamp, _ in run.events:
                assert sum(stamp - timedelta(minutes=1) < t <= stamp for t, _ in run.events) <= 150

        stores = dict(objects=Objects(), pins=Pins())
        saved = checkpoint.publish(db, fresh(), binding, market, expected=None, **stores)
        restored = fresh()
        assert checkpoint.recover(restored, binding, market, expected=saved, **stores)["held"] is True
        assert ex.capture(restored, binding) == ex.capture(db, binding)
        assert ex.halted(restored, binding) == ex.halted(db, binding)
        with pytest.raises(ValueError):
            ex.halt(restored, binding)
