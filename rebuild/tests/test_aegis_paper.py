"""Aegis formation through the isolated approval, claim, fill and recovery machinery."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import aegis_max, aegis_paper as engine, execution, paper_coordination, paper_morning
from stocker_batch import rc1_approval, rc1_supervised, testudo_source
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_rc1_approval import journal
from test_testudo_engine import setup


def test_issuer_quarantine_also_blocks_topups_but_preserves_exits(monkeypatch):
    terms = dict(account=dict(balances={"ABC": "5"}), legs=[dict(symbol="ABC", notional="100")])
    market = SimpleNamespace(securities={"sid": SimpleNamespace(ticker="ABC", issuer_id="SEC_CIK:18")})
    monkeypatch.setattr(engine.rc1_admission, "validate", lambda proposal: {})
    engine._issuers(terms, market)
    with pytest.raises(PaperReadBlocked):
        engine._issuers(terms, market, ("ABC",))
    terms["legs"] = [dict(symbol="ABC", shares="5")]
    engine._issuers(terms, market, ("ABC",))
    _, mandate, close = case(monkeypatch)
    assert engine._seal(mandate, close) != engine._seal(mandate, replace(close, quarantined=("AAA",)))


def test_issuer_comparison_keeps_the_native_admission_mandatory(monkeypatch):
    terms = dict(account=dict(balances={}), legs=[dict(symbol="ABC", notional="100")])
    row = SimpleNamespace(ticker="ABC", issuer_id="SEC_CIK:12345")
    market = SimpleNamespace(securities={"sid": row})
    resolved = {"ABC": "SEC_CIK:0000012345"}
    monkeypatch.setattr(engine.rc1_admission, "validate", lambda proposal: resolved)
    engine._issuers(terms, market)
    for mismatch in ("SEC_CIK:12346", "SEC_CIK:", "SEC_CIK:0", "SEC_CIK:12345 "):
        row.issuer_id = mismatch
        with pytest.raises(PaperReadBlocked):
            engine._issuers(terms, market)
    row.issuer_id = "SID:abc"
    engine._issuers(terms, market)
    resolved.clear()
    with pytest.raises(PaperReadBlocked):
        engine._issuers(terms, market)


@pytest.mark.parametrize("field", ["asset_id", "exchange", "composite", "share_class", "session", "issuer", "sid"])
def test_successor_is_specific_to_one_native_listing_and_opening(monkeypatch, field):
    listing = dict(exchange="NYSE", ticker="FTI", asset_id="3da39dd1-747d-4b23-99ab-e59c22a69ab7")
    decision = dict(composite="BBG00DL8NMV2", share_class="BBG00DL8NMT5")
    proof = dict(bindings={"FTI": dict(asset=listing, decision=decision)})
    terms = dict(session="2026-12-29", account=dict(balances={}), issuer_admission=proof,
                 legs=[dict(symbol="FTI", notional="100")])
    row = SimpleNamespace(ticker="FTI", issuer_id="SEC_CIK:1135152")
    market = SimpleNamespace(securities={"13303": row})
    resolved = {"FTI": "SEC_CIK:0001681459"}
    monkeypatch.setattr(engine.rc1_admission, "validate", lambda proposal: resolved)
    engine._issuers(terms, market)
    assert terms.pop("issuer_succession")["current"] == resolved["FTI"]
    later = dict(terms, session="2027-01-04", aegis_paper="continuation/1", aegis_series="e" * 64)
    engine._issuers(later, market)
    assert later["issuer_succession"]["current"] == resolved["FTI"]
    if field in listing:
        listing[field] = "different"
    elif field in decision:
        decision[field] = "different"
    elif field == "issuer":
        resolved["FTI"] = "SEC_CIK:0001135152"
    elif field == "sid":
        market.securities = {"123": row}
    else:
        terms["session"] = "2026-12-30"
    with pytest.raises(PaperReadBlocked):
        engine._issuers(terms, market)


def case(monkeypatch, *, collision=False, target=.375):
    broker, fixture = setup(monkeypatch, collision=collision)
    day = broker.session
    with testudo_source.locked(fixture.source, day) as saved:
        reading = aegis_max.Reading(saved.market.session, day, 60, 40, True, True, True, 1., target, 1., .20)
        close = engine.Close(reading, saved.state.portfolio, saved.market, saved.marks, saved.instruments,
                             saved.nav, fixture.source.tip, saved.parent, saved.receipt)
    mandate = engine.Mandate(broker.account_id, fixture.source.bill, day, day, broker.cash)
    return broker, mandate, close


def test_first_formation_keeps_continuous_target_and_rechecks_source(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate
    seen = []
    execute = engine.rc1_auto_open.execute

    def capture(*params):
        seen.append(params[2])
        return execute(*params)

    monkeypatch.setattr(engine.rc1_auto_open, "execute", capture)
    day = broker.session
    assert engine.opening(*args, close, "planning") == dict(status="verified", opening=str(day), filled=4)
    assert [(r["symbol"], Decimal(r["notional"])) for r in broker.accepted.values()] == [
        ("DDD", Decimal("186.50")), ("AAA", 374), ("BBB", 749), ("BIL", 6249)]
    approval = paper_coordination.find_session_approval(journal, broker.account_id, day)
    selected = rc1_approval.load(journal, broker.account_id, day, approval.approval_id)
    proposal = selected.saved["proposal"]
    assert proposal["exposure"] == "0.375" and proposal["aegis_paper"] == "formation/1"
    assert proposal["request_id"] == close.lineage and proposal["valuation"]["capture"] == close.receipt
    assert "aegis_max" not in proposal and "testudo" not in proposal and not rc1_approval.pending(journal)
    for action in (engine.opening, engine.recover):
        report = dict(status="verified", opening=str(day))
        if action is engine.recover:
            report["filled"] = 4
        assert action(*args, close, "planning") == report
        with pytest.raises(PaperReadBlocked, match="AEGIS_PAPER_HELD"):
            action(*args, replace(close, receipt="9" * 64), "planning")
    route, = seen
    with pytest.raises(PaperReadBlocked, match="AEGIS_PAPER_HELD"):
        route.read(close.reading.session, route.verified.account, None)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_EXECUTION_HELD"):
        rc1_supervised.run(journal, broker, "open", day, selected.saved["preview_digest"], route)
    assert len(broker.accepted) == 4
    # Even a verified timestamp cannot stand in for a lost receipt in the disposable journal.
    assert journal.execute(f"DELETE FROM {execution.INTENTS} WHERE security_id='BIL'").rowcount == 1
    with pytest.raises(PaperReadBlocked):
        engine.recover(*args, close, "planning")


def test_preflight_no_binding_or_trading(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"
    day = broker.session
    opening = closing_calendar(day).session_open(day).to_pydatetime()
    now = opening + timedelta(minutes=2)
    original = broker.request

    def timed(path, **kwargs):
        assert not kwargs.get("order")
        row = original(path, **kwargs)
        if path == "/v2/clock":
            row.update(timestamp=now.isoformat(), next_open=opening.isoformat(), is_open=now >= opening)
        return row

    monkeypatch.setattr(broker, "request", timed)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_REHEARSAL_CLOCK_INVALID"):
        engine.preflight(*args)
    now = opening - timedelta(minutes=50)
    assert engine.preflight(*args) == dict(status="ready", opening=str(day), exposure="0.375", purchases=4)
    tiny = replace(close, reading=replace(close.reading, target=0.0001))
    assert engine.preflight(*args[:4], tiny, "planning") == dict(
        status="ready", opening=str(day), exposure="0.0001", proposed=4, purchases=1)
    with monkeypatch.context() as changed:
        current = broker.snapshot()
        changed.setattr(engine.v3_broker, "observe", lambda *a: replace(current, activity=(object(),)))
        with pytest.raises(PaperReadBlocked, match="AEGIS_PAPER_HELD"):
            engine.preflight(*args)
    with pytest.raises(PaperReadBlocked, match="PAPER_MARKET_WINDOW_ELAPSED"):
        engine.opening(*args)
    broker.multiplier = "2"
    with pytest.raises(PaperReadBlocked, match="RC1_BUYING_POWER_INVALID"):
        engine.preflight(*args)
    assert not broker.accepted and not rc1_approval._journal(journal, broker.account_id)


@pytest.mark.parametrize("fault", ["issuer", "cash", "window", "bill", "voters", "stale", "approval", "revoke"])
def test_no_implicit_authority(journal, monkeypatch, fault):
    broker, mandate, close = case(monkeypatch, collision=fault == "issuer")
    if fault == "cash":
        mandate = replace(mandate, cash=mandate.cash - 1)
    if fault == "window":
        mandate = replace(mandate, last=mandate.last + timedelta(days=1))
    if fault == "bill":
        mandate = replace(mandate, bill=UUID(int=998))
    if fault == "voters":
        close = replace(close, reading=replace(close.reading, voters=59))
    if fault == "stale":
        close = replace(close, reading=replace(close.reading, session=mandate.first))

    def authorize(db):
        if fault == "revoke" and paper_coordination.find_session_approval(db, broker.account_id, broker.session):
            return None
        return mandate if fault != "approval" else None

    with pytest.raises(PaperReadBlocked):
        engine.opening(journal, broker, mandate, authorize, close, "planning")
    assert not broker.accepted


def test_withdraw_after_first_claim(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)

    def authorize(db):
        return None if db.execute(f"SELECT 1 FROM {paper_coordination.CLAIMS}").fetchone() else mandate

    result = engine.opening(journal, broker, mandate, authorize, close, "planning")
    assert result["status"] == "blocked" and not broker.accepted
    assert not journal.execute(f"SELECT FROM {paper_coordination.CLAIMS}").fetchall()
    with pytest.raises(PaperReadBlocked):
        engine.opening(journal, broker, mandate, lambda _: mandate, close, "planning")
    assert not broker.accepted


def test_unknown_never_retransmitted(journal, monkeypatch):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"
    broker.interrupt = 1
    with pytest.raises(SystemExit):
        engine.opening(*args)
    order_id, = broker.accepted
    with pytest.raises(PaperReadBlocked):
        engine.opening(*args)
    result = engine.recover(*args)
    assert result["status"] == "reconciled" and result["client_order_id"] == order_id
    assert (result["filled"], result["purchases"], result["unknown_orders"]) == (1, 4, 0)
    assert broker.lookups == [order_id]
    with pytest.raises(PaperReadBlocked):
        engine.recover(*args)
    with pytest.raises(PaperReadBlocked):
        engine.opening(*args)
    assert list(broker.accepted) == [order_id]


@pytest.mark.parametrize("lost_ack", [True, False])
def test_complete_fills_after_interruption_require_exact_broker_state(journal, monkeypatch, lost_ack):
    broker, mandate, close = case(monkeypatch)
    args = journal, broker, mandate, lambda _: mandate, close, "planning"

    def interrupted(*args):
        raise SystemExit(74)

    with monkeypatch.context() as stop:
        if lost_ack:
            broker.interrupt = 4
        else:
            stop.setattr(rc1_supervised, "_verify", interrupted)
        with pytest.raises(SystemExit):
            engine.opening(*args)
    ids = list(broker.accepted)
    assert len(ids) == 4
    original = broker.request

    def reads_only(path, **kwargs):
        assert not kwargs.get("order")
        return original(path, **kwargs)

    monkeypatch.setattr(broker, "request", reads_only)
    broker.cash += 1
    with pytest.raises(PaperReadBlocked):
        engine.recover(*args)
    assert rc1_approval.pending(journal) == [broker.session]
    broker.cash -= 1
    result = engine.recover(*args)
    assert result == dict(status="verified", opening=str(broker.session), filled=4)
    assert list(broker.accepted) == ids and broker.lookups == ([ids[-1]] if lost_ack else [])
    assert not rc1_approval.pending(journal)
