"""A cooling slot opens after a confirmed idle day in the paired Roth simulator."""
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal as D
from itertools import count

import psycopg
import pytest
from psycopg.types.json import Jsonb

from aegis_ira import broker, checkpoint, daily_fees, dispatch, execution as ex, guard, order_wire
from stocker_batch.v3_choice import Cooldown
from stocker_batch.v3_entries import Entry, Quote, fill_entries, target_dollars
from stocker_batch.v3_ownership import tick
import test_ira_daily_fees as daily
from test_ira_defensive import Defensive
from test_ira_execution import replay
from test_ira_fixed_sale import Fixed, RETAINED
from test_ira_paired_dispatch import READ_COST
import test_ira_roundtrip as rotation


TARGETS = ("0", "0.55", "0.55", "0.55")
FULL, CAP = "settled-full-v1", "settled-cap-v1"


class Cooling(Fixed):
    cooling = (Cooldown(security_id="OLD", slot=19, age=18),)

    def prepare(self, data, previous):
        if previous is not None:
            self.cooling = tick(self.cooling, ())
        book = data["portfolio"]["book"]
        book["holdings"] = book["holdings"][:19]
        book["cooling"] = [q.model_dump(mode="json") for q in self.cooling]
        data["nav"] = "20000"  # 19 shadow lots at $1,000 each and $1,000 shadow cash.
        if self.cooling:
            del data["marks"]["T"]
            data["assets"] = [a for a in data["assets"] if a["symbol"] != "TTT"]
        else:
            intended = target_dollars(D(data["nav"]), D(book["cash"]))
            self.admission = Entry(slot=19, security_id="T", issuer_id="T", intended=intended)
            book["entries"] = [self.admission.model_dump(mode="json")]
        return Defensive.prepare(self, data, previous)

    def friday(self):
        self.remember()
        # Day.load has four dates. Extend it by one actual session, keeping
        # the shadow purchase independent of the simulated Roth principal.
        data, _ = rotation.mandate.model(date(2027, 1, 7), date(2027, 1, 8), 100, "3", "4")
        cash, (lot,) = fill_entries(D(1000), (self.admission,), {"T": Quote(raw_open=D(100), signal_open=D(100))})
        book = data["portfolio"]["book"]
        book["cash"] = str(cash)
        book["holdings"][-1] = lot.model_dump(mode="json")
        data.update(nav=str(cash + 19000 + 100 * lot.shares), target="0.55")
        self.statement = daily.statement(self.plan, self.charges, self.now + timedelta(hours=15))
        debit, = self.statement.debits
        self.statement = self.statement.model_copy(update={"debits": (debit.model_copy(
            update={"key": "2027-01-07::CAT"}),)})
        Defensive.prepare(self, data, D("0.55"))
        self.offset, self.partials = len(self.orders), {}
        self.qty = self.sold = D(0)
        self.charges = {"CAT": D(0), "SEC": D(0)}
        self.peer = order_wire.SimulatedOrders(self.binding.account, self.exchange, daily=True)


@pytest.fixture
def cooled(disposable_database, disposable_databases, monkeypatch, request):
    mode, price = request.param
    # The paired wall clock already charges 1.4 seconds for the synthetic read.
    # Model local work at 10 ms per sample independently of CI coverage load.
    monkeypatch.setattr(dispatch, "monotonic_ns", count(0, 10_000_000).__next__)
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES)
    monkeypatch.setattr(rotation, "READ_COST", READ_COST)
    monkeypatch.setattr(daily, "READ_COST", READ_COST)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Cooling(db, disposable_databases, order_protocol=daily_fees.PROTOCOL, stock_return="fixed-sale-v1",
                    paired_daily="net-accrual-v1", settled_entry=mode)
        r.load(0, TARGETS)
        assert r.cooling[0].age == 18
        r.stage("buy", 1)
        r.load(1, TARGETS)
        assert r.cooling[0].age == 19 and r.plan.stock_return == "fixed-sale-v1"
        with monkeypatch.context() as patch:
            patch.setattr(daily, "PRICE", D(price))
            r.stage("sell", 1)
        r.stage("buy", 19)
        r.load(2, TARGETS)
        assert r.cooling[0].age == 20 and r.plan.entry is None
        r.now = r.earliest
        r.stage("idle", 0)
        assert r.positions["BIL"] == RETAINED and "TTT" not in r.positions
        assert r.calls.count("POST") == 21 and ex.previous(db, r.binding) == r.plan
        yield r


@pytest.mark.parametrize("cooled", [(CAP, 95)], indirect=True)
def test_cooling_entry_cannot_handoff_after_late_encoding(cooled, monkeypatch):
    r = cooled
    r.load(3, TARGETS)
    r.command, = r.claim()
    r.now = r.pacer.reserve(r.earliest - rotation.READ, READ_COST + 3, rotation.READ) + rotation.READ
    elapsed, encode = [0], order_wire._request

    def delayed(intent, method):
        raw = encode(intent, method)
        if method == "POST":
            elapsed[0] += 650_000_000
        return raw

    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed[0])
    monkeypatch.setattr(order_wire, "_request", delayed)
    before = len(r.calls)
    assert r.step(r.cutoff) == "held"
    assert elapsed == [650_000_000] and r.calls[before:] == ["GET"]
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == "unknown"


def _forge_entry(image):
    event, = (e for e in image["history"]["history"] if e["kind"] == "stage" and e["plan"].get("entry"))
    assert len(event["requests"]) == 1 and event["plan"]["entry"]["slot"] == 19
    event["plan"]["entry"]["slot"] = 18


@pytest.mark.parametrize("cooled,cash,ceiling,gross,left", [
    ((FULL, 100), "3455.25", "3437.46", "3437.46", "18.78"),
    ((CAP, 95), "19.09", "1566.55", "19.09", ".99"),
], indirect=["cooled"])
def test_settled_entry_and_next_day_checkpoint(cooled, cash, ceiling, gross, left):
    r = cooled
    retained = r.positions.copy()
    stale = r.source
    r.load(3, TARGETS)
    assert not r.cooling and r.admission.intended == 1000 and not r.statement.debits
    plan = r.plan
    assert plan.opening == date(2027, 1, 7) and plan.cash == plan.settled == plan.power == D(cash)
    assert plan.entry == guard.EntryProof(mode=r.binding.settled_entry, slot=19, receipt="e"*64, ceiling=D(ceiling))
    assert plan.stock_return is plan.defensive_bill is None
    assert [(q.symbol, q.start, q.buy) for q in plan.lines if q.buy or q.sell] == [("TTT", 0, D(gross))]
    assert RETAINED * 100 > plan.capital * D(".45")
    current = r.source
    r.source = stale
    with pytest.raises(ValueError):
        r.claim()
    assert r.calls.count("POST") == 21 and ex.halted(r.db, r.binding) is None
    r.source = current
    sweeps = r.sweeps
    buy, = r.stage("buy", 1)
    assert buy.size == D(gross) - 1 and r.sweeps == sweeps + 2
    assert r.partials[str(r.order_id(buy.asset))]["status"] == "partially_filled"
    assert r.positions == {**retained, "TTT": buy.size / 100} and r.cash == D(left)
    assert ex.lookup(r.db, r.binding, plan) == (buy,)
    replay(r.db, r.disposable_databases, _forge_entry, binding=r.binding)

    r.friday()
    debit, = r.statement.debits
    assert (debit.subtype, debit.net) == ("CAT", D("-.01"))
    assert r.plan.entry is None and all(not q.buy and not q.sell for q in r.plan.lines)
    r.now = r.earliest
    r.stage("idle", 0)
    assert r.cash == D(left) and r.positions == {**retained, "TTT": buy.size / 100}
    assert r.calls.count("POST") == len(r.orders) == 22
    r._checkpoint()
    with psycopg.connect(r.disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, r.binding)
        checkpoint.recover(cold, r.binding, r.market, expected=r.source.expected, **r.stores)
        assert ex.capture(cold, r.binding) == ex.capture(r.db, r.binding)
        assert ex.previous(cold, r.binding) == r.plan and ex.lookup(cold, r.binding, plan) == (buy,)
        with pytest.raises(ValueError):
            ex.halt(cold, r.binding)


@pytest.mark.parametrize("cooled", [(FULL, 95), (None, 100)], indirect=True)
def test_full_shortfall_and_legacy_sleeve_hold_without_an_order(cooled):
    r = cooled
    previous = r.plan
    if r.binding.settled_entry:
        assert r.cash == D("19.09")
        with pytest.raises(ValueError):
            r.load(3, TARGETS)
    else:
        r.load(3, TARGETS)
        assert r.plan.entry is None
        assert guard.evaluate(r.plan, r.evidence(), r.now).reason == "capital"
    assert ex.previous(r.db, r.binding) == previous
    assert r.calls.count("POST") == 21 and r.positions["BIL"] == RETAINED and "TTT" not in r.positions


def _reject_changed_entry_history(r, monkeypatch, path, value):
    original = ex.capture(r.db, r.binding)
    locked = ex._locked
    mutations = []

    @contextmanager
    def changed(*args, **kwargs):
        # Both readers require an idle connection. Inject the one-field mutation
        # inside their real transaction, then roll back just that savepoint.
        with locked(*args, **kwargs) as ledger, r.db.transaction(force_rollback=True):
            if path is None:
                rows = r.db.execute("""
                    UPDATE roth_execution.intents SET issued=issued+interval '1 microsecond'
                    WHERE request=%s RETURNING issued
                """, (r.command.request,)).fetchall()
            else:
                rows = r.db.execute("""
                    UPDATE roth_execution.history SET event=jsonb_set(event, %s, %s, false)
                    WHERE event->>'kind'='stage' AND event->'requests'->>0=%s
                    RETURNING event #> %s
                """, (path, Jsonb(value), r.command.request, path)).fetchall()
            assert rows == [(value,)]
            mutations.append(value)
            yield ledger

    with monkeypatch.context() as patch:
        patch.setattr(ex, "_locked", changed)
        with pytest.raises(ValueError):
            ex.lookup(r.db, r.binding, r.plan)
        with pytest.raises(ValueError):
            ex.capture(r.db, r.binding)
    assert mutations == [value, value]
    assert ex.capture(r.db, r.binding) == original
    assert ex.lookup(r.db, r.binding, r.plan) == (r.command,)


@pytest.mark.parametrize("cooled", [(CAP, 95)], indirect=True)
def test_uncertain_capped_entry_keeps_one_identity(cooled, monkeypatch):
    r = cooled
    r.load(3, TARGETS)
    r.command, = r.claim()
    assert r.command.size == D("18.09")
    _reject_changed_entry_history(r, monkeypatch, None, r.now + timedelta(microseconds=1))
    _reject_changed_entry_history(r, monkeypatch, ["evidence", "settled"], str(r.plan.settled - D(".01")))
    _reject_changed_entry_history(r, monkeypatch, ["plan", "entry", "slot"], 18)

    def lost(raw):
        reply = r.exchange(raw)
        if r.calls[-1] == "POST":
            raise TimeoutError
        return reply

    r.peer = order_wire.SimulatedOrders(r.binding.account, lost, daily=True)
    r.now = r.pacer.reserve(r.earliest - rotation.READ, READ_COST + 3, rotation.READ) + rotation.READ
    before = len(r.calls)
    assert r.step(r.cutoff) == "unknown" and ex.halted(r.db, r.binding) == "lost_receipt"
    replay(r.db, r.disposable_databases, _forge_entry, binding=r.binding)
    assert ex.lookup(r.db, r.binding, r.plan) == (r.command,)
    r.now += timedelta(seconds=3)
    r.orders[broker.client_id(r.command)].update(status="filled", filled_qty="0.1809",
                                                 filled_avg_price="100", filled_at=r.now.isoformat())
    assert r.step(r.cutoff) == "filled" and r.step(r.cutoff) == "held"
    assert ex.halted(r.db, r.binding) == "lost_receipt" and r.calls[before:] == ["GET", "POST", "GET"]
