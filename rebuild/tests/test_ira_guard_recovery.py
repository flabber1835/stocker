"""Only synthetic disposable PostgreSQL accounts. No DSNs outside the test suite."""
from decimal import Decimal as D
from hashlib import sha256
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import guard_journal as j, guard_recovery as recovery
from aegis_ira.guard import fingerprint
from aegis_ira.guard_exercise import sample
from stocker_batch.postgres import canonical_json
from test_ira_guard_journal import _held_next, _posted, _purchase, _review


@pytest.fixture
def pair(disposable_databases):
    with (psycopg.connect(disposable_databases(), autocommit=True) as source,
          psycopg.connect(disposable_databases(), autocommit=True) as target):
        j.initialize(source)
        j.initialize(target)
        yield source, target


def _restore(pair, plan):
    src, dst = pair
    data = recovery.capture(src, plan.account)
    digest = sha256(data).hexdigest()
    recovery.restore(dst, plan.account, data, digest)
    assert j.lookup(src, plan) == j.lookup(dst, plan)
    return data, digest


def _match(db, plan, digest, results, cash, holdings, pending=False):
    return recovery.verify(db, plan.account, digest, results=tuple(results), pending=pending,
                           cash=cash, holdings=holdings)


def test_lost_reply_and_never_sent_are_both_unknown_in_permanent_fence(pair):
    src, dst = pair
    plan, e, now = sample("formation")
    first, second = j.claim(src, plan, e, now)
    assert j.reconcile(src, first, "unknown") == "unknown"
    _, digest = _restore(pair, plan)
    rows = dst.execute("SELECT request, outcome FROM roth_sim.intents").fetchall()
    assert dict(rows) == {first.request: "unknown", second.request: "unknown"}
    for leg in first, second:
        with pytest.raises(ValueError):
            j.reconcile(dst, leg, "filled", **_purchase(leg, now, 11))
    with pytest.raises(ValueError):
        _match(dst, plan, digest, [], plan.cash, {})
    with pytest.raises(ValueError):
        j.claim(dst, *_held_next())
    # The original is the only writer. Later evidence cannot mutate the image.
    j.reconcile(src, first, "filled", **_purchase(first, now, 11))
    assert dst.execute("SELECT DISTINCT outcome FROM roth_sim.intents").fetchall() == [("unknown",)]


def test_completed_duplicate_posting_identity_cash_and_holdings_must_match(pair):
    src, dst = pair
    plan, e, now = sample("formation")
    legs = j.claim(src, plan, e, now)
    holdings, confirmations = {}, []
    for i, leg in enumerate(legs):
        details = _purchase(leg, now, 120 + i)
        for _ in range(2):
            j.reconcile(src, leg, "filled", **details)
        confirmations.append(j.Receipt(request=leg.request, outcome="filled", **details))
        holdings[(leg.asset, leg.symbol)] = details["quantity"]
    data, digest = _restore(pair, plan)
    assert len(json.loads(data)["history"]) == 3
    good = (confirmations, D("2.10"), holdings)
    assert _match(dst, plan, digest, *good) == dict(matched=True, held=True, trading=False)
    for bad in (good + (True,), (confirmations, D("2.11"), holdings), (confirmations, D("2.10"), {}),
                (confirmations[1:], D("2.10"), holdings), (confirmations * 2, D("2.10"), holdings),
                ([confirmations[0].model_copy(update=dict(broker=UUID(int=8))), confirmations[1]], D("2.10"), holdings)):
        with pytest.raises(ValueError):
            _match(dst, plan, digest, *bad)
    with pytest.raises(ValueError):
        j.claim(dst, *_held_next())
    assert j.claim(src, *_held_next()) == ()


def test_partial_cancellation_and_proof_backed_nontrade_activity_survive_replay(pair):
    src, dst = pair
    plan, e, now = sample("formation")
    first, second = j.claim(src, plan, e, now)
    event = _purchase(first, now, 160) | {"gross": D(500)}
    for outcome in ["partial", "canceled"]:
        j.reconcile(src, first, outcome, **event)
    other = _purchase(second, now, 161)
    j.reconcile(src, second, "filled", **other)
    current, e, stamp = _held_next(cash=D("5002.10"))
    payment = j.Activity(identity=UUID(int=12), kind="dividend", amount=D(1), effective=stamp)
    j.claim(src, current, e, stamp, recovery=_review(plan, current, payment))
    # The exact same simulation archive must be refused by the compound replay.
    original = recovery.capture(src, plan.account)
    with pytest.raises(ValueError, match="^Held Roth rehearsal blocked$"), j._write(dst, plan.account):
        recovery._restore_locked(dst, plan.account, recovery._Image.model_validate_json(original),
                                 original, sha256(original).hexdigest(), compound=True)
    assert not dst.execute("SELECT 1 FROM roth_sim.openings").fetchone()
    data, digest = _restore(pair, current)
    assert [r.get("outcome") for r in json.loads(data)["history"]] == [None, "partial", "canceled", "filled", None]
    assert dst.execute("SELECT identity FROM roth_sim.activities").fetchone() == (payment.identity,)
    receipts = (j.Receipt(request=first.request, outcome="canceled", **event),
                j.Receipt(request=second.request, outcome="filled", **other))
    holdings = {(i.asset, i.symbol): D(10) for i in (first, second)}
    assert _match(dst, plan, digest, receipts, current.cash, holdings)["held"]


def test_recorded_sale_does_not_issue_missing_buys_on_restore(pair):
    src, dst = pair
    plan, e, now = sample("sale")
    leg, = j.claim(src, plan, e, now)
    posted, details = _posted()
    j.reconcile(src, leg, "filled", **details)
    _, digest = _restore(pair, plan)
    confirmation = j.Receipt(request=leg.request, outcome="filled", **details)
    assert _match(dst, plan, digest, [confirmation], D("10000.10"), {})["held"]
    with pytest.raises(ValueError):
        j.claim(dst, *posted)
    assert j.lookup(dst, plan) == (leg,)
    assert len(j.claim(src, *posted)) == 2


@pytest.mark.parametrize("conflict", ["rejection", "overfill"])
def test_conflict_remains_frozen_and_other_accounts_never_enter_the_image(pair, conflict):
    src, dst = pair
    plan, e, now = sample("formation")
    first, second = j.claim(src, plan, e, now)
    other = plan.model_copy(update={"account": UUID(int=202)})
    other_e = e.model_copy(update=dict(account=other.account, plan_hash=fingerprint(other)))
    j.claim(src, other, other_e, now)
    events = [_purchase(i, now, n) for i, n in [(first, 301), (second, 302)]]
    for intent, event in zip((first, second), events):
        j.reconcile(src, intent, "filled", **event)
    with pytest.raises(ValueError, match="Contradictory"):
        if conflict == "rejection":
            j.reconcile(src, first, "rejected", broker=events[0]["broker"])
        else:
            j.reconcile(src, first, "filled", **(events[0] | dict(gross=first.size + D("0.01"))))
    data, digest = _restore(pair, plan)
    assert str(other.account).encode() not in data
    if conflict == "overfill":
        assert json.loads(data)["conflicts"][0]["receipt"]["gross"] == "5499.01"
        assert dst.execute("SELECT gross FROM roth_sim.intents WHERE request=%s",
                           (first.request,)).fetchone() == (first.size,)
    report = [j.Receipt(request=i.request, outcome="filled", **details)
              for i, details in zip((first, second), events)]
    with pytest.raises(ValueError):
        _match(dst, plan, digest, report, D("2.10"), {(i.asset, i.symbol): D(10) for i in (first, second)})
    assert dst.execute("SELECT count(*) FROM roth_sim.conflicts WHERE review IS NULL").fetchone() == (1,)
    with pytest.raises(ValueError):
        j.resolve(dst, first, 1, proof="a"*64, outcome="filled", **events[0])


def test_broker_identity_collision_does_not_copy_evidence_between_accounts(pair):
    src, _ = pair
    plan, e, now = sample("formation")
    original, _ = j.claim(src, plan, e, now)
    other = plan.model_copy(update={"account": UUID(int=203)})
    _, duplicate = j.claim(src, other, e.model_copy(update=dict(
        plan_hash=fingerprint(other), account=other.account)), now)
    j.reconcile(src, original, "filled", **_purchase(original, now, 401))
    with pytest.raises(ValueError, match="Duplicate"):
        j.reconcile(src, duplicate, "filled", **(_purchase(duplicate, now, 401) | dict(quantity=D("555.55"))))
    data, _ = _restore(pair, plan)
    assert duplicate.request.encode() not in data and b"555.55" not in data
    assert json.loads(data)["conflicts"][0]["external"] is True
    other_data = recovery.capture(src, other.account)
    assert original.request.encode() not in other_data and b"555.55" in other_data


def test_invalid_image_wrong_account_tampered_state_and_existing_journal_are_refused(pair):
    src, dst = pair
    plan, e, now = sample("formation")
    first, second = j.claim(src, plan, e, now)
    data = recovery.capture(src, plan.account)
    pin = sha256(data).hexdigest()
    with pytest.raises(ValueError):
        recovery.restore(dst, UUID(int=203), data, pin)
    with pytest.raises(ValueError):
        recovery.restore(dst, plan.account, data, "0"*64)
    original = json.loads(data)
    for edited in [data+b" ", data[:-1], data.replace(first.request.encode(), second.request.encode()),
                   canonical_json(dict(original, version="live")), canonical_json(dict(original, state="0"*64)),
                   canonical_json(dict(original, secret="forbidden"))]:
        with pytest.raises(ValueError):
            recovery.restore(dst, plan.account, edited, sha256(edited).hexdigest())
        for table in ("openings", "intents", "history", "fence"):
            assert dst.execute(f"SELECT count(*) FROM roth_sim.{table}").fetchone() == (0,)
    with pytest.raises(ValueError):
        recovery.restore(src, plan.account, data, pin)
    # Legacy simulations cannot be upgraded by borrowing event history from another journal.
    dst.execute("DROP TABLE roth_sim.fence")
    with pytest.raises(ValueError):
        recovery.restore(dst, plan.account, data, pin)
    assert j.lookup(src, plan) == (first, second)


def test_concurrent_other_account_never_writes_behind_a_new_restore_fence(pair, disposable_databases, monkeypatch):
    src, _ = pair
    plan, e, now = sample("formation")
    j.claim(src, plan, e, now)
    data = recovery.capture(src, plan.account)
    pin = sha256(data).hexdigest()
    other = plan.model_copy(update={"account": UUID(int=203)})
    snapshot = e.model_copy(update=dict(plan_hash=fingerprint(other), account=other.account))
    dsn = disposable_databases()
    with (psycopg.connect(dsn, autocommit=True) as writer, psycopg.connect(dsn, autocommit=True) as dst):
        j.initialize(dst)
        writer.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        execute = psycopg.Connection.execute

        def interleave(connection, sql, *args, **kwargs):
            result = execute(connection, sql, *args, **kwargs)
            if connection is writer and "pg_try_advisory_xact_lock" in sql:
                # The first statement already acquired a snapshot. A stale
                # snapshot would miss a new restore for a different account.
                recovery.restore(dst, plan.account, data, pin)
            return result

        monkeypatch.setattr(psycopg.Connection, "execute", interleave)
        with pytest.raises(ValueError):
            j.claim(writer, other, snapshot, now)
        assert dst.execute("SELECT account FROM roth_sim.openings").fetchall() == [(plan.account,)]
