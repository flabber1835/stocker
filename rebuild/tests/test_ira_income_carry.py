"""Exercise authenticated dividend carry through paired openings and fenced restores."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import daily_fees, daily_statement, dispatch, execution as ex, guard, income, order_wire
from aegis_ira import posted_close as pc
from aegis_ira.guard_exercise import sample
from stocker_batch.aegis_payments import Dividend
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_checkpoint import Objects, Pins
from test_ira_paired_dispatch import Paired, READ_COST
from test_ira_paired_recovery import _pin, run
from test_ira_posted_close import _evidence, _terms
from test_ira_reentry_reads import _body
import test_ira_roundtrip as rotation


class Carrying(Paired):
    def __init__(self, db, disposable_databases):
        self.db, self.disposable_databases = db, disposable_databases
        self.stores = dict(objects=Objects(), pins=Pins())
        self.source = None
        _, base, _ = sample("formation")
        self.base = base.model_copy(update={"account": UUID(int=100001)})
        self.cash = D(125000)
        self.binding = ex.Binding(account=self.base.account, first=rotation.mandate.FIRST, capital=self.cash,
                                  compound=True, mandate="f"*64, reuse_posted=True, defensive_bill="posted-v1",
                                  stock_return="proportional-v1", order_protocol=daily_fees.PROTOCOL,
                                  paired_daily="net-accrual-v1", income_policy="verified-div-v1")
        ex.initialize(db, self.binding)
        self.positions, self.orders, self.calls = {}, {}, []
        self.terms, self.payments = (), {}

    def _checkpoint(self):
        # advance already published this predecessor and keeps its fenced replay open.
        assert self.source.expected == self.stores["pins"].latest()
        assert ex.capture(self.posted.cold, self.binding) == ex.capture(self.db, self.binding)

    @contextmanager
    def advance(self, *, terms=(), payments=(), target="0"):
        """Close the old session and independently prepare the next simulated inventory."""
        close = self.plan.opening
        self.terms += (_terms(self, *terms),)
        self.payments[close] = deepcopy(payments)
        with _pin(self) as x:
            args = _evidence(self, x, self.terms, payments)
            for name in ("first", "second"):
                # Include every calendar date and all prior receipts in each fresh sweep.
                dates = (self.binding.first + timedelta(days=i)
                         for i in range((close - self.binding.first).days + 1))
                pages = tuple(income.Page(d, deepcopy(list(self.payments.get(d, ())))) for d in dates)
                args[name] = replace(args[name], pages=pages)
            self.remember()
            self.statement = args.pop("statement")
            self.posted = pc.Inputs(cold=x.cold, **args)
            self.prior_posts.extend(deepcopy(payments))
            self.cash += sum((D(row["net_amount"]) for row in payments), D(0))
            day = closing_calendar(close).next_session(close).date()
            index = len(self.terms)
            data, _ = rotation.mandate.model(close, day, 100, "ace135"[index], "bdf246"[index])
            data["target"] = target
            if target == "0":
                data["assets"] = data["assets"][-1:]
            self.prepare(data, self.plan.exposure)
            self.offset, self.partials = len(self.orders), {}
            self.qty = self.sold = D(0)
            self.charges = {"CAT": D(0), "SEC": D(0)}
            self.peer = order_wire.SimulatedOrders(self.binding.account, self.exchange, daily=True)
            self.now = self.earliest
            yield self

    def begin(self, posted, *, statement=None):
        return dispatch.begin_next(self.db, self.binding, self.plan, self.evidence, lambda: self.now,
                                   checkpoint_source=self.source, eligible=self.permit, posted=posted,
                                   statement=self.statement if statement is None else statement)

    def claim(self):
        if self.plan.opening == self.binding.first or self.sales:
            return super().claim()
        self.now = self.pacer.reserve(self.now, READ_COST, rotation.READ) + rotation.READ
        group = self.begin(self.posted)
        if group:
            with self.publish() as cold:
                assert ex.lookup(cold, self.binding, self.plan) == group
                assert all(ex.status(cold, self.binding, cmd) == "ready" for cmd in group)
        return group


@pytest.fixture
def carry(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(rotation.mandate, "NAMES", rotation.NAMES)
    monkeypatch.setattr(rotation, "READ_COST", READ_COST)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        yield Carrying(db, disposable_databases)


def _right(r, n):
    return Dividend(symbol="BIL", asset=r.bill, action=UUID(int=8800+n), session=str(r.plan.opening),
                    payable=str(r.plan.opening + timedelta(days=1)), rate="0.1", fingerprint=str(n)*64)


def _payment(r, term, key):
    assert str(r.plan.opening) == str(term.payable)
    return dict(id=key, activity_type="DIV", account_id=str(r.binding.account), asset_id=str(term.asset),
                symbol=term.symbol, corporate_action_id=str(term.action), net_amount="124.99", qty="1249.99",
                status="executed", date=str(r.plan.opening), currency="USD",
                created_at=(r.now + timedelta(hours=1)).isoformat())


def _earn(r):
    r.load(0, ("0",))
    r.stage("buy", 1)
    assert r.cash == r.power == D(".99") and r.positions == {"BIL": D("1249.99")}
    with r.advance():
        assert r.stage("idle", 0) == ()
    first = _right(r, 1)
    with r.advance(terms=(first,)):
        assert r.stage("idle", 0) == ()
    return _payment(r, first, "income::one")


def _check_overlap(r, row):
    calls = r.calls.copy()
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert run(x) == "matched" and run(x, restored=True) == "matched_held"
        for fault in ("missing", "changed", "duplicate"):
            bad = deepcopy(x.pair)
            for batch in bad.first, bad.second:
                rows = _body(batch, "activities").rows
                payment, = (item for item in rows if item["activity_type"] == "DIV")
                assert payment == row
                if fault == "missing":
                    rows.remove(payment)
                elif fault == "changed":
                    payment["qty"] = "0"  # Still an admissible standalone quantity.
                else:
                    rows.append(payment.copy())
            assert run(x, restored=True, read=lambda: bad) == "held", fault
        assert ex.capture(x.db, x.binding) == ex.capture(x.cold, x.binding) == original
    assert calls == r.calls


def paid(carry):
    """Leave a confirmed, checkpointed January 7 opening with a second right outstanding."""
    r = carry
    row = _earn(r)
    with r.advance(terms=(_right(r, 2),), payments=(row,)):
        assert r.plan.cash == r.plan.power == r.plan.settled == D("125.98")
        assert r.plan.capital == D("125124.98")
        assert r.stage("idle", 0) == ()
        # The sealed evidence must no longer depend on the caller's mutable pages.
        r.posted.first.pages[-1].rows[0].clear()
        r.posted.second.pages[-1].rows.clear()
    _check_overlap(r, row)
    return r


def _reject(r, posted, **kwargs):
    before = ex.capture(r.db, r.binding)
    calls = r.calls.copy()
    with pytest.raises(ValueError):
        r.begin(posted, **kwargs)
    assert ex.capture(r.db, r.binding) == before and r.calls == calls
    assert r.source.expected == r.stores["pins"].latest() and ex.halted(r.db, r.binding) is None


def test_income_policy_requires_an_independent_close_even_without_a_payment(carry):
    r = carry
    r.load(0, ("0",))
    r.stage("buy", 1)
    with r.advance():
        assert r.statement.income is None
        _reject(r, None)
        _reject(r, replace(r.posted, cold=r.db))
        _reject(r, replace(r.posted, expected="0"*64))
        _reject(r, replace(r.posted, second=replace(r.posted.second, pages=r.posted.first.pages)))
        debit, = r.statement.debits
        changed = debit.model_copy(update={"created": debit.created + timedelta(microseconds=1)})
        _reject(r, r.posted, statement=r.statement.model_copy(update={"debits": (changed,)}))
        assert r.stage("idle", 0) == () and r.plan.cash == D(".99")
    with _pin(r) as x:
        assert run(x, restored=True) == "matched_held"
        for edit in ({"id": "fill::substitute"}, {"price": "100.00"}):
            # Identical cumulative order economics cannot replace a sealed partial fill.
            changed = deepcopy(x.pair)
            for batch in changed.first, changed.second:
                fills = _body(batch, "activities").rows
                partial = next(item for item in fills if item.get("type") == "partial_fill")
                assert partial["price"] == "100"
                partial.update(edit)
            assert run(x, restored=True, read=lambda: changed) == "held"
    assert r.calls.count("POST") == 1


def test_matching_payment_changes_only_the_next_opening_by_exact_cents(carry):
    r = carry
    row = _earn(r)
    with r.advance(payments=(row,)):
        history = json.loads(ex.capture(r.db, r.binding))["history"]["history"]
        old = daily_statement.Carry.model_validate_json(canonical_json(history[-1]["statement"]["income"]))
        _reject(r, r.posted, statement=r.statement.model_copy(update={"income": old}))
        earlier = next(e["statement"]["income"] for e in history if e.get("statement"))
        expired = earlier["fills"][0]["key"]
        first, second, pair = deepcopy((r.posted.first, r.posted.second, r.posted.pair))
        for observation in first, second:
            observation.pages[-1].rows[0]["id"] = expired
        for batch in pair.first, pair.second:
            payment, = _body(batch, "activities").rows
            assert payment == row
            payment["id"] = expired
        _reject(r, replace(r.posted, first=first, second=second, pair=pair))
        plan = r.plan
        for delta in (D("-.01"), D("124.99")):
            cash = plan.cash + delta
            r.plan = plan.model_copy(update=dict(cash=cash, power=cash, settled=cash, capital=plan.capital + delta))
            r.cash = r.power = r.settled = cash
            assert guard.evaluate(r.plan, r.evidence(), r.now).stage == "idle"
            _reject(r, r.posted)
        r.plan = plan
        r.cash = r.power = r.settled = plan.cash
        assert r.stage("idle", 0) == ()
    assert r.calls.count("POST") == 1


def test_two_equal_distributions_are_credited_once_each_and_require_unchanged_history(carry):
    r = paid(carry)
    row = _payment(r, r.terms[-1].rows[0], "income::two")
    with r.advance(payments=(row,)):
        assert r.plan.cash == r.plan.power == r.plan.settled == D("250.97")
        assert r.plan.capital == D("125249.97")
        changed = list(r.terms)
        term, = changed[1].rows
        changed[1] = replace(changed[1], rows=(term.model_copy(update={"fingerprint": "9"*64}),))
        digest = pc.digest(r.source.expected, tuple(changed))
        _reject(r, replace(r.posted, terms=tuple(changed), expected=digest))
        # Even agreeing revised histories and paired reads cannot rewrite the first payment.
        first, second, pair = deepcopy((r.posted.first, r.posted.second, r.posted.pair))
        for observation in first, second:
            observation.pages[-2].rows[0]["qty"] = "0"
        for batch in pair.first, pair.second:
            prior, = (p for p in _body(batch, "activities").rows if p["id"] == "income::one")
            prior["qty"] = "0"
        _reject(r, replace(r.posted, first=first, second=second, pair=pair))
        assert r.stage("idle", 0) == ()
    _check_overlap(r, row)
    assert r.calls.count("POST") == 1
    history = json.loads(ex.capture(r.db, r.binding))["history"]["history"]
    statements = [e["statement"] for e in history if e.get("statement")]
    assert len(statements) == 4
    for day, statement in zip(r.terms, statements, strict=True):
        record = statement.pop("income")
        assert record["fee_hash"] == sha256(canonical_json(statement)).hexdigest()
        assert list(map(json.loads, record["first"])) == list(r.payments[day.opening])
        assert record["first"] == record["second"]


def test_rotation_after_income_consumes_one_credit_and_keeps_old_ids_reserved(carry):
    r = paid(carry)
    row = _payment(r, r.terms[-1].rows[0], "income::two")
    with r.advance(payments=(row,), target="1"):
        sale, = r.stage("sell", 1)
        assert sale.symbol == "BIL" and sale.size == D("1249.99")
        assert r.settled == D("250.97") and r.cash == r.power == D("125247.38")
        buys = r.stage("buy", 20)
        assert sum(b.size for b in buys) + r.cash + sum(r.charges.values()) == r.plan.capital
        assert set(r.positions) == rotation.STOCKS and r.calls.count("POST") == 22
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert ex.capture(x.cold, x.binding) == original and run(x, restored=True) == "matched_held"
        history = json.loads(original)["history"]["history"]
        stages = [e for e in history if e.get("plan", {}).get("opening") == str(r.plan.opening)]
        sale, buy = stages
        assert sale["statement"]["income"]["first"] and buy.get("statement") is None
        first = next(e["statement"]["income"] for e in history if e.get("statement"))
        for expired in ("income::one", first["fills"][0]["key"]):
            bad = deepcopy(x.pair)
            for batch in bad.first, bad.second:
                rows = _body(batch, "activities").rows
                assert all(item["id"] != expired for item in rows)
                next(item for item in rows if item["activity_type"] == "FILL")["id"] = expired
            assert run(x, restored=True, read=lambda: bad) == "held"
        assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == original
