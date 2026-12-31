"""Held Roth stage recovery in the test suite's isolated PostgreSQL databases."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID

import psycopg
import pytest

from aegis_ira import guard_journal as j
from aegis_ira.guard import evaluate, fingerprint
from aegis_ira.guard_exercise import sample
from stocker_batch.planning import closing_calendar


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        j.initialize(conn)
        yield conn


def _following():
    plan, evidence, now = sample("formation")
    day = closing_calendar(plan.opening).next_session(plan.opening).date()
    now += day - plan.opening
    plan = plan.model_copy(update=dict(close=plan.opening, opening=day))
    inventory = tuple(q.model_copy(update={"observed": now}) for q in evidence.inventory)
    evidence = evidence.model_copy(update=dict(observed=now, plan_hash=fingerprint(plan), inventory=inventory))
    assert evaluate(plan, evidence, now).stage == "buy"
    return plan, evidence, now


def _posted():
    plan, evidence, now = sample("posted")
    sale, = evidence.sales
    event = {name: getattr(sale, name) for name in ("broker", "quantity", "gross", "fee", "filled")}
    return (plan, evidence, now), event


def _held_next(cash=D("2.10"), quantity=D(10), symbol="AAA"):
    plan, e, now = _following()
    names = [symbol, "BIL"]
    lines = tuple(line.model_copy(update=dict(start=quantity, buy=D(0), symbol=name, raw_close=price))
                  for line, name, price in zip(plan.lines, names, (D(110), D(90))))
    plan = plan.model_copy(update=dict(lines=lines, cash=cash, settled=cash, power=cash))
    inventory = tuple(q.model_copy(update=dict(position=quantity, symbol=name)) for q, name in zip(e.inventory, names))
    e = e.model_copy(update=dict(inventory=inventory, plan_hash=fingerprint(plan), cash=cash, power=cash, settled=cash))
    assert evaluate(plan, e, now).stage == "idle"
    return plan, e, now


def _purchase(leg, stamp, uid):
    return dict(broker=UUID(int=uid), quantity=D(10), gross=leg.size, fee=D(0), filled=stamp)


def test_disposable_only_and_no_nested_transaction(db, monkeypatch):
    with db.transaction(), pytest.raises(ValueError):
        j.claim(db, *sample("formation"))
    with pytest.raises(ValueError):
        j.initialize(db)
    with monkeypatch.context() as patch:
        patch.setattr(type(db.info), "dbname", property(lambda _: "unrelated"))
        with pytest.raises(ValueError):
            j.claim(db, *sample("formation"))
    assert not db.execute("SELECT 1 FROM roth_sim.openings").fetchone()


def test_lock_is_per_account_and_crash_leaves_durable_unknown(db, disposable_database):
    plan, evidence, now = sample("formation")
    with psycopg.connect(disposable_database, autocommit=True) as other:
        with j._write(other, plan.account):
            with pytest.raises(ValueError):
                j.claim(db, plan, evidence, now)
            with j._write(db, UUID(int=12)):
                pass
        first, second = j.claim(db, plan, evidence, now)
        assert (first.size, second.size) == (D(5499), D(4499))
        assert len({first.request, second.request}) == 2
        assert other.execute("SELECT count(*) FROM roth_sim.intents WHERE outcome='unknown'").fetchone() == (2,)
        db.close()
        assert j.lookup(other, plan) == (first, second)
        with pytest.raises(ValueError):
            j.claim(other, plan, evidence, now)
        assert j.reconcile(other, first, "unknown") == "unknown"
        with pytest.raises(ValueError):
            j.claim(other, *_following())
        event = _purchase(first, now, 100)
        assert j.reconcile(other, first, "filled", **event) == "filled"
        assert j.reconcile(other, first, "filled", **event) == "filled"
        assert j.reconcile(other, first, "unknown") == "filled"
        with pytest.raises(ValueError):
            j.reconcile(other, first, "rejected", broker=event["broker"])
        with pytest.raises(ValueError, match="Duplicate"):
            j.reconcile(other, second, "filled", **_purchase(second, now, 100))
        with pytest.raises(ValueError):
            j.claim(other, *_following())
        j.reconcile(other, second, "filled", **_purchase(second, now, 101))
        incidents = other.execute("SELECT id, request FROM roth_sim.conflicts ORDER BY id").fetchall()
        assert [r for _, r in incidents] == [first.request, second.request]
        with pytest.raises(ValueError):
            j.claim(other, *_held_next())
        with pytest.raises(ValueError):
            j.resolve(other, first, incidents[0][0], proof="a"*64, outcome="rejected", broker=event["broker"])
        j.resolve(other, first, incidents[0][0], proof="a"*64, outcome="filled", **event)
        with pytest.raises(ValueError):
            j.claim(other, *_held_next())
        with pytest.raises(ValueError):
            j.resolve(other, second, incidents[1][0], proof="a"*64, outcome="filled", **_purchase(second, now, 101))
        j.resolve(other, second, incidents[1][0], proof="b"*64, outcome="filled", **_purchase(second, now, 101))
        assert other.execute("SELECT count(*) FROM roth_sim.conflicts WHERE review IS NOT NULL").fetchone() == (2,)
        for later in _following(), _held_next(cash=D(100)), _held_next(quantity=D(11)), _held_next(symbol="CCC"):
            with pytest.raises(ValueError):
                j.claim(other, *later)
        assert j.claim(other, *_held_next()) == ()


def test_lookup_before_and_after_lost_response(db):
    plan, evidence, now = sample("formation")
    with pytest.raises(ValueError):
        j.lookup(db, plan)
    saved = j.claim(db, plan, evidence, now)
    assert j.lookup(db, plan) == saved
    with pytest.raises(ValueError):
        j.lookup(db, plan.model_copy(update={"lineage": "c"*64}))
    assert db.execute("SELECT count(*) FROM roth_sim.intents WHERE outcome='unknown'").fetchone() == (2,)
    db.execute("DELETE FROM roth_sim.intents WHERE request=%s", (saved[0].request,))
    with pytest.raises(ValueError):
        j.lookup(db, plan)


@pytest.mark.parametrize("status", ["rejected", "canceled"])
def test_refused_leg_never_retried_and_blocks_next_session(db, status):
    day = sample("formation")
    first, second = j.claim(db, *day)
    assert j.reconcile(db, first, status, broker=UUID(int=58)) == status
    j.reconcile(db, second, "filled", **_purchase(second, day[-1], 59))
    with pytest.raises(ValueError):
        j.reconcile(db, first, "filled", **_purchase(first, day[-1], 58))
    for attempt in day, _following():
        with pytest.raises(ValueError):
            j.claim(db, *attempt)


def test_identity_evidence_partial_and_recovery_only_on_original_id(db):
    intent, = j.claim(db, *sample("sale"))
    posted, event = _posted()
    assert intent.side == "sell" and intent.size == 100
    for changes in (dict(request="x"), dict(account=UUID(int=2)), dict(asset=UUID(int=3)),
                    dict(side="buy"), dict(symbol="AAA"), dict(size=D(101)), dict(size=100),
                    dict(opening=intent.opening + timedelta(days=4))):
        with pytest.raises(ValueError):
            j.reconcile(db, replace(intent, **changes), "filled", **event)
    for changes in (dict(quantity=D("99.999999999")), dict(quantity=D("100.000000001")),
                    dict(gross=D("1.001")), dict(gross=D("NaN")), dict(fee=D(-1)),
                    dict(fee=event["gross"]), dict(broker=UUID(int=0)), dict(filled=None),
                    dict(filled=event["filled"]-timedelta(minutes=2)),
                    dict(filled=event["filled"]+timedelta(days=1))):
        with pytest.raises(ValueError):
            j.reconcile(db, intent, "filled", **(event | changes))
    partial = event | dict(quantity=D(20), gross=D(2000), fee=D("0.10"))
    assert j.reconcile(db, intent, "partial", **partial) == "partial"
    assert j.reconcile(db, intent, "unknown") == "partial"
    for attempt in posted, _following():
        with pytest.raises(ValueError):
            j.claim(db, *attempt)
    with pytest.raises(ValueError):
        j.reconcile(db, intent, "canceled", broker=event["broker"])
    with pytest.raises(ValueError):
        j.reconcile(db, intent, "partial", **(partial | dict(quantity=D(19))))
    with pytest.raises(ValueError):
        j.reconcile(db, intent, "filled", **(event | dict(broker=UUID(int=57))))
    assert j.reconcile(db, intent, "filled", **event) == "filled"
    with pytest.raises(ValueError):
        j.claim(db, *posted)
    conflicts = db.execute("SELECT id FROM roth_sim.conflicts ORDER BY id").fetchall()
    assert len(conflicts) == 3
    for index, (incident,) in enumerate(conflicts):
        j.resolve(db, intent, incident, proof=str(index+1)*64, outcome="filled", **event)
    assert len(j.claim(db, *posted)) == 2


def test_rotation_requires_matching_committed_sales_and_fresh_buy_evidence(db):
    (plan, e, now), event = _posted()
    assert evaluate(plan, e, now).stage == "buy"
    with pytest.raises(ValueError):
        j.claim(db, plan, e, now)
    sale, = j.claim(db, *sample("sale"))
    with pytest.raises(ValueError):
        j.claim(db, plan, e, now)
    j.reconcile(db, sale, "filled", **event)
    with pytest.raises(ValueError):
        j.claim(db, *_following())
    for change in (dict(broker=UUID(int=100)), dict(filled=now),
                   dict(gross=D("10000.50"), fee=D("0.40"))):
        mismatch = e.model_copy(update={"sales": (e.sales[0].model_copy(update=change),)})
        assert evaluate(plan, mismatch, now).stage == "buy"
        with pytest.raises(ValueError):
            j.claim(db, plan, mismatch, now)
    revised = plan.model_copy(update=dict(lineage="c"*64))
    changed = e.model_copy(update=dict(lineage=revised.lineage, restored_lineage=revised.lineage,
                                       plan_hash=fingerprint(revised)))
    assert evaluate(revised, changed, now).stage == "buy"
    with pytest.raises(ValueError):
        j.claim(db, revised, changed, now)
    for change in (dict(incident=True), dict(open_orders=1), dict(independent_close=False)):
        with pytest.raises(ValueError):
            j.claim(db, plan, e.model_copy(update=change), now)
    with pytest.raises(ValueError):
        j.claim(db, plan, e, now+timedelta(seconds=3))
    first, second = j.claim(db, plan, e, now)
    fill = _purchase(first, now, 110)
    for change in (dict(gross=first.size+D("0.01")), dict(gross=first.size-D("0.01")), dict(fee=D("0.01")),
                   dict(quantity=D("10000000000"))):
        with pytest.raises(ValueError):
            j.reconcile(db, first, "filled", **(fill | change))
    j.reconcile(db, first, "filled", **fill)
    j.reconcile(db, second, "filled", **_purchase(second, now, 111))
    with pytest.raises(ValueError):
        j.claim(db, plan, e, now)


def test_late_execution_reconciles_but_cannot_reopen_expired_window(db):
    sale, = j.claim(db, *sample("sale"))
    (plan, e, now), event = _posted()
    late = now + timedelta(minutes=30)
    assert j.reconcile(db, sale, "filled", **(event | dict(filled=late))) == "filled"
    with pytest.raises(ValueError):
        j.claim(db, plan, e, late)
    with pytest.raises(ValueError):
        j.claim(db, *_following())


def test_completed_sale_only_carries_net_cash_and_no_positions(db):
    plan, e, now = sample("sale")
    plan = plan.model_copy(update={"lines": (plan.lines[-1],)})
    e = e.model_copy(update=dict(plan_hash=fingerprint(plan), inventory=(e.inventory[-1],)))
    sale, = j.claim(db, plan, e, now)
    _, fill = _posted()
    j.reconcile(db, sale, "filled", **fill)
    assert j.lookup(db, plan) == (sale,)
    assert len(j.claim(db, *_following())) == 2


def test_idle_cannot_be_replaced_or_backdated(db):
    plan, e, now = _following()
    lines = tuple(line.model_copy(update=dict(buy=D(0))) for line in plan.lines)
    idle = plan.model_copy(update=dict(lines=lines))
    assert j.claim(db, idle, e.model_copy(update=dict(plan_hash=fingerprint(idle))), now) == ()
    for attempt in (plan, e, now), sample("formation"):
        with pytest.raises(ValueError):
            j.claim(db, *attempt)


def _review(prior, current, *activities, proof="c"*64):
    return j.Recovery(previous=fingerprint(prior), current=fingerprint(current), proof=proof,
                      cash=current.cash, settled=current.settled, activities=activities)


def test_unknown_request_never_creates_an_incident_and_terminal_conflict_survives_disconnect(db, disposable_database):
    plan, evidence, now = sample("formation")
    first, second = j.claim(db, plan, evidence, now)
    with pytest.raises(ValueError):
        j.reconcile(db, replace(first, request="c"*64), "rejected", broker=UUID(int=121))
    fill = _purchase(first, now, 121)
    j.reconcile(db, first, "filled", **fill)
    j.reconcile(db, first, "filled", **fill)
    j.reconcile(db, second, "filled", **_purchase(second, now, 122))
    assert not db.execute("SELECT 1 FROM roth_sim.conflicts").fetchone()
    with pytest.raises(ValueError):
        j.reconcile(db, first, "rejected", broker=fill["broker"])
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        incident, = fresh.execute("SELECT id FROM roth_sim.conflicts WHERE review IS NULL").fetchone()
        assert j.reconcile(fresh, first, "unknown") == "filled"
        with pytest.raises(ValueError):
            j.claim(fresh, *_held_next())
        with pytest.raises(ValueError):
            j.resolve(fresh, first, incident, proof="0"*64, outcome="filled", **fill)
        j.resolve(fresh, first, incident, proof="f"*64, outcome="filled", **fill)
        assert j.claim(fresh, *_held_next()) == ()


def test_normalized_plan_and_funding_priority_survive_restart(db, disposable_database):
    plan, e, now = sample("formation")
    reverse = plan.model_copy(update=dict(lines=plan.lines[::-1], exposure=D(".5500")))
    first, second = j.claim(db, reverse, e, now)
    assert [first.symbol, second.symbol] == ["AAA", "BIL"]
    assert [first.size, second.size] == [D("5499"), D("4499")]
    j.reconcile(db, first, "filled", **_purchase(first, now, 200))
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        assert j.lookup(fresh, plan) == j.lookup(fresh, reverse) == (first, second)
        assert j.reconcile(fresh, first, "unknown") == "filled"
        assert j.reconcile(fresh, second, "unknown") == "unknown"
        with pytest.raises(ValueError):
            j.claim(fresh, reverse, e, now)
        j.reconcile(fresh, second, "filled", **_purchase(second, now, 201))
        assert j.claim(fresh, *_held_next()) == ()


@pytest.mark.parametrize("change", ["higher", "lower", "purchase_fee"])
def test_complete_contradictory_economics_hold_an_already_filled_purchase(db, change):
    plan, e, now = sample("formation")
    first, second = j.claim(db, plan, e, now)
    fill = _purchase(first, now, 201)
    j.reconcile(db, first, "filled", **fill)
    j.reconcile(db, second, "filled", **_purchase(second, now, 202))
    revision = ({"fee": D("0.01")} if change == "purchase_fee" else
                {"gross": first.size + (D("0.01") if change == "higher" else D("-0.01"))})
    with pytest.raises(ValueError, match="Contradictory"):
        j.reconcile(db, first, "filled", **(fill | revision))
    assert j.reconcile(db, first, "filled", **fill) == "filled"
    with pytest.raises(ValueError):
        j.claim(db, *_held_next())
    incident, = db.execute("SELECT id FROM roth_sim.conflicts WHERE review IS NULL").fetchone()
    with pytest.raises(ValueError):
        j.resolve(db, first, incident, proof="e"*64, outcome="filled", **(fill | revision))
    j.resolve(db, first, incident, proof="e"*64, outcome="filled", **fill)
    assert j.claim(db, *_held_next()) == ()


def test_overfill_cannot_advance_a_growing_partial_or_release_a_sale(db):
    sale, = j.claim(db, *sample("sale"))
    posted, event = _posted()
    partial = event | dict(quantity=D(20), gross=D(2000), fee=D("0.10"))
    j.reconcile(db, sale, "partial", **partial)
    for outcome in "partial", "filled":
        with pytest.raises(ValueError, match="Contradictory"):
            j.reconcile(db, sale, outcome, **(event | dict(quantity=sale.size + D("0.000000001"))))
    assert j.reconcile(db, sale, "unknown") == "partial"
    assert j.reconcile(db, sale, "filled", **event) == "filled"
    with pytest.raises(ValueError):
        j.claim(db, *posted)
    assert db.execute("SELECT count(*) FROM roth_sim.conflicts WHERE review IS NULL").fetchone() == (2,)


def test_conflicting_fill_keeps_raw_timestamp_and_correlated_observation(db):
    plan, evidence, now = sample("sale")
    sale, = j.claim(db, plan, evidence, now)
    (_, _, later), event = _posted()
    assert j.reconcile(db, sale, "filled", **event) == "filled"
    raw = now - timedelta(seconds=1)
    stamp = j.Correlation(request=sale.request, broker=event["broker"], offset_us=2_000_000,
                          accepted=now-timedelta(seconds=2), received=later, proof="f"*64)
    with pytest.raises(ValueError, match="Contradictory"):
        j.reconcile(db, sale, "filled", clock=stamp, **(event | dict(filled=raw, quantity=D("101"))))
    record, = db.execute("SELECT evidence->'receipt' FROM roth_sim.conflicts").fetchone()
    assert record["clock"] == stamp.model_dump(mode="json")
    assert record["filled"] == raw.isoformat().replace("+00:00", "Z")


def test_broker_clock_correlation_and_exact_decimal_normalization(db, disposable_database):
    plan, e, now = sample("sale")
    sale, = j.claim(db, plan, e, now)
    (plan, e, later), event = _posted()
    # The broker clock is two seconds behind the simulation's clock.
    stamped = event | dict(quantity=D("100.0000000000"), gross=D("10000.3000"), fee=D("0.2000"),
                           filled=now-timedelta(seconds=1))
    clock = j.Correlation(request=sale.request, broker=event["broker"], offset_us=2_000_000,
                          accepted=now-timedelta(seconds=2), received=later, proof="d"*64)
    for correlation in [None, clock.model_copy(update={"request": "b"*64}),
                        clock.model_copy(update={"broker": UUID(int=2)}), clock.model_copy(update={"offset_us": 0}),
                        clock.model_copy(update={"accepted": now}), clock.model_copy(update={"received": now})]:
        with pytest.raises(ValueError):
            j.reconcile(db, sale, "filled", clock=correlation, **stamped)
    assert j.reconcile(db, sale, "unknown") == "unknown"
    assert j.reconcile(db, sale, "filled", clock=clock, **stamped) == "filled"
    assert db.execute("SELECT raw_fill FROM roth_sim.clocks").fetchone() == (stamped["filled"],)
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        assert j.reconcile(fresh, sale, "filled", **event) == "filled"
        before = later - timedelta(microseconds=1)
        early = e.model_copy(update=dict(observed=before, inventory=tuple(
            q.model_copy(update={"observed": before}) for q in e.inventory)))
        assert evaluate(plan, early, later).stage == "buy"
        with pytest.raises(ValueError):
            j.claim(fresh, plan, early, later)
        assert len(j.claim(fresh, plan, e, later)) == 2


def test_underfunded_expired_rotation_requires_explicit_cash_recovery(db, disposable_database):
    plan, e, now = sample("sale")
    sale, = j.claim(db, plan, e, now)
    (plan, posted, later), event = _posted()
    actual = D("9900.00")
    event.update(gross=actual+event["fee"])
    j.reconcile(db, sale, "filled", **event)
    posted = posted.model_copy(update=dict(cash=actual, power=actual, sales=(
        posted.sales[0].model_copy(update=event),)))
    with pytest.raises(ValueError):
        j.claim(db, plan, posted, later)
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        current, e, stamp = _following()
        current = current.model_copy(update=dict(cash=actual, power=actual, settled=actual,
                                                 lines=tuple(t.model_copy(update={"buy": D(0)}) for t in current.lines)))
        e = e.model_copy(update=dict(cash=actual, power=actual, settled=actual, plan_hash=fingerprint(current)))
        review = _review(plan, current)
        for bad in (None, review.model_copy(update={"cash": D(0)}), review.model_copy(update={"settled": D(0)}),
                    review.model_copy(update={"previous": "f"*64})):
            with pytest.raises(ValueError):
                j.claim(fresh, current, e, stamp, recovery=bad)
        assert j.claim(fresh, current, e, stamp, recovery=review) == ()
        assert j.lookup(fresh, plan) == (sale,)
        assert fresh.execute("SELECT count(*) FROM roth_sim.recoveries").fetchone() == (1,)


def test_canceled_partial_fill_preserved_but_never_bypasses_unresolved_work(db, disposable_database):
    prior, e, now = sample("formation")
    first, second = j.claim(db, prior, e, now)
    partial = _purchase(first, now, 301) | dict(gross=D(500))
    j.reconcile(db, first, "partial", **partial)
    current, e, stamp = _held_next(cash=D("5001.10"))
    proof = _review(prior, current)
    with pytest.raises(ValueError):
        j.claim(db, current, e, stamp, recovery=proof)
    assert j.reconcile(db, first, "canceled", **partial) == "canceled"
    with pytest.raises(ValueError):
        j.claim(db, current, e, stamp, recovery=proof)
    db.close()
    with psycopg.connect(disposable_database, autocommit=True) as fresh:
        j.reconcile(fresh, second, "filled", **_purchase(second, now, 302))
        with pytest.raises(ValueError):
            j.claim(fresh, current, e, stamp)
        assert j.claim(fresh, current, e, stamp, recovery=proof) == ()
        assert j.lookup(fresh, prior) == (first, second)


def test_missed_monday_dividend_split_fee_and_repeated_activity(db):
    prior, e, now = sample("formation")
    first, second = j.claim(db, prior, e, now)
    for i, leg in enumerate((first, second)):
        j.reconcile(db, leg, "filled", **_purchase(leg, now, 400+i))
    monday, e, stamp = _held_next(cash=D("3.09"))
    dividend = j.Activity(identity=UUID(int=501), effective=stamp, kind="dividend", amount=D("1.00"))
    split = j.Activity(identity=UUID(int=502), effective=stamp+timedelta(minutes=1), kind="split",
                       asset=first.asset, amount=D(0), numerator=2)
    fee = j.Activity(identity=UUID(int=503), effective=stamp+timedelta(minutes=2), kind="fee", amount=D("0.01"))

    def following(index, cash):
        at = stamp + timedelta(days=index)
        lines = (monday.lines[0].model_copy(update=dict(start=D(20))), monday.lines[1])
        day = monday.model_copy(update=dict(lines=lines, close=at.date()-timedelta(days=1), opening=at.date(),
                                            cash=cash, settled=cash, power=cash))
        inventory = tuple(q.model_copy(update=dict(position=leg.start, observed=at)) for q, leg in zip(e.inventory, lines))
        snapshot = e.model_copy(update=dict(plan_hash=fingerprint(day), observed=at, inventory=inventory,
                                            cash=cash, settled=cash, power=cash))
        return day, snapshot, at

    tuesday = following(1, D("3.09"))
    for bad in [None, (), (dividend, fee), (split, dividend, fee), (dividend, split), (dividend, split, fee, fee)]:
        with pytest.raises(ValueError):
            j.claim(db, *tuesday, recovery=None if bad is None else _review(prior, tuesday[0], *bad))
    assert j.claim(db, *tuesday, recovery=_review(prior, tuesday[0], dividend, split, fee)) == ()
    wednesday = following(2, D("4.09"))
    replay = dividend.model_copy(update=dict(effective=tuesday[-1]+timedelta(hours=1)))
    with pytest.raises(ValueError, match="Reused"):
        j.claim(db, *wednesday, recovery=_review(tuesday[0], wednesday[0], replay, proof="d"*64))
    assert db.execute("SELECT count(*) FROM roth_sim.activities").fetchone() == (3,)
