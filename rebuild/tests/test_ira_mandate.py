"""Three consecutive synthetic Roth sessions, using disposable databases and in-memory wire and stores."""

from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, checkpoint, dispatch, execution as ex, guard, projection, transition, vault
from aegis_ira.guard_exercise import sample
from stocker_batch.aegis_max import Reading
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from stocker_batch.testudo_scaling import Mark
from test_ira_capital import checkpoint_source
from test_ira_checkpoint import Objects, Pins
from test_testudo import position


NAMES = tuple("ABCDEFGHIJKLMNOPQRS")  # Permanent IDs sort on both sides of BIL.
FIRST = date(2027, 1, 4)
START = datetime(2027, 1, 4, 14, 32, tzinfo=UTC)


def model(day, opening, price, lineage, shared):
    portfolio = position(NAMES)
    calendar = closing_calendar(day)
    history = tuple(rank.model_copy(update=dict(session=str(session)))
                    for rank, session in zip(portfolio.book.history, calendar.sessions_window(day, -4).date, strict=True))
    book = portfolio.book.model_copy(update=dict(session=day, history=history, cash=D(1000)))
    marks = {sid: Mark(session=day, asset_id=UUID(int=index), symbol="BIL" if sid == "BIL" else sid * 3,
                       raw_close=D(100 if sid == "BIL" else price))
             for index, sid in enumerate((*NAMES, "BIL"), 1)}
    close = SimpleNamespace(reading=Reading(day, opening, 60, 40, True, True, True, .55, .55, 1., .2),
                            portfolio=portfolio.model_copy(update=dict(book=book)), marks=marks,
                            nav=D(1000 + 19 * 10 * price), lineage=lineage * 64, receipt="e" * 64,
                            notices=(), quarantined=())
    data = projection._model(close, shared * 64)
    return data, vault.Market(close=day, lineage=close.lineage, shared_sha256=data["shared_sha256"])


def test_january_fourth_full_compounding_mandate_and_cold_carry(disposable_databases):
    _, base, _ = sample("formation")
    binding = ex.Binding(account=base.account, first=FIRST, capital=D(20000), compound=True,
                         mandate="f" * 64, reuse_posted=True)
    now, cash = START, binding.capital
    positions, orders, calls = {}, {}, []

    def read():
        holdings = tuple(guard.Holding(asset=line.asset, symbol=line.symbol, observed=now,
                                       eligible_fractional_us_equity=True, position=positions.get(line.symbol, D(0)))
                         for line in plan.lines)
        return base.model_copy(update=dict(plan_hash=guard.fingerprint(plan), approved_cap=plan.capital,
                                           observed=now, lineage=plan.lineage, restored_lineage=plan.lineage,
                                           cash=cash, power=cash, settled=cash, inventory=holdings))

    def wire(method, path, body):
        calls.append(method)
        if method == "GET":
            assert body is None and path.startswith("/v2/orders:by_client_order_id?client_order_id=")
            item = orders.get(path.split("=")[1])
            return (200, canonical_json(item)) if item else (404, b"{}")
        assert method == "POST" and path == "/v2/orders"
        item = json.loads(body)
        key = item["client_order_id"]
        assert key not in orders and item["side"] == "buy" and "qty" not in item
        asset = next(line.asset for line in plan.lines if line.symbol == item["symbol"])
        item.update(id=str(UUID(int=1000 + asset.int)), asset_id=str(asset), asset_class="us_equity",
                    order_class="simple", status="accepted", filled_qty="0", filled_avg_price=None, filled_at=None)
        orders[key] = item
        return 200, canonical_json(item)

    with ExitStack() as stack:
        def fresh(dsn=None):
            conn = stack.enter_context(psycopg.connect(dsn or disposable_databases(), autocommit=True))
            ex.initialize(conn, binding)
            return conn

        source = disposable_databases()
        db = fresh(source)
        peer = broker.synthetic(binding.account, wire)
        stores = dict(objects=Objects(), pins=Pins())
        data, market = model(date(2026, 12, 31), FIRST, 100, "a", "b")
        inventory = transition.Inventory(account=binding.account, cash=cash, power=cash, settled=cash,
                                         commitments=D(0), positions=(), previous_exposure=None,
                                         as_of=market.close, reconciled=True)
        plan = transition.bound(db, binding, data, inventory)
        assert plan.opening == FIRST and plan.exposure == D(".55")
        group = dispatch.begin(db, binding, plan, read(), now)
        assert len(group) == 20 and group[-1].symbol == "BIL"
        for command in group:
            assert dispatch.step(db, binding, plan, peer, read, lambda: now) == "pending"
            order = orders[broker.client_id(command)]
            cost = D(order["notional"])
            assert cost == (8999 if command.symbol == "BIL" else 549)
            assert command.symbol not in positions
            now += timedelta(seconds=1)
            positions[command.symbol] = cost / 100
            cash -= cost
            order.update(status="filled", filled_qty=str(positions[command.symbol]), filled_avg_price="100",
                         filled_at=now.isoformat())
            assert dispatch.step(db, binding, plan, peer, read, lambda: now) == "filled"
        assert cash == 570 and len(positions) == 20
        assert dispatch.step(db, binding, plan, peer, read, lambda: now) == "confirmed"
        assert ex.previous(db, binding) == plan
        first = checkpoint.publish(db, fresh(), binding, market, expected=None, **stores)
        assert first.tip.sequence == 1
        bill = group[-1].asset
        formed = checkpoint_source(market, first, stores, bill=bill)

        now = START + timedelta(days=1)
        data, market = model(FIRST, now.date(), 101, "c", "d")
        owned = tuple(transition.Position(asset=UUID(item["asset_id"]), symbol=item["symbol"], security=sid,
                                          quantity=positions[item["symbol"]]) for sid, item in data["marks"].items())
        inventory = inventory.model_copy(update=dict(cash=cash, power=cash, settled=cash, positions=owned,
                                                     previous_exposure=plan.exposure, as_of=FIRST))
        plan = transition.bound(db, binding, data, inventory)
        assert plan.capital == D("20104.31") and not any(line.buy or line.sell for line in plan.lines)
        saved = ex.capture(db, binding)
        with pytest.raises(ValueError):
            dispatch.begin(db, binding, plan, read(), now)
        with pytest.raises(ValueError):
            dispatch.begin_next(db, binding, plan, read, lambda: now, checkpoint_source=None)
        assert ex.capture(db, binding) == saved
        assert dispatch.begin_next(db, binding, plan, read, lambda: now, checkpoint_source=formed) == ()

        # Interrupt after the empty claim. Neither a restart nor a cold replay may infer confirmation.
        db.close()
        db = stack.enter_context(psycopg.connect(source, autocommit=True))
        cold = fresh()
        pending = checkpoint.publish(db, cold, binding, market, expected=first, **stores)
        assert pending.tip.prior == first.digest and pending.tip.sequence == 2
        incomplete = checkpoint_source(market, pending, stores, bill=bill)
        tomorrow, _ = model(plan.opening, date(2027, 1, 6), 98, "e", "f")
        carry = inventory.model_copy(update=dict(as_of=plan.opening))
        for journal in (db, cold):
            assert ex.lookup(journal, binding, plan) == ()
            with pytest.raises(ValueError):
                ex.previous(journal, binding)
            with pytest.raises(ValueError):
                transition.bound(journal, binding, tomorrow, carry)
        with pytest.raises(ValueError):
            dispatch.begin_next(db, binding, plan, read, lambda: now, checkpoint_source=incomplete)

        now += timedelta(seconds=3)  # The claim's original inventory has expired.
        observe = Mock(wraps=read)
        assert dispatch.step(db, binding, plan, peer, observe, lambda: now) == "confirmed"
        confirmed = ex.capture(db, binding)
        assert dispatch.step(db, binding, plan, peer, observe, lambda: now) == "confirmed"
        observe.assert_called_once_with()
        assert ex.capture(db, binding) == confirmed

        # The latest published image contains the idle claim but lacks the confirmation.
        prior = plan
        now = START + timedelta(days=2)
        plan = transition.bound(db, binding, tomorrow, carry)
        assert plan.capital == D("19791.38") and not any(line.buy or line.sell for line in plan.lines)
        with pytest.raises(ValueError):
            dispatch.begin_next(db, binding, plan, read, lambda: now, checkpoint_source=incomplete)
        assert ex.capture(db, binding) == confirmed
        final = checkpoint.publish(db, fresh(), binding, market, expected=pending, **stores)
        assert final.tip.prior == pending.digest and final.tip.sequence == 3
        assert final.tip.events == pending.tip.events and final.tip.journal != pending.tip.journal
        complete = checkpoint_source(market, final, stores, bill=bill)
        restored = fresh()
        assert checkpoint.recover(restored, binding, market, expected=final, **stores) == {
            "restored": True, "held": True, "trading": False}
        assert ex.capture(restored, binding) == ex.capture(db, binding)
        assert ex.previous(restored, binding) == prior
        with pytest.raises(ValueError):
            ex.halt(restored, binding)

        assert plan == transition.bound(restored, binding, tomorrow, carry)
        with pytest.raises(ValueError):
            dispatch.begin_next(restored, binding, plan, read, lambda: now, checkpoint_source=complete)
        assert dispatch.begin_next(db, binding, plan, read, lambda: now, checkpoint_source=complete) == ()
        stale = read()
        now += timedelta(seconds=3)
        assert dispatch.step(db, binding, plan, peer, lambda: stale, lambda: now) == "held"
        assert ex.halted(db, binding) == "stage_evidence"
        with pytest.raises(ValueError):
            ex.previous(db, binding)
        assert calls == ["GET", "POST", "GET"] * 20
