"""Simulated retail accruals and independent next-opening debit evidence."""
from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal as D, ROUND_UP
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, daily_fees as fees, daily_statement as report, dispatch
from aegis_ira import execution as ex, guard, guard_journal as journal, order_wire as wire
from stocker_batch.postgres import canonical_json
from test_ira_capital import formation
from test_ira_defensive import Defensive
from test_ira_execution import NOW, replay
from test_ira_order_wire import FREE, SUCCESS, WIRE, parse, response
from test_ira_roundtrip import NAMES, PRICE, READ, READ_COST, STOCKS, mandate


def test_account_day_rounding():
    qty = D("59.5138")
    assert fees.assess(qty, D(0)).total == fees.assess(qty * 20, D(0)).total == D(".01")
    assert fees.assess(D(2500), D(125000)) == fees.Charges(sec=D("2.58"), cat=D(".01"), taf=D(0))
    assert fees.assess(D("10000"), D("50000")).total == D("1.06")
    assert fees.assess(D("10000.000000001"), D("50000.0000000001")).total == D("1.08")
    assert fees.assess(D(0), D(0)).total == 0
    with pytest.raises(ValueError):
        fees.assess(D(-1), D(0))


def posting(plan, code, amount, when):
    return report.Debit(key=f"{plan.opening}/{code}", subtype=code, kind="FEE", status="executed",
                        currency="USD", net=-amount, created=when)


def statement(plan, charges, when):
    debits = tuple(posting(plan, kind, value, when) for kind, value in charges.items() if value)
    return report.Statement(account=plan.account, effective=plan.opening, plan_hash=guard.fingerprint(plan),
                            complete=True, debits=debits)


class Day(Defensive):
    def load(self, index, targets=("1", "0", "1")):
        if index:
            self.statement = statement(self.plan, self.charges, self.now + timedelta(hours=15))
        day = mandate.FIRST + timedelta(days=index)
        close = day - timedelta(days=1) if index else date(2026, 12, 31)
        data, _ = mandate.model(close, day, 100, "ace1"[index], "bdf2"[index])
        data["portfolio"]["book"]["cash"] = "1000"
        data.update(nav="21000", target=targets[index])
        if targets[index] == "0":
            data["assets"] = data["assets"][-1:]
        self.prepare(data, D(targets[index - 1]) if index else None)
        self.qty = self.sold = D(0)
        self.charges = {"CAT": D(0), "SEC": D(0)}
        self.peer = wire.SimulatedOrders(self.binding.account, self.exchange, daily=True)

    def exchange(self, raw):
        method, path, body = parse(raw)
        status, data = self.wire(method, path, body)
        if status == 404:
            return wire.Absent(self.binding.account, path.split("=")[1])
        row = json.loads(data)
        if row["status"] != "filled":
            return wire.Reply(response(data))
        qty = D(row["filled_qty"])
        self.qty += qty
        if row["side"] == "sell":
            self.sold += qty * PRICE
        before = sum(self.charges.values())
        self.charges = {"CAT": (self.qty * 3 / 1000000).quantize(D(".01"), rounding=ROUND_UP),
                        "SEC": (self.sold * 206 / 10000000).quantize(D(".01"), rounding=ROUND_UP)}
        self.increment = sum(self.charges.values()) - before
        return wire.Reply(response(data), accrual=fees.Accrual(
            account=self.binding.account, opening=self.plan.opening, order=UUID(row["id"]),
            quantity=qty, amount=self.increment,
            charges=fees.Charges(cat=self.charges["CAT"], sec=self.charges["SEC"], taf=D(0))))

    def claim(self):
        if self.plan.opening == self.binding.first or self.sales:
            return super().claim()
        self.now = self.pacer.reserve(self.now, READ_COST, READ) + READ
        return dispatch.begin_next(self.db, self.binding, self.plan, self.evidence, lambda: self.now,
                                   checkpoint_source=self.source, eligible=self.permit, statement=self.statement)

    def post(self, cmd, quantity, lag):
        gross = quantity * PRICE
        if cmd.side == "sell":
            assert self.positions.pop(cmd.symbol) == quantity
            self.sales.append(guard.Sale(asset=cmd.asset, broker=self.order_id(cmd.asset), quantity=quantity,
                                         gross=gross, fee=self.increment, filled=self.now))
            self.cash += gross - self.increment
        else:
            self.positions[cmd.symbol] = quantity
            self.settled = max(D(0), self.settled - gross - self.increment)
            self.cash -= gross + self.increment
        self.power = self.cash
        self.now += timedelta(seconds=4)
        assert self.cash >= 0


@pytest.fixture
def run(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Day(db, disposable_databases, order_protocol=fees.PROTOCOL)


def test_portfolio_and_next_day_postings(run):
    run.load(0)
    run.stage("buy", 20)
    assert run.cash == D("5972.39") and set(run.positions) == STOCKS
    run.load(1)
    assert run.plan.capital == D("124999.99")
    run.stage("sell", 20)
    assert run.charges == {"CAT": D(".01"), "SEC": D("2.46")}
    assert run.cash == D("124997.52") and not run.positions
    bill, = run.stage("buy", 1)
    assert bill.symbol == "BIL" and bill.size == D("124996.52") and run.cash == 1
    run.load(2)
    assert run.plan.capital == D("124997.52")
    run.stage("sell", 1)
    run.stage("buy", 20)
    assert run.cash + PRICE * sum(run.positions.values()) == D("124994.93")
    assert run.calls.count("POST") == len(run.orders) == 62
    assert ex.previous(run.db, run.binding) == run.plan
    run._checkpoint()


def test_reg_and_sec_consume_one_daily_charge_without_renaming_the_posting():
    _, plan, _ = formation()
    totals = fees.Charges(cat=D(".01"), sec=D("1.22"), taf=D(0))
    stamp = NOW + timedelta(hours=17)
    valid = statement(plan, {"CAT": D(".01"), "REG": D("1.22")}, stamp)
    cat, reg = valid.debits
    sec = posting(plan, "SEC", D("1.22"), stamp)
    assert reg.subtype == "REG" and reg.key != sec.key
    assert report.Statement.model_validate_json(valid.model_dump_json()) == valid

    def check(debits, used):
        report.verify(valid.model_copy(update={"debits": debits}), plan, totals,
                      earliest=NOW, observed=NOW + timedelta(days=1), used=used)

    used = set()
    for bad in ((cat, reg, sec), (cat, sec, reg), (cat, reg.model_copy(update={"net": D("-1.21")})),
                (reg.model_copy(update={"net": cat.net}), sec), (cat,)):
        with pytest.raises(ValueError):
            check(bad, used)
        assert not used
    for spelling in ("reg", "REG ", "REGULATORY", "", None):
        with pytest.raises(ValueError):
            report.Debit.model_validate(reg.model_copy(update={"subtype": spelling}))
    check(valid.debits, used)
    assert used == {reg.key, cat.key}
    with pytest.raises(ValueError):
        check((cat.model_copy(update={"key": "fresh"}), sec.model_copy(update={"key": reg.key})), used)
    assert used == {reg.key, cat.key}


def test_prior_debit_identity_and_chronology():
    _, plan, _ = formation()
    totals = fees.Charges(cat=D(".01"), sec=D("1.22"), taf=D(0))
    stamp = NOW + timedelta(hours=17)
    observed = NOW + timedelta(days=1)
    valid = statement(plan, {"CAT": D(".01"), "SEC": D("1.22")}, stamp)
    cat, sec = valid.debits
    assert report.Statement.model_validate_json(valid.model_dump_json()) == valid

    def check(value, used):
        report.verify(value, plan, totals, earliest=NOW, observed=observed, used=used)

    used = set()
    check(valid, used)
    assert used == {cat.key, sec.key}
    with pytest.raises(ValueError):
        check(valid, used)
    for changes in (dict(complete=False), dict(effective=plan.close), dict(plan_hash="e" * 64),
                    dict(account=UUID(int=2028)), dict(debits=(cat,)), dict(debits=(cat, sec, sec))):
        with pytest.raises(ValueError):
            check(valid.model_copy(update=changes), set())
    for changes in (dict(created=NOW), dict(created=observed + timedelta(microseconds=1)), dict(net=D("1.22")),
                    dict(net=D("-1.21")), dict(net=D("-1.221")), dict(subtype="CAT"), dict(kind="DIV"),
                    dict(status="pending"), dict(key=cat.key), dict(currency="EUR"), dict(subtype="TAF")):
        used = set()
        with pytest.raises(ValueError):
            check(valid.model_copy(update={"debits": (cat, sec.model_copy(update=changes))}), used)
        assert not used
    with pytest.raises(ValueError):
        report.Statement.model_validate_json(valid.model_dump_json().replace('"-1.22"', '-1.220000000000000001'))
    empty = statement(plan, {}, stamp)
    report.verify(empty, plan, fees.assess(D(0), D(0)), earliest=NOW, observed=observed, used=set())


@pytest.fixture
def first(disposable_database):
    binding, plan, evidence = formation()
    binding = binding.model_copy(update={"order_protocol": fees.PROTOCOL})
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, binding)
        leg, sibling = dispatch.begin(db, binding, plan, evidence, NOW)
        row = fees.Accrual(account=binding.account, opening=plan.opening, order=FREE.order,
                           quantity=FREE.quantity, amount=D(".01"),
                           charges=fees.Charges(cat=D(".01"), sec=D(0), taf=D(0)))
        yield db, binding, plan, evidence, leg, sibling, row


def responses(first, *rows):
    db, binding, plan, evidence, leg, _, _ = first
    calls = []
    items = iter((wire.Absent(binding.account, broker.client_id(leg)), *rows))

    def exchange(raw):
        calls.append(parse(raw)[0])
        item = next(items)
        if item is TimeoutError:
            raise TimeoutError
        return item

    peer = wire.SimulatedOrders(binding.account, exchange, daily=True)

    def step(read=lambda: evidence):
        return dispatch.step(db, binding, plan, peer, read, lambda: NOW)

    return calls, step


def charged(row):
    return replace(SUCCESS, fee=None, accrual=row)


@pytest.mark.parametrize("fault", ["sibling", "opening", "offset", "requests", "evidence"])
def test_inconsistent_formation_cannot_be_looked_up_exported_or_delivered(first, fault):
    db, binding, plan, _, leg, sibling, row = first
    calls, step = responses(first, charged(row))
    assert ex.lookup(db, binding, plan) == (leg, sibling) and ex.capture(db, binding)
    if fault == "sibling":
        change = db.execute("""
            UPDATE roth_execution.intents SET issued=issued-interval '1 microsecond' WHERE request=%s
        """, (sibling.request,))
    elif fault == "opening":
        change = db.execute("UPDATE roth_execution.openings SET issued=issued+interval '1 microsecond'")
    elif fault == "offset":
        same_instant = NOW.astimezone(timezone(timedelta(hours=1))).isoformat()
        change = db.execute("""
            UPDATE roth_execution.history SET event=jsonb_set(event, '{issued}', to_jsonb(%s::text))
        """, (same_instant,))
    elif fault == "requests":
        change = db.execute("""
            UPDATE roth_execution.history SET event=jsonb_set(event, '{requests}',
                jsonb_build_array(event->'requests'->1, event->'requests'->0))
        """)
    else:
        change = db.execute("""
            UPDATE roth_execution.history SET event=jsonb_set(event, '{evidence,pending_transfer}', 'true')
        """)
    assert change.rowcount == 1
    with pytest.raises(ValueError):
        ex.lookup(db, binding, plan)
    with pytest.raises(ValueError):
        ex.capture(db, binding)
    with pytest.raises(ValueError):
        step()
    assert calls == [] and ex.halted(db, binding) == "stage_integrity"
    assert all(ex.status(db, binding, c) == "ready" for c in (leg, sibling))


@pytest.mark.parametrize("change", ["account", "order", "day", "quantity", "increment", "type", "legacy", "both"])
def test_invalid_accrual_stops_before_second_purchase(first, disposable_databases, change):
    db, binding, plan, _, leg, sibling, initial = first
    altered = {"account": dict(account=UUID(int=5252)), "day": dict(opening=plan.close),
               "order": dict(order=UUID(int=12)), "quantity": dict(quantity=D(1)),
               "increment": dict(amount=D(0)),
               "type": dict(charges=fees.Charges(cat=D(0), sec=D(".01"), taf=D(0)))}
    reply = SUCCESS if change == "legacy" else replace(SUCCESS, accrual=initial) if change == "both" else (
        charged(initial.model_copy(update=altered[change])))
    calls, step = responses(first, reply)
    assert step() == "conflict" and ex.halted(db, binding) in ("invalid_order", "invalid_fill")
    assert step() == "held"
    assert calls == ["GET", "POST"] and not ex._delivery(db, sibling).attempted
    replay(db, disposable_databases, binding=binding)


@pytest.mark.parametrize("lost", [True, False])
def test_lookup_of_missing_accrual_and_cold_recovery(first, disposable_databases, lost):
    db, binding, plan, evidence, leg, sibling, row = first
    calls, step = responses(first, TimeoutError if lost else charged(None), charged(row))
    assert step() == "unknown"
    replay(db, disposable_databases, binding=binding)
    assert step() == "filled" and calls == ["GET", "POST", "GET"]
    assert not ex._delivery(db, sibling).attempted
    assert bool(ex.halted(db, binding)) is lost
    with pytest.raises(ValueError):
        dispatch.step(db, binding, plan, wire.SimulatedOrders(binding.account, lambda raw: SUCCESS),
                      lambda: evidence, lambda: NOW)

    def alter(archive):
        obs = next(d["seen"] for d in archive["delivery"] if d["seen"])
        obs["daily"]["cat"] = "0.02"

    replay(db, disposable_databases, alter, binding=binding)


@pytest.mark.parametrize("cash_error", [0, 1, -1])
def test_accrued_cash_must_be_posted_exactly_once(first, cash_error):
    from test_ira_dispatch import snapshot

    db, binding, plan, _, leg, sibling, row = first
    absent = wire.Absent(binding.account, broker.client_id(sibling))
    calls, step = responses(first, charged(row), absent, TimeoutError)
    assert step() == "filled"
    amount = plan.cash - leg.size - D(".01") + D(cash_error).scaleb(-2)
    reading = snapshot(1, plan_hash=guard.fingerprint(plan), approved_cap=plan.capital,
                       cash=amount, power=amount, settled=amount)
    assert step(lambda: reading) == ("held" if cash_error else "unknown")
    assert calls.count("POST") == (1 if cash_error else 2)


def test_missing_statement_blocks_new_day_and_replay(run):
    run.load(0)
    run.stage("buy", 20)
    run.load(1)
    prior = run.statement
    posts = run.calls.count("POST")
    for bad in (None, prior.model_copy(update={"debits": ()}), prior.model_copy(update={"complete": False})):
        run.statement = bad
        with pytest.raises(ValueError, match="(Unverified simulated fee statement|Held Roth rehearsal blocked)"):
            run.claim()
        assert run.calls.count("POST") == posts
    run.statement = prior
    plan, power = run.plan, run.power
    run.power += D(".01")
    run.plan = run.plan.model_copy(update={"power": run.power})
    with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
        run.claim()
    run.plan, run.power = plan, power
    group = run.claim()
    assert len(group) == 20

    def alter(archive):
        archive["history"]["history"][-1]["statement"]["debits"] = []

    replay(run.db, run.disposable_databases, alter, binding=run.binding)

    # A changed debit ID after a restart must block delivery too.
    run.db.execute("""
        UPDATE roth_execution.history
        SET event=jsonb_set(event,'{statement,debits,0,key}','"altered"')
        WHERE event ? 'statement'
    """)
    run.command = group[0]
    with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
        run.step(run.cutoff)
    assert ex.halted(run.db, run.binding) == "stage_integrity" and run.calls.count("POST") == posts


@pytest.mark.parametrize("status", ["canceled", "expired"])
def test_terminal_partial_is_a_durable_incident(first, disposable_databases, status):
    db, binding, _, _, leg, sibling, _ = first
    raw = dict(WIRE, status=status, filled_qty="1")
    calls, step = responses(first, wire.Reply(response(canonical_json(raw))))
    assert step() == "unknown" and ex.halted(db, binding) == "incomplete"
    assert ex._delivery(db, leg).seen.status == status and not ex._delivery(db, sibling).attempted
    assert step() == "held" and calls == ["GET", "POST"]
    replay(db, disposable_databases, lambda data: data.update(halt=None), binding=binding)


def test_buy_charge_cannot_exceed_existing_headroom(first):
    _, _, _, _, leg, _, _ = first
    args = leg, NOW, "filled", FREE.order, FREE.quantity, leg.size
    assert journal._receipt(*args, D("1.00"), NOW, None, daily=True)[4] == 1
    with pytest.raises(ValueError):
        journal._receipt(*args, D("1.01"), NOW, None, daily=True)
    with pytest.raises(ValueError):
        journal._receipt(*args, D(".01"), NOW, None)


def test_legacy_mode_refuses_daily_supplement(first):
    _, binding, _, _, leg, _, row = first
    with pytest.raises(broker.Malformed):
        wire.SimulatedOrders(binding.account, lambda raw: charged(row))._read(leg, "GET")
    with pytest.raises(PermissionError):
        broker.live()


def test_daily_protocol_rejects_noncompound_binding(disposable_database):
    binding = formation()[0].model_copy(update={"order_protocol": fees.PROTOCOL, "compound": False})
    with psycopg.connect(disposable_database, autocommit=True) as db, pytest.raises(ValueError):
        ex.initialize(db, binding)
