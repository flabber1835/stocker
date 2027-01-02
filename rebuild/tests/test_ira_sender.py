"""Exercise one disarmed order against an in-memory exchange and a disposable sender ledger."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal as D
from itertools import count
import json
from threading import Barrier
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, guard, guard_journal as journal, pacing
from aegis_ira.guard_exercise import sample
from aegis_sender import ledger, sender
from stocker_batch.postgres import canonical_json
from test_ira_broker import LEG, NOW, PLAN, WIRE


_, EVIDENCE, _ = sample("formation")
CUTOFF = NOW + timedelta(seconds=1)
CLIENT = WIRE["client_order_id"]
POST = ("POST", "/v2/orders", broker.payload(LEG))
GET = ("GET", "/v2/orders:by_client_order_id?client_order_id=" + CLIENT, None)
FILLED = 200, "application/json", canonical_json(WIRE)
MISSING = 404, "application/json", b"{}"


class Exchange:
    def __init__(self, reply=FILLED):
        self.calls = []
        self.reply = reply

    def __call__(self, method, path, body):
        self.calls.append((method, path, body))
        return self.reply


def _initialize(db, plan=PLAN, stage="buy", cutoff=CUTOFF):
    pin = sender.seal(plan, stage, cutoff)
    ledger.initialize(db, plan.account, pin)
    return pin


def _submit(db, channel, *, plan=PLAN, evidence=EVIDENCE, cutoff=CUTOFF, now=NOW):
    return sender.submit(db, plan, evidence, channel, cutoff=cutoff, clock=lambda: now)


def _lookup(db, channel, *, plan=PLAN, stage="buy", cutoff=CUTOFF, prior=None):
    # Lookup survives the original placement deadline.
    return sender.lookup(db, plan, stage, channel, cutoff=cutoff, clock=lambda: NOW + timedelta(hours=8),
                         prior=prior)


def _check(result, outcome):
    assert result.held is True and result.trading is False and result.outcome == outcome
    if outcome == "observed":
        assert type(result.observation) is broker.Observation
        assert result.observation.daily is result.observation.fee is None
    else:
        assert result.observation is None
    return result.observation


@pytest.fixture(autouse=True)
def simulated_time(monkeypatch):
    monkeypatch.setattr(sender, "monotonic_ns", count(0, 10_000_000).__next__)


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as connection:
        yield connection


def test_only_the_first_fractional_purchase_can_be_delivered(db):
    pin = _initialize(db)
    exchange = Exchange()
    channel = sender.Channel(PLAN.account, exchange)
    _check(_lookup(db, channel), "unknown")
    assert exchange.calls == []
    seen = _check(_submit(db, channel), "observed")
    assert seen.quantity == D("54.99") and seen.status == "filled" and seen.receipt(LEG) is None
    assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == NOW
    _check(_submit(db, channel), "unknown")
    assert exchange.calls == [POST]
    assert json.loads(POST[2]) == dict(symbol="AAA", side="buy", notional="5499.00", type="market",
                                      time_in_force="day", extended_hours=False, client_order_id=CLIENT)


def _formation_evidence(now):
    inventory = tuple(row.model_copy(update={"observed": now}) for row in EVIDENCE.inventory)
    return EVIDENCE.model_copy(update={"observed": now, "inventory": inventory})


@pytest.mark.parametrize("offset, outcome", [(-1, "observed"), (0, "held"), (1, "held")])
def test_first_purchase_needs_time_for_both_purchases(db, monkeypatch, offset, outcome):
    cutoff = guard.opening_window(PLAN.close, PLAN.opening)[1]
    now = pacing.formation_window(PLAN).start_before + timedelta(microseconds=offset)
    evidence = _formation_evidence(now)
    assert guard.evaluate(PLAN, evidence, now).stage == "buy"
    pin = _initialize(db, cutoff=cutoff)
    exchange = Exchange((200, "application/json", canonical_json(dict(WIRE, filled_at=now.isoformat()))))
    monkeypatch.setattr(sender, "monotonic_ns", lambda: 0)
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel, evidence=evidence, cutoff=cutoff, now=now), outcome)
    if outcome == "held":
        assert db.execute("SELECT client, marked_at FROM roth_sender.gate").fetchone() == (None, None)
        assert not exchange.calls
    else:
        assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == now
        assert exchange.calls == [POST]


@pytest.mark.parametrize("after_marker", [False, True])
def test_stalled_clock_crosses_basket_deadline(db, monkeypatch, after_marker):
    cutoff = guard.opening_window(PLAN.close, PLAN.opening)[1]
    deadline = pacing.formation_window(PLAN).start_before
    now = deadline - timedelta(microseconds=1)
    pin = _initialize(db, cutoff=cutoff)
    exchange = Exchange(MISSING)
    channel = sender.Channel(PLAN.account, exchange)
    mark = ledger.mark
    elapsed = 0

    def clock():
        nonlocal elapsed
        if not after_marker:
            elapsed = 1_000
        return now

    def delayed_mark(*args, **kwargs):
        nonlocal elapsed
        ticket = mark(*args, **kwargs)
        elapsed = 1_000
        return ticket

    monkeypatch.setattr(sender, "monotonic_ns", lambda: elapsed)
    monkeypatch.setattr(ledger, "mark", delayed_mark)
    result = sender.submit(db, PLAN, _formation_evidence(now), channel, cutoff=cutoff, clock=clock)
    assert not exchange.calls
    if not after_marker:
        _check(result, "held")
        assert db.execute("SELECT client, marked_at FROM roth_sender.gate").fetchone() == (None, None)
        return
    _check(result, "unknown")
    assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == now
    _check(_lookup(db, channel, cutoff=deadline), "unknown")
    assert not exchange.calls
    _check(_lookup(db, channel, cutoff=cutoff), "unknown")
    assert exchange.calls == [GET]


def test_reopened_lookup_checks_stored_observation_without_a_caller_hint(db, disposable_database):
    _initialize(db)
    exchange = Exchange()
    channel = sender.Channel(PLAN.account, exchange)
    seen = _check(_submit(db, channel), "observed")
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as restored:
        for change in (dict(id=str(UUID(int=932))), dict(status="accepted", filled_qty="0",
                                                         filled_at=None, filled_avg_price=None)):
            exchange.reply = 200, "application/json", canonical_json(dict(WIRE, **change))
            _check(_lookup(restored, channel), "unknown")
        exchange.reply = FILLED
        _check(_lookup(restored, channel, prior=seen.model_copy(update={"broker": UUID(int=934)})), "unknown")
        assert _check(_lookup(restored, channel), "observed").broker == seen.broker
    assert exchange.calls == [POST, GET, GET, GET, GET]


def test_omissions_cannot_erase_terminal_or_update_history(db):
    _initialize(db)
    row = dict(WIRE, status="canceled", filled_at=None, filled_qty="0", filled_avg_price=None)
    at = NOW.isoformat()
    first = dict(row, canceled_at=at, updated_at=at)
    exchange = Exchange((200, "application/json", canonical_json(first)))
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel), "observed")
    exchange.reply = 200, "application/json", canonical_json(row)
    _check(_lookup(db, channel), "observed")
    for change in (dict(canceled_at=(NOW + timedelta(seconds=1)).isoformat()),
                   dict(updated_at=(NOW - timedelta(seconds=1)).isoformat())):
        exchange.reply = 200, "application/json", canonical_json(dict(row, **change))
        _check(_lookup(db, channel), "unknown")
    exchange.reply = 200, "application/json", canonical_json(first)
    _check(sender.lookup(db, PLAN, "buy", channel, cutoff=CUTOFF, clock=lambda: NOW), "unknown")
    _check(_lookup(db, channel), "observed")
    assert exchange.calls == [POST] + [GET] * 5


@pytest.mark.parametrize("status,field", [("canceled", "canceled_at"), ("expired", "expired_at"),
                                          ("rejected", "failed_at")])
def test_first_terminal_receipt_bounds_later_details(db, disposable_database, status, field):
    _initialize(db)
    row = dict(WIRE, status=status, filled_at=None, filled_qty="0", filled_avg_price=None)
    exchange = Exchange((200, "application/json", canonical_json(row)))
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel), "observed")
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as restored:
        _check(_lookup(restored, channel), "observed")
        for seconds, result in ((3600, "unknown"), (2, "observed")):
            completed = {**row, field: (NOW + timedelta(seconds=seconds)).isoformat()}
            exchange.reply = 200, "application/json", canonical_json(completed)
            _check(_lookup(restored, channel), result)
    assert exchange.calls == [POST, GET, GET, GET]


@pytest.mark.parametrize("field", ["created_at", "submitted_at"])
def test_first_update_bounds_late_order_details(db, field):
    _initialize(db)
    base = dict(WIRE, status="accepted", filled_at=None, filled_qty="0", filled_avg_price=None)
    exchange = Exchange((200, "application/json", canonical_json(dict(base, updated_at=NOW.isoformat()))))
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel), "observed")
    later = (NOW + timedelta(seconds=1)).isoformat()
    exchange.reply = 200, "application/json", canonical_json(dict(base, updated_at=later))
    _check(_lookup(db, channel), "observed")
    for t, result in ((later, "unknown"), (NOW.isoformat(), "observed")):
        exchange.reply = 200, "application/json", canonical_json({**base, field: t})
        _check(_lookup(db, channel), result)
    assert exchange.calls == [POST, GET, GET, GET]


def test_terminal_update_bounds_fill_even_if_cancel_time_was_omitted(db):
    _initialize(db)
    base = dict(WIRE, status="canceled", filled_qty="1.5", filled_at=None)
    exchange = Exchange((200, "application/json", canonical_json(dict(base, updated_at=NOW.isoformat()))))
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel), "observed")
    for delta, result in ((1, "unknown"), (0, "observed")):
        row = dict(base, filled_at=(NOW + timedelta(seconds=delta)).isoformat())
        exchange.reply = 200, "application/json", canonical_json(row)
        _check(_lookup(db, channel), result)
    assert exchange.calls == [POST, GET, GET]


def test_pre_cancel_update_does_not_bound_subsequent_cancellation(db):
    _initialize(db)
    base = dict(WIRE, filled_at=None, filled_qty="0", filled_avg_price=None)
    sent = dict(base, status="accepted", updated_at=NOW.isoformat())
    exchange = Exchange((200, "application/json", canonical_json(sent)))
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, channel), "observed")
    final = dict(base, status="canceled", canceled_at=(NOW + timedelta(seconds=1)).isoformat())
    exchange.reply = 200, "application/json", canonical_json(final)
    _check(_lookup(db, channel), "observed")
    assert exchange.calls == [POST, GET]


def test_cash_funded_topup_is_outside_initial_sender(db):
    stock, bill = PLAN.lines
    plan = PLAN.model_copy(update={"lines": (stock, bill.model_copy(update={"start": D(".01"), "buy": D(4498)}))})
    first, last = EVIDENCE.inventory
    e = EVIDENCE.model_copy(update={"plan_hash": guard.fingerprint(plan),
                                    "inventory": (first, last.model_copy(update={"position": D(".01")}))})
    assert guard.evaluate(plan, e, NOW).stage == "buy"
    _initialize(db, plan)
    exchange = Exchange()
    _check(_submit(db, sender.Channel(plan.account, exchange), plan=plan, evidence=e), "held")
    assert not exchange.calls


@pytest.mark.parametrize("when", ["before", "marker", "rollback", "stop", "verify", "wall"])
def test_deadlines_and_stop_apply_to_the_final_handoff(db, monkeypatch, when):
    pin = _initialize(db)
    exchange = Exchange()
    channel = sender.Channel(PLAN.account, exchange)
    elapsed = [0]
    mark = ledger.mark
    handoff = ledger.handoff

    def delayed(*args, **kwargs):
        ticket = mark(*args, **kwargs)
        if when == "marker":
            elapsed[0] = 1_000_000_000
        if when == "rollback":
            elapsed[0] = -1
        if when == "stop":
            ledger.stop(db, PLAN.account)
        return ticket

    @contextmanager
    def delayed_verify(*args):
        with handoff(*args) as verify:
            def checked():
                verify()
                if when == "verify":
                    elapsed[0] = 1_000_000_000
            yield checked

    def wall():
        if when == "before":
            elapsed[0] = 1_000_000_000
        if when == "wall":
            return next(walls)
        return NOW

    walls = iter([NOW, NOW, NOW - timedelta(microseconds=1)])
    monkeypatch.setattr(ledger, "mark", delayed)
    monkeypatch.setattr(ledger, "handoff", delayed_verify)
    monkeypatch.setattr(sender, "monotonic_ns", lambda: elapsed[0])
    result = sender.submit(db, PLAN, EVIDENCE, channel, cutoff=CUTOFF, clock=wall)
    if when == "before":
        _check(result, "held")
        assert db.execute("SELECT client FROM roth_sender.gate").fetchone() == (None,)
    else:
        _check(result, "unknown")
        assert ledger.check_lookup(db, PLAN.account, pin, CLIENT) == NOW
        _check(_submit(db, channel), "unknown")
    assert exchange.calls == []


def test_fractional_sale_only_uses_the_available_shares(db):
    plan, evidence, now = sample("sale")
    quantity = D("99.123456789")
    lines = tuple(line.model_copy(update=dict(start=quantity, sell=quantity) if line.sell else dict(buy=D(0)))
                  for line in plan.lines)
    plan = plan.model_copy(update=dict(lines=lines, reuse_posted=False))
    holdings = tuple(h.model_copy(update={"position": quantity}) if h.position else h for h in evidence.inventory)
    evidence = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(plan), inventory=holdings))
    assert guard.evaluate(plan, evidence, now).stage == "sell"
    command, = journal._intents(plan, guard.fingerprint(plan), "sell")
    _initialize(db, plan, "sell")
    request = dict(symbol="BIL", side="sell", qty="99.123456789", type="market", time_in_force="day",
                   extended_hours=False, client_order_id=broker.client_id(command))
    answer = dict(request, order_class="simple", asset_class="us_equity", asset_id=str(command.asset),
                  account_id=str(plan.account), position_intent="sell_to_close", id=str(UUID(int=202)),
                  status="filled", filled_qty=request["qty"], filled_avg_price="100", filled_at=now.isoformat())
    exchange = Exchange((200, "application/json", canonical_json(answer)))
    channel = sender.Channel(plan.account, exchange)
    result = _submit(db, channel, plan=plan, evidence=evidence, now=now)
    assert _check(result, "observed").quantity == quantity
    assert exchange.calls == [("POST", "/v2/orders", canonical_json(request))]


@pytest.mark.parametrize("case,stage", [("sale", "sell"), ("posted", "buy")])
def test_guarded_rotation_cannot_supply_settled_capital_to_this_sender(db, case, stage):
    plan, evidence, now = sample(case)
    assert guard.evaluate(plan, evidence, now).stage == stage
    _initialize(db, plan, stage)
    exchange = Exchange()
    result = _submit(db, sender.Channel(plan.account, exchange), plan=plan, evidence=evidence, now=now)
    _check(result, "held")
    assert not exchange.calls
    assert db.execute("SELECT client, marked_at FROM roth_sender.gate").fetchone() == (None, None)


def test_bad_evidence_or_account_never_reaches_the_attempt_marker(db):
    _initialize(db)
    exchange = Exchange()
    channel = sender.Channel(PLAN.account, exchange)
    _check(_submit(db, sender.Channel(UUID(int=911), exchange)), "held")
    _check(_submit(db, channel, now=NOW - timedelta(microseconds=1)), "held")
    _check(_submit(db, channel, now=CUTOFF), "held")
    old = NOW - guard.EVIDENCE_AGE - timedelta(microseconds=1)
    stale = EVIDENCE.inventory[0].model_copy(update={"observed": old})
    for change in (dict(account=UUID(int=456)), dict(plan_hash="8"*64), dict(incident=True),
                   dict(pending_transfer=True), dict(held=False), dict(trading=True), dict(open_orders=1),
                   dict(settled=None), dict(commitments=None), dict(commitments=D("0.01")),
                   dict(inventory=(stale, *EVIDENCE.inventory[1:]))):
        _check(_submit(db, channel, evidence=EVIDENCE.model_copy(update=change)), "held")
    malformed = PLAN.lines[0].model_copy(update={"buy": D("5499.999")})
    bad_plan = PLAN.model_copy(update={"lines": (malformed, *PLAN.lines[1:])})
    _check(_submit(db, channel, plan=bad_plan), "held")
    assert not exchange.calls
    assert db.execute("SELECT client, marked_at FROM roth_sender.gate").fetchone() == (None, None)
    _check(_submit(db, channel), "observed")
    assert exchange.calls == [POST]


def test_exact_plan_and_cutoff_survive_same_client_id_and_size_revisions(db):
    pin = _initialize(db)
    exchange = Exchange()
    channel = sender.Channel(PLAN.account, exchange)
    # A changed sibling leaves even the first request body unchanged.
    for index in (0, 1):
        lines = list(PLAN.lines)
        lines[index] = lines[index].model_copy(update={"buy": lines[index].buy - D("1")})
        revised = PLAN.model_copy(update={"lines": tuple(lines)})
        evidence = EVIDENCE.model_copy(update={"plan_hash": guard.fingerprint(revised)})
        assert guard.evaluate(revised, evidence, NOW).stage == "buy"
        command = next(journal._intents(revised, evidence.plan_hash, "buy"))
        assert broker.client_id(command) == CLIENT and command.request != LEG.request
        assert (broker.payload(command) == POST[2]) == (index == 1)
        assert sender.seal(revised, "buy", CUTOFF) != pin
        _check(_submit(db, channel, plan=revised, evidence=evidence), "unknown")
    other = CUTOFF + timedelta(microseconds=1)
    assert sender.seal(PLAN, "buy", other) != pin
    _check(_submit(db, channel, cutoff=other), "unknown")
    assert not exchange.calls
    _check(_submit(db, channel), "observed")
    _check(_lookup(db, channel, plan=revised), "unknown")
    _check(_lookup(db, channel, cutoff=other), "unknown")
    _check(_lookup(db, channel, stage="sell"), "unknown")
    _check(_lookup(db, sender.Channel(UUID(int=911), exchange)), "unknown")
    assert exchange.calls == [POST]


def test_lost_reply_after_acceptance_reopens_for_lookup_only(disposable_database):
    calls, durable = [], []
    accepted = dict(WIRE, status="accepted", filled_qty="0", filled_at=None, filled_avg_price=None)
    with (psycopg.connect(disposable_database, autocommit=True) as writer,
          psycopg.connect(disposable_database, autocommit=True) as observer):
        pin = _initialize(writer)

        def lose(method, path, body):
            calls.append((method, path, body))
            durable.append(ledger.check_lookup(observer, PLAN.account, pin, CLIENT))
            raise TimeoutError("private exchange details")

        lost = _submit(writer, sender.Channel(PLAN.account, lose))
        _check(lost, "unknown")
        assert calls == [POST] and durable == [NOW] and "private" not in repr(lost)
    with psycopg.connect(disposable_database, autocommit=True) as restored:
        exchange = Exchange(MISSING)
        channel = sender.Channel(PLAN.account, exchange)
        _check(_submit(restored, channel), "unknown")
        _check(_lookup(restored, channel), "unknown")
        assert exchange.calls == [GET]
        _check(_submit(restored, channel), "unknown")
        exchange.reply = 200, "application/json", canonical_json(accepted)
        prior = _check(_lookup(restored, channel), "observed")
        assert prior.status == "accepted" and prior.broker == UUID(WIRE["id"])
        exchange.reply = 200, "application/json", canonical_json(dict(WIRE, id=str(UUID(int=999))))
        _check(_lookup(restored, channel, prior=prior), "unknown")
        ledger.stop(restored, PLAN.account)
        exchange.reply = FILLED
        seen = _check(_lookup(restored, channel, prior=prior), "observed")
        assert seen.status == "filled" and seen.broker == prior.broker and seen.receipt(LEG) is None
        assert calls + exchange.calls == [POST, GET, GET, GET, GET]


def test_process_lost_after_marker_leaves_no_submission_path(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as writer:
        pin = _initialize(writer)
        ledger.mark(writer, PLAN.account, pin, CLIENT, marked_at=NOW)
    with psycopg.connect(disposable_database, autocommit=True) as restored:
        exchange = Exchange(MISSING)
        channel = sender.Channel(PLAN.account, exchange)
        _check(_submit(restored, channel), "unknown")
        _check(_lookup(restored, channel), "unknown")
        _check(_submit(restored, channel), "unknown")
        assert exchange.calls == [GET]
        assert ledger.check_lookup(restored, PLAN.account, pin, CLIENT) == NOW


def test_competing_sender_sessions_deliver_at_most_once(db, disposable_database):
    _initialize(db)
    exchange = Exchange()
    barrier = Barrier(2)

    def compete(connection):
        connection.execute("SET lock_timeout = '3s'")
        channel = sender.Channel(PLAN.account, exchange)
        barrier.wait(timeout=5)
        return _submit(connection, channel)

    with (psycopg.connect(disposable_database, autocommit=True) as rival,
          ThreadPoolExecutor(max_workers=2) as pool):
        results = list(pool.map(compete, (db, rival)))
    winner, loser = sorted(results, key=lambda result: result.outcome)
    _check(winner, "observed")
    _check(loser, "unknown")
    assert exchange.calls == [POST]
