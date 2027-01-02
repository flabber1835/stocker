"""A missing recovery record vetoes new simulated orders, never an attempted lookup."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from aegis_ira import checkpoint, dispatch, execution as ex, execution_recovery, guard_recovery, order_wire, vault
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


def test_stage_projection_is_single_use_and_cannot_change_the_next_capture(sibling, monkeypatch):
    r = sibling
    anchor = r.source.expected
    original, raw = vault._open(r.binding, anchor, r.source.objects.get(anchor.digest))
    event = original.history.history[-1]
    remaining = ex.lookup(r.db, r.binding, r.plan)[1:]
    initial = ex.capture(r.db, r.binding)
    assert initial != raw and remaining[0] == r.command
    projections = []
    state = guard_recovery._state

    def count(ledger, account, *, before_fills=()):
        projections.append(before_fills)
        return state(ledger, account, before_fills=before_fills)

    monkeypatch.setattr(guard_recovery, "_state", count)
    with ex._locked(r.db, r.binding, readonly=True) as ledger:
        checkpoint._stage_prefix(ledger, r.binding, event, remaining, original, raw)
    assert projections == [event.requests[:1]]
    assert ex.capture(r.db, r.binding) == initial
    assert projections == [event.requests[:1], ()]

    # A later transaction must see a change even to a numerically equal row.
    assert r.db.execute("UPDATE roth_execution.intents SET gross=gross*1.0 WHERE outcome='filled'").rowcount == 1
    with ex._locked(r.db, r.binding, readonly=True) as ledger:
        with pytest.raises(ValueError):
            checkpoint._stage_prefix(ledger, r.binding, event, remaining, original, raw)
    assert projections == [event.requests[:1], (), event.requests[:1]]


@pytest.mark.parametrize("module", [guard_recovery, execution_recovery])
def test_partial_stage_still_enforces_both_archive_limits(sibling, monkeypatch, module):
    r = sibling
    anchor = r.source.expected
    original, raw = vault._open(r.binding, anchor, r.source.objects.get(anchor.digest))
    remaining = ex.lookup(r.db, r.binding, r.plan)[1:]
    with ex._locked(r.db, r.binding, readonly=True) as ledger:
        image, data = execution_recovery._build(ledger, r.binding)
        inner = guard_recovery._capture(ledger, r.binding.account)
        assert image.history == guard_recovery._Image.model_validate_json(inner)
        # PostgreSQL's event text includes whitespace absent from canonical JSON.
        size, = ledger.execute("SELECT sum(length(event::text)) FROM roth_execution.history").fetchone()
        limit = max(size, len(inner)) if module is guard_recovery else len(data)
        event = original.history.history[-1]
        monkeypatch.setattr(module, "_LIMIT", limit)
        checkpoint._stage_prefix(ledger, r.binding, event, remaining, original, raw)
        monkeypatch.setattr(module, "_LIMIT", limit - 1)
        with pytest.raises(ValueError):
            checkpoint._stage_prefix(ledger, r.binding, event, remaining, original, raw)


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


@pytest.mark.parametrize(("read_ms", "checkpoint_ns", "wall_ms", "encode_ns", "outcome"), [
    pytest.param(0, 650_000_000, 0, 0, "ready", id="stalled-wall"),
    pytest.param(1400, 650_000_000, 650, 0, "ready", id="advancing-wall"),
    pytest.param(1400, -1, 0, 0, "ready", id="monotonic-reversal"),
    pytest.param(0, 350_000_000, 0, 300_000_000, "unknown", id="split-across-commit"),
    pytest.param(1400, 400_000_000, 400, 0, "pending", id="wall-catches-up"),
    pytest.param(1400, 400_000_000, 0, 0, "pending", id="journal-keeps-wall-time"),
    pytest.param(0, 600_000_000, 0, 0, "pending", id="exact-age-limit"),
    pytest.param(0, 600_000_001, 0, 0, "ready", id="past-age-limit"),
    pytest.param(0, 0, 0, 600_000_001, "unknown", id="past-age-at-encoding"),
])
def test_paired_budget_spans_checkpoint_and_encoding(sibling, monkeypatch, read_ms, checkpoint_ns, wall_ms,
                                                    encode_ns, outcome):
    r = sibling
    fetch, get, encode = r.fetch, r.source.objects.get, order_wire._request
    elapsed = 0
    steps = []

    def delayed(digest):
        nonlocal elapsed
        # Charge only the first archive check after the paired read.
        r.source.objects.get = get
        elapsed += checkpoint_ns
        r.now += timedelta(milliseconds=wall_ms)
        steps.append("checkpoint")
        return get(digest)

    def read():
        nonlocal elapsed
        pair, evidence = fetch()
        # Separate the two-second freshness constraint from the reservation.
        window = replace(pair.window, end=pair.window.start + timedelta(seconds=3))
        # The simulated read advances either UTC alone or both clocks by 1.4 s.
        elapsed += read_ms * 1_000_000
        r.source.objects.get = delayed
        return replace(pair, window=window), evidence

    def request(intent, method):
        nonlocal elapsed
        raw = encode(intent, method)
        if method == "POST":
            elapsed += encode_ns
            steps.append("encoding")
        return raw

    r.fetch = read
    monkeypatch.setattr(order_wire, "_request", request)
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
    before = len(r.calls)
    result = r.step(r.cutoff)
    assert steps == (["checkpoint"] if outcome == "ready" else ["checkpoint", "encoding"])
    if outcome == "pending":
        assert result == "pending" and r.calls[before:] == ["GET", "POST"]
        assert ex.halted(r.db, r.binding) is None
        assert ex._delivery(r.db, r.command).attempted_at == r.now
    else:
        assert result == "held" and r.calls[before:] == ["GET"]
        assert ex.halted(r.db, r.binding) == "stage_evidence"
        assert ex.status(r.db, r.binding, r.command) == outcome
        if outcome == "unknown":
            assert dispatch.lookup_pending(r.db, r.binding, r.peer, lambda: r.now) == "unknown"
            assert r.calls[before:] == ["GET", "GET"]


@pytest.mark.parametrize("when", ["marker", "encoding"])
def test_earlier_caller_deadline_is_exclusive_while_pair_still_fresh(sibling, monkeypatch, when):
    r = sibling
    elapsed = [0]
    fetch, get, encode = r.fetch, r.source.objects.get, order_wire._request

    def delayed(digest):
        if when == "marker":
            elapsed[0] = 350_000_000
        return get(digest)

    def read():
        result = fetch()
        r.source.objects.get = delayed
        return result

    def request(intent, method):
        raw = encode(intent, method)
        if method == "POST" and when == "encoding":
            elapsed[0] = 350_000_000
        return raw

    r.fetch = read
    monkeypatch.setattr(order_wire, "_request", request)
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed[0])
    before = len(r.calls)
    assert r.step(r.now + timedelta(milliseconds=350)) == "held"
    assert elapsed == [350_000_000] and r.calls[before:] == ["GET"]
    assert ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == ("ready" if when == "marker" else "unknown")


def test_later_utc_sample_tightens_the_budget_after_commit(sibling, monkeypatch):
    r = sibling
    start = r.pair().window.start
    later = r.now + timedelta(milliseconds=450)
    ticks = iter((start, r.now))
    encode = order_wire._request
    elapsed = 0

    def request(intent, method):
        nonlocal elapsed
        raw = encode(intent, method)
        if method == "POST":
            elapsed += 200_000_000
        return raw

    # UTC advanced to 1.85 s at the marker. Then it stalled during encoding.
    # Neither the first monotonic reading nor the 1.4 s receipt alone catches this.
    monkeypatch.setattr(order_wire, "_request", request)
    monkeypatch.setattr(dispatch, "monotonic_ns", lambda: elapsed)
    before = len(r.calls)
    result = dispatch.step(r.db, r.binding, r.plan, r.peer, r.reader, lambda: next(ticks, later),
                           stage_source=r.source)
    assert elapsed == 200_000_000 and result == "held"
    assert r.calls[before:] == ["GET"] and ex.halted(r.db, r.binding) == "stage_evidence"
    assert ex.status(r.db, r.binding, r.command) == "unknown"
    assert ex._delivery(r.db, r.command).attempted_at == later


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
