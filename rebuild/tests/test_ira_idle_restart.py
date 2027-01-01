"""Recover an idle opening after disconnecting at each committed boundary."""

from decimal import Decimal

import pytest

from aegis_ira import dispatch, execution as ex, guard, reentry_reads, vault
from test_ira_capital import following
from test_ira_quiet import case, record
from test_ira_reentry import exercise, forbidden, observations, pin, run, state


def _idle(previous, basis, lineage):
    plan, evidence, stamp = following(previous, basis, Decimal("2.10"))
    plan = plan.model_copy(update=dict(lineage=lineage))
    assert plan.lines and all(not line.buy and not line.sell for line in plan.lines)
    evidence = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(plan), lineage=lineage,
                                               restored_lineage=lineage))
    return plan, evidence, stamp


@pytest.fixture
def checked_sweeps(monkeypatch):
    """Observe the two all-status reads only after the real batch validator accepts them."""
    checked = []
    validate = reentry_reads._batch

    def observe(batch, sweep, *args):
        result = validate(batch, sweep, *args)
        assert sweep.status == "all" and sweep.rows == []
        checked.append(sweep)
        return result

    monkeypatch.setattr(reentry_reads, "_batch", observe)
    return checked


@pytest.mark.parametrize("cut", ["before_claim", "after_claim", "after_confirmation"])
def test_idle_recovery_and_next_session_without_new_orders(case, checked_sweeps, cut):
    x = case
    original_calls = x.peer.calls.copy()
    plan, evidence, stamp = _idle(x.plan, x.evidence, x.market.lineage)
    if cut != "before_claim":
        assert dispatch.begin_next(x.db, x.binding, plan, lambda: evidence, lambda: stamp,
                                   checkpoint_source=x.source) == ()
        if cut == "after_confirmation":
            assert dispatch.step(x.db, x.binding, plan, x.peer.adapter,
                                 lambda: evidence, lambda: stamp) == "confirmed"

    # Resume the same journal from a new connection, without a transaction in progress.
    x.db.close()
    x.db = x.other()
    assert state(x.db) == (None, False, 2 if cut == "after_confirmation" else 1)
    if cut == "before_claim":
        # Only a genuinely unclaimed opening may be reconstructed from the verified close.
        assert record(x) == "recorded"
        plan = ex.previous(x.db, x.binding)
        assert plan.opening == x.next.opening and plan.lineage == x.market.lineage
    else:
        x.plan = plan
        x.pair = observations(plan, [])
        pin(x, x.market)
        assert run(x) == ("confirmed" if cut == "after_claim" else "matched")
    assert len(checked_sweeps) == 2
    assert checked_sweeps[0] is x.pair.first_orders and checked_sweeps[1] is x.pair.second_orders
    assert state(x.db) == (None, False, 2) and ex.lookup(x.db, x.binding, plan) == ()

    # Recovery is idempotent. The private restore remains fenced throughout.
    saved = ex.capture(x.db, x.binding)
    pin(x, x.market)
    assert ex.capture(x.cold, x.binding) == saved and ex.previous(x.cold, x.binding) == plan
    if cut == "before_claim":
        assert record(x) == "existing" and x.read.call_count == 1
    else:
        x.pair = observations(plan, [])
        assert run(x, restored=True) == "matched_held"
        x.pair = observations(plan, [])
        assert run(x) == "matched"
    assert ex.capture(x.db, x.binding) == ex.capture(x.cold, x.binding) == saved
    assert dispatch.step(x.db, x.binding, plan, x.peer.adapter, forbidden, forbidden) == "confirmed"

    next_plan, next_evidence, when = _idle(plan, x.evidence, "a" * 64)
    assert dispatch.begin_next(x.db, x.binding, next_plan, lambda: next_evidence, lambda: when,
                               checkpoint_source=x.source) == ()
    assert dispatch.step(x.db, x.binding, next_plan, x.peer.adapter,
                         lambda: next_evidence, lambda: when) == "confirmed"
    pin(x, vault.Market(close=next_plan.close, lineage=next_plan.lineage, shared_sha256="f" * 64))
    for db in x.db, x.cold:
        assert state(db) == (None, False, 3) and ex.previous(db, x.binding) == next_plan
        assert ex.lookup(db, x.binding, next_plan) == ()
    assert x.peer.calls == original_calls
