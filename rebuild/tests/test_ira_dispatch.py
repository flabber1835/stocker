"""No keys, real network, production ledger or clock."""
from datetime import timedelta
from decimal import Decimal as D

import psycopg
import pytest

from aegis_ira import dispatch, execution as ex, guard
from aegis_ira.guard_exercise import sample
from test_ira_execution import BINDING, EVIDENCE, NOW, PLAN, Fixture, replay


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        dispatch.begin(conn, BINDING, PLAN, EVIDENCE, NOW)
        yield conn


def snapshot(prefix=0, *, when=NOW, **changes):
    filled = (D("54.99"), D("44.99"))
    spent = sum((q * 100 for q in filled[:prefix]), D(0))
    rows = tuple(q.model_copy(update=dict(observed=when, position=filled[i] if i < prefix else D(0)))
                 for i, q in enumerate(EVIDENCE.inventory))
    return EVIDENCE.model_copy(update=dict(dict(inventory=rows, observed=when, cash=PLAN.cash - spent,
                                                power=PLAN.power - spent, settled=PLAN.settled - spent), **changes))


def step(db, peer, prefix=0, *, stamp=NOW, read=None, **changes):
    return dispatch.step(db, BINDING, PLAN, peer.adapter,
                         read or (lambda: snapshot(prefix, when=stamp, **changes)), lambda: stamp)


def test_accepted_wait_fill_refresh_then_next_order(db, disposable_databases):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    assert step(db, peer, read=lambda: pytest.fail("must only look up")) == "pending"
    later = NOW + timedelta(seconds=6)
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=later.isoformat())
    assert step(db, peer, stamp=later) == "filled"
    peer.status = "filled"
    peer.failure = lambda order: order.update(filled_at=later.isoformat())
    assert step(db, peer, 1, stamp=later) == "filled"
    assert step(db, peer, 2, stamp=later) == "confirmed"
    assert step(db, peer, stamp=later + timedelta(days=1), read=lambda: pytest.fail("already done")) == "confirmed"
    assert ex.previous(db, BINDING) == PLAN
    assert peer.calls == ["GET", "POST", "GET", "GET", "GET", "POST"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("change", [
    dict(cash=D("10000.10")), dict(power=D("10000.10")), dict(settled=D("10000.10")),
    dict(open_orders=1), dict(incident=True), dict(pending_transfer=True),
    dict(commitments=D("0.01")), dict(inventory=EVIDENCE.inventory),
    dict(restored_lineage="e" * 64), dict(reconciled=False),
])
def test_every_new_submission_requires_new_exact_account_evidence(db, change):
    peer = Fixture()
    assert step(db, peer) == "filled"
    assert step(db, peer, 1, **change) == "held"
    assert ex.halted(db, BINDING)
    assert step(db, peer, 1) == "held"
    assert peer.calls.count("POST") == 1


def test_lost_response_never_resubmits_even_after_restart(db, disposable_databases):
    def lost(_):
        raise TimeoutError
    peer = Fixture(failure=lost)
    assert step(db, peer) == "unknown"
    assert ex.halted(db, BINDING)
    peer.orders.clear()
    assert step(db, peer) == "unknown"
    assert peer.calls == ["GET", "POST", "GET"]
    replay(db, disposable_databases)


def test_manual_hold_tracks_late_fill_and_blocks_sibling(db):
    peer = Fixture(status="new")
    assert step(db, peer) == "pending"
    ex.halt(db, BINDING)
    later = NOW + timedelta(minutes=27)
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=later.isoformat())
    assert step(db, peer, stamp=later) == "filled"
    assert step(db, peer, 1, stamp=later) == "held"
    assert ex.halted(db, BINDING) == "manual"
    assert peer.calls == ["GET", "POST", "GET"]


@pytest.mark.parametrize("offset", [-1, 1])
def test_fill_outside_dispatch_interval_never_releases_sibling(db, offset, disposable_databases):
    peer = Fixture()
    assert step(db, peer) == "filled"
    delivery = NOW + timedelta(seconds=10)
    peer.failure = lambda row: row.update(filled_at=(delivery + timedelta(seconds=offset)).isoformat())
    assert step(db, peer, 1, stamp=delivery) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_fill"
    replay(db, disposable_databases)


def test_cannot_substitute_a_filled_prefix_or_a_stale_read(db):
    peer = Fixture()
    assert step(db, peer) == "filled"
    db.execute("UPDATE roth_execution.intents SET broker=%s WHERE outcome='filled'", (PLAN.account,))
    with pytest.raises(ValueError):
        step(db, peer, 1)
    assert ex.halted(db, BINDING) == "stage_integrity"
    assert peer.calls == ["GET", "POST"]


def test_expired_evidence_after_commit_is_lookup_only(db, disposable_databases):
    peer = Fixture()
    clock = iter([NOW, NOW + timedelta(seconds=3)])
    assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, lambda: next(clock)) == "held"
    assert ex.halted(db, BINDING) == "stage_evidence"
    assert step(db, peer) == "unknown"
    assert peer.calls == ["GET", "GET"]
    replay(db, disposable_databases)


def test_competing_tick_at_commit_cannot_read_or_stop_in_flight(db, disposable_database, monkeypatch):
    from contextlib import contextmanager
    peer = Fixture()
    prior = ex._locked
    checks = []
    with psycopg.connect(disposable_database, autocommit=True) as other:
        @contextmanager
        def interleave(conn, *args, **kwargs):
            with prior(conn, *args, **kwargs) as ledger:
                yield ledger
            if conn is db and kwargs.get("probe"):
                checks.append(step(other, peer))
        monkeypatch.setattr(ex, "_locked", interleave)
        assert step(db, peer) == "filled"
    assert checks == ["busy"] and ex.halted(db, BINDING) is None
    assert peer.calls == ["GET", "POST"]


def test_stop_after_look_up_before_marker(db, disposable_database):
    peer = Fixture()
    def arrive():
        with psycopg.connect(disposable_database, autocommit=True) as other:
            ex.halt(other, BINDING)
        return EVIDENCE
    assert step(db, peer, read=arrive) == "held"
    assert ex.halted(db, BINDING) == "manual"
    assert peer.calls == ["GET"]
    assert all(ex.status(db, BINDING, c) == "ready" for c in ex.lookup(db, BINDING, PLAN))


@pytest.mark.parametrize("condition", ["allowed", "revoked", "unverified", "timeout", "unposted", "missing"])
def test_rotation_waits_for_confirmation_permission_and_posting(disposable_database, disposable_databases, condition):
    peer = Fixture()
    plan, before, start = sample("sale")
    _, after, end = sample("posted")
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        assert len(dispatch.begin(conn, BINDING, plan, before, start)) == 1
        times = iter((start, start, end))
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: before, lambda: next(times)) == "filled"
        with pytest.raises(ValueError):
            dispatch.begin(conn, BINDING, plan, after, end, eligible=True)
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: after, lambda: end) == "confirmed"
        if condition == "allowed":
            conn.execute("UPDATE roth_execution.delivery SET seen_at=%s", (end + timedelta(seconds=1),))
            with pytest.raises(ValueError):
                dispatch.begin(conn, BINDING, plan, after, end, eligible=True)
            conn.execute("UPDATE roth_execution.delivery SET seen_at=%s", (end,))
        proof = after.model_copy(update=dict(cash=D(0))) if condition == "unposted" else after
        if condition == "missing":
            proof = after.model_copy(update=dict(sales=()))
        group = dispatch.begin(conn, BINDING, plan, proof, end, eligible=condition != "unverified")
        if condition in ("unverified", "unposted", "missing"):
            assert group is None
        else:
            def eligible():
                if condition == "timeout":
                    raise TimeoutError
                return condition == "allowed"
            outcome = dispatch.step(conn, BINDING, plan, peer.adapter, lambda: after, lambda: end, eligible=eligible)
            assert outcome == ("filled" if condition == "allowed" else "held")
        if condition != "allowed":
            assert ex.halted(conn, BINDING) == "proceeds_review"
            assert peer.calls == ["GET", "POST"] or peer.calls == ["GET", "POST", "GET"]
        def move_sale(raw):
            sale = next(d for d in raw["delivery"] if d["seen"] and d["seen"]["broker"] == str(after.sales[0].broker))
            sale["seen_at"] = (end + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        replay(conn, disposable_databases, move_sale if condition == "allowed" else None)


def test_partial_then_final_never_repeats_original_post(db, disposable_databases):
    peer = Fixture(status="partially_filled")
    assert step(db, peer) == "partial"
    assert step(db, peer) == "partial"
    peer.first.update(status="filled", filled_qty="54.99")
    assert step(db, peer) == "filled"
    assert peer.calls == ["GET", "POST", "GET", "GET"]
    replay(db, disposable_databases)


def test_rejection_persists_no_automatic_replacement(db, disposable_databases):
    peer = Fixture(status="rejected")
    assert step(db, peer) == "rejected" and step(db, peer) == "held"
    assert ex.halted(db, BINDING) == "rejected" and peer.calls == ["GET", "POST"]
    replay(db, disposable_databases)
