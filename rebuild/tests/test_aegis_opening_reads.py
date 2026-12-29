"""Max approval, dispatch and verification remain independent for each new session."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import aegis_paper as engine, aegis_payments, paper_coordination, rc1_paper_check
from stocker_batch import execution, rc1_supervised, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _args, _following, _opening, _start
from test_aegis_settlement import _credit, _earned, _observe
from test_rc1_approval import journal


def _monday(db, patch, *, rotate=False, target=.375):
    broker, mandate, close = _start(db, patch, target=target)
    close = _following(broker, close, target, rotate=rotate)
    _advance(broker, patch)
    assert broker.session - close.reading.session == timedelta(days=3)
    return broker, mandate, close


@pytest.mark.parametrize("change", [None, "prior", "weekend", "position", "activity"])
def test_premarket_checks_prior_and_brackets_current_state(journal, monkeypatch, change):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch, preflight=True)
    prior = close.reading.session
    reads, events = Counter(), []
    history, live = v3_broker.activity_history, v3_broker.observe
    verify = rc1_paper_check.verify_assets
    if change == "prior":
        broker.history[prior] = broker.history[prior][:-1]
    if change == "weekend":
        broker.history[prior + timedelta(days=2)] = broker.history[prior][:1]

    def posted(client, day):
        reads[day] += 1
        return history(client, day)

    def observe(client, account, day, **kw):
        assert account == mandate.paper and day == broker.session
        events.append("live")
        current = live(client, account, day, **kw)
        if "assets" in events and change == "activity":
            return replace(current, activity=broker.history[prior][:1])
        return current

    def assets(*args, **kw):
        events.append("assets")
        verify(*args, **kw)
        if change == "position":
            broker.held["AAA"] += Decimal("0.000000001")

    monkeypatch.setattr(v3_broker, "activity_history", posted)
    monkeypatch.setattr(v3_broker, "observe", observe)
    monkeypatch.setattr(rc1_paper_check, "verify_assets", assets)
    args = _args(journal, broker, mandate, close)
    if change:
        with pytest.raises(PaperReadBlocked):
            engine.preflight(*args)
    else:
        assert engine.preflight(*args)["status"] == "ready"
        assert reads == {prior + timedelta(days=i): 1 for i in range(3)}
        assert events == ["live", "live", "assets", "live"]
    assert not paper_coordination.find_session_approval(journal, mandate.paper, broker.session)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("case", ["quiet", "rotate", "entitlement", "fractional", "wrong_approval"])
def test_only_fresh_plain_quiet_approval_reuses_asset_sweep(journal, monkeypatch, case):
    target = .0001 if case == "fractional" else .375
    broker, mandate, close = _monday(journal, monkeypatch, rotate=case == "rotate", target=target)
    if case == "entitlement":
        term = aegis_payments.Dividend(symbol="BBB", asset=broker.assets["BBB"], session=str(broker.session),
                                      payable=str(broker.session + timedelta(days=1)), fingerprint="1"*64,
                                      rate="1", action=UUID(int=7123))
        close = replace(close, dividends=(term,))
    if case == "wrong_approval":
        run = rc1_supervised.run

        def mismatch(db, client, *args):
            client.max_checked_approval = "other"
            return run(db, client, *args)

        monkeypatch.setattr(rc1_supervised, "run", mismatch)
    counts, sweeps, progress, plans = Counter(), [], [], []
    read, verify = v3_broker.activity_history, rc1_paper_check.verify_assets
    check, build = rc1_supervised._progress, engine._proposal

    def history(client, day):
        counts[day] += 1
        return read(client, day)

    def assets(*args, **kwargs):
        sweeps.append(len(broker.accepted))
        return verify(*args, **kwargs)

    def observe(*args, **kwargs):
        progress.append(bool(kwargs.get("final")))
        return check(*args, **kwargs)

    def proposal(*args):
        saved = build(*args)
        plans.append(saved["request_id"])
        return saved

    monkeypatch.setattr(v3_broker, "activity_history", history)
    monkeypatch.setattr(rc1_paper_check, "verify_assets", assets)
    monkeypatch.setattr(rc1_supervised, "_progress", observe)
    monkeypatch.setattr(engine, "_proposal", proposal)
    before = len(broker.accepted)
    result = _opening(journal, broker, mandate, close)
    assert result["status"] == "verified" and len(plans) == 3 and len(set(plans)) == 1
    assert result["filled"] == (2 if case == "rotate" else 0)
    assert sweeps == [before] * (1 if case == "quiet" else 2)
    assert progress[-2:] == [False, True]
    assert counts == {close.reading.session + timedelta(days=i): 3 for i in range(3)}
    if case == "quiet":
        assert journal.execute(f"""
            SELECT result->>'status' FROM {execution.PREFLIGHT} WHERE target_session=%s
        """, (broker.session,)).fetchall() == [("no_trade",)]


def test_adjusted_cash_keeps_independent_replay_and_sweeps(journal, monkeypatch):
    broker, mandate, previous, right = _earned(journal, monkeypatch)
    close = _following(broker, previous, .375)
    _advance(broker, monkeypatch)
    _observe(broker, monkeypatch, [_credit(right, broker.session)])
    broker.cash += right.gross
    calls = []
    read, verify = v3_broker.activity_history, rc1_paper_check.verify_assets

    def history(client, day):
        calls.append(day)
        return read(client, day)

    def assets(*args, **kw):
        calls.append("assets")
        return verify(*args, **kw)

    monkeypatch.setattr(v3_broker, "activity_history", history)
    monkeypatch.setattr(rc1_paper_check, "verify_assets", assets)
    result = _opening(journal, broker, mandate, close)
    assert result["status"] == "verified" and result["filled"] == 0
    assert calls[:3] == [close.reading.session, close.reading.session, "assets"]
    assert calls.count("assets") == 2


def test_standalone_observation_keeps_prior_recheck(journal, monkeypatch):
    broker, mandate, close = _monday(journal, monkeypatch)
    read = v3_broker.activity_history
    dates = []

    def posted(client, day):
        dates.append(day)
        return read(client, day)

    monkeypatch.setattr(v3_broker, "activity_history", posted)
    engine.continuation.observe(journal, broker, mandate, close)
    assert dates == [close.reading.session + timedelta(days=i) for i in range(3)] * 2
    assert not paper_coordination.find_session_approval(journal, mandate.paper, broker.session)


@pytest.mark.parametrize("read_number", [2, 3])
def test_changed_history_stops_approval_or_execution(journal, monkeypatch, read_number):
    broker, mandate, close = _monday(journal, monkeypatch)
    read = v3_broker.activity_history
    reads = []

    def history(client, day):
        rows, evidence = read(client, day)
        if day == close.reading.session:
            reads.append(day)
            if len(reads) == read_number:
                return rows[:-1], evidence[:-1]
        return rows, evidence

    monkeypatch.setattr(v3_broker, "activity_history", history)
    with pytest.raises(PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
        _opening(journal, broker, mandate, close)
    approval = paper_coordination.find_session_approval(journal, mandate.paper, broker.session)
    assert bool(approval) == (read_number == 3) and len(broker.accepted) == 4
    assert not journal.execute(f"SELECT 1 FROM {execution.PREFLIGHT} WHERE target_session=%s",
                               (broker.session,)).fetchone()


@pytest.mark.parametrize("build_number", [2, 3])
def test_changed_plan_stops_after_observation_or_at_dispatch(journal, monkeypatch, build_number):
    broker, mandate, close = _monday(journal, monkeypatch, rotate=True)
    build = engine._proposal
    plans = []

    def proposal(*args):
        saved = build(*args)
        plans.append(saved)
        return saved if len(plans) != build_number else dict(saved, request_id="0"*64)

    monkeypatch.setattr(engine, "_proposal", proposal)
    with pytest.raises(PaperReadBlocked, match="RC1_PROPOSAL_CHANGED"):
        _opening(journal, broker, mandate, close)
    assert len(plans) == build_number and len(broker.accepted) == 4
    approval = paper_coordination.find_session_approval(journal, mandate.paper, broker.session)
    assert bool(approval) == (build_number == 3)


@pytest.mark.parametrize("final", [False, True])
def test_quiet_day_cannot_attest_changed_cash(journal, monkeypatch, final):
    broker, mandate, close = _monday(journal, monkeypatch)
    observe = rc1_supervised._progress

    def change(*args, **kw):
        if bool(kw.get("final")) == final:
            broker.cash += Decimal(".01")
        return observe(*args, **kw)

    monkeypatch.setattr(rc1_supervised, "_progress", change)
    if final:
        result = _opening(journal, broker, mandate, close)
        assert result["status"] == "unknown" and result["reason"] == "RC1_OPENING_VERIFICATION_REQUIRED"
    else:
        with pytest.raises(PaperReadBlocked, match="RC1_FILL_DISCREPANCY"):
            _opening(journal, broker, mandate, close)
    assert journal.execute(f"""
        SELECT rc1_verified_at FROM {paper_coordination.APPROVALS} WHERE target_session=%s
    """, (broker.session,)).fetchone() == (None,)
    assert len(broker.accepted) == 4
