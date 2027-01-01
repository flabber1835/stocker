"""End-to-end missed session recovery using a verified synthetic close and disposable ledger."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from aegis_ira import dispatch, execution as ex, guard, guard_journal as journal, quiet, quiet_source, vault
from stocker_batch.postgres import canonical_json
from test_ira_acquisition import US
from test_ira_capital import following
from test_ira_inventory import MS
from test_ira_quiet_source import synthetic
from test_ira_reentry import exercise, forbidden, observations, pin, state
from test_ira_reentry_reads import _body


@pytest.fixture
def case(exercise, monkeypatch, tmp_path):
    x = exercise(3)
    x.market, x.sample = synthetic(x.plan)
    x.folder = tmp_path / "shared"
    x.load = Mock(return_value=x.sample)
    x.current = Mock()
    monkeypatch.setattr(quiet_source, "load", x.load)
    monkeypatch.setattr(quiet_source, "current", x.current)
    x.next, _, _ = following(x.plan, x.evidence, D("2.10"))
    pair = observations(x.next, [])

    def inclusive(sweep):
        return replace(sweep, after=sweep.after - timedelta(seconds=1))

    x.pair = replace(pair, first_orders=inclusive(pair.first_orders), second_orders=inclusive(pair.second_orders))
    x.read = Mock(return_value=x.pair)
    x.policy = quiet.Policy(binding=x.binding, selected=x.market, exclusive=True, incident=False,
                            held=True, trading=False)
    x.check = Mock(return_value=x.policy)
    return x


def record(x, *, finish=None, db=None):
    t = x.pair.window.start
    clock = iter((t, t, t + 1500*MS, t + 1600*MS, finish or t + 1800*MS)).__next__
    return quiet.record(db or x.db, x.binding, x.source, x.folder, x.market, x.read, clock, x.check)


def test_missed_opening_proves_empty_without_backdating_and_compounds_after_restore(case):
    x = case
    before = x.peer.calls.copy()
    assert record(x, finish=x.pair.window.end) == "recorded"
    x.read.assert_called_once_with()
    x.load.assert_called_once_with(x.folder, x.market)
    assert x.current.call_count == x.check.call_count == 2
    current = ex.previous(x.db, x.binding)
    assert current.opening == x.next.opening and current.close == x.plan.opening
    assert current.cash == current.power == D("2.10") and current.settled == 0
    assert current.capital == D("10500.00") and current.exposure == x.plan.exposure
    assert ex.lookup(x.db, x.binding, current) == ()
    assert state(x.db) == (None, False, 2)
    image = ex.capture(x.db, x.binding)
    assert x.source.number.encode() not in image
    event = json.loads(image)["history"]["history"][-1]
    assert event["quiet"]["anchor"] == x.source.expected.digest and event["requests"] == []
    assert guard.fill_time(event["issued"])[0] == x.pair.window.start + 1600*MS
    assert record(x) == "existing" and x.read.call_count == 1 and image == ex.capture(x.db, x.binding)
    assert dispatch.step(x.db, x.binding, current, x.peer.adapter, forbidden, forbidden) == "confirmed"
    next_plan, evidence, stamp = following(current, x.evidence, D("2.10"))
    next_plan = next_plan.model_copy(update=dict(lineage="a"*64))
    evidence = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(next_plan)))
    for missing_or_stale in (None, x.source):
        with pytest.raises(ValueError):
            dispatch.begin_next(x.db, x.binding, next_plan, lambda: evidence, lambda: stamp,
                                checkpoint_source=missing_or_stale)
        assert ex.capture(x.db, x.binding) == image
    pin(x, x.market)
    assert ex.capture(x.cold, x.binding) == image and ex.previous(x.cold, x.binding) == current
    assert record(x) == "existing"
    with pytest.raises(ValueError):
        record(x, db=x.cold)
    assert dispatch.begin_next(x.db, x.binding, next_plan, lambda: evidence, lambda: stamp,
                               checkpoint_source=x.source) == ()
    assert dispatch.step(x.db, x.binding, next_plan, x.peer.adapter, lambda: evidence, lambda: stamp) == "confirmed"
    assert ex.previous(x.db, x.binding) == next_plan
    pin(x, vault.Market(close=next_plan.close, lineage=next_plan.lineage, shared_sha256="f"*64))
    assert ex.previous(x.cold, x.binding) == next_plan and x.peer.calls == before


@pytest.mark.parametrize("fault", ["first_order", "last_order", "lower_bound", "open_order", "transfer", "cash",
                                   "inventory", "policy", "issuer", "source", "foreign", "late", "rollback"])
def test_empty_current_order_list_is_insufficient_and_stops_survive_restore(case, fault, monkeypatch):
    x = case
    if fault in {"first_order", "last_order"}:
        sweep = x.pair.first_orders if fault == "first_order" else x.pair.second_orders
        sweep.rows.append(dict(status="canceled", filled_qty="0"))
    elif fault == "lower_bound":
        x.read.return_value = replace(x.pair, second_orders=replace(x.pair.second_orders, after=x.pair.second.since))
    elif fault in {"transfer", "cash", "inventory", "open_order"}:
        # Reject the discrepancy at the first comparison, before another
        # expensive independent policy/checkpoint/source verification.
        monkeypatch.setattr(quiet, "_evidence", lambda *_: forbidden())
        for batch in x.pair.first, x.pair.second:
            if fault == "transfer":
                _body(batch, "account")["pending_transfer_out"] = "1.00"
            elif fault == "cash":
                _body(batch, "account").update(cash="2.11", equity="10000.11")
            elif fault == "inventory":
                _body(batch, "positions")[0].update(qty="54.98", qty_available="54.98")
            else:
                _body(batch, "orders").append(x.peer.first.copy())
    elif fault == "policy":
        x.check.side_effect = [x.policy, x.policy.model_copy(update={"incident": True})]
    elif fault == "issuer":
        original = quiet_source._issuers
        seals = iter((None, "f"*64))
        monkeypatch.setattr(quiet_source, "_issuers", lambda *args: next(seals) or original(*args))
    elif fault == "source":
        x.current.side_effect = [None, ValueError("Changed Shared object")]
    elif fault == "foreign":
        x.source = replace(x.source, number="ANOTHER001")
    elif fault == "rollback":
        original = ex._confirm

        def crash(*args):
            original(*args)
            raise RuntimeError("interrupted after confirmation")

        monkeypatch.setattr(ex, "_confirm", crash)
    assert record(x, finish=x.pair.window.end + US if fault == "late" else None) == "held"
    assert state(x.db) == ("quiet", False, 1)
    assert ex.previous(x.db, x.binding) == x.plan
    assert len(json.loads(ex.capture(x.db, x.binding))["history"]["history"]) == 3
    pin(x, x.source.market)
    assert state(x.cold) == ("quiet", False, 1)
    assert record(x) == "held" and x.read.call_count == 1
    assert x.peer.calls.count("POST") == 2


def test_final_clock_pin_loss_rolls_back_empty_session(case):
    x = case
    t = x.pair.window.start
    ticks = iter((t, t, t + 1500*MS, t + 1600*MS, t + 1800*MS))

    def clock():
        now = next(ticks)
        if now == t + 1800*MS:
            x.source.pins.anchor = None
        return now

    assert quiet.record(x.db, x.binding, x.source, x.folder, x.market, x.read, clock, x.check) == "held"
    assert state(x.db) == ("quiet", False, 1)
    assert ex.previous(x.db, x.binding) == x.plan


def test_first_clock_cannot_rollback_before_request(case):
    x = case
    start = x.pair.window.start
    clock = iter((start + US, start, start + 1500*MS, start + 1600*MS, start + 1800*MS)).__next__
    assert quiet.record(x.db, x.binding, x.source, x.folder, x.market, forbidden, clock, x.check) == "held"
    assert state(x.db) == ("quiet", False, 1)


def test_stop_before_commit_and_competing_writer(case):
    x = case
    other = x.other()
    with ex._writer(other, x.binding) as owned:
        assert owned and record(x) == "busy"
        x.read.assert_not_called()

    def stop():
        ex.halt(other, x.binding)
        return x.pair

    x.read.side_effect = stop
    assert record(x) == "held"
    assert state(x.db) == ("manual", False, 1)
    assert ex.previous(x.db, x.binding) == x.plan


def test_new_account_observation_must_follow_prior_delivery_even_if_fill_was_earlier(case):
    x = case
    _, last = ex.lookup(x.db, x.binding, x.plan)
    x.db.execute("UPDATE roth_execution.delivery SET seen_at=%s WHERE request=%s",
                 (x.pair.window.start + US, last.request))
    pin(x, x.source.market)
    assert record(x) == "held" and x.read.call_count == 1
    assert state(x.db) == ("quiet", False, 1) and ex.previous(x.db, x.binding) == x.plan


def test_no_claim_before_first_formation_or_after_unconfirmed_predecessor(case):
    x = case
    virgin = x.fresh()
    assert record(x, db=virgin) == "held" and state(virgin) == ("quiet", False, 0)
    x.read.assert_not_called()
    x.db.execute("DELETE FROM roth_execution.confirmed")
    assert record(x) == "held"
    x.read.assert_not_called()


def test_validly_bound_but_unrelated_anchor_cannot_be_published(case, monkeypatch):
    x = case
    prior = x.source.expected
    real = journal._quiet_stage

    def substitute(*args, **kwargs):
        return real(*args, **dict(kwargs, anchor="7"*64))

    monkeypatch.setattr(journal, "_quiet_stage", substitute)
    assert record(x) == "recorded"
    with pytest.raises(ValueError):
        vault.seal(x.db, x.binding, x.market, previous=(prior, x.source.objects.get(prior.digest)))
    assert x.source.pins.latest() == prior


@pytest.mark.parametrize("fault", ["shared", "confirmed", "prior", "stripped", "altered", "wrong_binding"])
def test_cold_replay_and_seal_require_real_time_no_send_evidence(case, fault):
    x = case
    assert record(x) == "recorded"
    prior = x.source.expected
    if fault == "shared":
        other = x.market.model_copy(update=dict(shared_sha256="a"*64))
        with pytest.raises(ValueError):
            vault.seal(x.db, x.binding, other, previous=(prior, x.source.objects.get(prior.digest)))
        return
    image = json.loads(ex.capture(x.db, x.binding))
    stage = image["history"]["history"][-1]
    if fault == "confirmed":
        image["confirmed"].pop()
    elif fault == "prior":
        stage["quiet"]["prior"] = "c"*64
    elif fault == "stripped":
        del stage["quiet"]
    elif fault == "altered":
        stage["quiet"]["first"][0] = stage["quiet"]["second"][0]
    else:
        stage["quiet"]["binding"] = "d"*64
    raw = canonical_json(image)
    other = x.fresh()
    with pytest.raises(ValueError):
        ex.restore(other, x.binding, raw, sha256(raw).hexdigest())
    assert state(other) == (None, False, 0)
