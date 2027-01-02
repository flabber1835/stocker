"""Synthetic histories only. No trade, transfer, persistence or broker interface."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from aegis_ira import suspension_study as study


START = datetime(2027, 1, 4, 14, 32, tzinfo=UTC)
SECOND = timedelta(seconds=1)
SCOPE = study.Scope(account=UUID(int=1), epoch=UUID(int=2), mandate="a"*64, opening_plan="b"*64)
NEXT = SCOPE.model_copy(update=dict(epoch=UUID(int=3), opening_plan="c"*64))


def _step(prior=None, phase="start", cash="1000", *, scope=SCOPE, rows=(), at=None, **changes):
    since = prior.second.at if prior else START - timedelta(minutes=6)
    at = at or (since + 10*SECOND if prior else START)
    owner = None
    if phase in ("start", "resume"):
        owner = study.Confirmation(scope=scope, purpose=phase, at=at - SECOND, settled=D(cash),
                                   exclusive_control=True, no_automatic_transfers=True,
                                   no_pending_transfers=True, wait_for_suspension=True, approved=True)
    ledger = tuple(study.Activity(key=key, kind=kind, amount=D(amount), at=at - (len(rows)-i)*SECOND)
                   for i, (key, kind, amount) in enumerate(rows))
    facts = dict(scope=scope, since=since, cash=D(cash), power=D(cash), settled=D(cash), commitments=D(0),
                 pending_in=None, pending_out=None, transfer_planned=False, orders_resolved=True,
                 no_positions=True, activities=ledger)
    facts.update(changes)
    return study.Step(sequence=prior.sequence + 1 if prior else 1, previous=study.digest(prior) if prior else None,
                      phase=phase, first=study.Read(at=at, facts=study.Facts(**facts)),
                      second=study.Read(at=at + SECOND, facts=study.Facts(**facts)),
                      ledger=ledger, owner=owner, initiated=since + SECOND if phase == "transfer" else None)


def _result(*history, expected=None, now=None):
    tip = history[-1]
    result = study.compare(SCOPE, history, expected=expected or study.digest(tip), now=now or tip.second.at)
    assert result.held and not result.trading
    return result.finding


def test_invisible_transfer_risk_is_identical_even_after_a_reconciled_buy():
    assert _result(_step(pending_in=D(0), pending_out=D(0))) == "explicit_zero"
    start = _step()
    purchase = _step(start, "observe", "100", rows=(("order::1", "BUY", "900"),), no_positions=False)
    pin = study.digest(purchase)
    saved = tuple(step.model_dump_json() for step in (start, purchase))
    # The unseen movement is known only to the test designer. No reader can identify it.
    for hidden in (0, 300, -300):
        replay = tuple(study.Step.model_validate_json(raw) for raw in saved)
        assert _result(*replay, expected=pin) == "agreement"
        if hidden < 0:
            assert replay[-1].second.facts.cash + hidden == -200
        visible = _step(replay[-1], "observe", "100", pending_in=D(max(0, hidden)),
                        pending_out=D(max(0, -hidden)), no_positions=False)
        assert _result(*replay, visible) == ("stopped" if hidden else "explicit_zero")
        if hidden:
            clear = _step(visible, "observe", "100", pending_in=D(0), pending_out=D(0), no_positions=False)
            assert _result(*replay, visible, clear) == "stopped"


@pytest.mark.parametrize("changes", [
    dict(pending_in=D(0)), dict(pending_out=D(0)), dict(pending_in=D(1)), dict(pending_out=D(1)),
    dict(pending_in=D(1), pending_out=D(0)), dict(pending_in=D(0), pending_out=D(1)),
    dict(pending_in=D(1), pending_out=D(1)),
    dict(transfer_planned=True), dict(orders_resolved=False), dict(commitments=D(".01")),
    dict(settled=D("999.99")), dict(power=D("1000.01")), dict(no_positions=False),
])
def test_agreement_cannot_replace_other_evidence(changes):
    assert _result(_step(**changes)) == "stopped"


@pytest.mark.parametrize("change", [
    dict(exclusive_control=False), dict(no_automatic_transfers=False), dict(wait_for_suspension=False),
    dict(no_pending_transfers=False), dict(approved=False), dict(purpose="resume"), dict(scope=NEXT),
    dict(settled=D("1000.01")), dict(at=START + SECOND), dict(at=START + SECOND - timedelta(minutes=5)),
])
def test_start_confirmation_is_scoped_fresh_and_explicit(change):
    start = _step()
    assert _result(start.model_copy(update={"owner": start.owner.model_copy(update=change)})) == "stopped"


def test_pair_and_coverage_gaps_or_an_operator_stop_terminate_the_trace():
    start = _step()
    expiring = start.owner.model_copy(update=dict(at=START + 2*SECOND - timedelta(minutes=5)))
    last_second = start.model_copy(update=dict(owner=expiring))
    assert _result(last_second) == "agreement"
    assert _result(last_second, now=START + 2*SECOND) == "stopped"
    second = _step(start, "observe", at=START + timedelta(days=1))
    assert _result(start, second) == "agreement"
    assert _result(start, second, now=second.first.at + 2*SECOND) == "agreement"
    for now in (second.first.at, second.first.at + 2*SECOND + timedelta(microseconds=1)):
        assert _result(start, second, now=now) == "stopped"
    conflict = _step(start, "observe", pending_out=D(1), at=second.first.at)
    late = second.second.model_copy(update={"at": second.first.at + 3*SECOND})
    for edit in (dict(sequence=3), dict(previous="0"*64), dict(second=conflict.second),
                 dict(second=second.first), dict(second=late)):
        assert _result(start, second.model_copy(update=edit)) == "stopped"
    for offset in (SECOND, -SECOND):
        assert _result(start, _step(start, "observe", since=start.second.at + offset)) == "stopped"
    for change in (dict(account=UUID(int=4)), dict(epoch=NEXT.epoch), dict(mandate="d"*64), dict(opening_plan="d"*64)):
        assert _result(start, _step(start, "observe", scope=SCOPE.model_copy(update=change))) == "stopped"
    for stopped in (_step(start, "stop"), _step(start, "observe", pending_in=D(1))):
        assert _result(start, stopped, _step(stopped, "observe")) == "stopped"


def test_disjoint_restart_needs_the_full_history_and_the_independent_tip():
    start = _step()
    rows = (("buy::1", "BUY", "100"), ("sale::1", "SELL", "130"), ("fee::1", "FEE", "0.01"))
    later = _step(start, "observe", "1029.99", rows=rows)
    pin = study.digest(later)
    raw = [item.model_dump_json() for item in (start, later)]
    first, second = (study.Step.model_validate_json(item) for item in raw)
    assert first is not start and second.first.facts is not later.first.facts
    assert _result(first, second, expected=pin) == "agreement"
    fork = _step(start, "observe", "1029.99", rows=(rows[0], ("sale::2", "SELL", "130"), rows[2]))
    for trace in ((second,), (first,), (first, fork), (_step(pending_in=D(0), pending_out=D(0)), second)):
        assert _result(*trace, expected=pin) == "stopped"
    assert _result(first, second, expected=study.digest(first)) == "stopped"
    assert study.compare(SCOPE, (first, second), expected=None, now=second.second.at).finding == "stopped"


def test_identical_funds_cannot_hide_unexpected_or_repeated_activity():
    start = _step()
    rows = (("buy::1", "BUY", "900"), ("fee::1", "FEE", "0.01"))
    buy = _step(start, "observe", "99.99", rows=rows, no_positions=False)
    assert _result(start, buy) == "agreement"
    assert _result(start, buy.model_copy(update=dict(ledger=buy.ledger[:1]))) == "stopped"
    assert _result(start, buy, _step(buy, "observe", "99.98", rows=rows[1:])) == "stopped"
    for bad in (_step(start, "observe", "1000.01"), _step(start, "observe", "999.99"),
                _step(start, "observe", rows=(("in", "CSD", 1), ("out", "CSW", 1))),
                _step(start, "observe", rows=(("buy", "BUY", 1001), ("credit", "DIV", 1001)))):
        assert _result(start, bad) == "stopped"


@pytest.mark.parametrize("kind,cash", [("CSW", "700"), ("CSD", "1300")])
def test_only_acknowledged_suspension_then_settlement_and_fresh_approval_can_resume(kind, cash):
    start = _step()
    rows = (("bank::1", kind, "300"),)
    assert _result(start, _step(start, "transfer", cash, rows=rows)) == "stopped"
    pause = _step(start, "suspend")
    assert _result(start, _step(start, "suspend", orders_resolved=False)) == "stopped"
    assert _result(start, pause) == "suspended"
    assert _result(start, pause, _step(pause, "observe")) == "stopped"
    assert _result(start, pause, _step(pause, "resume", scope=NEXT)) == "stopped"
    moved = _step(pause, "transfer", cash, rows=rows)
    assert _result(start, pause, moved) == "reconciled"
    for when in (pause.second.at, moved.ledger[0].at, None):
        assert _result(start, pause, moved.model_copy(update={"initiated": when})) == "stopped"
    resumed = _step(moved, "resume", cash, scope=NEXT)
    trace = (start, pause, moved)
    assert _result(*trace, resumed, _step(resumed, "observe", cash, scope=NEXT)) == "agreement"
    for bad in (_step(moved, "resume", cash), _step(moved, "resume", "1000", scope=NEXT),
                resumed.model_copy(update={"owner": None}), resumed.model_copy(update={"owner": start.owner}),
                _step(moved, "resume", cash, scope=NEXT.model_copy(update=dict(account=UUID(int=4))))):
        assert _result(*trace, bad) == "stopped"


def test_second_resumption_cannot_recycle_the_original_epoch():
    start = _step()
    pause = _step(start, "suspend")
    withdrawal = _step(pause, "transfer", "700", rows=(("bank::1", "CSW", "300"),))
    resumed = _step(withdrawal, "resume", "700", scope=NEXT)
    again = _step(resumed, "suspend", "700", scope=NEXT)
    deposit = _step(again, "transfer", scope=NEXT, rows=(("bank::2", "CSD", "300"),))
    history = (start, pause, withdrawal, resumed, again, deposit)
    fresh = SCOPE.model_copy(update=dict(epoch=UUID(int=4), opening_plan="d"*64))
    recycled = fresh.model_copy(update=dict(epoch=SCOPE.epoch))
    assert _result(*history, _step(deposit, "resume", scope=fresh)) == "agreement"
    assert _result(*history, _step(deposit, "resume", scope=recycled)) == "stopped"
