"""No keys, real network, production ledger or clock."""
from datetime import timedelta
from decimal import Decimal as D

import psycopg
from psycopg.types.json import Jsonb
import pytest

from aegis_ira import broker, dispatch, execution as ex, guard, vault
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


@pytest.mark.parametrize("failure", [TimeoutError, KeyboardInterrupt])
def test_lost_response_never_resubmits_even_after_restart(db, disposable_databases, failure):
    def lost(_):
        raise failure

    peer = Fixture(failure=lost)
    sent = NOW + timedelta(seconds=1)
    times = iter((NOW, NOW, sent))
    if failure is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, lambda: next(times))
    else:
        assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, lambda: next(times)) == "unknown"
        assert ex.halted(db, BINDING) == "lost_receipt"
    first, _ = ex.lookup(db, BINDING, PLAN)
    # A crash rolls back the handoff transaction. The earlier marker still forbids another POST.
    bound = NOW if failure is KeyboardInterrupt else sent
    assert ex._delivery(db, first).attempted_at == bound
    peer.orders.clear()
    assert step(db, peer, stamp=sent) == "unknown"
    assert ex._delivery(db, first).attempted_at == bound
    assert ex.halted(db, BINDING) == "lost_receipt"
    assert peer.calls == ["GET", "POST", "GET"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("case", ["receipt_regressed", "early_fill", "early_fill_on_lookup"])
def test_handoff_is_the_lower_bound_for_receipt_and_fill(db, disposable_databases, case):
    sent = NOW + timedelta(seconds=1)
    times = iter((NOW, NOW, sent, NOW if case == "receipt_regressed" else sent))
    peer = Fixture(status="filled" if case == "early_fill" else "accepted")
    outcome = dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, lambda: next(times))
    if case == "early_fill_on_lookup":
        assert outcome == "pending"
        peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=NOW.isoformat())
        outcome = step(db, peer, stamp=sent, read=lambda: pytest.fail("lookup only"))
    assert outcome == "conflict" and ex.halted(db, BINDING) == "invalid_fill"
    first, sibling = ex.lookup(db, BINDING, PLAN)
    assert ex._delivery(db, first).attempted_at == sent
    assert ex.status(db, BINDING, first) == "unknown" and ex.status(db, BINDING, sibling) == "ready"
    assert peer.calls == ["GET", "POST"] + (["GET"] if case == "early_fill_on_lookup" else [])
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


def test_operator_stop_commits_while_capture_queues_behind_compound_post(disposable_database):
    from concurrent.futures import ThreadPoolExecutor
    import json
    from time import monotonic, sleep

    from test_ira_capital import formation

    binding, plan, evidence = formation()
    with (
        psycopg.connect(disposable_database, autocommit=True) as writer,
        psycopg.connect(disposable_database, autocommit=True) as reader,
        psycopg.connect(disposable_database, autocommit=True) as operator,
        psycopg.connect(disposable_database, autocommit=True) as observer,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        ex.initialize(writer, binding)
        first, sibling = dispatch.begin(writer, binding, plan, evidence, NOW)
        reader.execute("SET statement_timeout = '8s'")
        operator.execute("SET lock_timeout = '300ms'")
        observer.execute("SET lock_timeout = '300ms'")
        reader_pid = reader.info.backend_pid
        writer_pid = writer.info.backend_pid
        capture = None

        def queued():
            blockers, = observer.execute("SELECT pg_blocking_pids(%s)", (reader_pid,)).fetchone()
            return writer_pid in blockers

        def in_flight(order):
            nonlocal capture
            assert order["client_order_id"] == broker.client_id(first)
            capture = pool.submit(ex.capture, reader, binding)
            deadline = monotonic() + 3
            while not queued():
                if capture.done() or monotonic() >= deadline:
                    pytest.fail("Capture did not queue behind the handoff transaction")
                sleep(0.01)
            try:
                ex.halt(operator, binding)
                assert ex.halted(observer, binding) == "manual"
            except psycopg.errors.LockNotAvailable:
                pytest.fail("Queued capture or in-flight submission blocked the operator")
            assert queued() and not capture.done()

        peer = Fixture(failure=in_flight)
        assert dispatch.step(writer, binding, plan, peer.adapter, lambda: evidence, lambda: NOW) == "filled"
        assert peer.calls == ["GET", "POST"]
        data = capture.result(timeout=5)
        assert data == ex.capture(writer, binding)
        image = json.loads(data)
        assert image["halt"] == "manual"
        receipt = image["history"]["history"][-1]
        assert receipt["request"] == first.request and receipt["outcome"] == "filled"
        deliveries = {row["request"]: row for row in image["delivery"]}
        assert deliveries[first.request]["seen"]["status"] == "filled"
        assert not deliveries[sibling.request]["attempted"]


@pytest.mark.parametrize("unknown", [False, True], ids=["pending", "unknown"])
def test_manual_stop_commits_during_stalled_lookup(db, disposable_database, disposable_databases, unknown):
    def crash(_):
        raise KeyboardInterrupt

    peer = Fixture(status="accepted", failure=crash if unknown else None)
    if unknown:
        # Leave only the committed possible-delivery marker, with no prior stop.
        with pytest.raises(KeyboardInterrupt):
            step(db, peer)
    else:
        assert step(db, peer) == "pending"
    assert ex.halted(db, BINDING) is None
    later = NOW + timedelta(minutes=27)
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=later.isoformat())
    competing = Fixture()
    reason = "lost_receipt" if unknown else "manual"

    with psycopg.connect(disposable_database, autocommit=True) as other:
        other.execute("SET lock_timeout = '200ms'")

        def stalled(method, path, body):
            assert method == "GET"
            assert step(other, competing) == "busy"
            # The missing-receipt stop must already be visible outside the writer.
            assert other.execute("SELECT halt FROM roth_execution.gate").fetchone() == (
                "lost_receipt" if unknown else None,)
            try:
                ex.halt(other, BINDING)
            except psycopg.errors.LockNotAvailable:
                pytest.fail("The pending lookup held the stop lock")
            assert ex.halted(other, BINDING) == reason
            return peer(method, path, body)

        peer.adapter = broker.synthetic(BINDING.account, stalled)
        assert step(db, peer, stamp=later, read=lambda: pytest.fail("lookup only")) == "filled"

    assert step(db, peer, 1, stamp=later) == "held"
    first, sibling = ex.lookup(db, BINDING, PLAN)
    assert ex.status(db, BINDING, first) == "filled" and ex.status(db, BINDING, sibling) == "ready"
    assert ex.halted(db, BINDING) == reason
    assert peer.calls == ["GET", "POST", "GET"] and not competing.calls
    replay(db, disposable_databases)


@pytest.mark.parametrize("corrupt", ["delivery", "issued", "plan"])
def test_changed_record_during_lookup_blocks_receipt(db, disposable_database, corrupt):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    first, sibling = ex.lookup(db, BINDING, PLAN)
    later = NOW + timedelta(seconds=1)
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=later.isoformat())

    def changed(method, path, body):
        assert method == "GET"
        with psycopg.connect(disposable_database, autocommit=True) as other:
            other.execute("SET lock_timeout = '1s'")
            if corrupt == "delivery":
                other.execute("UPDATE roth_execution.delivery SET seen_at=seen_at+interval '1 microsecond' "
                              "WHERE request=%s", (first.request,))
            elif corrupt == "issued":
                other.execute("UPDATE roth_execution.intents SET issued=issued-interval '1 microsecond' "
                              "WHERE request=%s", (first.request,))
            else:
                other.execute("UPDATE roth_execution.intents SET size=size+1 WHERE request=%s", (sibling.request,))
        return peer(method, path, body)

    peer.adapter = broker.synthetic(BINDING.account, changed)
    with pytest.raises(ValueError):
        step(db, peer, stamp=later)
    assert ex.halted(db, BINDING) == "stage_integrity"
    assert ex._delivery(db, first).seen.status == "accepted"
    assert not ex._delivery(db, sibling).attempted
    assert peer.calls == ["GET", "POST", "GET"]


def test_send_proof_requires_same_transaction_marker_and_gate(db):
    first, sibling = ex.lookup(db, BINDING, PLAN)
    with ex._locked(db, BINDING, fixture=True) as ledger:
        db.execute("UPDATE roth_execution.delivery SET attempted=true,attempted_at=%s WHERE request=%s",
                   (NOW, first.request))
        tx, = db.execute("SELECT pg_current_xact_id()::text").fetchone()
        dispatch._send_proof(ledger, tx, BINDING, first, NOW)
        other = BINDING.model_copy(update=dict(mandate="f" * 64))
        for args in [("0", BINDING, first, NOW), (tx, other, first, NOW), (tx, BINDING, sibling, NOW),
                     (tx, BINDING, first, NOW + timedelta(microseconds=1))]:
            with pytest.raises(RuntimeError, match="send transaction"):
                dispatch._send_proof(ledger, *args)
        db.execute("INSERT INTO roth_execution.fence VALUES (%s,%s)", (BINDING.account, "a" * 64))
        with pytest.raises(RuntimeError, match="send transaction"):
            dispatch._send_proof(ledger, tx, BINDING, first, NOW)
        db.execute("DELETE FROM roth_execution.fence WHERE account=%s", (BINDING.account,))
        ex._stop(ledger, "manual")
        with pytest.raises(guard._Hold, match="stopped"):
            dispatch._send_proof(ledger, tx, BINDING, first, NOW)


@pytest.mark.parametrize(("delay_ns", "reservation", "expected"), [
    (2_000_000_000, None, "pending"), (2_000_000_001, None, "held"),
    (-1, None, "held"), (1_000_000_000, 1, "held"),
])
def test_compound_send_includes_final_proof_time(disposable_database, monkeypatch, delay_ns, reservation, expected):
    from test_ira_capital import formation

    binding, plan, evidence = formation()
    peer = Fixture(status="accepted")
    proof = dispatch._send_proof
    elapsed = 0

    def delayed(*args):
        nonlocal elapsed
        proof(*args)
        elapsed = delay_ns

    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, binding)
        dispatch.begin(conn, binding, plan, evidence, NOW)
        monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
        monkeypatch.setattr(dispatch, "_send_proof", delayed)
        end = NOW + timedelta(seconds=reservation) if reservation else None
        assert dispatch.step(conn, binding, plan, peer.adapter, lambda: evidence, lambda: NOW,
                             send_before=end) == expected
        assert elapsed == delay_ns
        assert ex.halted(conn, binding) == ("stage_evidence" if expected == "held" else None)
        assert peer.calls == (["GET"] if expected == "held" else ["GET", "POST"])
        first, sibling = ex.lookup(conn, binding, plan)
        assert ex._delivery(conn, first).attempted_at == NOW
        assert not ex._delivery(conn, sibling).attempted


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


@pytest.mark.parametrize("when", ["first", "after_commit", "expired_slot", "naive_slot"])
def test_clock_or_reservation_failure_keeps_the_correct_delivery_state(db, disposable_databases, when):
    peer = Fixture()
    stamps = iter({"first": (), "after_commit": (NOW,)}.get(when, (NOW,) * 4))
    deadline = {"expired_slot": NOW, "naive_slot": NOW.replace(tzinfo=None)}.get(when)

    def clock():
        stamp = next(stamps, None)
        if stamp is None:
            raise TimeoutError
        return stamp

    assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, clock, send_before=deadline) == "held"
    assert ex.halted(db, BINDING) == "stage_evidence" and peer.calls == ["GET"]
    first, _ = ex.lookup(db, BINDING, PLAN)
    assert ex.status(db, BINDING, first) == ("unknown" if when == "after_commit" else "ready")
    replay(db, disposable_databases)


def test_expired_evidence_after_commit_is_lookup_only(db, disposable_databases):
    peer = Fixture()
    clock = iter([NOW, NOW + timedelta(seconds=3)])
    assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot, lambda: next(clock)) == "held"
    assert ex.halted(db, BINDING) == "stage_evidence"
    assert step(db, peer) == "unknown"
    assert peer.calls == ["GET", "GET"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("case", [
    "exact", "validation", "encoding", "oldest_asset", "cutoff", "backstep", "missing", "naive", "timeout",
])
def test_final_handoff_checks_after_validation_and_encoding(db, disposable_databases, monkeypatch, case):
    peer = Fixture(status="accepted")
    end = guard.opening_window(PLAN.close, PLAN.opening)[1]
    tick = timedelta(microseconds=1)
    start = end - timedelta(milliseconds=300) if case == "cutoff" else NOW + tick
    reading = snapshot(when=start)
    if case == "oldest_asset":
        rows = (*reading.inventory[:-1], reading.inventory[-1].model_copy(update={"observed": NOW}))
        reading = reading.model_copy(update={"inventory": rows})
    validate, encode = dispatch._validate, broker.payload
    validations = 0
    encoded = False

    def validated(*args):
        nonlocal validations
        result = validate(*args)
        assert result is not None
        validations += 1
        return result

    def payload(intent):
        nonlocal encoded
        body = encode(intent)
        encoded = True
        return body

    def clock():
        if not validations:
            return start
        if validations == 1 or (case == "encoding" and not encoded):
            return start + tick
        if case == "timeout":
            raise TimeoutError
        if case == "missing":
            return None
        if case == "naive":
            return start.replace(tzinfo=None)
        if case == "backstep":
            return start  # Equal to the marker but earlier than the second validation.
        if case == "cutoff":
            return end
        age = timedelta(seconds=2)
        return start + age if case in ("exact", "oldest_asset") else start + age + tick

    with monkeypatch.context() as patch:
        patch.setattr(dispatch, "_validate", validated)
        patch.setattr(broker, "payload", payload)
        outcome = dispatch.step(db, BINDING, PLAN, peer.adapter, lambda: reading, clock)
    assert validations == 2
    if case == "exact":
        assert outcome == "pending" and ex.halted(db, BINDING) is None
        assert peer.calls == ["GET", "POST"]
    else:
        assert outcome == "held" and ex.halted(db, BINDING) == "stage_evidence"
        assert case != "encoding" or encoded
        first, sibling = ex.lookup(db, BINDING, PLAN)
        assert ex.status(db, BINDING, first) == "unknown" and ex.status(db, BINDING, sibling) == "ready"
        assert step(db, peer, stamp=end, read=lambda: pytest.fail("lookup only")) == "unknown"
        assert peer.calls == ["GET", "GET"] and ex.halted(db, BINDING) == "stage_evidence"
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


@pytest.mark.parametrize("after_close", [False, True])
def test_pending_sale_checks_fill_time_before_the_fee_arrives(disposable_database, disposable_databases, after_close):
    plan, before, start = sample("sale")
    peer = Fixture(status="accepted")
    adapter = broker.synthetic(BINDING.account, peer)
    close = ex.closing_calendar(plan.opening).session_close(plan.opening).to_pydatetime()
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        sale, = dispatch.begin(conn, BINDING, plan, before, start, eligible=permit(plan, start))
        assert dispatch.step(conn, BINDING, plan, adapter, lambda: before, lambda: start,
                             eligible=lambda: permit(plan, start)) == "pending"
        stamp = close.strftime("%Y-%m-%dT%H:%M:%S.000000001Z") if after_close else close.isoformat()
        peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=stamp)
        state = dispatch.step(conn, BINDING, plan, adapter, lambda: pytest.fail("lookup only"),
                              lambda: close + timedelta(minutes=1))
        assert state == ("conflict" if after_close else "pending")
        assert ex.halted(conn, BINDING) == ("invalid_fill" if after_close else None)
        assert ex.status(conn, BINDING, sale) == "unknown"
        assert peer.calls == ["GET", "POST", "GET"]
        replay(conn, disposable_databases)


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
        times = iter((start, start, start, end))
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


@pytest.mark.parametrize("lookup", [False, True], ids=["submit", "after_partial"])
@pytest.mark.parametrize("field", ["expired_at", "canceled_at", "failed_at", "replaced_at", "currency"])
def test_conflicting_final_cannot_release_sibling(db, disposable_databases, field, lookup):
    change = {field: "EUR" if field == "currency" else NOW.isoformat()}
    if lookup:
        peer = Fixture(status="partially_filled")
        assert step(db, peer) == "partial"
        peer.first.update(status="filled", filled_qty="54.99", **change)
    else:
        peer = Fixture(failure=lambda order: order.update(change))
    assert step(db, peer) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_order"
    first, second = ex.lookup(db, BINDING, PLAN)
    assert ex.status(db, BINDING, first) == ("partial" if lookup else "unknown")
    assert ex.status(db, BINDING, second) == "ready"
    assert peer.calls == ["GET", "POST"] + (["GET"] if lookup else [])
    replay(db, disposable_databases)

    # An independently consistent lookup can account for the fill, never clear the incident.
    del peer.first[field]
    assert step(db, peer) == "filled"
    assert step(db, peer, 1) == "held"
    assert ex.halted(db, BINDING) == "invalid_order"
    assert peer.calls.count("POST") == 1


def test_partial_then_final_never_repeats_original_post(db, disposable_databases):
    peer = Fixture(status="partially_filled")
    assert step(db, peer) == "partial"
    assert step(db, peer) == "partial"
    peer.first.update(status="filled", filled_qty="54.99")
    assert step(db, peer) == "filled"
    assert peer.calls == ["GET", "POST", "GET", "GET"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("key", ["created_at", "submitted_at"])
@pytest.mark.parametrize("delta", [-1, 1])
def test_zero_fill_ack_bound_to_attempt_and_receipt(db, disposable_databases, key, delta):
    when = (NOW + timedelta(microseconds=delta)).isoformat()
    peer = Fixture(status="accepted", failure=lambda order: order.update({key: when}))
    assert step(db, peer) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_fill"
    assert ex.status(db, BINDING, ex.lookup(db, BINDING, PLAN)[0]) == "unknown"
    assert peer.calls == ["GET", "POST"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("key", ["created_at", "submitted_at"])
def test_omission_preserves_order_time_and_cannot_hide_a_later_change(db, disposable_databases, key):
    peer = Fixture(status="accepted", failure=lambda order: order.update({key: NOW.isoformat()}))
    assert step(db, peer) == "pending"
    first, _ = ex.lookup(db, BINDING, PLAN)
    del peer.first[key]
    later = NOW + timedelta(seconds=1)
    assert step(db, peer, stamp=later) == "pending"
    seen = ex._delivery(db, first).seen
    assert getattr(seen, key) == (NOW, 0)
    assert not ex._consistent(seen, seen.model_copy(update={key: None}))
    peer.first[key] = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000001Z")
    assert step(db, peer, stamp=later) == "conflict"
    assert ex.halted(db, BINDING) == "conflict"
    assert ex._delivery(db, first).seen == seen
    assert peer.calls.count("POST") == 1
    replay(db, disposable_databases)


@pytest.mark.parametrize("fault", [None, "created_at", "submitted_at", "updated_at"])
def test_order_update_bounds_survive_omission_and_restart(db, disposable_database, disposable_databases, fault):
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    received = NOW + timedelta(microseconds=1)
    peer = Fixture(status="accepted", failure=lambda order: order.update(updated_at=stamp + "500Z"))
    assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot,
                         lambda: received if peer.orders else NOW) == "pending"
    peer.first["updated_at"] = stamp + "800Z"
    assert step(db, peer, stamp=received) == "pending"
    del peer.first["updated_at"]
    assert step(db, peer, stamp=received) == "pending"
    first, sibling = ex.lookup(db, BINDING, PLAN)
    prior = ex._delivery(db, first)
    db.close()

    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        later = NOW + timedelta(seconds=1)
        if fault == "updated_at":
            peer.first["updated_at"] = stamp + "799Z"
        else:
            # An omitted update cannot date this later fill. The original update still bounds submission.
            peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100",
                              filled_at=later.isoformat(), submitted_at=stamp + "500Z")
            if fault:
                peer.first[fault] = stamp + "501Z"
        assert step(fresh, peer, stamp=later) == ("conflict" if fault else "filled")
        saved = ex._delivery(fresh, first)
        assert saved.seen.first_update == (received, -500) and saved.seen.updated_at == (received, -200)
        if fault:
            assert saved == prior and ex.halted(fresh, BINDING)
        else:
            assert ex.halted(fresh, BINDING) is None
        assert ex.status(fresh, BINDING, sibling) == "ready"
        assert peer.calls == ["GET", "POST", "GET", "GET", "GET"]

        def earlier_update(raw):
            delivery, = (d for d in raw["delivery"] if d["attempted"])
            delivery["seen"]["first_update"][1] = -501

        replay(fresh, disposable_databases, None if fault else earlier_update)


@pytest.mark.parametrize("seconds,fraction,expected", [
    (-3, "999999999", "conflict"), (-2, "000000000", "pending"),
    (2, "000000000", "pending"), (2, "000000001", "conflict"),
])
def test_order_update_clock_tolerance(db, disposable_databases, seconds, fraction, expected):
    updated = (NOW + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.") + fraction + "Z"
    peer = Fixture(status="accepted", failure=lambda order: order.update(updated_at=updated))
    assert step(db, peer) == expected
    assert bool(ex.halted(db, BINDING)) == (expected == "conflict")
    assert peer.calls == ["GET", "POST"]
    replay(db, disposable_databases)


@pytest.mark.parametrize("offset,outcome", [("499", "conflict"), ("500", "pending")])
def test_new_update_cannot_predate_carried_partial_time(db, disposable_databases, offset, outcome):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    received = NOW + timedelta(microseconds=1)
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=stamp + "500Z")
    assert step(db, peer, stamp=received) == "partial"
    first, sibling = ex.lookup(db, BINDING, PLAN)
    previous = ex._delivery(db, first)
    peer.first.update(filled_qty="2", filled_at=None, updated_at=stamp + offset + "Z")
    assert step(db, peer, stamp=received) == outcome
    current = ex._delivery(db, first)
    if outcome == "conflict":
        assert current == previous and ex.halted(db, BINDING) == "invalid_fill"
    else:
        assert current.seen.quantity == 2 and current.seen.last_known == (received, -500)
    assert ex.status(db, BINDING, sibling) == "ready" and peer.calls.count("POST") == 1
    replay(db, disposable_databases)


@pytest.mark.parametrize("inherited", [False, True])
def test_checkpoint_cannot_introduce_an_update_older_than_a_known_fill(db, inherited):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    received = NOW + timedelta(microseconds=1)
    if inherited:
        peer.first["updated_at"] = stamp + "100Z"
        assert step(db, peer, stamp=received) == "pending"
        del peer.first["updated_at"]
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=stamp + "500Z")
    assert step(db, peer, stamp=received) == "partial"
    market = vault.Market(close=PLAN.close, lineage=PLAN.lineage, shared_sha256="c"*64)
    prior = vault.seal(db, BINDING, market)
    assert vault.seal(db, BINDING, market, previous=prior) == prior
    first, _ = ex.lookup(db, BINDING, PLAN)
    saved = ex._delivery(db, first).seen

    def revise(ns):
        at = guard.fill_time(stamp + ns + "Z")
        seen = saved.model_copy(update={"first_update": saved.first_update or at, "updated_at": at})
        assert db.execute("UPDATE roth_execution.delivery SET seen=%s WHERE request=%s",
                          (Jsonb(seen.model_dump(mode="json")), first.request)).rowcount == 1

    revise("499")
    with pytest.raises(ValueError):
        vault.seal(db, BINDING, market, previous=prior)
    revise("500")
    assert vault.seal(db, BINDING, market, previous=prior)[0].tip.prior == prior[0].digest


def test_later_reported_submission_must_precede_the_prior_partial(db, disposable_databases):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%S.000000")
    later = NOW + timedelta(microseconds=1)
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100", filled_at=stamp + "500Z")
    assert step(db, peer, stamp=later) == "partial"
    peer.first.update(filled_qty="2", filled_at=stamp + "800Z")
    assert step(db, peer, stamp=later) == "partial"
    peer.first.update(filled_qty="3", filled_at=stamp + "850Z")
    assert step(db, peer, stamp=later) == "partial"
    first, _ = ex.lookup(db, BINDING, PLAN)
    seen = ex._delivery(db, first).seen
    assert seen.first_fill_by == (later, -500)
    for lost in (None, (later, -499)):
        assert not ex._consistent(seen, seen.model_copy(update={"first_fill_by": lost}))
    peer.first.update(status="filled", filled_qty="54.99", filled_at=stamp + "900Z", submitted_at=stamp + "501Z")
    assert step(db, peer, stamp=later) == "conflict"
    assert ex.halted(db, BINDING) == "conflict"
    assert peer.calls.count("POST") == 1
    replay(db, disposable_databases)


def test_carried_creation_must_precede_first_reported_fill(db, disposable_databases):
    later = NOW + timedelta(seconds=1)
    peer = Fixture(status="accepted", failure=lambda order: order.update(created_at=later.isoformat()))
    assert dispatch.step(db, BINDING, PLAN, peer.adapter, snapshot,
                         lambda: later if peer.orders else NOW) == "pending"
    del peer.first["created_at"]
    peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=NOW.isoformat())
    assert step(db, peer, stamp=later) == "conflict"
    assert ex.halted(db, BINDING) and peer.calls.count("POST") == 1
    replay(db, disposable_databases)


def test_creation_first_reported_after_prior_ack_must_still_fit(db, disposable_databases):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    later = NOW + timedelta(seconds=1)
    assert step(db, peer, stamp=later) == "pending"
    peer.first["created_at"] = later.isoformat()
    assert step(db, peer, stamp=later) == "conflict"
    assert ex.halted(db, BINDING) == "invalid_fill"
    assert peer.calls.count("POST") == 1
    replay(db, disposable_databases)


def test_untimed_positive_quantity_also_bounds_new_order_times(db, disposable_databases):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100")
    assert step(db, peer) == "pending"
    first, _ = ex.lookup(db, BINDING, PLAN)
    assert ex._delivery(db, first).seen.first_fill_by == (NOW, 0)
    later = NOW + timedelta(seconds=1)
    assert step(db, peer, stamp=later) == "pending"
    peer.first.update(status="filled", filled_qty="54.99", filled_at=later.isoformat(),
                      submitted_at=later.isoformat())
    assert step(db, peer, stamp=later) == "conflict"
    assert ex.halted(db, BINDING) and peer.calls.count("POST") == 1
    replay(db, disposable_databases)


@pytest.mark.parametrize("qty,stamp,result", [
    ("1", NOW, "partial"), ("1", NOW + timedelta(microseconds=1), "conflict"),
    ("2", NOW + timedelta(microseconds=1), "partial"),
])
def test_untimed_quantity_has_an_independent_ceiling(db, disposable_databases, qty, stamp, result):
    peer = Fixture(status="accepted")
    assert step(db, peer) == "pending"
    peer.first.update(status="partially_filled", filled_qty="1", filled_avg_price="100")
    assert step(db, peer) == "pending"
    later = NOW + timedelta(seconds=1)
    assert step(db, peer, stamp=later) == "pending"
    peer.first.update(filled_qty=qty, filled_at=stamp.isoformat())
    assert step(db, peer, stamp=later) == result
    assert peer.calls.count("POST") == 1
    replay(db, disposable_databases)


def test_late_lookup_preserves_valid_order_time_and_checks_prior_partial_on_restore(db, disposable_databases):
    peer = Fixture(status="partially_filled", failure=lambda order: order.update(created_at=NOW.isoformat()))
    assert step(db, peer) == "partial"
    del peer.first["created_at"]
    cutoff = guard.opening_window(PLAN.close, PLAN.opening)[1]
    peer.first.update(status="filled", filled_qty="54.99", filled_at=cutoff.isoformat())
    assert step(db, peer, stamp=cutoff) == "filled"
    first, _ = ex.lookup(db, BINDING, PLAN)
    assert ex._delivery(db, first).seen.created_at == (NOW, 0)

    def after_partial(raw):
        seen, = (d["seen"] for d in raw["delivery"] if d["attempted"])
        seen["created_at"] = [cutoff.isoformat().replace("+00:00", "Z"), 0]

    replay(db, disposable_databases, after_partial)
    assert peer.calls.count("POST") == 1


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
