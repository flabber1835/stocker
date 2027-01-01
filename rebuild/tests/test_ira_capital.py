"""Account-wide compounding must not create cash, trades or transfer authority."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal as D, localcontext
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from aegis_ira import capital, checkpoint, dispatch, execution as ex, execution_recovery
from aegis_ira import guard, guard_journal as journal, reentry, transition
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_checkpoint import MARKET, Objects, Pins
from test_ira_dispatch import snapshot
import test_ira_execution as wire
from test_ira_inventory import NUMBER
from test_ira_sizing import model
from test_ira_transition import ACCOUNT, BILL, DAY, OWNED, inventory, orders


def binding(first=DAY):
    return ex.Binding(account=ACCOUNT, first=first, capital=D(300), mandate="e" * 64, compound=True)


def carry(monkeypatch, data, inv):
    prior = SimpleNamespace(opening=inv.as_of, exposure=inv.previous_exposure)
    monkeypatch.setattr(ex, "previous", lambda *_: prior)
    return transition.bound(None, binding(), data, inv)


def test_exact_clean_formation_and_legacy_separation(monkeypatch):
    data = model()
    b = binding(date.fromisoformat(data["next"]))
    monkeypatch.setattr(ex, "previous", lambda *_: None)
    fresh = inventory(cash=300)
    p = transition.bound(None, b, data, fresh)
    assert p.capital == b.capital and p.commitments == 0 and p.exposure == D(".375")
    assert all(not line.start and not line.sell and line.buy for line in p.lines)
    for change in (dict(cash=D(301), power=D(301), settled=D(301)), dict(power=D("299.99")),
                   dict(commitments=D(".01")), dict(settled=D("299.99")),
                   dict(positions=inventory(None, [BILL]).positions)):
        with pytest.raises(ValueError):
            transition.bound(None, b, data, fresh.model_copy(update=change))
    legacy = b.model_copy(update=dict(compound=False))
    fixed = transition.bound(None, legacy, data, inventory(cash=500))
    assert fixed.capital == 300 and fixed.cash == 500
    assert "compound" not in legacy.model_dump() and "commitments" not in fixed.model_dump()
    with pytest.raises(ValueError):
        ex._bound(b, fixed)
    with pytest.raises(ValueError):
        ex._bound(legacy, p)


@pytest.mark.parametrize(("price", "value"), [("8", "268"), ("14", "334")])
def test_appreciation_or_loss_uses_current_marks_without_rebalancing(monkeypatch, price, value):
    data = model(1., full=True)
    data["marks"]["A"]["raw_close"] = price
    data["nav"] = str(10 * D(price) + 200)
    p = carry(monkeypatch, data, inventory("1", OWNED[:2], cash=0))
    assert p.capital == D(value) and p.exposure == 1
    assert orders(p) == {"AAA": (0, 0), "BBB": (0, 0)}
    for change in (dict(capital=D(300)), dict(commitments=None), dict(reuse_posted=True),
                   dict(account=UUID(int=101)), dict(cash=D(1))):
        with pytest.raises(ValueError):
            ex._bound(binding(), p.model_copy(update=change))


def test_subcent_appreciation_neither_forces_a_sale_nor_funds_a_cent(monkeypatch):
    holdings = [(1, "A", "AAA", "11.000000001"), OWNED[1]]
    with localcontext() as ctx:
        ctx.prec = 4
        p = carry(monkeypatch, model(1., full=True), inventory("1", holdings, cash=0))
        assert p.capital == D("290.01") and not any(line.sell or line.buy for line in p.lines)
        inv = inventory("1", holdings, cash=53).model_copy(update=dict(commitments=D(3)))
        defensive = carry(monkeypatch, model(0., full=True), inv)
    assert defensive.capital == D("340.01") and defensive.commitments == 3
    assert orders(defensive) == {"AAA": (D("11.000000001"), 0), "BBB": (9, 0), "BIL": (0, 340)}
    with pytest.raises(ValueError):
        capital.verify(binding(), defensive.model_copy(update=dict(commitments=D("3.01"))))


def test_rotation_includes_exits_and_sleeve_in_basis(monkeypatch):
    inv = inventory(".375", OWNED + [BILL], cash=9000)
    p = carry(monkeypatch, model(), inv)
    assert p.capital == 9910 and p.cash == 9000 and p.exposure == D(".375")
    assert orders(p) == {"AAA": (0, 0), "BBB": (0, 0), "CCC": (3, 0),
                         "DDD": (0, D("185.81")), "BIL": (0, 0)}
    for missing in (OWNED, OWNED[:2] + [BILL]):
        with pytest.raises(ValueError):
            carry(monkeypatch, model(), inventory(".375", missing))
    with pytest.raises(ValueError):
        capital.verify(binding(), p.model_copy(update=dict(lines=tuple(l for l in p.lines if l.symbol != "CCC"))))


def formation():
    first = wire.PLAN.model_copy(update=dict(capital=wire.PLAN.cash, commitments=D(0)))
    evidence = wire.EVIDENCE.model_copy(update=dict(approved_cap=first.capital, plan_hash=guard.fingerprint(first)))
    b = wire.BINDING.model_copy(update=dict(compound=True, capital=first.cash))
    return b, first, evidence


def checkpoint_source(market, anchor, stores, *, bill=UUID(int=103)):
    """Use the independent synthetic stores read back by checkpoint.publish."""
    return reentry.Source(market, anchor, number=NUMBER, bill=guard.Asset(asset=bill, symbol=guard.BILL), **stores)


@pytest.mark.parametrize("phase", ["marker", "validation", "encoding", "proof"])
def test_operator_stop_before_submission(disposable_database, monkeypatch, phase):
    b, plan, evidence = formation()
    peer = wire.Fixture()
    calls = []
    with (psycopg.connect(disposable_database, autocommit=True) as db,
          psycopg.connect(disposable_database, autocommit=True) as operator):
        ex.initialize(db, b)
        first, sibling = dispatch.begin(db, b, plan, evidence, wire.NOW)
        operator.execute("SET lock_timeout = '250ms'")

        def interrupt(where):
            if phase == where:
                try:
                    ex.halt(operator, b)
                except psycopg.errors.LockNotAvailable:
                    pytest.fail("Operator stop blocked during " + where)
                assert ex.halted(operator, b) == "manual"

        def clock():
            where = ("marker", "validation", "proof")[len(calls)]
            calls.append(where)
            interrupt(where)
            return wire.NOW

        encode = wire.broker.payload

        def payload(command):
            body = encode(command)
            interrupt("encoding")
            return body

        monkeypatch.setattr(wire.broker, "payload", payload)
        assert dispatch.step(db, b, plan, peer.adapter, lambda: evidence, clock) == "held"
        assert ex.halted(db, b) == "manual" and peer.calls == ["GET"]
        assert ex.status(db, b, first) == ("ready" if phase == "marker" else "unknown")
        assert ex.status(db, b, sibling) == "ready"
        assert dispatch.step(db, b, plan, peer.adapter, lambda: pytest.fail("no fresh order"),
                             lambda: wire.NOW) == ("held" if phase == "marker" else "unknown")
        assert peer.calls == (["GET"] if phase == "marker" else ["GET", "GET"])
        assert ex.halted(db, b) == "manual"


def test_binding_cannot_change_during_compound_handoff(disposable_database):
    b, plan, evidence = formation()
    peer = wire.Fixture()
    with (psycopg.connect(disposable_database, autocommit=True) as db,
          psycopg.connect(disposable_database, autocommit=True) as other):
        ex.initialize(db, b)
        dispatch.begin(db, b, plan, evidence, wire.NOW)
        other.execute("SET lock_timeout = '150ms'")

        def wire_call(method, path, body):
            if method == "POST":
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    other.execute("UPDATE roth_execution.gate SET binding=binding || '{\"capital\": 1}'::jsonb")
                ex.halt(other, b)
            return peer(method, path, body)

        adapter = wire.broker.synthetic(b.account, wire_call)
        assert dispatch.step(db, b, plan, adapter, lambda: evidence, lambda: wire.NOW) == "filled"
        assert ex.halted(db, b) == "manual"


def test_missing_key_blocks_new_attempt_but_preserves_lookup(disposable_database):
    b, plan, evidence = formation()
    peer = wire.Fixture(status="accepted")
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, b)
        first, sibling = dispatch.begin(db, b, plan, evidence, wire.NOW)
        assert dispatch.step(db, b, plan, peer.adapter, lambda: evidence, lambda: wire.NOW) == "pending"
        db.execute("DROP INDEX roth_execution.gate_binding_key")
        peer.first.update(status="filled", filled_qty="54.99", filled_avg_price="100", filled_at=wire.NOW.isoformat())
        assert dispatch.step(db, b, plan, peer.adapter, lambda: pytest.fail("lookup only"),
                             lambda: wire.NOW) == "filled"
        with pytest.raises(ValueError):
            dispatch.step(db, b, plan, peer.adapter, lambda: pytest.fail("missing protection"), lambda: wire.NOW)
        assert peer.calls == ["GET", "POST", "GET"]
        assert ex.halted(db, b) == "stage_integrity"
        assert ex.status(db, b, first) == "filled" and ex.status(db, b, sibling) == "ready"
        assert ex.capture(db, b)


@pytest.mark.parametrize("replacement", [
    "CREATE INDEX gate_binding_key ON roth_execution.gate (binding)",
    "CREATE UNIQUE INDEX gate_binding_key ON roth_execution.gate (binding) WHERE halt IS NULL",
    "CREATE UNIQUE INDEX gate_binding_key ON roth_execution.gate (singleton)",
])
def test_binding_protection_rechecked_after_marker(disposable_database, monkeypatch, replacement):
    b, plan, evidence = formation()
    peer = wire.Fixture()
    locked = ex._locked
    with psycopg.connect(disposable_database, autocommit=True) as db:
        ex.initialize(db, b)
        first, sibling = dispatch.begin(db, b, plan, evidence, wire.NOW)

        @contextmanager
        def between_commits(*args, **kwargs):
            with locked(*args, **kwargs) as ledger:
                yield ledger
            if kwargs.get("probe"):
                assert ex._delivery(db, first).attempted
                db.execute("DROP INDEX roth_execution.gate_binding_key")
                db.execute(replacement)

        with monkeypatch.context() as patch:
            patch.setattr(ex, "_locked", between_commits)
            with pytest.raises(ValueError):
                dispatch.step(db, b, plan, peer.adapter, lambda: evidence, lambda: wire.NOW)
        assert peer.calls == ["GET"] and ex.halted(db, b) == "stage_integrity"
        assert ex.status(db, b, first) == "unknown" and ex.status(db, b, sibling) == "ready"
        assert dispatch.step(db, b, plan, peer.adapter, lambda: pytest.fail("lookup only"),
                             lambda: wire.NOW) == "unknown"
        assert peer.calls == ["GET", "GET"] and ex.halted(db, b) == "stage_integrity"


def test_initial_cap_and_reservations_are_pinned_independently():
    b, p, evidence = formation()
    ex._bound(b, p)
    for change in (dict(capital=p.cash - 1), dict(commitments=D(1)), dict(settled=p.cash - 1),
                   dict(power=p.cash - 1), dict(reuse_posted=False),
                   dict(lines=(p.lines[0].model_copy(update=dict(start=D(1))), p.lines[1]))):
        with pytest.raises(ValueError):
            ex._bound(b, p.model_copy(update=change))
    assert guard.evaluate(p, evidence, wire.NOW).stage == "buy"
    altered = evidence.model_copy(update=dict(commitments=D(".01")))
    assert guard.evaluate(p, altered, wire.NOW).stage == "hold"


def following(first, evidence, cash):
    day = closing_calendar(first.opening).next_session(first.opening).date()
    stamp = wire.NOW + (day - wire.NOW.date())
    lines = tuple(line.model_copy(update=dict(start=wire.POSITIONS[line.asset, line.symbol], buy=D(0),
                                              raw_close=D(105))) for line in first.lines)
    funds = dict(cash=cash, power=cash, settled=cash)
    # Repriced 99.98 shares plus actual cash. No reinvestment at an unchanged target.
    plan = first.model_copy(update=dict(close=first.opening, opening=day, capital=D("10497.90") + cash,
                                        lines=lines, **funds))
    holdings = tuple(h.model_copy(update=dict(position=wire.POSITIONS[h.asset, h.symbol], observed=stamp))
                     for h in evidence.inventory)
    seen = evidence.model_copy(update=dict(plan_hash=guard.fingerprint(plan), observed=stamp,
                                           inventory=holdings, approved_cap=plan.capital, **funds))
    return plan, seen, stamp


def test_compound_rejects_unlinked_income_and_restores_unchanged_cash(disposable_databases):
    b, first, evidence = formation()
    peer = wire.Fixture()
    with psycopg.connect(disposable_databases(), autocommit=True) as db:
        ex.initialize(db, b)
        with pytest.raises(ValueError):
            ex.run(db, b, first, evidence, wire.NOW, peer.adapter)
        commands = dispatch.begin(db, b, first, evidence, wire.NOW)
        assert len(commands) == 2
        with pytest.raises(ValueError):
            ex.recover(db, b, commands[0], peer.adapter)
        with pytest.raises(ValueError):
            ex.retire_unsent(db, b, first, cash=first.cash, holdings={}, open_orders=())
        for index, outcome in enumerate(("filled", "filled", "confirmed")):
            if index == 2:
                with pytest.raises(ValueError):
                    ex.reconcile(db, b, commands[0], b"{}")
                with pytest.raises(ValueError):
                    ex.cancel(db, b, commands[0], peer.adapter)
                with pytest.raises(ValueError):
                    ex.confirm(db, b, first, cash=D("2.10"), holdings=wire.POSITIONS)
            def read():
                return snapshot(index, plan_hash=evidence.plan_hash, approved_cap=b.capital)
            assert dispatch.step(db, b, first, peer.adapter, read, lambda: wire.NOW) == outcome
        before = ex.capture(db, b)
        # A confirmed cash balance cannot vouch for a corrupted order timeline.
        key = commands[0].request
        saved, = db.execute("SELECT seen::text FROM roth_execution.delivery WHERE request=%s", (key,)).fetchone()
        db.execute("""UPDATE roth_execution.delivery
                      SET seen = seen || '{"created_at":["2027-01-08T14:35:00Z",0]}'::jsonb
                      WHERE request=%s""", (key,))
        try:
            with pytest.raises(ValueError):
                ex.previous(db, b)
        finally:
            db.execute("UPDATE roth_execution.delivery SET seen=%s::jsonb WHERE request=%s", (saved, key))
        assert ex.capture(db, b) == before
        stores = dict(objects=Objects(), pins=Pins())
        with psycopg.connect(disposable_databases(), autocommit=True) as cold:
            ex.initialize(cold, b)
            anchor = checkpoint.publish(db, cold, b, MARKET, expected=None, **stores)
            assert ex.capture(cold, b) == before
        source = checkpoint_source(MARKET, anchor, stores)
        for cash in (D("1.10"), D("3.10")):
            p, e, stamp = following(first, evidence, cash)
            capital.verify(b, p)
            with pytest.raises(ValueError):
                dispatch.begin_next(db, b, p, lambda: e, lambda: stamp, checkpoint_source=source)
            assert ex.capture(db, b) == before
        p, e, stamp = following(first, evidence, D("3.10"))
        paid = journal.Activity(identity=UUID(int=999), effective=stamp, kind="dividend", amount=D(1))
        review = journal.Recovery(previous=guard.fingerprint(first), current=guard.fingerprint(p),
                                  proof="f" * 64, cash=p.cash, settled=p.settled, activities=(paid,))
        count = len(peer.calls)
        with pytest.raises(ValueError):
            dispatch.begin(db, b, p, e, stamp, recovery=review)
        with pytest.raises(TypeError, match="recovery"):
            dispatch.begin_next(db, b, p, lambda: e, lambda: stamp, checkpoint_source=source, recovery=review)
        assert ex.capture(db, b) == before
        assert not db.execute("SELECT 1 FROM roth_execution.recoveries").fetchone()
        p, e, stamp = following(first, evidence, D("2.10"))
        assert dispatch.begin_next(db, b, p, lambda: e, lambda: stamp, checkpoint_source=source) == ()
        assert dispatch.step(db, b, p, peer.adapter, lambda: e, lambda: stamp) == "confirmed"
        assert len(peer.calls) == count
        assert ex.previous(db, b).capital == D("10500.00")
        archive = ex.capture(db, b)
        # An obsolete adjustment on an earlier stage, even with a new outer digest.
        altered = json.loads(archive)
        altered["history"]["history"][0]["recovery"] = review.model_dump(mode="json")
        invalid = canonical_json(altered)
        with pytest.raises(ValueError):
            execution_recovery.inspect(invalid, sha256(invalid).hexdigest())
        # The latest opening is clean. An older, structurally valid adjustment still blocks it.
        old = altered["history"]["history"][0]
        assert journal.Stage.model_validate_json(canonical_json(old)).recovery == review
        db.execute("""UPDATE roth_execution.history SET event=%s::jsonb
                      WHERE sequence=(SELECT min(sequence) FROM roth_execution.history)""", (json.dumps(old),))
        with pytest.raises(ValueError):
            ex.previous(db, b)
    with psycopg.connect(disposable_databases(), autocommit=True) as fresh:
        ex.initialize(fresh, b)
        with pytest.raises(ValueError):
            ex.restore(fresh, b, invalid, sha256(invalid).hexdigest())
        assert not fresh.execute("SELECT 1 FROM roth_execution.history").fetchone()
        assert ex.restore(fresh, b, archive, sha256(archive).hexdigest())["held"]
        assert ex.capture(fresh, b) == archive


def test_reject_preexisting_compound_adjustment_before_io_but_allow_stops(disposable_databases):
    b, p, e = formation()
    peer = wire.Fixture()
    with psycopg.connect(disposable_databases(), autocommit=True) as db:
        ex.initialize(db, b)
        assert dispatch.begin(db, b, p, e, wire.NOW)
        # Only the side table survived, while all request identities are still valid.
        db.execute("""INSERT INTO roth_execution.recoveries VALUES (%s,%s,%s,'{}')""",
                   ("f"*64, b.account, p.opening))
        with pytest.raises(ValueError):
            ex.capture(db, b)
        with pytest.raises(ValueError):
            dispatch.step(db, b, p, peer.adapter, lambda: pytest.fail("reader"), lambda: wire.NOW)
        assert not peer.calls and ex.halted(db, b) == "stage_integrity"
        ex.halt(db, b)
        assert ex.halted(db, b) == "stage_integrity"
        assert db.execute("SELECT count(*) FROM roth_execution.history").fetchone() == (1,)
