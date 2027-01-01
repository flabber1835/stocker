"""Independent in-memory stores. All journal operations use disposable PostgreSQL."""
from contextlib import ExitStack
from decimal import Decimal

import psycopg
import pytest

from aegis_ira import checkpoint, execution as ex, vault
from test_ira_execution import BINDING, EVIDENCE, NOW, PLAN, POSITIONS, Fixture


MARKET = vault.Market(close=PLAN.close, lineage=PLAN.lineage, shared_sha256="c" * 64)


class Objects:
    def __init__(self):
        self.data = {}

    def put_if_absent(self, digest, data):
        self.data.setdefault(digest, data)

    def get(self, digest):
        return self.data[digest]


class Pins:
    def __init__(self):
        self.anchor = None
        self.calls = 0
        self.before = self.after = lambda: None

    def latest(self):
        return self.anchor

    def compare_and_swap(self, expected, new):
        self.calls += 1
        self.before()
        if self.anchor != expected:
            return False
        self.anchor = new
        self.after()
        return True


@pytest.fixture
def drill(disposable_databases):
    with ExitStack() as stack:
        def empty():
            db = stack.enter_context(psycopg.connect(disposable_databases(), autocommit=True))
            ex.initialize(db, BINDING)
            return db

        source = empty()
        ex.run(source, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
        yield source, empty, dict(objects=Objects(), pins=Pins())


def publish(source, target, stores, prior=None):
    return checkpoint.publish(source, target, BINDING, MARKET, expected=prior, **stores)


def confirmed(source):
    assert ex.confirm(source, BINDING, PLAN, cash=Decimal("2.10"), holdings=POSITIONS)


def test_cold_replay_precedes_pin_and_preserves_earlier_objects_and_stop(drill):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]
    target = empty()

    def check_fenced():
        assert ex.capture(target, BINDING) == ex.capture(source, BINDING)
        with pytest.raises(ValueError):
            ex.halt(target, BINDING)

    pins.before = check_fenced
    first = publish(source, target, stores)
    original = objects.get(first.digest)
    assert first == pins.latest() and first.tip.sequence == 1
    assert publish(source, empty(), stores, first) == first and pins.calls == 1
    confirmed(source)
    ex.halt(source, BINDING, "manual")
    target = empty()
    last = publish(source, target, stores, first)
    assert last.tip.prior == first.digest and last.tip.sequence == 2 and pins.calls == 2
    assert objects.get(first.digest) == original and len(objects.data) == 2
    restored = empty()
    result = checkpoint.recover(restored, BINDING, MARKET, expected=last, **stores)
    assert result == {"restored": True, "held": True, "trading": False}
    assert ex.previous(restored, BINDING) == PLAN and ex.halted(restored, BINDING) == "manual"
    with pytest.raises(ValueError):
        publish(restored, empty(), stores, last)
    with pytest.raises(ValueError):
        publish(source, empty(), stores, first)
    assert ex.halted(source, BINDING) == "manual" and pins.latest() == last


def test_old_or_corrupt_images_and_wrong_market_never_recover(drill):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]
    first = publish(source, empty(), stores)
    confirmed(source)
    last = publish(source, empty(), stores, first)
    target = empty()

    def refuse(anchor, market=MARKET):
        with pytest.raises(ValueError):
            checkpoint.recover(target, BINDING, market, expected=anchor, **stores)
        assert not target.execute("SELECT 1 FROM roth_execution.fence").fetchone()

    refuse(first)  # Internally consistent older object with an obsolete external pin.
    refuse(last, MARKET.model_copy(update={"shared_sha256": "d" * 64}))
    pins.anchor = first
    refuse(last)  # Pin rollback is detectable even when the old object is valid.
    pins.anchor = last
    for substitution in (objects.get(last.digest)[:-1], objects.get(first.digest)):
        objects.data[last.digest] = substitution
        refuse(last)


def test_replay_rejects_partial_storage_and_latches_hold(drill):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]
    anchor, data = vault.seal(source, BINDING, MARKET)
    objects.data[anchor.digest] = data[:-1]
    with pytest.raises(ValueError):
        publish(source, empty(), stores)
    assert pins.latest() is None and not pins.calls
    assert objects.get(anchor.digest) == data[:-1] and ex.halted(source, BINDING) == "checkpoint"


def test_older_source_cannot_erase_a_confirmed_inventory(drill):
    source, empty, stores = drill
    confirmed(source)
    last = publish(source, empty(), stores)
    stale = empty()
    ex.run(stale, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
    with pytest.raises(ValueError):
        publish(stale, empty(), stores, last)
    assert stores["pins"].latest() == last and ex.halted(stale, BINDING) == "checkpoint"


def test_compare_and_swap_loser_keeps_winning_publication(drill):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]
    first = publish(source, empty(), stores)
    other = empty()
    ex.run(other, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
    ex.halt(other, BINDING, "independent")
    winner, data = vault.seal(other, BINDING, MARKET, previous=(first, objects.get(first.digest)))
    confirmed(source)

    def competing_publication():
        objects.put_if_absent(winner.digest, data)
        pins.anchor = winner

    pins.before = competing_publication
    with pytest.raises(ValueError):
        publish(source, empty(), stores, first)
    assert pins.latest() == winner and len(objects.data) == 3 and pins.calls == 2
    assert ex.halted(source, BINDING) == "checkpoint"


def test_publication_serializes_writers_but_a_manual_stop_is_independent(disposable_database, disposable_databases):
    with (psycopg.connect(disposable_database, autocommit=True) as source,
          psycopg.connect(disposable_database, autocommit=True) as other,
          psycopg.connect(disposable_databases(), autocommit=True) as target):
        ex.initialize(source, BINDING)
        ex.initialize(target, BINDING)
        ex.run(source, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
        pins = Pins()
        with ex._writer(other, BINDING) as acquired:
            assert acquired
            with pytest.raises(ValueError):
                checkpoint.publish(source, target, BINDING, MARKET, expected=None, objects=Objects(), pins=pins)
        assert ex.halted(source, BINDING) is None

        class Interrupt(Objects):
            def put_if_absent(self, digest, data):
                super().put_if_absent(digest, data)
                with ex._writer(other, BINDING) as competing:
                    assert competing is False
                ex.halt(other, BINDING, "manual")

        with pytest.raises(ValueError):
            checkpoint.publish(source, target, BINDING, MARKET, expected=None, objects=Interrupt(), pins=pins)
        assert pins.calls == 0 and ex.halted(source, BINDING) == "manual"
        with ex._writer(other, BINDING) as released:
            assert released


@pytest.mark.parametrize("failure", ["lost_ack", "source", "pin", "object"])
def test_unconfirmed_publication_never_rewinds_or_clears_hold(drill, failure):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]

    def race():
        if failure == "lost_ack":
            raise TimeoutError
        if failure == "source":
            ex.halt(source, BINDING, "manual")
        if failure == "pin":
            pins.anchor = None
        if failure == "object":
            objects.data[pins.anchor.digest] = b"truncated"

    pins.after = race
    with pytest.raises(TimeoutError if failure == "lost_ack" else ValueError):
        publish(source, empty(), stores)
    assert pins.calls == 1 and len(objects.data) == 1
    assert (pins.latest() is None) == (failure == "pin")
    assert ex.halted(source, BINDING) == ("manual" if failure == "source" else "checkpoint")


@pytest.mark.parametrize("operation", ["before_swap", "publish", "recover"])
@pytest.mark.parametrize("damage", ["fence", "journal"])
def test_final_pin_read_cannot_hide_damaged_cold_target(drill, operation, damage):
    source, empty, stores = drill
    pins, objects = stores["pins"], stores["objects"]
    anchor, data = vault.seal(source, BINDING, MARKET)
    if operation == "recover":
        assert publish(source, empty(), stores) == anchor
    target = empty()
    damaged = False

    def latest():
        nonlocal damaged
        # Interrupt the last pin read before the swap, or the one after publication or restore.
        if not damaged and (operation == "before_swap" or pins.anchor == anchor) and target.execute(
            "SELECT 1 FROM roth_execution.fence WHERE account=%s AND digest=%s",
            (BINDING.account, anchor.tip.journal),
        ).fetchone():
            if damage == "fence":
                assert target.execute("DELETE FROM roth_execution.fence").rowcount == 1
            else:
                assert target.execute("UPDATE roth_execution.gate SET halt='manual' WHERE halt IS NULL").rowcount == 1
            damaged = True
        return pins.anchor

    pins.latest = latest
    with pytest.raises(ValueError):
        if operation != "recover":
            publish(source, target, stores)
        else:
            checkpoint.recover(target, BINDING, MARKET, expected=anchor, **stores)
    assert damaged
    assert (pins.calls, pins.anchor) == ((0, None) if operation == "before_swap" else (1, anchor))
    assert objects.get(anchor.digest) == data
    assert ex.halted(source, BINDING) == (None if operation == "recover" else "checkpoint")


def test_refuse_source_alias_dirty_or_foreign_target_before_writing(drill):
    source, empty, stores = drill
    dirty = empty()
    ex.run(dirty, BINDING, PLAN, EVIDENCE, NOW, Fixture().adapter)
    for target in (source, dirty):
        with pytest.raises(ValueError):
            publish(source, target, stores)
    with pytest.raises(ValueError):
        checkpoint.publish(source, empty(), BINDING.model_copy(update=dict(mandate="f" * 64)), MARKET,
                           expected=None, **stores)
    with pytest.raises(ValueError):
        checkpoint.publish(source, empty(), BINDING, MARKET, expected=None,
                           objects=stores["pins"], pins=stores["pins"])
    assert not stores["pins"].calls and not stores["objects"].data
