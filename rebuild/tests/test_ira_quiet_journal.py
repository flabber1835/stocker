"""A post-cutoff, no-send fact must remain distinct from an ordinary claim on replay."""

from datetime import timedelta, timezone
from decimal import Decimal as D
from hashlib import sha256
import json
from uuid import UUID

import psycopg
import pytest

from aegis_ira import guard, guard_journal as j, guard_recovery as recovery
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_capital import formation, following
from test_ira_execution import NOW, POSITIONS


MS = timedelta(milliseconds=1)
US = timedelta(microseconds=1)


def sample():
    _, prior, initial = formation()
    plan, e, _ = following(prior, initial, D("2.10"))
    plan = plan.model_copy(update=dict(settled=D(0), lineage="b" * 64))
    _, t = guard.opening_window(plan.close, plan.opening)
    holdings = tuple(h.model_copy(update=dict(observed=t)) for h in e.inventory)
    evidence = e.model_copy(update=dict(plan_hash=guard.fingerprint(plan), observed=t, inventory=holdings,
                                        lineage=plan.lineage, restored_lineage=plan.lineage, settled=D(0)))
    return dict(plan=plan, evidence=evidence, issued=t + 2000*MS, prior=prior, anchor="c" * 64, shared="d" * 64,
                inputs="e" * 64, issuers="f" * 64, first=(t + 100*MS, t + 450*MS),
                second=(t + 700*MS, t + 1050*MS), received=t + 1400*MS)


def test_exact_cutoff_and_two_seconds_are_valid_only_for_no_send():
    args = sample()
    event = j._quiet_stage(**args)
    assert event.requests == () and event.recovery is None
    assert event.issued - event.evidence.observed == guard.EVIDENCE_AGE
    assert event.quiet.prior == guard.fingerprint(args["prior"]) and event.quiet.anchor == args["anchor"]
    assert guard.evaluate(event.plan, event.evidence, event.issued).reason == "window"
    assert j._verify_quiet(j.Stage.model_validate_json(event.model_dump_json())) is None
    assert j._verify_quiet(event, args["prior"]) is None


@pytest.mark.parametrize("fault", [
    "early", "stale", "stale_holding", "before_observed", "zero_interval", "overlap",
    "before_clock", "future", "naive", "non_utc", "closed", "exact_bell", "holiday",
])
def test_bound_stage_rechecks_actual_clock_and_both_sweeps(fault):
    args = sample()
    p, e = args["plan"], args["evidence"]
    start = e.observed
    if fault == "early":
        args["evidence"] = e.model_copy(update=dict(observed=start - US))
        args["issued"] -= US
    elif fault == "stale":
        args["issued"] += US
    elif fault == "stale_holding":
        args["evidence"] = e.model_copy(update=dict(
            inventory=(e.inventory[0].model_copy(update=dict(observed=start - US)), *e.inventory[1:])))
    elif fault == "before_observed":
        args["first"] = start - US, args["first"][1]
    elif fault == "zero_interval":
        args["first"] = start, start
    elif fault == "overlap":
        args["second"] = args["first"][1] - US, args["second"][1]
    elif fault == "before_clock":
        args["received"] = args["second"][1] - US
    elif fault == "future":
        args["received"] = args["issued"] + US
    elif fault == "naive":
        args["first"] = args["first"][0].replace(tzinfo=None), args["first"][1]
    elif fault == "non_utc":
        args["received"] = args["received"].astimezone(timezone(timedelta(hours=-5)))
    elif fault == "closed":
        args["evidence"] = e.model_copy(update=dict(market_open=False))
    elif fault == "exact_bell":
        shift = closing_calendar(p.close).session_close(p.opening).to_pydatetime() - args["issued"]
        for name in ("first", "second"):
            args[name] = tuple(t + shift for t in args[name])
        for name in ("received", "issued"):
            args[name] += shift
        holdings = tuple(h.model_copy(update=dict(observed=start + shift)) for h in e.inventory)
        args["evidence"] = e.model_copy(update=dict(observed=start + shift, inventory=holdings))
    else:
        args["plan"] = p.model_copy(update=dict(opening=p.opening - timedelta(days=1)))
        args["evidence"] = e.model_copy(update=dict(plan_hash=guard.fingerprint(args["plan"])))
    with pytest.raises(ValueError):
        j._quiet_stage(**args)


@pytest.mark.parametrize("change", [
    dict(open_orders=1), dict(trading=True), dict(held=False), dict(incident=True), dict(exclusive=False),
    dict(pending_transfer=True), dict(commitments=None), dict(settled=None), dict(settled=D("0.01")),
    dict(independent_close=False), dict(restored_lineage="1"*64), dict(plan_hash="1"*64), dict(multiplier=2),
    dict(reconciled=False), dict(cash=D("2.11")), dict(power=D("2.11")),
])
def test_no_send_still_requires_ordinary_account_safeguards(change):
    args = sample()
    args["evidence"] = args["evidence"].model_copy(update=change)
    with pytest.raises(ValueError):
        j._quiet_stage(**args)


@pytest.mark.parametrize("key", ["anchor", "shared", "inputs", "issuers"])
def test_pins_cannot_be_empty_or_replaced(key):
    args = sample()
    event = j._quiet_stage(**args)
    with pytest.raises(ValueError):
        j._quiet_stage(**(args | {key: "0" * 64}))
    with pytest.raises(ValueError):
        j._verify_quiet(event.model_copy(update=dict(quiet=event.quiet.model_copy(update={key: "1"*64}))))


def test_proof_binds_even_otherwise_valid_time_and_evidence_changes():
    args = sample()
    event = j._quiet_stage(**args)
    for changes in (dict(issued=event.issued - US), dict(received=event.quiet.received + US),
                    dict(evidence=event.evidence.model_copy(update=dict(inventory=event.evidence.inventory[::-1])))):
        valid = j._quiet_stage(**(args | changes))
        edited = json.loads(valid.model_dump_json())
        edited["quiet"]["binding"] = event.quiet.binding
        with pytest.raises(ValueError):
            j._verify_quiet(j.Stage.model_validate_json(canonical_json(edited)), args["prior"])


def test_even_a_rehashed_event_may_not_create_an_intent_or_adjustment():
    args = sample()
    event = j._quiet_stage(**args)
    review = j.Recovery(previous=event.quiet.prior, current=event.evidence.plan_hash, proof="1"*64,
                        cash=event.plan.cash, settled=event.plan.cash, activities=())
    for changes in (dict(requests=("1"*64,)), dict(recovery=review)):
        edited = event.model_copy(update=changes)
        proof = event.quiet.model_copy(update=dict(binding=j._quiet_binding(edited)))
        with pytest.raises(ValueError):
            j._verify_quiet(edited.model_copy(update=dict(quiet=proof)), args["prior"])


@pytest.mark.parametrize("change", [
    dict(account=UUID(int=999)), dict(exposure=D(1)), dict(commitments=D("0.01")),
    dict(reuse_posted=False), dict(cash=D("10000.11"), power=D("10000.11")), dict(power=D("10000.11")),
    dict(opening=NOW.date() - timedelta(days=1)),
])
def test_recomputed_binding_cannot_hide_a_different_predecessor(change):
    args = sample()
    args["prior"] = args["prior"].model_copy(update=change)
    with pytest.raises(ValueError):
        j._quiet_stage(**args)


@pytest.mark.parametrize("change", [dict(buy=D(10)), dict(sell=D(1)), dict(start=D(0))])
def test_recomputed_binding_cannot_admit_any_action(change):
    args = sample()
    p = args["plan"]
    args["plan"] = p.model_copy(update=dict(lines=(p.lines[0].model_copy(update=change), *p.lines[1:])))
    args["evidence"] = args["evidence"].model_copy(update=dict(plan_hash=guard.fingerprint(args["plan"])))
    with pytest.raises(ValueError):
        j._quiet_stage(**args)


def test_append_and_replay_never_issue_even_one_more_intent(disposable_databases):
    args = sample()
    prior, plan = args["prior"], args["plan"]
    event = j._quiet_stage(**args)
    with (psycopg.connect(disposable_databases(), autocommit=True) as src,
          psycopg.connect(disposable_databases(), autocommit=True) as dst):
        j.initialize(src)
        j.initialize(dst)

        def append():
            with j._write(src, plan.account):
                return j._quiet(src, event)

        with pytest.raises(ValueError):
            append()  # Not a way to create a first session.
        commands = j.claim(src, prior, formation()[2], NOW)
        for i, cmd in enumerate(commands):
            with pytest.raises(ValueError):
                append()  # Includes the case where just one intent remains unresolved.
            j.reconcile(src, cmd, "filled", broker=UUID(int=300+i), quantity=POSITIONS[cmd.asset, cmd.symbol],
                        gross=cmd.size, fee=D(0), filled=NOW)
        assert append() == ()
        assert j.lookup(src, plan) == ()
        data = recovery.capture(src, plan.account)
        assert "quiet" not in json.loads(data)["history"][0]
        with pytest.raises(ValueError):
            append()
        assert recovery.capture(src, plan.account) == data
        digest = sha256(data).hexdigest()
        with pytest.raises(ValueError):
            recovery.restore(dst, plan.account, data, digest)  # Standalone guard cannot opt in.
        assert dst.execute("SELECT count(*) FROM roth_sim.history").fetchone() == (0,)
        image = recovery._Image.model_validate_json(data)
        with j._write(dst, plan.account):
            recovery._restore_locked(dst, plan.account, image, data, digest, compound=True)
        assert j.lookup(dst, plan) == ()
        assert dst.execute("SELECT count(*) FROM roth_sim.intents").fetchone() == (len(commands),)
        assert dst.execute("SELECT issued FROM roth_sim.openings WHERE stage='idle'").fetchone() == (event.issued,)
        with pytest.raises(ValueError), j._write(dst, plan.account):
            pytest.fail("restore must stay fenced")
        src.execute("UPDATE roth_sim.history SET event=event-'quiet' WHERE event ? 'quiet'")
        with pytest.raises(ValueError):
            recovery.capture(src, plan.account)
