"""Prove the entire filled prefix before each simulated delivery and confirmation."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import psycopg
import pytest

from aegis_ira import acquisition as acq, broker, checkpoint, daily_fees, daily_pair, dispatch, execution as ex
from aegis_ira import guard, inventory, order_wire, pacing, reentry, reentry_reads as reads
from stocker_batch.planning import closing_calendar
import test_ira_daily_fees as daily
from test_ira_inventory import MS, NUMBER, read as template
from test_ira_reentry_orders import _component
from test_ira_reentry_reads import _body
import test_ira_roundtrip as rotation
from test_ira_stock_return import Full


READ_COST = pacing.read_cost(21, 1, bulk=True) + 2


class Paired(Full):
    sweeps = 0
    statement = None

    def remember(self):
        self.prior_orders = deepcopy(list(self.orders.values())[self.offset:])
        self.prior_posts = self._activities(self.prior_orders)

    def load(self, index, targets=("1", "0", "1")):
        if index:
            self.remember()
        else:
            self.prior_orders, self.prior_posts = [], []
        super().load(index, targets)
        self.offset = len(self.orders)
        self.partials = {}
        if index:
            debits = tuple(d.model_copy(update={"key": d.key.replace("/", "::")}) for d in self.statement.debits)
            self.statement = self.statement.model_copy(update={"debits": debits})

    @property
    def bill_asset(self):
        return guard.Asset(symbol="BIL", asset=self.bill)

    @contextmanager
    def publish(self):
        """Retain the verified anchor even when the current stage is unconfirmed."""
        prior = self.source.expected if self.source else None
        with psycopg.connect(self.disposable_databases(), autocommit=True) as cold:
            ex.initialize(cold, self.binding)
            anchor = checkpoint.publish(self.db, cold, self.binding, self.market, expected=prior, **self.stores)
            self.source = reentry.Source(self.market, anchor, number=NUMBER, bill=self.bill_asset, **self.stores)
            yield cold

    def claim(self):
        group = super().claim()
        if group:
            with self.publish() as cold:
                # The opening can also contain confirmed sales before these purchases.
                assert ex.lookup(cold, self.binding, self.plan)[-len(group):] == group
                assert all(ex.status(cold, self.binding, cmd) == "ready" for cmd in group)
        return group

    def wire(self, method, path, body):
        result = super().wire(method, path, body)
        if method == "GET" and result[0] == 200:
            self.sampled = True  # A pending lookup skips the paired read.
            row = self.orders[broker.client_id(self.command)]
            if row["status"] == "partially_filled":
                self.partials[row["id"]] = row.copy()
        return result

    def _activities(self, orders):
        rows = []
        for order in orders:
            key = order["id"]
            early = self.partials[key]
            left = D(order["filled_qty"]) - D(early["filled_qty"])
            rows.append(_component(order, key + ":1", early["filled_qty"], early["filled_avg_price"],
                                   left, early["filled_at"]))
            rows.append(_component(order, key + ":2", str(left), order["filled_avg_price"], 0, order["filled_at"]))
        if self.statement:
            for d in self.statement.debits:
                rows.append(dict(id=d.key, activity_type=d.kind, activity_sub_type=d.subtype,
                                 net_amount=str(d.net), currency=d.currency, status=d.status,
                                 date=str(self.statement.effective), created_at=d.created.isoformat()))
        return rows

    def pair(self, start=None):
        start = self.now - 1400 * MS if start is None else start
        calendar = closing_calendar(self.plan.close)
        first_day = self.plan.opening == self.binding.first
        bell = calendar.session_close if first_day else calendar.session_open
        since = bell(self.plan.close).to_pydatetime() - timedelta(seconds=1)
        assets = [l for l in self.plan.lines if l.symbol != "BIL"] + [self.bill_asset]
        orders = list(self.orders.values())[self.offset:]

        def sample(at, price):
            source = template()
            value = sum(self.positions.values(), D(0)) * price
            account = dict(source.account, id=str(self.binding.account), cash=str(self.cash),
                           buying_power=str(self.power), accrued_fees=str(sum(self.charges.values())),
                           long_market_value=str(value), equity=str(self.cash + value))
            directory = [dict(source.assets[0], id=str(a.asset), symbol=a.symbol) for a in assets]
            positions = [dict(source.positions[0], asset_id=str(a.asset), symbol=a.symbol,
                              qty=str(self.positions[a.symbol]), qty_available=str(self.positions[a.symbol]))
                         for a in assets if a.symbol in self.positions]
            prior = [row.copy() for row in self.prior_posts
                     if row["activity_type"] == "FILL" or inventory._stamp(row["created_at"]) > since]
            bodies = dict(configuration=source.configuration, positions=positions, orders=[],
                          activities=inventory.Page(None, prior + self._activities(orders)), directory=directory)
            first = acq.Reply("account", at, at + 100*MS, account)
            rest = tuple(acq.Reply(k, first.received, at + 500*MS, v) for k, v in bodies.items())
            sweep = reads.AllOrders(since, first.received, at + 450*MS, deepcopy(self.prior_orders + orders))
            return acq.Batch(since, (first, *rest)), sweep

        first, before = sample(start, 100)
        second, after = sample(start + 600*MS, 101)
        day = self.plan.opening
        clock = acq.Reply("clock", start + 1200*MS, start + 1400*MS, dict(
            is_open=True, timestamp=(start + 1300*MS).isoformat(),
            next_open=calendar.session_open(calendar.next_session(day)).isoformat(),
            next_close=calendar.session_close(day).isoformat()))
        window = pacing.Window(start, start + 2000*MS, 1, len(assets), True, READ_COST)
        return reads.Pair(first, second, before, after, clock, window, False)

    def fetch(self):
        self.sampled = True
        self.sweeps += 1
        pair = self.pair()
        evidence = self.evidence()
        observed = pair.window.start
        positions = tuple(q.model_copy(update={"observed": observed}) for q in evidence.inventory)
        return pair, evidence.model_copy(update={"observed": observed, "inventory": positions})

    @property
    def reader(self):
        return daily_pair.Reader(NUMBER, self.bill_asset, self.fetch)

    def step(self, end):
        self.sampled = False

        def clock():
            return self.now if self.sampled else self.now - 1400*MS

        return dispatch.step(self.db, self.binding, self.plan, self.peer, self.reader, clock,
                             eligible=self.permit, send_before=end, stage_source=self.source)


@pytest.fixture
def paired(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES)
    monkeypatch.setattr(rotation, "READ_COST", READ_COST)
    monkeypatch.setattr(daily, "READ_COST", READ_COST)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Paired(db, disposable_databases, order_protocol=daily_fees.PROTOCOL,
                     stock_return="proportional-v1", paired_daily="net-accrual-v1")


@pytest.mark.parametrize("minutes", [3, 8])
def test_from_cash_with_19_stocks_and_bill_needs_time_before_claim(paired, monkeypatch, minutes):
    from test_ira_defensive import Defensive

    # One cooling slot. Use the original 19-name model without the full-investment override.
    r = paired
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES[:-1])
    data, _ = rotation.mandate.model(date(2026, 12, 31), r.binding.first, 100, "a", "b")
    r.prior_orders, r.prior_posts, r.offset, r.partials = [], [], 0, {}
    Defensive.prepare(r, data, None)
    r.qty = r.sold = D(0)
    r.charges = {"CAT": D(0), "SEC": D(0)}
    r.peer = order_wire.SimulatedOrders(r.binding.account, r.exchange, daily=True)
    r.now += timedelta(minutes=minutes)
    r.pacer = pacing.Pacer(r.plan.close, r.plan.opening, restart_at=r.now)
    assert len(r.plan.lines) == 20 and r.plan.lines[-1].symbol == "BIL"
    group = r.claim()
    if minutes == 8:
        assert group is None and not r.calls and not r.orders and not r.positions
        assert ex.halted(r.db, r.binding) == "formation_capacity"
        for table in ("openings", "history", "intents", "delivery"):
            assert r.db.execute(f"SELECT count(*) FROM roth_execution.{table}").fetchone() == (0,)
        return
    assert len(group) == 20
    r.now += timedelta(seconds=7)
    for cmd in group:
        r.now = max(r.now, r.earliest - rotation.READ) + 500 * MS
        r.post(cmd, r.fill(cmd), None)
    r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
    assert r.step(r.cutoff) == "confirmed"
    assert len(r.orders) == r.calls.count("POST") == 20 and len(r.positions) == 20 and "BIL" in r.positions
    assert r.cash == r.power and r.cash + sum(r.positions.values()) * 100 + sum(r.charges.values()) == r.binding.capital
    with r.publish() as cold:
        assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding)
        assert all(ex.status(cold, r.binding, cmd) == "filled" for cmd in group)


@pytest.mark.parametrize("case", ["just_inside", "equal", "transfer", "trading", "stale"])
def test_formation_deadline_preserves_claim_evidence_and_transfer_priority(paired, case):
    r = paired
    r.load(0)
    now = pacing.formation_window(r.plan).claim_before
    r.now = now - (timedelta(microseconds=1) if case == "just_inside" else timedelta())
    evidence = r.evidence()
    if case in ("trading", "stale"):
        change = {"trading": True} if case == "trading" else {"observed": now - timedelta(seconds=3)}
        with pytest.raises(ValueError):
            dispatch.begin(r.db, r.binding, r.plan, evidence.model_copy(update=change), now)
        assert ex.halted(r.db, r.binding) is None
        return
    if case == "transfer":
        evidence = evidence.model_copy(update={"pending_transfer": True})
    group = dispatch.begin(r.db, r.binding, r.plan, evidence, r.now)
    if case == "just_inside":
        assert len(group) == 20 and ex.halted(r.db, r.binding) is None
    else:
        assert group is None
        assert ex.halted(r.db, r.binding) == ("transfer_review" if case == "transfer" else "formation_capacity")


@pytest.mark.parametrize("when", ["inside", "boundary", "proof", "commit", "encoding"])
def test_first_buy_preserves_time_for_the_whole_basket(paired, monkeypatch, when):
    r = paired
    r.load(0)
    group = r.claim()
    r.command = group[0]
    end = pacing.formation_window(r.plan).handoff_before(len(group))
    r.now = end if when == "boundary" else end - timedelta(microseconds=1)
    elapsed = 0
    fetch, get, encode = r.fetch, r.source.objects.get, order_wire._request

    def archive(digest):
        nonlocal elapsed
        r.source.objects.get = get
        if when == "proof":
            elapsed = 1
        if when == "commit":
            r.now = end
        return get(digest)

    def read():
        result = fetch()
        r.source.objects.get = archive
        return result

    def delayed(command, method):
        nonlocal elapsed
        raw = encode(command, method)
        if method == "POST" and when == "encoding":
            elapsed = 1
        return raw

    r.fetch = read
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
    monkeypatch.setattr(order_wire, "_request", delayed)
    result = r.step(r.cutoff)
    if when == "inside":
        assert result == "pending" and r.calls == ["GET", "POST"]
        return
    assert result == "held" and r.calls == ["GET"]
    assert ex.halted(r.db, r.binding) == "formation_capacity"
    attempted = when in ("commit", "encoding")
    assert ex.status(r.db, r.binding, r.command) == ("unknown" if attempted else "ready")
    if attempted:
        assert dispatch.lookup_pending(r.db, r.binding, r.peer, lambda: r.cutoff) == "unknown"
        assert r.calls == ["GET", "GET"] and ex.halted(r.db, r.binding) == "formation_capacity"


def test_paired_schedule_includes_both_sweeps(paired):
    r = paired
    r.load(0)
    schedule = pacing.schedule(r.plan, r.start, assets=21, pages=1, bulk=True, duration=2*rotation.READ,
                               paired=True)
    assert [w.calls for w in schedule] == [15] + [18] * 20 + [15]
    for bulk, pages in ((True, 3), (False, 1)):
        with pytest.raises(ValueError):
            pacing.schedule(r.plan, r.start, assets=21, pages=pages, bulk=bulk, duration=rotation.READ, paired=True)


def midday_transfers(pair, day):
    # Filter an independent synthetic account log by the requested creation-time range.
    midday = closing_calendar(day).session_open(day).to_pydatetime() + timedelta(minutes=90)
    for batch in pair.first, pair.second:
        rows = _body(batch, "activities").rows
        for n, (kind, amount) in enumerate((("CSW", "-0.25"), ("CSD", "0.25"))):
            at = midday + timedelta(minutes=5*n)
            if batch.since < at <= pair.clock.received:
                rows.append(dict(id="outside::" + kind, activity_type=kind, net_amount=amount,
                                 date=str(day), status="executed", currency="USD", created_at=at.isoformat()))
    return pair


@pytest.mark.parametrize("fault", [
    "midday", "cursor", "lost-order", "lost-fill", "amended-price", "receipt", "confirmation", "early-attempt",
])
def test_previous_session_compared_before_next_sale(paired, fault):
    r = paired
    r.load(0, ("0", "1"))
    bill, = r.stage("buy", 1)
    assert r.cash == D(".99")
    r.load(1, ("0", "1"))
    prior = r.source.expected
    r.command, = r.claim()
    anchor = r.source.expected
    assert anchor.tip.prior == prior.digest
    r.now = r.pacer.reserve(max(r.now, r.earliest - rotation.READ), READ_COST + 4, rotation.READ) + rotation.READ
    original = r.pair
    completed = []

    def fetch():
        p = original()
        # Change the journal after checkpoint preflight to exercise the paired comparison.
        if fault == "receipt":
            assert r.db.execute("DELETE FROM roth_execution.history WHERE event->>'request'=%s",
                                (bill.request,)).rowcount == 1
        elif fault == "confirmation":
            assert r.db.execute("DELETE FROM roth_execution.confirmed WHERE opening=%s",
                                (r.plan.close,)).rowcount == 1
        elif fault == "early-attempt":
            assert r.db.execute("""
                UPDATE roth_execution.delivery d SET attempted_at=i.issued-interval '1 microsecond'
                FROM roth_execution.intents i WHERE i.request=d.request AND i.request=%s
            """, (bill.request,)).rowcount == 1
        elif fault == "midday":
            midday_transfers(p, r.plan.close)
        elif fault == "cursor":
            cut = closing_calendar(r.plan.close).session_close(r.plan.close).to_pydatetime() - timedelta(seconds=1)
            p = replace(p, first=replace(p.first, since=cut), second=replace(p.second, since=cut),
                        first_orders=replace(p.first_orders, after=cut), second_orders=replace(p.second_orders, after=cut))
        elif fault in ("lost-order", "lost-fill", "amended-price"):
            for batch, sweep in ((p.first, p.first_orders), (p.second, p.second_orders)):
                rows = _body(batch, "activities").rows
                fill = next(a for a in rows if a["activity_type"] == "FILL")
                if fault == "lost-order":
                    sweep.rows.clear()
                elif fault == "lost-fill":
                    rows.remove(fill)
                else:
                    fill["price"] = "101"
        completed.append(True)
        return p

    r.pair = fetch
    assert r.step(r.cutoff) == "held"
    assert completed == [True] and r.calls.count("POST") == 1
    assert ex.halted(r.db, r.binding) == ("transfer_review" if fault == "midday" else "stage_evidence")
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert r.stores["pins"].latest() == anchor


def test_partial_history_overflow_holds_without_erasing_the_observed_prefix(paired):
    r = paired
    r.load(0)
    r.command = r.claim()[0]
    r.now = r.pacer.reserve(max(r.now, r.earliest - rotation.READ), READ_COST + 9,
                            rotation.READ + timedelta(seconds=1)) + rotation.READ
    assert r.step(r.cutoff) == "pending"
    order = r.orders[broker.client_id(r.command)]
    first = r.now + 100 * MS
    for cumulative in (1, 1, 2, 3, 4, 5, 6):
        r.now += 100 * MS
        order.update(status="partially_filled", filled_qty=str(cumulative), filled_avg_price="100",
                     filled_at=(first if cumulative == 1 else r.now).isoformat())
        assert r.step(r.cutoff) == ("pending" if cumulative <= 5 else "conflict")
    assert r.step(r.cutoff) == "held" and ex.halted(r.db, r.binding) == "invalid_fill"
    saved = ex._delivery(r.db, r.command).seen
    assert saved.quantity == 5 and [p.quantity for p in saved.partials] == [1, 2, 3, 4]
    assert saved.partials[0].by == first
    assert r.calls.count("POST") == 1
    assert ex.capture(r.db, r.binding)


def test_paired_cash_fees_and_fills_through_return(paired):
    r = paired
    assert READ_COST == 15
    r.load(0)
    r.stage("buy", 20)
    assert r.sweeps == 21 and r.cash == D("20.09") and r.charges["CAT"] == D(".01")
    r.load(1)
    assert len(r.statement.debits) == 1 and r.source.number == NUMBER
    r.stage("sell", 20)
    assert r.sweeps == 42 and not r.positions and r.cash == D("124997.40")
    r.stage("buy", 1)
    assert r.sweeps == 44 and r.cash == 1 and r.positions == {"BIL": D("1249.964")}
    r.load(2)
    assert {d.subtype: d.net for d in r.statement.debits} == {"CAT": D("-.01"), "SEC": D("-2.58")}
    r.stage("sell", 1)
    assert r.sweeps == 46 and r.cash == D("124994.81")
    buys = r.stage("buy", 20)
    assert r.sweeps == 67 and r.calls.count("POST") == len(r.orders) == 62
    assert r.cash == r.power == D("20.10") and set(r.positions) == rotation.STOCKS
    assert r.positions == {b.symbol: b.size / rotation.PRICE for b in buys}
    assert r.now < r.cutoff and ex.halted(r.db, r.binding) is None
    r._checkpoint()


@pytest.mark.parametrize("at_claim", [True, False])
def test_paired_rotation_reserves_both_order_sweeps_before_selling(paired, at_claim):
    r = paired
    r.load(0)
    r.stage("buy", 20)
    r.load(1)
    # At two pages plus four polls, seven paired deliveries cost 161 calls
    # versus 147 without the sweeps. Include the replacement BIL stage.
    remaining = None if at_claim else 20
    # The PAPER trace and later sale floors must also fit. The former
    # seven-second veto alone left only 303 seconds at the first sale.
    limit = r.cutoff - timedelta(milliseconds=428960 if at_claim else 419960)
    assert pacing.rotation_cutoff(r.plan, remaining_sales=remaining, paired=True) == limit
    assert limit < r.cutoff - timedelta(seconds=310 if at_claim else 303)
    assert limit < pacing.rotation_cutoff(r.plan, remaining_sales=remaining)
    before = len(r.calls)
    if at_claim:
        r.now = limit - rotation.READ
        assert r.claim() is None and r.now == limit
        assert r.calls[before:] == []
    else:
        sales = r.claim()
        assert len(sales) == 20
        r.command = sales[0]
        r.now = limit
        assert r.step(r.cutoff) == "held" and r.calls[before:] == ["GET"]
        assert ex.status(r.db, r.binding, r.command) == "ready"
    assert ex.halted(r.db, r.binding) == "rotation_capacity"
    assert set(r.positions) == rotation.STOCKS and r.calls.count("POST") == 20


@pytest.mark.parametrize("when", ["304s", "marker", "handoff", "enough"])
def test_bil_sale_must_leave_time_for_the_whole_return(paired, monkeypatch, when):
    r = paired
    r.load(0, ("0", "1"))
    r.stage("buy", 1)
    r.load(1, ("0", "1"))
    sell, = r.claim()
    r.command = sell
    limit = r.cutoff - timedelta(milliseconds=366978)
    assert pacing.rotation_cutoff(r.plan, remaining_sales=1, paired=True) == limit
    if when == "enough":
        r.now = limit - rotation.READ - timedelta(seconds=1)
        r.post(sell, r.fill(sell), None)
        r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
        assert r.step(r.cutoff) == "confirmed"
        buys = r.claim()
        assert len(buys) == 20
        # The purchase checkpoint is published after the claim, before the first handoff.
        r.now += timedelta(seconds=7)
        for cmd in buys:
            r.post(cmd, r.fill(cmd), None)
        r.now = r.pacer.reserve(r.now, READ_COST, rotation.READ) + rotation.READ
        assert r.step(r.cutoff) == "confirmed"
        assert r.now < r.cutoff and r.calls.count("POST") == 22
        assert set(r.positions) == rotation.STOCKS and ex.halted(r.db, r.binding) is None
        return

    # At 304 s the original veto admitted the sale, then stopped before buy 18.
    r.now = r.cutoff - timedelta(seconds=304) if when == "304s" else limit - timedelta(microseconds=1)
    ticks = [0]
    get = r.source.objects.get
    fetch = r.fetch
    reads = []

    def delayed(digest):
        reads.append(digest)
        if len(reads) == (1 if when == "marker" else 2):
            ticks[0] += 1  # One nanosecond rounds up to the exclusive deadline.
        return get(digest)

    def observe():
        result = fetch()
        r.source.objects.get = delayed
        return result

    r.fetch = observe
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: ticks[0])
    before = len(r.calls)
    assert r.step(r.cutoff) == "held" and r.calls[before:] == ["GET"]
    assert ex.halted(r.db, r.binding) == "rotation_capacity"
    assert ex.status(r.db, r.binding, sell) == ("unknown" if when == "handoff" else "ready")
    assert set(r.positions) == {"BIL"} and ticks[0] == int(when != "304s")
