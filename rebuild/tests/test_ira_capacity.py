"""Exercise provisional admissions on the disposable 20-stock rotation ledger."""

import json
from unittest.mock import Mock

import pytest

from aegis_ira import capacity, dispatch, execution as ex, execution_recovery, guard, guard_journal, guard_recovery, vault
from aegis_ira.guard_exercise import sample
from stocker_batch.postgres import canonical_json
from test_ira_admission import opening
from test_ira_quiet import case, record
from test_ira_reentry import exercise, state
from test_ira_roundtrip import account, invested


def _near_full(x, patch):
    # The previous image still fits, but even one new idle stage would cross the limit.
    size, = x.db.execute("SELECT sum(octet_length(event::text)) FROM roth_execution.history").fetchone()
    previous = ex.capture(x.db, x.binding)
    image_bytes = len(canonical_json(json.loads(previous)["history"]))
    patch.setattr(guard_recovery, "_LIMIT", max(size, image_bytes) + 10)
    assert ex.capture(x.db, x.binding) == previous
    return previous


def test_next_idle_opening_rolls_back_before_outgrowing_the_prior_image(opening, monkeypatch):
    x = opening
    previous = _near_full(x, monkeypatch)
    with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
        dispatch.begin_next(x.db, x.binding, x.next, lambda: x.current, lambda: x.current.observed,
                            checkpoint_source=x.source)
    assert ex.capture(x.db, x.binding) == ex.capture(x.cold, x.binding) == previous
    assert x.source.pins.latest() == x.source.expected


def test_quiet_continuation_retains_prior_image_and_stops(case, monkeypatch):
    x = case
    calls = x.peer.calls.copy()
    previous = _near_full(x, monkeypatch)
    assert record(x) == "held" and state(x.db) == ("quiet", False, 1)
    assert ex.previous(x.db, x.binding) == x.plan and x.peer.calls == calls
    assert ex.capture(x.cold, x.binding) == previous and x.source.pins.latest() == x.source.expected
    assert not x.db.execute("SELECT 1 FROM roth_execution.openings WHERE opening=%s", (x.next.opening,)).fetchone()


def test_sale_reserves_every_replacement_and_purchase_does_not_double_count(monkeypatch):
    plan, _, _ = sample("sale")
    ledger = Mock()
    # One sale, two replacement purchases. The second snapshot already
    # includes both sale receipts and the provisional purchase stage.
    for side, events, deliveries in (("sell", 3, 1), ("buy", 6, 3)):
        group = tuple(guard_journal._intents(plan, guard.fingerprint(plan), side))
        ledger.execute.return_value.fetchone.return_value = (events, 8192, deliveries, 0, 0, False)
        monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", 10)
        capacity.require_room(ledger, plan, group)
        monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", 9)
        with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
            capacity.require_room(ledger, plan, group)


def _refuse(run, monkeypatch, module, name, limit):
    image = ex.capture(run.db, run.binding)
    calls = run.calls.copy()
    anchor = run.stores["pins"].latest()
    with monkeypatch.context() as patch:
        patch.setattr(module, name, limit)
        with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
            run.claim()
    assert ex.capture(run.db, run.binding) == image and run.calls == calls
    assert run.stores["pins"].latest() == anchor


def test_formation_reserves_the_two_receipts_per_order_and_cold_restores(account, monkeypatch):
    account.opening(0)
    _refuse(account, monkeypatch, guard_recovery, "_MAX_EVENTS", 40)
    _refuse(account, monkeypatch, execution_recovery, "_LIMIT", 2048)
    _refuse(account, monkeypatch, vault, "LIMIT", 2048)
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", 41)
    account.stage("buy", 20)
    account._checkpoint()
    assert account.source.expected.tip.events == 41
    assert account.calls.count("POST") == 20


def test_rotation_must_fit_before_any_sale_and_recheck_at_the_purchase(invested, monkeypatch):
    run = invested
    run.opening(1)
    assert run.source.expected.tip.events == 41
    # Stage and 40 receipts fit at 82. The BIL stage and both receipts need 85.
    _refuse(run, monkeypatch, guard_recovery, "_MAX_EVENTS", 82)
    _refuse(run, monkeypatch, guard_recovery, "_MAX_EVENTS", 84)
    _refuse(run, monkeypatch, guard_recovery, "_LIMIT", 64 << 10)
    assert run.calls.count("POST") == 20
    monkeypatch.setattr(guard_recovery, "_MAX_EVENTS", 85)
    sold = run.stage("sell", 20)
    _refuse(run, monkeypatch, guard_recovery, "_MAX_EVENTS", 84)
    assert ex.lookup(run.db, run.binding, run.plan) == sold
    assert run.calls.count("POST") == 40
    bill, = run.stage("buy", 1)
    assert bill.symbol == "BIL" and run.calls.count("POST") == 41
    run._checkpoint()
    assert run.source.expected.tip.events == 85


def test_byte_boundaries_include_prior_observations_both_legs_and_seal(invested, monkeypatch):
    run = invested
    run.opening(1)
    sales = run.claim()
    assert len(sales) == 20
    # Inspect the admitted stage before any of its orders have been attempted.
    with ex._locked(run.db, run.binding, fixture=True, readonly=True) as ledger:
        used, = ledger.execute("SELECT sum(octet_length(event::text)) FROM roth_execution.history").fetchone()
        observed, = ledger.execute("SELECT sum(octet_length(seen::text)) FROM roth_execution.delivery").fetchone()
        assert observed > 0
        # One pending 64 KiB purchase stage, 42 receipts, 85 event separators.
        inner = used + (64 << 10) + 42 * 512 + 85 + 512
        # 20 original deliveries, 20 sales and a purchase. Three confirmations.
        outer = inner + 1024 + 41 * 512 + observed + 21 * 1024 + 3 * 256
        for module, name, boundary in (
            (guard_recovery, "_LIMIT", inner),
            (execution_recovery, "_LIMIT", outer),
            (vault, "LIMIT", outer + len(vault.MAGIC) + 1024 + 1),
        ):
            with monkeypatch.context() as patch:
                patch.setattr(module, name, boundary)
                capacity.require_room(ledger, run.plan, sales)
                patch.setattr(module, name, boundary - 1)
                with pytest.raises(ValueError, match="Held Roth rehearsal blocked"):
                    capacity.require_room(ledger, run.plan, sales)
