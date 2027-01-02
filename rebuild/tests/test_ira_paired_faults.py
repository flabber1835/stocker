"""Intraday vetoes on an untouched sibling after the first daily CAT accrual."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from aegis_ira import dispatch, execution as ex, guard
from test_ira_paired_dispatch import READ_COST, paired
from test_ira_reentry_reads import _body
from test_ira_roundtrip import READ


@pytest.fixture
def sibling(paired):
    r = paired
    r.load(0)
    first, second, *_ = r.claim()
    r.post(first, r.fill(first), None)
    assert r.charges["CAT"] == Decimal(".01") and r.calls.count("POST") == 1
    assert ex.status(r.db, r.binding, first) == "filled"
    r.command = second
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 3, READ) + READ
    return r


def _veto(r, change, reason="stage_evidence"):
    original = r.fetch
    changed = []

    def fetch():
        pair, evidence = original()
        result = change(pair)
        changed.append(True)  # A fixture error must not pass as a reader failure.
        return result, evidence

    r.fetch = fetch
    assert r.step(r.cutoff) == "held"
    assert changed == [True] and ex.halted(r.db, r.binding) == reason
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert r.calls.count("POST") == 1


@pytest.mark.parametrize("fault", [
    "no-fee", "wrong-fee", "double-debit", "early-posting", "missing-taf", "adjustment",
    "wrong-account", "power", "transfer-unknown", "reserved", "quantity", "open-order",
    "missing-order", "changed-order", "missing-fill", "component-price", "outside-activity",
    "early-update", "past-expiry", "foreign-origin",
])
def test_even_matching_raw_pairs_cannot_override_the_journal(sibling, fault):
    def damage(pair):
        for batch, sweep in ((pair.first, pair.first_orders), (pair.second, pair.second_orders)):
            raw = _body(batch, "account")
            position, = _body(batch, "positions")
            order, = sweep.rows
            fills = _body(batch, "activities").rows
            assert Decimal(raw["accrued_fees"]) == Decimal(".01") and len(fills) == 2
            if fault == "no-fee":
                del raw["accrued_fees"]
            elif fault == "wrong-fee":
                raw["accrued_fees"] = "0.00"
            elif fault == "double-debit":
                for field in ("cash", "buying_power"):
                    raw[field] = str(Decimal(raw[field]) - Decimal(".01"))
            elif fault in ("early-posting", "outside-activity"):
                fee = fault == "early-posting"
                fills.append(dict(id="outside::1", activity_type="FEE" if fee else "DIV",
                                  activity_sub_type="CAT" if fee else "DIV", net_amount="-0.01" if fee else "0.01",
                                  currency="USD", status="executed", date=str(sibling.plan.opening),
                                  created_at=sibling.last_fill.isoformat()))
            elif fault == "missing-taf":
                del raw["pending_reg_taf_fees"]
            elif fault == "adjustment":
                raw["intraday_adjustments"] = "0.01"
            elif fault == "wrong-account":
                raw["account_number"] += "X"
            elif fault == "power":
                raw["buying_power"] = str(Decimal(raw["buying_power"]) + Decimal(".01"))
            elif fault == "transfer-unknown":
                del raw["pending_transfer_in"]
            elif fault == "reserved":
                position["qty_available"] = "0"
            elif fault == "quantity":
                position["qty"] = position["qty_available"] = "1"
            elif fault == "open-order":
                _body(batch, "orders").append(dict(order, id=str(UUID(int=9123)), client_order_id="outside",
                                                   status="accepted", filled_qty="0", filled_avg_price=None,
                                                   filled_at=None))
            elif fault == "missing-order":
                sweep.rows.clear()
            elif fault == "changed-order":
                order["notional"] = str(Decimal(order["notional"]) + Decimal(".01"))
            elif fault == "early-update":
                order["updated_at"] = (sibling.last_fill - timedelta(microseconds=1)).isoformat()
            elif fault == "past-expiry":
                order["expires_at"] = (sibling.last_fill - timedelta(seconds=1)).isoformat()
            elif fault == "foreign-origin":
                order["origin"] = "broker"
            elif fault == "missing-fill":
                fills.pop(0)
            else:
                assert fault == "component-price"
                fills[0]["price"] = str(Decimal(fills[0]["price"]) + Decimal(".01"))
        return pair

    _veto(sibling, damage, "transfer_unknown" if fault == "transfer-unknown" else "stage_evidence")


@pytest.mark.parametrize("fault", ["price", "quantity", "earlier-nanosecond"])
def test_same_final_average_cannot_replace_an_observed_partial(sibling, fault):
    def damage(pair):
        for batch in pair.first, pair.second:
            first, final = _body(batch, "activities").rows
            half = Decimal(first["qty"])
            assert half == Decimal(final["qty"]) and first["price"] == final["price"] == "100"
            if fault == "price":
                first["price"], final["price"] = "99", "101"
            elif fault == "quantity":
                delta = Decimal("0.000000001")
                first["qty"] = first["cum_qty"] = str(half + delta)
                first["leaves_qty"] = final["qty"] = str(half - delta)
            else:
                # The original first-fill upper bound still passes, but the known instant differs.
                stamp = datetime.fromisoformat(first["transaction_time"]) - timedelta(microseconds=1)
                first["transaction_time"] = stamp.strftime("%Y-%m-%dT%H:%M:%S.%f999Z")
            assert Decimal(first["qty"]) + Decimal(final["qty"]) == Decimal(final["cum_qty"]) == 2 * half
            assert sum(Decimal(f["qty"]) * Decimal(f["price"]) for f in (first, final)) == 2 * half * 100
        return pair

    _veto(sibling, damage)


@pytest.mark.parametrize("fault", ["alias", "drift", "calls", "window", "clock", "cursor"])
def test_repeated_or_incomplete_sweeps_block_the_sibling(sibling, fault):
    def damage(pair):
        if fault == "alias":
            pair.second_orders.rows[0] = pair.first_orders.rows[0]
        elif fault == "drift":
            _body(pair.second, "account")["accrued_fees"] = "0.02"
        elif fault == "calls":
            return replace(pair, window=replace(pair.window, calls=READ_COST - 1))
        elif fault == "window":
            return replace(pair, second_orders=replace(pair.second_orders, sent=pair.first_orders.sent))
        elif fault == "clock":
            pair.clock.body["is_open"] = False
        else:
            assert fault == "cursor"
            bell = pair.first.since + timedelta(seconds=1)
            return replace(pair, first=replace(pair.first, since=bell), second=replace(pair.second, since=bell),
                           first_orders=replace(pair.first_orders, after=bell),
                           second_orders=replace(pair.second_orders, after=bell))
        return pair

    _veto(sibling, damage)


@pytest.mark.parametrize("field", ["pending_transfer_in", "pending_transfer_out", "planned"])
def test_transfer_survives_unknown_obligations(sibling, field):
    def transfer(pair):
        for batch in pair.first, pair.second:
            account = _body(batch, "account")
            del account["accrued_fees"]
            if field != "planned":
                account[field] = "1"
        return replace(pair, transfer_planned=field == "planned")

    _veto(sibling, transfer, "transfer_review")


@pytest.mark.parametrize("signal,reason", [
    ("absent", "transfer_unknown"), ("positive", "transfer_review"),
    ("wrong-account", "transfer_unknown"), ("stale", "transfer_unknown"),
    ("planned", "transfer_review"), ("unknown-plan", "transfer_unknown"),
    ("clear-stale", "stage_evidence"), ("clear-positive", "transfer_review"),
    ("clear-foreign", "stage_evidence"),
])
def test_independent_transfer_signals_keep_a_durable_stop(sibling, signal, reason):
    r = sibling
    fetch = r.fetch
    seen = []

    def missing():
        pair, evidence = fetch()
        if signal != "unknown-plan" and not signal.startswith("clear-"):
            for batch in pair.first, pair.second:
                account = _body(batch, "account")
                del account["pending_transfer_in"]
                account["pending_transfer_out"] = None
        if signal in ("positive", "wrong-account", "stale") or signal.startswith("clear-"):
            evidence = evidence.model_copy(update=dict(pending_transfer=True, commitments=None))
        if signal in ("wrong-account", "clear-foreign"):
            evidence = evidence.model_copy(update=dict(account=UUID(int=17)))
        if signal in ("stale", "clear-stale"):
            earlier = pair.window.start - timedelta(microseconds=1)
            positions = tuple(p.model_copy(update=dict(observed=earlier)) for p in evidence.inventory)
            evidence = evidence.model_copy(update=dict(observed=earlier, inventory=positions))
        if signal in ("planned", "unknown-plan"):
            pair = replace(pair, transfer_planned=True if signal == "planned" else None)
        seen.append(True)
        return pair, evidence

    r.fetch = missing
    assert r.step(r.cutoff) == "held"
    assert seen == [True] and ex.halted(r.db, r.binding) == reason
    r.fetch = fetch
    assert r.step(r.cutoff) == "held" and ex.halted(r.db, r.binding) == reason
    assert r.calls.count("POST") == 1 and ex.status(r.db, r.binding, r.command) == "ready"


def test_bare_callback_cannot_authorize_paired_delivery(sibling):
    r = sibling
    assert dispatch.step(r.db, r.binding, r.plan, r.peer, r.evidence, lambda: r.now,
                         stage_source=r.source) == "held"
    assert r.calls.count("POST") == 1 and ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == "ready"


def test_pair_expires_at_last_handoff_and_preserves_lookup_only_marker(sibling):
    r = sibling
    start = min(reply.sent for reply in r.pair().first.replies)
    stale = start + guard.EVIDENCE_AGE + timedelta(microseconds=1)
    assert r.now < stale < r.cutoff
    ticks = iter((start, r.now, r.now, r.now, stale))
    before = len(r.calls)
    assert dispatch.step(r.db, r.binding, r.plan, r.peer, r.reader, ticks.__next__,
                         stage_source=r.source) == "held"
    assert next(ticks, None) is None and r.calls[before:] == ["GET"]
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert r.step(r.cutoff) == "unknown"
    assert r.calls[before:] == ["GET", "GET"] and r.calls.count("POST") == 1


@pytest.mark.parametrize("delay_clock", ["utc", "monotonic", "exact-end"])
def test_expired_final_read_rolls_back_only_the_tentative_confirmation(paired, monkeypatch, delay_clock):
    r = paired
    r.load(0, ("0",))
    bill, = r.claim()
    r.post(bill, r.fill(bill), None)
    r.now = r.pacer.reserve(r.now, READ_COST, READ) + READ
    calls = r.calls.copy()
    confirm = ex._confirm
    inserted = []
    elapsed = 0

    def delay(*args, **kwargs):
        nonlocal elapsed
        confirm(*args, **kwargs)
        inserted.extend(r.db.execute("SELECT stage FROM roth_execution.confirmed").fetchall())
        if delay_clock == "utc":
            r.now += timedelta(seconds=1)
        else:
            # UTC stalls after the 1.4-second paired read.
            elapsed += 600_000_000 if delay_clock == "exact-end" else 650_000_000

    monkeypatch.setattr(ex, "_confirm", delay)
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
    assert r.step(r.cutoff) == "held"
    assert inserted == [("buy",)] and r.calls == calls
    assert not r.db.execute("SELECT 1 FROM roth_execution.confirmed").fetchone()
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, bill) == "filled"
