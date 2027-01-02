"""Compare fresh synthetic account reads with active and fenced daily-fee ledgers."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
from types import SimpleNamespace

from psycopg.types.json import Jsonb
import pytest

from aegis_ira import broker, execution as ex, inventory, vault
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_paired_dispatch import READ_COST, midday_transfers, paired
from test_ira_reentry import forbidden, run, state
from test_ira_reentry_reads import _body
from test_ira_roundtrip import PRICE, READ


@contextmanager
def _pin(r):
    """Publish even if the final confirmation is absent. Never clear the restore fence."""
    with r.publish() as cold:
        yield SimpleNamespace(db=r.db, cold=cold, source=r.source, plan=r.plan, binding=r.binding,
                              pair=r.pair(start=r.cutoff))


def _check_capture_reads(x, original, monkeypatch):
    """Exercise both rotations and their posted charges without building another three-day ledger."""
    counts = {x.binding.first: 20, x.plan.close: 21, x.plan.opening: 21}
    execute = ex._Ledger.execute
    openings, joins = [], []

    def read(ledger, sql, args=None):
        query = " ".join(sql.lower().split())
        if "from roth_execution.openings where account=" in query:
            openings.append(args)
        if "from roth_execution.delivery where request=" in query:
            pytest.fail("Capture fetched a single delivery")
        cursor = execute(ledger, sql, args)
        if "join roth_execution.delivery d using(request)" not in query:
            return cursor
        assert query.endswith("limit %s")
        joins.append(args)
        # Return the newest fill first so the fee replay has to reconstruct the command order.
        rows = sorted(cursor.fetchall(), key=lambda row: row[7], reverse=True)
        if fault and args[1] == x.plan.close:
            _damage_deliveries(rows, fault)
        return SimpleNamespace(fetchall=lambda: rows)

    with monkeypatch.context() as patch:
        patch.setattr(ex._Ledger, "execute", read)
        fault = None
        for db in (x.db, x.db, x.cold):
            openings.clear()
            joins.clear()
            assert ex.capture(db, x.binding) == original
            assert openings == [(x.binding.account, day) for day in counts]
            assert joins == [(x.binding.account, day, count + 1) for day, count in counts.items()]
        for fault in ("drop", "duplicate", "substitute", "client", "broker", "accrual", "timing"):
            with pytest.raises(ValueError):
                ex.capture(x.db, x.binding)


def _damage_deliveries(rows, fault):
    if fault == "drop":
        rows.pop()
    elif fault == "duplicate":
        rows.append(rows[0])
    else:
        row = list(rows[0])
        if fault == "substitute":
            row[0] = "f" * 64
        elif fault == "client":
            row[1] = rows[1][1]
        elif fault == "broker":
            row[5] = rows[1][5]
        elif fault == "accrual":
            seen = json.loads(row[6])
            seen["daily"]["cat"] = "0.02"
            row[6] = json.dumps(seen)
        else:
            assert fault == "timing"
            row[7] = row[8] + timedelta(microseconds=1)
        rows[0] = tuple(row)


def _check_reused_debit(x, history):
    # Two valid CAT amounts on different days must still have distinct identities.
    earlier, later = [event["statement"] for event in history if event.get("statement")]
    prior = next(row for row in earlier["debits"] if row["subtype"] == "CAT")
    current = next(row for row in later["debits"] if row["subtype"] == "CAT")
    assert prior["net"] == current["net"] and prior["key"] != current["key"]
    current["key"] = prior["key"]
    _check_false_statement(x, later, idle=False)


def _check_false_statement(x, later, *, idle):
    assert x.db.execute("""
        UPDATE roth_execution.history SET event=jsonb_set(event,'{statement}',%s)
        WHERE event->'plan'->>'opening'=%s AND event->'statement'->>'effective'=%s
    """, (Jsonb(later), x.plan.opening.isoformat(), x.plan.close.isoformat())).rowcount == 1
    assert x.db.execute("""
        UPDATE roth_execution.openings SET statement_hash=%s WHERE opening=%s
    """, (sha256(canonical_json(later)).hexdigest(), x.plan.opening)).rowcount == 1
    # The day's own pin still matches. Cross-day settlement must fail.
    assert (ex.lookup(x.db, x.binding, x.plan) == ()) == idle
    with pytest.raises(ValueError, match="Unverified simulated fee statement"):
        ex.capture(x.db, x.binding)


@pytest.mark.parametrize("code,alternate", [("REG", "SEC"), ("SEC", "REG")])
def test_regulatory_posting_survives_reentry_with_its_original_label(paired, code, alternate, monkeypatch):
    r = paired
    r.load(0)
    r.stage("buy", 20)
    r.load(1)
    r.stage("sell", 20)
    r.stage("buy", 1)
    r.load(2)
    cat, sec = r.statement.debits
    assert sec.subtype == "SEC" and sec.net == D("-2.58")
    debit = sec.model_copy(update={"key": "prior::fee-02", "subtype": code})
    r.statement = r.statement.model_copy(update={"debits": (cat, debit)})
    r.stage("sell", 1)
    r.stage("buy", 20)
    assert r.cash == r.power == D("20.10") and r.calls.count("POST") == 62
    calls = r.calls.copy()
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        history = json.loads(original)["history"]["history"]
        postings = [d for e in history if e.get("statement") for d in e["statement"]["debits"]]
        assert [d for d in postings if d["key"] == debit.key] == [debit.model_dump(mode="json")]
        _check_capture_reads(x, original, monkeypatch)
        assert run(x, restored=True) == "matched_held" and run(x) == "matched"
        for both in (False, True):
            bad = deepcopy(x.pair)
            for batch in ((bad.first, bad.second) if both else (bad.second,)):
                row, = (a for a in _body(batch, "activities").rows if a["id"] == debit.key)
                assert row["activity_sub_type"] == code
                row["activity_sub_type"] = alternate
            assert run(x, restored=True, read=lambda: bad) == "held"
        assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == original
        _check_reused_debit(x, history)
        assert ex.capture(x.cold, x.binding) == original
    assert r.calls == calls


def test_paired_recovery_uses_the_first_statement_on_both_ledgers(paired):
    r = paired
    r.load(0)
    r.stage("buy", 20)
    r.load(1)
    # A posting exactly at the prior bell must survive the switch to the buy stage.
    close = closing_calendar(r.plan.close).session_close(r.plan.close).to_pydatetime()
    debit, = r.statement.debits
    assert debit.subtype == "CAT" and debit.net == D("-.01")
    debit = debit.model_copy(update={"created": close})
    r.statement = r.statement.model_copy(update={"debits": (debit,)})
    r.stage("sell", 20)
    bill, = r.claim()
    r.post(bill, r.fill(bill), None)
    assert r.cash == 1 and r.charges == {"CAT": D(".01"), "SEC": D("2.58")}
    calls = r.calls.copy()
    assert calls.count("POST") == 41
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert state(x.cold) == state(x.db) == (None, False, 2)
        assert run(x, restored=True) == "matched_held"
        for count in (100, 199, 200):
            pages = _two_pages(x.pair, count)
            assert run(x, restored=True, read=lambda: pages) == ("matched_held" if count < 200 else "held")
            unreserved = replace(pages, window=x.pair.window)
            assert run(x, restored=True, read=lambda: unreserved) == "held"
        # Each damaged pair agrees internally. Comparison must use independent journal facts.
        for fault in ("omitted", "rekeyed", "clock", "duplicate", "lost_sale", "changed_split", "accrual"):
            bad = deepcopy(x.pair)
            for batch in bad.first, bad.second:
                rows = _body(batch, "activities").rows
                fee, = (a for a in rows if a["activity_type"] == "FEE")
                if fault == "omitted":
                    rows.remove(fee)
                elif fault == "rekeyed":
                    fee.update(id=debit.key + "x")
                elif fault == "clock":
                    fee.update(created_at=(close + timedelta(microseconds=1)).isoformat())
                elif fault == "duplicate":
                    rows.append(dict(fee, id=debit.key + "x"))
                elif fault == "lost_sale":
                    rows.remove(next(a for a in rows if a.get("side") == "sell"))
                elif fault == "changed_split":
                    # Keep the final BIL average and principal exact, contradict the earlier partial poll.
                    first, last = (a for a in rows if a.get("symbol") == "BIL")
                    assert first["type"] == "partial_fill" and last["type"] == "fill"
                    assert D(first["qty"]) == D(last["qty"]) and D(first["price"]) == D(last["price"]) == 100
                    first["price"], last["price"] = "99", "101"
                    assert sum(D(a["qty"]) * D(a["price"]) for a in (first, last)) == bill.size
                else:
                    _body(batch, "account").update(accrued_fees="2.58")
            assert run(x, restored=True, read=lambda: bad) == "held", fault
        assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == original
        assert run(x) == "confirmed" and ex.previous(x.db, x.binding) == x.plan
        assert state(x.db) == (None, False, 3) and ex.capture(x.cold, x.binding) == original
        with _pin(r) as latest:
            assert latest.source.expected != x.source.expected
            assert run(x, restored=True, read=forbidden) == "held"
            assert run(latest, restored=True) == "matched_held" and run(latest) == "matched"
    assert r.calls == calls


@pytest.mark.parametrize("fault", ["manual", "accrual", "order", "expired", "incomplete", "transfer", "omitted"])
def test_paired_recovery_cannot_certify_or_clear_a_stop(paired, fault):
    r = paired
    r.load(0, ("1" if fault == "incomplete" else "0",))
    first, *remaining = r.claim()
    assert bool(remaining) == (fault == "incomplete")
    r.post(first, r.fill(first), None)
    if fault == "manual":
        ex.halt(r.db, r.binding)
    with _pin(r) as x:
        if fault == "accrual":
            for batch in x.pair.first, x.pair.second:
                del _body(batch, "account")["accrued_fees"]
        if fault == "transfer":
            for batch in x.pair.first, x.pair.second:
                _body(batch, "account")["pending_transfer_out"] = "0.01"
        if fault == "omitted":
            for batch in x.pair.first, x.pair.second:
                account = _body(batch, "account")
                del account["pending_transfer_in"], account["pending_transfer_out"]
        if fault == "order":
            for sweep in x.pair.first_orders, x.pair.second_orders:
                sweep.rows.clear()
        end = x.pair.window.end + timedelta(microseconds=1) if fault == "expired" else None
        read = forbidden if fault == "incomplete" else None
        expected = "matched_held" if fault == "manual" else "held"
        before = ex.capture(x.cold, x.binding)
        assert run(x, restored=True, read=read, end=end) == expected
        assert run(x, read=read, end=end) == expected
        assert ex.capture(x.cold, x.binding) == before
        stop = {"manual": "manual", "transfer": "transfer_review", "omitted": "transfer_unknown"}.get(fault, "reentry")
        assert state(x.db) == (stop, False, 0)
    assert r.calls.count("POST") == 1


def _two_pages(pair, count):
    """Subdivide a prior buy at one price and time, keeping every cumulative poll exact."""
    def split(batch):
        reply, = (r for r in batch.replies if r.kind == "activities")
        rows = deepcopy(reply.body.rows)
        assert len(rows) == 83
        early = rows[0]
        assert early["type"] == "partial_fill" and early["side"] == "buy"
        extra, unit = count - len(rows), D(".000001")
        total = D(early["cum_qty"]) + D(early["leaves_qty"])
        prefix = [dict(early, id=f"split::{i}", qty=str(unit), cum_qty=str(i * unit),
                       leaves_qty=str(total - i * unit)) for i in range(1, extra + 1)]
        early["qty"] = str(D(early["qty"]) - extra * unit)
        rows = prefix + rows
        mid = reply.sent + (reply.received - reply.sent) / 2
        first = replace(reply, received=mid, body=inventory.Page(None, rows[:100]))
        second = replace(reply, sent=mid, body=inventory.Page(rows[99]["id"], rows[100:]))
        rest = tuple(r for r in batch.replies if r.kind != "activities")
        return replace(batch, replies=(*rest, first, second))

    return replace(pair, first=split(pair.first), second=split(pair.second),
                   window=replace(pair.window, pages=2, calls=READ_COST + 2))


def test_rotation_fees_cannot_carry_into_an_idle_opening(paired):
    r = paired
    targets = ("1", "0", "0", "0")
    r.load(0, targets)
    r.stage("buy", 20)
    r.load(1, targets)
    r.stage("sell", 20)
    r.stage("buy", 1)
    calls = r.calls.copy()
    assert calls.count("POST") == 41
    for index in (2, 3):
        r.load(index, targets)
        assert r.statement.complete and r.statement.effective == r.plan.close
        if index == 2:
            cat, sec = r.statement.debits
            assert (cat.net, sec.net) == (D("-.01"), D("-2.58"))
        else:
            assert not r.statement.debits
        r.now = r.earliest
        assert r.stage("idle", 0) == ()
        assert r.positions == {"BIL": D("1249.964")} and r.cash == r.power == 1
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert run(x, restored=True) == "matched_held" and run(x) == "matched"
        assert state(x.db) == state(x.cold) == (None, False, 5)
        assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == original
        # Even with fresh identifiers, the original rotation fees cannot post a second time.
        false = r.statement.model_dump(mode="json")
        close = closing_calendar(r.plan.close).session_close(r.plan.close).to_pydatetime()
        for debit in (cat, sec):
            false["debits"].append(dict(debit.model_dump(mode="json"), key=f"{r.plan.close}::{debit.subtype}",
                                        created=close.isoformat().replace("+00:00", "Z")))
        _check_false_statement(x, false, idle=True)
        assert ex.capture(x.cold, x.binding) == original
    assert r.calls == calls


def test_older_posting_and_midday_transfers_across_idle_days(paired):
    r = paired
    targets = ("0", "0", "0")
    r.load(0, targets)
    r.stage("buy", 1)
    r.load(1, targets)
    debit, = r.statement.debits
    # The first day's fee posts at 09:31 on the second day, inside both comparisons.
    later = debit.model_copy(update={"created": r.start - timedelta(minutes=1)})
    r.statement = r.statement.model_copy(update={"debits": (later,)})
    r.now = r.earliest
    r.stage("idle", 0)
    r.load(2, targets)
    assert not r.statement.debits
    r.now = r.earliest
    r.stage("idle", 0)
    assert r.cash == r.power == D(".99")
    calls = r.calls.copy()
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert run(x, restored=True) == "matched_held" and run(x) == "matched"
        for fault in ("lost", "changed-day", "transfer"):
            p = deepcopy(x.pair)
            for batch in p.first, p.second:
                rows = _body(batch, "activities").rows
                fee, = rows
                assert fee["id"] == debit.key
                if fault == "lost":
                    rows.clear()
                if fault == "changed-day":
                    fee["date"] = str(r.plan.close)
            if fault == "transfer":
                midday_transfers(p, r.plan.close)
                assert len(_body(p.first, "activities").rows) == 3
            assert run(x, restored=True, read=lambda: p) == "held"
        assert ex.capture(x.cold, x.binding) == ex.capture(x.db, x.binding) == original
        assert run(x, read=lambda: p) == "held" and ex.halted(r.db, r.binding) == "transfer_review"
        assert r.stores["pins"].latest() == x.source.expected
    assert r.calls == calls and calls.count("POST") == 1


@pytest.mark.parametrize("pin_at", ["partial", "filled"])
def test_successor_cannot_rewrite_or_drop_a_pinned_quantity(paired, pin_at):
    r = paired
    r.load(0, ("0",))
    bill, = r.claim()
    r.command = bill
    span = timedelta(seconds=8)
    r.now = r.pacer.reserve(max(r.now, r.earliest - READ), READ_COST + 5, READ + span) + READ
    end = r.now + span
    assert r.step(end) == "pending"
    order = r.orders[broker.client_id(bill)]
    quantity = bill.size / PRICE
    r.now += timedelta(seconds=1)
    order.update(status="partially_filled", filled_qty=str(quantity / 2),
                 filled_avg_price=str(PRICE), filled_at=r.now.isoformat())
    assert r.step(end) == "pending"
    partial = ex._delivery(r.db, bill)
    assert partial.seen.quantity == quantity / 2

    def publish():
        prior = r.source.expected
        with r.publish() as cold:
            anchor = r.source.expected
            assert anchor.tip.prior == prior.digest
            assert ex._delivery(cold, bill) == ex._delivery(r.db, bill)
            return anchor, r.stores["objects"].get(anchor.digest)

    if pin_at == "partial":
        previous = publish()
    # An unchanged, timed poll must not extend when the first quantity was known.
    r.now += timedelta(seconds=1)
    assert r.step(end) == "pending"
    r.now += timedelta(seconds=1)
    order.update(status="filled", filled_qty=str(quantity), filled_at=r.now.isoformat())
    assert r.step(end) == "filled"
    r.post(bill, quantity, None)
    final = ex._delivery(r.db, bill).seen
    sample, = final.partials
    assert (sample.quantity, sample.price, sample.instant, sample.by) == (
        partial.seen.quantity, partial.seen.price, partial.seen.instant, partial.seen_at)
    if pin_at == "filled":
        previous = publish()
    anchor, _ = vault.seal(r.db, r.binding, r.market, previous=previous)
    assert (anchor == previous[0]) == (pin_at == "filled")

    # Both alterations preserve the final order, posted cash and cumulative fee.
    for samples in ((sample.model_copy(update={"price": D("99")}),), ()):
        damaged = final.model_copy(update={"partials": samples})
        assert r.db.execute("UPDATE roth_execution.delivery SET seen=%s WHERE request=%s",
                            (Jsonb(damaged.model_dump(mode="json")), bill.request)).rowcount == 1
        with pytest.raises(ValueError):
            vault.seal(r.db, r.binding, r.market, previous=previous)
        assert r.stores["pins"].latest() == previous[0]
