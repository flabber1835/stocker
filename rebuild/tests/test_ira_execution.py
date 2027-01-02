"""Offline wire exercises against one private disposable PG database per binding."""

from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, execution as ex, execution_recovery as restore, guard_journal as journal, vault
from aegis_ira.guard import fingerprint
from aegis_ira.guard_exercise import sample
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json


PLAN, EVIDENCE, NOW = sample("formation")
BINDING = ex.Binding(account=PLAN.account, first=PLAN.opening, capital=PLAN.capital,
                     mandate="d" * 64, reuse_posted=True)
POSITIONS = {(line.asset, line.symbol): D(q) for line, q in zip(PLAN.lines, ("54.99", "44.99"))}


class Fixture:
    def __init__(self, *, status="filled", failure=None):
        self.status = status
        self.failure = failure
        self.calls = []
        self.orders = {}
        self.adapter = broker.synthetic(BINDING.account, self, fees={UUID(int=9801): D(".20")})

    def __call__(self, method, path, body):
        self.calls.append(method)
        if method == "GET":
            assert body is None and path.startswith("/v2/orders:by_client_order_id?client_order_id=")
            record = self.orders.get(path.split("=")[1])
            return (200, canonical_json(record)) if record else (404, b"{}")
        if method == "DELETE":
            assert body is None and path == "/v2/orders/" + self.first["id"]
            return 204, b""
        assert method == "POST" and path == "/v2/orders"
        order = json.loads(body)
        sale = order["side"] == "sell"
        asset = {"AAA": 101, "BBB": 102, "BIL": 103}[order["symbol"]]
        qty = "100" if sale else str(D(order["notional"]) / D(100))
        price = "100.003" if sale else "100"
        stamp = (NOW - timedelta(seconds=1) if sale else NOW).isoformat()
        if self.status == "partially_filled":
            qty = "1"
        elif self.status != "filled":
            price, qty, stamp = None, "0", None
        order.update(id=str(UUID(int=9801 if sale else asset + 100)), asset_id=str(UUID(int=asset)),
                     asset_class="us_equity", order_class="simple", status=self.status,
                     filled_qty=qty, filled_avg_price=price, filled_at=stamp)
        self.orders[order["client_order_id"]] = order
        if self.failure:
            self.failure(order)
        return 200, canonical_json(order)

    @property
    def first(self):
        return next(iter(self.orders.values()))


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        yield conn


def replay(db, disposable_databases, change=None, *, binding=BINDING):
    archive = ex.capture(db, binding)
    with psycopg.connect(disposable_databases(), autocommit=True) as fresh:
        ex.initialize(fresh, binding)
        digest = sha256(archive).hexdigest()
        assert restore.inspect(archive, digest) == binding
        with pytest.raises(ValueError):
            ex.restore(fresh, binding, archive, "0" * 64)
        if change:
            raw = json.loads(archive)
            change(raw)
            forged = canonical_json(raw)
            with pytest.raises(ValueError):
                ex.restore(fresh, binding, forged, sha256(forged).hexdigest())
            assert not fresh.execute("SELECT 1 FROM roth_execution.fence").fetchone()
        assert ex.restore(fresh, binding, archive, digest) == dict(restored=True, held=True, trading=False)
        assert ex.capture(fresh, binding) == archive
        with pytest.raises(ValueError):
            ex.halt(fresh, binding)


def test_held_disposable_only_and_binding(db, monkeypatch):
    adapter = Fixture().adapter
    with pytest.raises(PermissionError):
        broker.live()
    with pytest.raises(ValueError):
        journal.claim(db, PLAN, EVIDENCE, NOW)
    with pytest.raises(ValueError):
        ex.initialize(db, BINDING)
    assert db.execute("SELECT armed FROM roth_execution.gate").fetchone() == (False,)
    with monkeypatch.context() as patch:
        patch.setattr(type(db.info), "dbname", property(lambda _: "aegis_roth_" + PLAN.account.hex))
        with pytest.raises(ValueError):
            ex.run(db, BINDING, PLAN, EVIDENCE, NOW, adapter)
    for change in (dict(account=UUID(int=5)), dict(mandate="e"*64), dict(capital=D("999")),
                   dict(reuse_posted=False), dict(first=PLAN.close)):
        with pytest.raises(ValueError):
            ex.run(db, BINDING.model_copy(update=change), PLAN, EVIDENCE, NOW, adapter)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, broker.synthetic(UUID(int=111), Fixture()))
    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE.model_copy(update={"trading": True}), NOW, adapter)
    assert not adapter.transport.calls


@pytest.mark.parametrize("field", ["asset", "account"])
def test_recovery_rejects_broker_order_id_equal_to_another_identity(db, disposable_databases, field):
    first, _ = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, Fixture(status="accepted").adapter)

    def change(raw):
        row, = [d for d in raw["delivery"] if d["seen"] is not None]
        assert row["seen"]["status"] == "accepted"
        row["seen"]["broker"] = str(getattr(first, field))

    replay(db, disposable_databases, change)


def test_untimed_fixture_cannot_authenticate_a_broker_update(db, disposable_databases):
    fixture = Fixture(failure=lambda order: order.update(updated_at=NOW.isoformat()))
    first, second = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    assert ex.halted(db, BINDING) == "invalid_fill"
    assert ex.status(db, BINDING, first) == "unknown"
    assert ex.status(db, BINDING, second) == "ready"
    assert fixture.calls == ["GET", "POST"]
    replay(db, disposable_databases)


def test_formation_confirm_replay_and_once_only(db, disposable_databases):
    fixture = Fixture()
    assert ex.previous(db, BINDING) is None
    commands = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    assert len(commands) == 2 and commands == ex.lookup(db, BINDING, PLAN)
    assert all(ex.status(db, BINDING, c) == "filled" for c in commands)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    assert fixture.calls == ["GET", "POST"] * 2
    with pytest.raises(ValueError):
        ex.previous(db, BINDING)
    assert ex.confirm(db, BINDING, PLAN, cash=D("2.10"), holdings=POSITIONS)
    assert ex.previous(db, BINDING) == PLAN
    replay(db, disposable_databases, lambda raw: raw["delivery"][0].update(client="other"))


def test_exact_posted_reuse_after_verifying_fee(db, disposable_databases):
    fixture = Fixture()
    no_fee = broker.synthetic(PLAN.account, fixture)
    sell, = ex.run(db, BINDING, *sample("sale"), no_fee)
    assert ex.status(db, BINDING, sell) == "unknown"
    with pytest.raises(ValueError):
        ex.run(db, BINDING, *sample("posted"), fixture.adapter)
    assert ex.recover(db, BINDING, sell, fixture.adapter) == "filled"
    buy = ex.run(db, BINDING, *sample("posted"), fixture.adapter)
    assert len(buy) == 2 and fixture.calls.count("POST") == 3
    replay(db, disposable_databases)


@pytest.mark.parametrize("error", [TimeoutError, KeyboardInterrupt])
def test_crash_after_transmission_lookup_only(db, disposable_database, disposable_databases, error):
    def crash(_):
        raise error()

    fixture = Fixture(failure=crash)
    if error == KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    else:
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    with psycopg.connect(disposable_database, autocommit=True) as restart:
        one, two = ex.lookup(restart, BINDING, PLAN)
        assert ex.status(restart, BINDING, one) == "unknown"
        assert ex.status(restart, BINDING, two) == "ready"
        assert ex.recover(restart, BINDING, two, fixture.adapter) == "ready"
        assert ex.recover(restart, BINDING, one, fixture.adapter) == "filled"
        assert ex.recover(restart, BINDING, one, fixture.adapter) == "filled"
        with pytest.raises(ValueError):
            ex.run(restart, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
        assert not ex.confirm(restart, BINDING, PLAN, cash=D(0), holdings={})
    assert fixture.calls == ["GET", "POST", "GET", "GET"]
    replay(db, disposable_databases)


def test_reconcile_will_not_overwrite_a_partial_with_a_missing_time_bound(db):
    f = Fixture(status="partially_filled")
    first, _ = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    raw = canonical_json(dict(f.first, filled_qty="2", filled_at=None))
    assert ex.reconcile(db, BINDING, first, raw) == "unknown"
    db.execute("UPDATE roth_execution.delivery SET seen = seen - 'last_known' WHERE attempted")
    assert ex.reconcile(db, BINDING, first, raw, timestamps={UUID(f.first["id"]): NOW}) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_fill"
    assert ex.status(db, BINDING, first) == "partial"
    assert f.calls == ["GET", "POST"]


def test_partial_cancel_late_fill_no_replacement(db, disposable_databases):
    f = Fixture(status="partially_filled")
    one, two = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    assert ex.status(db, BINDING, one) == "partial" and ex.status(db, BINDING, two) == "ready"
    assert ex.cancel(db, BINDING, one, f.adapter) == "unknown"
    assert ex.status(db, BINDING, one) == "partial"
    with pytest.raises(ValueError):
        ex.cancel(db, BINDING, one, f.adapter)
    f.first.update(status="canceled", filled_qty="2", filled_at=None)
    raw = canonical_json(f.first)
    assert ex.reconcile(db, BINDING, one, raw) == "unknown"
    assert ex.reconcile(db, BINDING, one, raw, timestamps={UUID(f.first["id"]): NOW}) == "canceled"
    assert f.calls == ["GET", "POST", "DELETE"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("qty,price", [("50", "109.98"), ("75", "73.32")])
def test_gap_changes_shares_only_on_dollar_buy(db, disposable_databases, qty, price):
    def gap(order):
        if order["symbol"] == "AAA":
            order.update(filled_qty=qty, filled_avg_price=price)

    f = Fixture(failure=gap)
    one, two = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    assert f.first["notional"] == "5499.00" and f.calls == ["GET", "POST"] * 2
    assert ex.status(db, BINDING, one) == ex.status(db, BINDING, two) == "filled"
    assert ex.halted(db, BINDING) is None
    positions = {**POSITIONS, (one.asset, one.symbol): D(qty)}
    assert ex.confirm(db, BINDING, PLAN, cash=D("2.10"), holdings=positions)
    replay(db, disposable_databases, lambda raw: raw.update(version="held-roth-execution/1"))


@pytest.mark.parametrize("price", ["89.25", "99.90", "111.11"])
def test_gap_on_sale_requires_real_net_proceeds(db, disposable_databases, price):
    def gap(order):
        if order["side"] == "sell":
            order.update(filled_avg_price=price)

    fixture = Fixture(failure=gap)
    sell, = ex.run(db, BINDING, *sample("sale"), fixture.adapter)
    assert fixture.first["qty"] == "100.000000000" and ex.status(db, BINDING, sell) == "filled"
    plan, evidence, now = sample("posted")
    gross = D(price) * 100
    net = gross - D(".20")
    assert ex.confirm(db, BINDING, plan, cash=net, holdings={})
    with pytest.raises(ValueError):
        ex.run(db, BINDING, plan, evidence, now, fixture.adapter)
    sale = evidence.sales[0].model_copy(update={"gross": gross})
    posted = evidence.model_copy(update=dict(cash=net, power=net, sales=(sale,)))
    if net < D(10000):
        with pytest.raises(ValueError):
            ex.run(db, BINDING, plan, posted, now, fixture.adapter)
        assert fixture.calls == ["GET", "POST"]
    else:
        assert len(ex.run(db, BINDING, plan, posted, now, fixture.adapter)) == 2
        assert fixture.calls == ["GET", "POST"] * 3
    assert ex.halted(db, BINDING) is None
    replay(db, disposable_databases)


def test_halt_before_post_and_lost_first_marker(db, disposable_database):
    def stop(method, path, body):
        assert method == "GET"
        with psycopg.connect(disposable_database, autocommit=True) as other:
            ex.halt(other, BINDING, "incident")
        return 404, b"{}"

    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, broker.synthetic(PLAN.account, stop))
    assert ex.halted(db, BINDING) == "incident"
    assert all(ex.status(db, BINDING, command) == "ready" for command in ex.lookup(db, BINDING, PLAN))


def test_pre_send_clock_expires_after_marker(db, disposable_databases):
    f = Fixture()
    clock = iter((NOW, NOW + timedelta(seconds=3)))
    commands = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, broker.synthetic(PLAN.account, f, clock=clock.__next__))
    assert ex.status(db, BINDING, commands[0]) == "unknown"
    assert ex.recover(db, BINDING, commands[0], f.adapter) == "unknown"
    assert f.calls == ["GET", "GET"]
    ex.halt(db, BINDING)
    with pytest.raises(ValueError):
        ex.retire_unsent(db, BINDING, PLAN, cash=PLAN.cash, holdings={}, open_orders=())
    replay(db, disposable_databases)


def test_retire_stopped_suffix_requires_matching_terminal_inventory_and_proof(db, disposable_databases):
    def crash(_):
        raise TimeoutError()

    f = Fixture(failure=crash)
    one, two = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    market = vault.Market(close=PLAN.close, lineage=PLAN.lineage, shared_sha256="c" * 64)
    cash = PLAN.cash - one.size
    holdings = {(one.asset, one.symbol): D("54.99")}

    def retire(plan=PLAN, funds=cash, shares=holdings, pending=()):
        return ex.retire_unsent(db, BINDING, plan, cash=funds, holdings=shares, open_orders=pending)

    ex.halt(db, BINDING, "exercise")
    with pytest.raises(ValueError):
        retire()
    assert ex.recover(db, BINDING, one, f.adapter) == "filled"
    previous = vault.seal(db, BINDING, market)
    for change in [dict(funds=cash + D(".01")), dict(shares={}), dict(pending=("open",)),
                   dict(plan=PLAN.model_copy(update=dict(lineage="e" * 64)))]:
        with pytest.raises(ValueError):
            retire(**change)
        assert ex.status(db, BINDING, two) == "ready"
    assert retire() == (two,)
    assert ex.status(db, BINDING, two) == ex.recover(db, BINDING, two, f.adapter) == "retired"
    assert f.calls == ["GET", "POST", "GET"]
    assert db.execute("SELECT outcome,broker FROM roth_execution.intents WHERE request=%s",
                      (two.request,)).fetchone() == ("unknown", None)
    assert ex.confirm(db, BINDING, PLAN, cash=cash, holdings=holdings)
    with pytest.raises(ValueError):
        retire()
    with pytest.raises(ValueError):
        ex.previous(db, BINDING)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    anchor, data = vault.seal(db, BINDING, market, previous=previous)
    assert anchor.tip.events == previous[0].tip.events and anchor.tip.prior == previous[0].digest
    assert data.startswith(b"AEGIS-ROTH/2\n")
    image, _ = vault._open(BINDING, anchor, data)
    altered = tuple(row.model_copy(update={"retired": False}) for row in image.delivery)
    with pytest.raises(ValueError):
        vault._continues(image.model_copy(update={"delivery": altered}), image)
    with psycopg.connect(disposable_databases(), autocommit=True) as fresh:
        ex.initialize(fresh, BINDING)
        vault.recover(fresh, BINDING, market, anchor, data)
        assert ex.status(fresh, BINDING, one) == "filled" and ex.status(fresh, BINDING, two) == "retired"
        assert ex.halted(fresh, BINDING) == "exercise"
    replay(db, disposable_databases, lambda raw: raw.update(confirmed=[]))
    replay(db, disposable_databases, lambda raw: raw.update(halt=None))


def test_all_unsent_require_halt_and_atomic_suffix(db, disposable_databases):
    f = Fixture()
    stale = broker.synthetic(PLAN.account, f, clock=lambda: NOW + timedelta(seconds=3))
    commands = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, stale)
    assert f.calls == ["GET"]
    with pytest.raises(ValueError):
        ex.retire_unsent(db, BINDING, PLAN, cash=PLAN.cash, holdings={}, open_orders=())
    ex.halt(db, BINDING)
    assert ex.retire_unsent(db, BINDING, PLAN, cash=PLAN.cash, holdings={}, open_orders=()) == commands
    assert all(ex.status(db, BINDING, c) == "retired" for c in commands)
    replay(db, disposable_databases, lambda raw: raw["delivery"][0].update(retired=False))
    replay(db, disposable_databases, lambda raw: raw["delivery"][0].update(attempted=True))


def test_retirement_serializes_unexpected_lookup_under_concurrent_halt(db, disposable_database, disposable_databases):
    attempts = []

    def lookup(method, path, body):
        assert method == "GET"
        with psycopg.connect(disposable_database, autocommit=True) as other:
            ex.halt(other, BINDING)
            with pytest.raises(ValueError):
                ex.retire_unsent(other, BINDING, PLAN, cash=PLAN.cash, holdings={}, open_orders=())
            attempts.append(True)
        return 200, b"malformed"

    commands = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, broker.synthetic(PLAN.account, lookup))
    assert attempts and ex.halted(db, BINDING) == "manual"
    with pytest.raises(ValueError):
        ex.retire_unsent(db, BINDING, PLAN, cash=PLAN.cash, holdings={}, open_orders=())
    assert all(ex.status(db, BINDING, c) == "ready" for c in commands)
    replay(db, disposable_databases)


def test_partial_or_canceled_partial_is_not_clean_retirement(db):
    f = Fixture(status="partially_filled")
    first, _ = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    ex.halt(db, BINDING)
    holdings = {(first.asset, first.symbol): D(1)}
    for status in ("partial", "canceled"):
        if status == "canceled":
            f.first.update(status="canceled")
            assert ex.recover(db, BINDING, first, f.adapter) == status
        with pytest.raises(ValueError):
            ex.retire_unsent(db, BINDING, PLAN, cash=PLAN.cash - 100, holdings=holdings, open_orders=())


def test_rejected_and_contradiction_after_restart(db, disposable_databases):
    f = Fixture(status="rejected")
    one, two = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, f.adapter)
    assert ex.status(db, BINDING, one) == "rejected" and ex.status(db, BINDING, two) == "ready"
    assert f.calls == ["GET", "POST"]
    assert ex.reconcile(db, BINDING, one, canonical_json(dict(f.first, status="new"))) == "conflict"
    assert ex.halted(db, BINDING) == "conflict"
    assert ex.status(db, BINDING, one) == "rejected"
    conflict, = json.loads(ex.capture(db, BINDING))["incidents"]
    assert conflict["previous"]["status"] == "rejected" and conflict["incoming"]["status"] == "new"
    replay(db, disposable_databases, lambda raw: raw.update(incidents=[]))


def test_partial_missing_timestamp_cannot_hide_reduced_cumulative_gross(db, disposable_databases):
    fixture = Fixture(status="partially_filled")
    first, _ = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    lower = dict(fixture.first, filled_qty="2", filled_avg_price="40", filled_at=None)
    assert ex.reconcile(db, BINDING, first, canonical_json(lower)) == "conflict"
    assert ex.halted(db, BINDING) == "conflict"
    assert ex.status(db, BINDING, first) == "partial"
    replay(db, disposable_databases)


def test_malformed_cumulative_wire_evidence_survives_restart_without_raw_input(db, disposable_databases):
    fixture = Fixture(status="partially_filled")
    first, _ = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    malformed = canonical_json(dict(fixture.first, filled_qty="10000", unrelated="never copy this"))
    assert ex.reconcile(db, BINDING, first, malformed) == "conflict"
    fixture.first.update(filled_avg_price="NaN")
    assert ex.recover(db, BINDING, first, fixture.adapter) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_order"
    archive = ex.capture(db, BINDING)
    bad, other = json.loads(archive)["incidents"]
    assert bad["raw_sha256"] == sha256(malformed).hexdigest() and b"never copy this" not in archive
    assert bad["previous"] == other["previous"] and bad["previous"]["status"] == "partially_filled"
    assert other["raw_sha256"] == sha256(canonical_json(fixture.first)).hexdigest()
    replay(db, disposable_databases)


def test_known_order_duplicate_broker_id_is_held_without_overwriting(db, disposable_databases):
    fixture = Fixture(failure=lambda order: order.update(id=str(UUID(int=300))))
    one, two = ex.run(db, BINDING, PLAN, EVIDENCE, NOW, fixture.adapter)
    assert ex.status(db, BINDING, one) == "filled" and ex.status(db, BINDING, two) == "unknown"
    assert ex.halted(db, BINDING) == "conflict"
    replay(db, disposable_databases)


def test_inventory_proof_rechecked_for_new_session(db):
    ex.run(db, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
    assert ex.confirm(db, BINDING, PLAN, cash=D("2.10"), holdings=POSITIONS)
    db.execute("UPDATE roth_execution.confirmed SET proof=repeat('a',64)")
    with pytest.raises(ValueError):
        ex.previous(db, BINDING)


def test_incorrect_confirm_persistent_stop(db, disposable_databases):
    ex.run(db, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
    assert not ex.confirm(db, BINDING, PLAN, cash=D("2.11"), holdings=POSITIONS)
    assert ex.halted(db, BINDING) == "inventory"
    replay(db, disposable_databases)


def test_missed_session_dividend_and_verified_split(db, disposable_databases):
    adapter = Fixture().adapter
    ex.run(db, BINDING, PLAN, EVIDENCE, NOW, adapter)
    cal = closing_calendar(PLAN.opening)
    close = cal.next_session(PLAN.opening).date()
    day = cal.next_session(close).date()
    stamp = NOW + (day - PLAN.opening)
    cash = D("3.10")
    capital = dict(cash=cash, settled=cash, power=cash)
    units = (D("109.98"), D("44.99"))
    lines = tuple(l.model_copy(update=dict(start=q, buy=D(0))) for l, q in zip(PLAN.lines, units))
    plan = PLAN.model_copy(update=dict(close=close, opening=day, lines=lines, **capital))
    inventory = tuple(q.model_copy(update=dict(position=quantity, observed=stamp))
                      for q, quantity in zip(EVIDENCE.inventory, units))
    evidence = EVIDENCE.model_copy(update=dict(plan_hash=fingerprint(plan), observed=stamp,
                                               inventory=inventory, **capital))
    events = (journal.Activity(identity=UUID(int=999), effective=stamp, kind="dividend", amount=D(1)),
              journal.Activity(identity=UUID(int=998), effective=stamp, kind="split", amount=D(0),
                               asset=lines[0].asset, numerator=2))
    recovery = journal.Recovery(previous=fingerprint(PLAN), current=fingerprint(plan),
                                proof="f" * 64, cash=cash, settled=cash, activities=events)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, plan, evidence, stamp, adapter, recovery=recovery)
    assert ex.confirm(db, BINDING, PLAN, cash=D("2.10"), holdings=POSITIONS)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, plan, evidence, stamp, adapter)
    assert ex.run(db, BINDING, plan, evidence, stamp, adapter, recovery=recovery) == ()
    replay(db, disposable_databases, lambda raw: raw.update(confirmed=[]))
