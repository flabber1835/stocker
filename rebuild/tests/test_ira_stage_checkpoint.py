"""A missing recovery record vetoes new simulated orders, never an attempted lookup."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from aegis_ira import dispatch, execution as ex, order_wire
from test_ira_paired_dispatch import paired, READ_COST
from test_ira_paired_faults import sibling
from test_ira_roundtrip import READ


def _ready(r, command):
    r.command = command
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 4, READ) + READ


@pytest.mark.parametrize("fault", ["absent", "pin", "bytes", "market", "number", "bill", "store"])
def test_first_order_needs_the_independent_stage_before_any_read(paired, fault):
    r = paired
    r.load(0)
    _ready(r, r.claim()[0])
    source = r.source
    if fault == "absent":
        r.source = None
    elif fault == "pin":
        source.pins.anchor = None
    elif fault == "bytes":
        source.objects.data[source.expected.digest] += b"x"
    elif fault == "market":
        r.source = replace(source, market=source.market.model_copy(update={"shared_sha256": "e"*64}))
    elif fault == "number":
        r.source = replace(source, number=source.number + "X")
    elif fault == "bill":
        r.source = replace(source, bill=source.bill.model_copy(update={"symbol": "BAD"}))
    else:
        def unavailable():
            raise OSError("storage offline")

        source.pins.latest = unavailable
    assert r.step(r.cutoff) == "held"
    assert ex.halted(r.db, r.binding) == "checkpoint"
    assert ex.status(r.db, r.binding, r.command) == "ready"
    assert r.sweeps == 0 and r.calls == []
    assert r.step(r.cutoff) == "held" and r.calls == []


@pytest.mark.parametrize("when", ["lookup", "fetch", "encode", "clock", "object", "operator", "row", "marker"])
def test_archive_loss_across_delivery_boundaries(sibling, when, monkeypatch, disposable_database):
    r = sibling
    source = r.source
    touched = []

    def lose():
        touched.append(when)
        source.pins.anchor = None

    original_request = order_wire._request
    original_fetch = r.fetch
    original_get = source.objects.get

    def get(digest):
        data = original_get(digest)
        if when == "object":
            lose()
        elif when == "operator":
            with psycopg.connect(disposable_database, autocommit=True) as other:
                other.execute("SET lock_timeout = '500ms'")
                ex.halt(other, r.binding)
            touched.append(when)
        elif when == "marker":
            assert r.db.execute("""
                UPDATE roth_execution.delivery SET client=client WHERE request=%s
            """, (r.command.request,)).rowcount == 1
            touched.append(when)
        else:
            assert when == "row"
            assert r.db.execute("UPDATE roth_execution.openings SET body=body").rowcount == 1
            touched.append(when)
        return data

    def request(intent, method):
        raw = original_request(intent, method)
        if method == "GET" and when == "lookup":
            lose()
        if method == "POST":
            if when == "encode":
                source.objects.data.pop(source.expected.digest)
                touched.append(when)
            elif when in ("object", "operator", "row", "marker"):
                source.objects.get = get
        return raw

    def fetch():
        result = original_fetch()
        if when == "fetch":
            lose()
        return result

    monkeypatch.setattr(order_wire, "_request", request)
    r.fetch = fetch
    before = len(r.calls)
    if when == "clock":
        def ticks():
            yield r.pair().window.start
            yield from (r.now,) * 3
            lose()
            yield r.now

        result = dispatch.step(r.db, r.binding, r.plan, r.peer, r.reader, ticks().__next__, stage_source=source)
    else:
        result = r.step(r.cutoff)
    assert result == "held" and touched == [when]
    assert ex.halted(r.db, r.binding) == ("manual" if when == "operator" else "checkpoint")
    assert r.calls[before:] == ["GET"] and r.calls.count("POST") == 1
    if when in ("lookup", "fetch"):
        assert ex.status(r.db, r.binding, r.command) == "ready"
    else:
        assert ex.status(r.db, r.binding, r.command) == "unknown"
        r.source = None
        assert r.step(r.cutoff) == "unknown"
        assert dispatch.lookup_pending(r.db, r.binding, r.peer, lambda: r.now) == "unknown"
        assert r.calls[before:] == ["GET"] * 3


def test_cannot_reseal_after_a_fill_to_replace_the_untouched_stage(sibling):
    r = sibling
    original = r.source.expected
    with r.publish():
        assert r.source.expected.tip.prior == original.digest
    before = r.calls.copy()
    assert r.step(r.cutoff) == "held" and r.calls == before
    assert ex.halted(r.db, r.binding) == "checkpoint"


@pytest.mark.parametrize("fault", ["old-stage", "price-precision"])
def test_equal_values_do_not_excuse_changed_canonical_bytes(paired, fault):
    r = paired
    targets = ("0", "1")
    r.load(0, targets)
    bill, = r.stage("buy", 1)
    r.load(1, targets)
    r.stage("sell", 1)
    first, second, *_ = r.claim()
    r.post(first, r.fill(first), None)
    _ready(r, second)
    if fault == "old-stage":
        seq, raw = r.db.execute("""
            SELECT sequence, event#>>'{evidence,observed}' FROM roth_execution.history
            ORDER BY sequence LIMIT 1
        """).fetchone()
        other = datetime.fromisoformat(raw).astimezone(timezone(timedelta(hours=1))).isoformat()
        assert other != raw
        assert r.db.execute("""
            UPDATE roth_execution.history SET event=jsonb_set(event,'{evidence,observed}',to_jsonb(%s::text))
            WHERE sequence=%s
        """, (other, seq)).rowcount == 1
    else:
        seen = ex._delivery(r.db, bill).seen
        assert seen.price == 100
        other = "100.0000" if str(seen.price) != "100.0000" else "100.0"
        assert r.db.execute("""
            UPDATE roth_execution.delivery SET seen=jsonb_set(seen,'{price}',to_jsonb(%s::text))
            WHERE request=%s
        """, (other, bill.request)).rowcount == 1
        assert ex._delivery(r.db, bill).seen == seen
    before = r.calls.copy()
    assert r.step(r.cutoff) == "held" and r.calls == before
    assert ex.halted(r.db, r.binding) == "checkpoint"
    assert ex.status(r.db, r.binding, second) == "ready"


@pytest.mark.parametrize("when", ["sale", "purchase", "permission"])
def test_each_rotation_leg_needs_its_own_claim(paired, when):
    r = paired
    targets = ("0", "1")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    if when == "purchase":
        r.stage("sell", 1)
    prior = r.source
    _ready(r, r.claim()[0])
    assert r.source.expected.tip.prior == prior.expected.digest
    before = len(r.calls)
    if when == "permission":
        permit = r.permit
        seen = []

        def permitted():
            seen.append(True)
            r.source.pins.anchor = None
            return permit()

        r.permit = permitted
    else:
        # Even a consistent pair of stale records must not authorize this leg.
        r.source = prior
        prior.pins.anchor = prior.expected
    assert r.step(r.cutoff) == "held" and ex.halted(r.db, r.binding) == "checkpoint"
    assert ex.status(r.db, r.binding, r.command) == "ready"
    if when == "permission":
        assert seen == [True] and r.calls[before:] == ["GET"]
    else:
        assert r.calls[before:] == []


@pytest.mark.parametrize("column", ["quantity", "gross", "fee"])
def test_rewritten_fill_must_still_round_trip_in_the_database(sibling, column):
    r = sibling
    sql = {
        "quantity": "UPDATE roth_execution.intents SET quantity=quantity*1.0 WHERE outcome='filled'",
        "gross": "UPDATE roth_execution.intents SET gross=gross*1.0 WHERE outcome='filled'",
        "fee": "UPDATE roth_execution.intents SET fee=fee*1.0 WHERE outcome='filled'",
    }
    assert r.db.execute(sql[column]).rowcount == 1
    before = r.calls.copy()
    assert r.step(r.cutoff) == "held" and r.calls == before
    assert ex.halted(r.db, r.binding) == "checkpoint"


def test_lost_source_still_allows_observation_of_an_accepted_order(paired):
    r = paired
    r.load(0)
    _ready(r, r.claim()[0])
    assert r.step(r.cutoff) == "pending"
    r.source.pins.anchor = None
    r.now += READ
    assert r.step(r.cutoff) == "pending"
    assert dispatch.lookup_pending(r.db, r.binding, r.peer, lambda: r.now) == "pending"
    assert r.calls == ["GET", "POST", "GET", "GET"]


def test_final_storage_read_stays_inside_the_freshness_budget(sibling, monkeypatch):
    r = sibling
    elapsed = [0]
    get = r.source.objects.get
    encode = order_wire._request

    def delayed(digest):
        elapsed[0] += 650_000_000
        return get(digest)

    def request(intent, method):
        body = encode(intent, method)
        if method == "POST":
            r.source.objects.get = delayed
        return body

    monkeypatch.setattr(order_wire, "_request", request)
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed[0])
    before = len(r.calls)
    assert r.step(r.cutoff) == "held" and elapsed == [650_000_000]
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert r.calls[before:] == ["GET"]
