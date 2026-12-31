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


def test_fill_one_nanosecond_before_attempt_is_preserved_as_an_incident(db, disposable_databases):
    attempt = NOW + timedelta(microseconds=1)
    peer = Fixture(failure=lambda row: row.update(filled_at=NOW.strftime("%Y-%m-%dT%H:%M:%S.000000999Z")))
    assert step(db, peer, stamp=attempt) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_fill"
    body, = db.execute("SELECT body::text FROM roth_execution.incidents").fetchone()
    assert ex.Incident.model_validate_json(body).incoming.instant == (attempt, -1)
    assert peer.calls == ["GET", "POST"]
    replay(db, disposable_databases)


def test_lookup_preserves_nanoseconds_and_restore_checks_the_exact_attempt_bound(db, disposable_databases):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    received = NOW + timedelta(microseconds=1)
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100",
                      filled_at=NOW.strftime("%Y-%m-%dT%H:%M:%S.000000123Z"))
    assert step(db, peer, stamp=received) == "filled"
    first, _ = ex.lookup(db, BINDING, PLAN)
    assert ex._delivery(db, first).seen.instant == (received, -877)

    def delay_attempt(raw):
        delivery, = (d for d in raw["delivery"] if d["attempted"])
        assert delivery["seen"]["offset_ns"] == -877
        delivery["attempted_at"] = delivery["seen_at"]

    replay(db, disposable_databases, delay_attempt)
    db.execute("UPDATE roth_execution.delivery SET attempted_at=seen_at WHERE attempted")
    with pytest.raises(ValueError):
        step(db, peer, 1, stamp=received)
    assert ex.halted(db, BINDING) == "stage_integrity"
    assert peer.calls == ["GET", "POST", "GET"]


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


def permit(plan, observed, allowed=True):
    return dispatch.Permission(account=BINDING.account, mandate=BINDING.mandate, plan_hash=guard.fingerprint(plan),
                               observed=observed, allowed=allowed)


@pytest.mark.parametrize("permission", [None, False, True, 1, "yes", "wrong_account", "wrong_mandate", "wrong_plan",
                                        "prior", "future", "refused"])
def test_rotation_requires_permission_before_creating_any_sale(disposable_database, disposable_databases, permission):
    plan, before, start = sample("sale")
    change = {"wrong_account": dict(account=plan.lines[0].asset), "wrong_mandate": dict(mandate="f" * 64),
              "wrong_plan": dict(plan_hash=guard.fingerprint(PLAN)), "refused": dict(allowed=False),
              "prior": dict(observed=start - timedelta(microseconds=1)),
              "future": dict(observed=start + timedelta(microseconds=1))}.get(permission)
    if change:
        permission = permit(plan, start).model_copy(update=change)
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        assert dispatch.begin(conn, BINDING, plan, before, start, eligible=permission) is None
        assert ex.halted(conn, BINDING) == "proceeds_review"
        assert not conn.execute("SELECT 1 FROM roth_execution.openings").fetchone()
        assert not conn.execute("SELECT 1 FROM roth_execution.delivery").fetchone()
        with pytest.raises(ValueError):
            dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))
        replay(conn, disposable_databases)


@pytest.mark.parametrize("unknown", [{}, {"settled": None}, {"commitments": None}])
def test_early_probe_cannot_manufacture_a_funding_incident(disposable_database, unknown):
    plan, before, start = sample("sale")
    early = start - timedelta(minutes=3)
    holdings = tuple(q.model_copy(update=dict(observed=early)) for q in before.inventory)
    probe = before.model_copy(update=dict(observed=early, inventory=holdings, **unknown))
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        with pytest.raises(ValueError):
            dispatch.begin(conn, BINDING, plan, probe, early)
        assert ex.halted(conn, BINDING) is None
        assert len(dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))) == 1


@pytest.mark.parametrize("when", ["absent", "revoked", "timeout", "after_marker", "regressed"])
def test_rotation_rechecks_permission_before_sale_and_never_reissues(disposable_database, disposable_databases, when):
    plan, before, start = sample("sale")
    peer = Fixture()
    probes = []

    def permitted():
        probes.append(when)
        if when == "timeout":
            raise TimeoutError
        if when == "regressed":
            return permit(plan, start + timedelta(milliseconds=300 if len(probes) == 1 else 100))
        return permit(plan, start, len(probes) == 1 and when == "after_marker")

    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        sale, = dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))
        now = start + timedelta(milliseconds=400)
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: before, lambda: now,
                             eligible=None if when == "absent" else permitted) == "held"
        assert ex.halted(conn, BINDING) == "proceeds_review"
        assert peer.calls == ["GET"]
        marked = when in ("after_marker", "regressed")
        assert ex.status(conn, BINDING, sale) == ("unknown" if marked else "ready")
        outcome = dispatch.step(conn, BINDING, plan, peer.adapter, lambda: pytest.fail("no resubmission"),
                                lambda: start, eligible=lambda: permit(plan, start))
        assert outcome == ("unknown" if marked else "held")
        assert peer.calls == (["GET", "GET"] if marked else ["GET"])
        assert ex.halted(conn, BINDING) == "proceeds_review"
        replay(conn, disposable_databases)


@pytest.mark.parametrize("sale_only", [True, False])
def test_sale_without_proceeds_reuse_does_not_require_permission(disposable_database, sale_only):
    plan, before, start = sample("sale")
    cash = D(0) if sale_only else PLAN.cash
    lines = tuple(line.model_copy(update=dict(buy=D(0))) for line in plan.lines) if sale_only else plan.lines
    plan = plan.model_copy(update=dict(cash=cash, settled=cash, power=cash, lines=lines, reuse_posted=sale_only))
    before = before.model_copy(update=dict(cash=cash, settled=cash, power=cash, plan_hash=guard.fingerprint(plan)))
    peer = Fixture(status="accepted")
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        binding = BINDING.model_copy(update=dict(reuse_posted=sale_only))
        ex.initialize(conn, binding)
        sale, = dispatch.begin(conn, binding, plan, before, start)
        assert sale.side == "sell"
        assert dispatch.step(conn, binding, plan, peer.adapter, lambda: before, lambda: start,
                             eligible=lambda: pytest.fail("no permission needed")) == "pending"
        assert peer.calls == ["GET", "POST"]


def test_pending_sale_is_polled_without_new_permission(disposable_database):
    plan, before, start = sample("sale")
    peer = Fixture(status="accepted")
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: before, lambda: start,
                             eligible=lambda: permit(plan, start)) == "pending"
        ex.halt(conn, BINDING)
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: pytest.fail("lookup only"), lambda: start,
                             eligible=lambda: pytest.fail("no permission required")) == "pending"
        assert ex.halted(conn, BINDING) == "manual"
        assert peer.calls == ["GET", "POST", "GET"]


@pytest.mark.parametrize("condition", ["allowed", "revoked", "unverified", "timeout", "unposted", "missing",
                                       "after_marker", "stale_permission"])
def test_rotation_waits_for_confirmation_permission_and_posting(disposable_database, disposable_databases, condition):
    peer = Fixture()
    plan, before, start = sample("sale")
    _, after, end = sample("posted")
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        assert len(dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))) == 1
        times = iter((start, start, end))
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: before, lambda: next(times),
                             eligible=lambda: permit(plan, start)) == "filled"
        with pytest.raises(ValueError):
            dispatch.begin(conn, BINDING, plan, after, end, eligible=permit(plan, end))
        assert dispatch.step(conn, BINDING, plan, peer.adapter, lambda: after, lambda: end) == "confirmed"
        if condition == "allowed":
            conn.execute("UPDATE roth_execution.delivery SET seen_at=%s", (end + timedelta(seconds=1),))
            with pytest.raises(ValueError):
                dispatch.begin(conn, BINDING, plan, after, end, eligible=permit(plan, end))
            conn.execute("UPDATE roth_execution.delivery SET seen_at=%s", (end,))
        proof = after.model_copy(update=dict(cash=D(0))) if condition == "unposted" else after
        if condition == "missing":
            proof = after.model_copy(update=dict(sales=()))
        group = dispatch.begin(conn, BINDING, plan, proof, end,
                               eligible=permit(plan, end, condition != "unverified"))
        if condition in ("unverified", "unposted", "missing"):
            assert group is None
        else:
            probes = []

            def eligible():
                probes.append(condition)
                if condition == "timeout":
                    raise TimeoutError
                if condition == "stale_permission":
                    return permit(plan, start)
                allow = condition == "allowed" or condition == "after_marker" and len(probes) == 1
                return permit(plan, end, allow)
            outcome = dispatch.step(conn, BINDING, plan, peer.adapter, lambda: after, lambda: end, eligible=eligible)
            assert outcome == ("filled" if condition == "allowed" else "held")
            if condition == "after_marker":
                assert ex.status(conn, BINDING, group[0]) == "unknown"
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


@pytest.mark.parametrize("quantity,ns", [("1", 501), ("2", 499)])
def test_partial_cannot_change_time_or_regress_within_a_microsecond(db, disposable_databases, quantity, ns):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    received = NOW + timedelta(microseconds=1)
    partial = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=partial + "500Z")
    assert step(db, peer, stamp=received) == "partial"
    peer.first.update(filled_qty=quantity, filled_at=f"{partial}{ns}Z")
    assert step(db, peer, stamp=received) == "conflict"
    assert ex.halted(db, BINDING) == "conflict"
    assert peer.calls == ["GET", "POST", "GET", "GET"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("last,expected", [(499, "conflict"), (501, "partial"), (499, "damaged")])
def test_untimed_updates_preserve_the_prior_fill_bound(db, disposable_databases, last, expected):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    received = NOW + timedelta(microseconds=1)
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=stamp + "500Z")
    assert step(db, peer, stamp=received) == "partial"
    for quantity in ("2", "3"):
        peer.first.update(filled_qty=quantity, filled_at=None)
        assert step(db, peer, stamp=received) == "pending"
    first, _ = ex.lookup(db, BINDING, PLAN)
    pending = ex._delivery(db, first).seen
    assert pending.instant is None and pending.receipt(first) is None
    assert pending.last_known == (received, -500)

    def erase_bound(raw):
        delivery, = (d for d in raw["delivery"] if d["attempted"])
        del delivery["seen"]["last_known"]

    replay(db, disposable_databases, erase_bound)
    peer.first.update(filled_qty="4", filled_at=f"{stamp}{last}Z")
    if expected == "damaged":
        db.execute("UPDATE roth_execution.delivery SET seen = seen - 'last_known' WHERE attempted")
        calls = list(peer.calls)
        with pytest.raises(ValueError):
            step(db, peer, stamp=received)
        assert ex.halted(db, BINDING) == "stage_integrity" and peer.calls == calls
        return
    assert step(db, peer, stamp=received) == expected
    assert peer.calls.count("POST") == 1
    replay(db, disposable_databases)


def test_rejection_persists_no_automatic_replacement(db, disposable_databases):
    peer = Fixture(status="rejected")
    assert step(db, peer) == "rejected" and step(db, peer) == "held"
    assert ex.halted(db, BINDING) == "rejected" and peer.calls == ["GET", "POST"]
    replay(db, disposable_databases)
