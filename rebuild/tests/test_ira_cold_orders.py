"""Discover possible fills from an earlier stage checkpoint without a source connection."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal

import psycopg
import pytest

from aegis_ira import broker, checkpoint, dispatch, execution as ex, pacing, uncertain
from test_ira_inventory import MS
from test_ira_paired_dispatch import paired
from test_ira_reentry import forbidden, state
from test_ira_reentry_reads import _body


def _seal(r):
    with r.publish():
        return r.source


@contextmanager
def _cold(r, source):
    r.db.close()
    with psycopg.connect(r.disposable_databases(), autocommit=True) as cold:
        ex.initialize(cold, r.binding)
        checkpoint.recover(cold, r.binding, source.market, expected=source.expected, **r.stores)
        original = ex.capture(cold, r.binding)
        before = state(cold)
        calls = r.calls.copy()
        yield cold
        assert state(cold) == before and ex.capture(cold, r.binding) == original
        assert r.calls == calls and r.db.closed
        checkpoint._verified_target(cold, r.binding, source.expected)


def _sample(r, commands):
    issued = {}
    for command in commands:
        r.post(command, r.fill(command), None)
        attempted = ex._delivery(r.db, command).attempted_at
        issued[broker.client_id(command)] = attempted.astimezone(timezone.utc).isoformat()
    pair = r.pair(start=r.cutoff)
    for sweep in (pair.first_orders, pair.second_orders):
        for order in sweep.rows:
            stamp = issued.get(order["client_order_id"])
            if stamp:
                order.update(account_id=str(r.binding.account), created_at=stamp, submitted_at=stamp)
    return pair


def _run(cold, binding, source, pair, *, clock=None, read=None):
    t = pair.window.start
    return uncertain.compare_cold_stage(cold, binding, source, read or (lambda: pair),
                                        clock or iter((t, t + 1500*MS, t + 1700*MS)).__next__)


@pytest.mark.parametrize("count", [1, 20])
def test_earlier_checkpoint_after_primary_loss(paired, count):
    r = paired
    r.load(0)
    commands = r.claim()
    source = r.source
    pair = _sample(r, commands[:count])
    assert r.calls.count("POST") == count
    with _cold(r, source) as cold:
        for _ in range(2):
            assert _run(cold, r.binding, source, pair) == ("held", count)
        assert state(cold) == (None, False, 0)
        assert all(ex.status(cold, r.binding, c) == "ready" for c in commands)
        with pytest.raises(ValueError):
            ex.halt(cold, r.binding)


@pytest.mark.parametrize("bill", [False, True])
def test_sale_and_bill_use_their_own_stage_and_fee_basis(paired, bill):
    r = paired
    r.load(0)
    r.stage("buy", 20)
    r.load(1)
    if bill:
        r.stage("sell", 20)
    commands = r.claim()
    source = r.source
    assert len(commands) == (1 if bill else 20)
    pair = _sample(r, commands)
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair) == ("held", len(commands))
        for batch in pair.first, pair.second:
            rows = _body(batch, "activities").rows
            rows.pop(0)
        assert _run(cold, r.binding, source, pair) == ("held", 0)


def test_manual_stop_before_attempt_prevents_even_a_read(paired):
    r = paired
    r.load(0)
    r.claim()
    ex.halt(r.db, r.binding)
    source = _seal(r)
    pair = r.pair(start=r.cutoff)
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair, read=forbidden) == ("held", 0)


def test_claim_before_quiet_minute_cannot_explain_an_early_order(paired):
    r = paired
    r.load(0)
    commands = dispatch.begin(r.db, r.binding, r.plan, r.evidence(), r.start)
    source = _seal(r)
    pair = _sample(r, commands[:1])
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair) == ("held", 1)
        early = (r.start + timedelta(seconds=30)).isoformat()
        for sweep in pair.first_orders, pair.second_orders:
            sweep.rows[0].update(created_at=early, submitted_at=early)
        assert _run(cold, r.binding, source, pair) == ("held", 0)


@pytest.mark.parametrize("restored", [False, True])
def test_old_formation_claim_at_new_deadline_cannot_explain_a_purchase(paired, monkeypatch, restored):
    r = paired
    r.load(0)
    window = pacing.formation_window(r.plan)
    r.now = window.claim_before - 1500 * MS
    legacy = replace(window, claim_before=window.claim_before + MS)
    with monkeypatch.context() as patch:
        patch.setattr(pacing, "formation_window", lambda plan: legacy)
        commands = r.claim()
        assert r.now == window.claim_before
        if restored:
            pair = _sample(r, commands[:1])
            assert ex._delivery(r.db, commands[0]).attempted_at < window.handoff_before(len(commands))
    if not restored:
        r.command = commands[0]
        r.now += 1500 * MS
        assert r.now < window.handoff_before(len(commands))
        assert r.step(r.cutoff) == "held" and not r.calls
        assert ex.halted(r.db, r.binding) == "formation_capacity"
        assert ex.status(r.db, r.binding, r.command) == "ready"
        return
    with _cold(r, r.source) as cold:
        assert _run(cold, r.binding, r.source, pair, read=forbidden) == ("held", 0)
        monkeypatch.setattr(pacing, "formation_window", lambda plan: legacy)
        assert _run(cold, r.binding, r.source, pair) == ("held", 1)


@pytest.mark.parametrize("restored", [False, True])
def test_old_rotation_claim_at_new_deadline_cannot_explain_a_sale(paired, monkeypatch, restored):
    r = paired
    r.load(0, ("0", "1"))
    r.stage("buy", 1)
    r.load(1, ("0", "1"))
    claim = pacing.rotation_cutoff(r.plan, paired=True)
    limit = pacing.rotation_cutoff(r.plan, remaining_sales=1, paired=True)
    assert claim < limit < r.cutoff - timedelta(seconds=303)
    r.now = claim - 1500 * MS

    def legacy(plan, *, remaining_sales=None, paired=False):
        assert paired and plan == r.plan
        return r.cutoff - timedelta(seconds=310 if remaining_sales is None else 303)

    with monkeypatch.context() as patch:
        patch.setattr(pacing, "rotation_cutoff", legacy)
        r.command, = r.claim()
        assert r.now == claim
        if restored:
            pair = _sample(r, (r.command,))
            assert ex._delivery(r.db, r.command).attempted_at < limit
    if restored:
        with _cold(r, r.source) as cold:
            assert _run(cold, r.binding, r.source, pair) == ("held", 0)
            with monkeypatch.context() as patch:
                patch.setattr(pacing, "rotation_cutoff", legacy)
                assert _run(cold, r.binding, r.source, pair) == ("held", 1)
    else:
        r.now += 1500 * MS
        before = r.calls.copy()
        assert r.step(r.cutoff) == "held" and r.calls == before
        assert ex.halted(r.db, r.binding) == "rotation_capacity"
        assert ex.status(r.db, r.binding, r.command) == "ready"


def _delay_second(pair, first_fill):
    for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
        first, second = sweep.rows[-2:]
        first["filled_at"] = first_fill.isoformat()
        sent = (first_fill + MS).isoformat()
        second.update(created_at=sent, submitted_at=sent, filled_at=(first_fill + 2*MS).isoformat())
        for row in _body(batch, "activities").rows:
            if row.get("order_id") == first["id"] and row["type"] == "fill":
                row["transaction_time"] = first["filled_at"]
            if row.get("order_id") == second["id"]:
                row["transaction_time"] = sent if row["type"] == "partial_fill" else second["filled_at"]


def test_cold_formation_requires_time_for_the_entire_remaining_basket(paired):
    r = paired
    r.load(0)
    commands = r.claim()
    pair = _sample(r, commands[:2])
    limit = pacing.formation_window(r.plan).handoff_before(len(commands) - 1)
    with _cold(r, r.source) as cold:
        _delay_second(pair, limit - MS)
        assert _run(cold, r.binding, r.source, pair) == ("held", 2)
        _delay_second(pair, limit)
        assert _run(cold, r.binding, r.source, pair) == ("held", 0)


@pytest.mark.parametrize("restored", [False, True])
def test_replacement_claim_at_deadline_blocks_reentry_and_cold_candidates(paired, monkeypatch, restored):
    r = paired
    targets = ("0", "1")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    r.stage("sell", 1)
    window = pacing.replacement_window(r.plan)
    r.now = window.claim_before - 1500 * MS
    legacy = replace(window, claim_before=window.claim_before + MS)
    with monkeypatch.context() as patch:
        patch.setattr(pacing, "replacement_window", lambda plan: legacy)
        commands = r.claim()
        assert len(commands) == 20 and r.now == window.claim_before
        if restored:
            pair = _sample(r, commands[:1])
    if restored:
        with _cold(r, r.source) as cold:
            assert _run(cold, r.binding, r.source, pair, read=forbidden) == ("held", 0)
            monkeypatch.setattr(pacing, "replacement_window", lambda plan: legacy)
            assert _run(cold, r.binding, r.source, pair) == ("held", 1)
    else:
        before = r.calls.copy()
        r.command = commands[0]
        r.now += 1500 * MS
        assert r.step(r.cutoff) == "held" and r.calls == before
        assert ex.halted(r.db, r.binding) == "rotation_capacity"


def test_prior_fill_leaves_no_time_for_next_replacement(paired):
    r = paired
    targets = ("0", "1")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    r.stage("sell", 1)
    commands = r.claim()
    pair = _sample(r, commands[:2])
    limit = pacing.replacement_window(r.plan).handoff_before(len(commands) - 1)
    with _cold(r, r.source) as cold:
        _delay_second(pair, limit - MS)
        assert _run(cold, r.binding, r.source, pair) == ("held", 2)
        _delay_second(pair, limit)
        assert _run(cold, r.binding, r.source, pair) == ("held", 0)


def test_prior_fill_leaves_no_time_for_next_defensive_sale(paired):
    r = paired
    r.load(0)
    r.stage("buy", 20)
    r.load(1)
    commands = r.claim()
    source = r.source
    pair = _sample(r, commands[:2])
    limit = pacing.rotation_cutoff(r.plan, remaining_sales=19, paired=True)
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair) == ("held", 2)
        _delay_second(pair, limit)
        assert _run(cold, r.binding, source, pair) == ("held", 0)


def test_interrupted_after_first_fill_preserves_the_stop_and_reply_gap(paired):
    r = paired
    r.load(0)
    first, second, *_ = r.claim()
    r.post(first, r.fill(first), None)
    peer = r.peer

    def interrupt(raw):
        reply = r.exchange(raw)
        if raw.startswith(b"POST "):
            raise KeyboardInterrupt
        return reply

    r.peer = replace(peer, exchange=interrupt)
    with pytest.raises(KeyboardInterrupt):
        r.fill(second)
    ex.halt(r.db, r.binding)
    source = _seal(r)
    # The simulated broker proceeds independently. The observer does not issue another order.
    r.peer = peer
    second_fill = r.orders[broker.client_id(second)]
    quantity = second.size / Decimal(100)
    stamp = r.now.isoformat()
    for part, status, outcome in ((quantity/2, "partially_filled", "pending"), (quantity, "filled", "filled")):
        r.now += 100*MS
        second_fill.update(status=status, filled_qty=str(part), filled_avg_price="100", filled_at=r.now.isoformat())
        assert r.step(r.cutoff) == outcome
    r.post(second, quantity, None)
    second_fill.update(account_id=str(r.binding.account), submitted_at=stamp, created_at=stamp)
    pair = r.pair(start=r.cutoff)
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair) == ("held", 1)
        assert ex.status(cold, r.binding, first) == "filled"
        assert ex.status(cold, r.binding, second) == "unknown"
        assert ex.halted(cold, r.binding) == "manual"
        for sweep in pair.first_orders, pair.second_orders:
            sweep.rows[1]["created_at"] = (r.now - timedelta(seconds=5)).isoformat()
        assert _run(cold, r.binding, source, pair) == ("held", 0)


def test_attempt_cannot_explain_an_untouched_sibling_after_a_stop(paired):
    r = paired
    r.load(0)
    commands = r.claim()
    # A separate disposable account simulation supplies internally consistent
    # reports. Neither the interrupted journal nor its restore sends a sibling.
    with psycopg.connect(r.disposable_databases(), autocommit=True) as db:
        other = type(r)(db, r.disposable_databases, order_protocol=r.binding.order_protocol,
                        stock_return=r.binding.stock_return, paired_daily=r.binding.paired_daily)
        other.load(0)
        assert other.claim() == commands
        first = _sample(other, commands[:1])
        both = _sample(other, commands[1:2])
        for earlier, later in ((first.first_orders, both.first_orders), (first.second_orders, both.second_orders)):
            later.rows[0].update(earlier.rows[0])

    def interrupt(raw):
        result = r.exchange(raw)
        if raw.startswith(b"POST "):
            raise KeyboardInterrupt
        return result

    r.peer = replace(r.peer, exchange=interrupt)
    with pytest.raises(KeyboardInterrupt):
        r.fill(commands[0])
    ex.halt(r.db, r.binding)
    source = _seal(r)
    assert r.calls.count("POST") == 1
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, first) == ("held", 1)
        assert _run(cold, r.binding, source, both) == ("held", 0)


def test_independent_archive_and_unchanged_fence_across_the_read(paired):
    r = paired
    r.load(0)
    commands = r.claim()
    source = r.source
    pair = _sample(r, commands[:1])
    assert _run(r.db, r.binding, source, pair, read=forbidden) == ("held", 0)
    with _cold(r, source) as cold:
        bad = source.market.model_copy(update={"shared_sha256": "e"*64})
        assert _run(cold, r.binding, replace(source, market=bad), pair, read=forbidden) == ("held", 0)
        source.pins.anchor = None
        assert _run(cold, r.binding, source, pair, read=forbidden) == ("held", 0)
        source.pins.anchor = source.expected
        assert _run(cold, r.binding, source, pair) == ("held", 1)

        def final_change():
            yield r.cutoff
            yield r.cutoff + 1500*MS
            source.pins.anchor = None
            yield r.cutoff + 1700*MS

        assert _run(cold, r.binding, source, pair, clock=iter(final_change()).__next__) == ("held", 0)
        source.pins.anchor = source.expected
        late = iter((r.cutoff, r.cutoff + 1500*MS, r.cutoff + 2001*MS)).__next__
        assert _run(cold, r.binding, source, pair, clock=late) == ("held", 0)
        assert _run(cold, r.binding, source, pair) == ("held", 1)


def test_consistent_sweeps_cannot_invent_identity_timing_or_economics(paired):
    r = paired
    r.load(0)
    commands = r.claim()
    source = r.source
    pair = _sample(r, commands[:2])
    with _cold(r, source) as cold:
        assert _run(cold, r.binding, source, pair) == ("held", 2)
        for fault in ("wrong_account", "missing_account", "skip", "broker", "early", "missing_time",
                      "partial", "quantity", "activity", "fee", "transfer", "power", "cash", "second_sweep"):
            bad = deepcopy(pair)
            for batch, sweep in ((bad.first, bad.first_orders), (bad.second, bad.second_orders)):
                first, second = sweep.rows
                account = _body(batch, "account")
                if fault == "wrong_account":
                    second["account_id"] = first["id"]
                elif fault == "missing_account":
                    del second["account_id"]
                elif fault == "skip":
                    second["client_order_id"] = broker.client_id(commands[2])
                elif fault == "broker":
                    second["id"] = first["id"]
                elif fault == "early":
                    second["submitted_at"] = first["submitted_at"]
                elif fault == "missing_time":
                    del second["created_at"]
                elif fault == "partial":
                    second["status"] = "partially_filled"
                elif fault == "quantity":
                    second["filled_qty"] = "1"
                elif fault == "activity":
                    _body(batch, "activities").rows[0]["price"] = "99.99"
                elif fault == "fee":
                    account["accrued_fees"] = "0.02"
                elif fault == "transfer":
                    account.pop("pending_transfer_in")
                    account.pop("pending_transfer_out")
                elif fault in ("power", "cash"):
                    name = "buying_power" if fault == "power" else "cash"
                    account[name] = str(Decimal(account[name]) - Decimal(".01"))
                elif fault == "second_sweep":
                    assert bad.first_orders is not bad.second_orders
                    bad.second_orders.rows[-1]["symbol"] = "WRONG"
            assert _run(cold, r.binding, source, bad) == ("held", 0), fault
