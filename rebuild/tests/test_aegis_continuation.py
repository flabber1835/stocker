"""Consecutive approved openings, real journal and synthetic broker only."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
from uuid import UUID

import pytest

from stocker_batch import aegis_paper as engine, execution, paper_coordination, paper_morning
from stocker_batch import rc1_approval, rc1_budget, rc1_fractional_history, testudo_band, v3_broker
from stocker_batch import testudo_execution, testudo_posted
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from stocker_batch.planning import closing_calendar
from stocker_batch.v3_entries import Entry
from test_aegis_paper import case
from test_rc1_admission import reference
from test_rc1_approval import journal
from test_rc1_issuer_reference import COMMON, asset
from test_testudo_account import Offline
from test_testudo_execution import inputs


def _args(db, broker, mandate, close):
    return db, broker, mandate, lambda _: mandate, close, "planning"


def _opening(db, broker, mandate, close):
    return engine.opening(*_args(db, broker, mandate, close))


def _latest(db, broker):
    key = paper_coordination.find_session_approval(db, broker.account_id, broker.session).approval_id
    return rc1_approval.load(db, broker.account_id, broker.session, key), key


def _start(db, monkeypatch, *, recurring=True, target=.375, duplicate=False):
    broker, mandate, close = case(monkeypatch, target=target)
    if recurring:
        mandate = replace(mandate, recurring=True, last=mandate.first + timedelta(days=14))
    if duplicate:
        book = close.portfolio.book
        second = book.holdings[0].model_copy(update=dict(slot=6, shares=D(20), age=50))
        book = book.model_copy(update=dict(holdings=(*book.holdings, second)))
        close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)), nav=close.nav + 200)
    broker.history = {}

    def history(client, day):
        activity = broker.history.get(day, ())
        return [json.loads(row.content) for row in activity], activity

    monkeypatch.setattr(v3_broker, "activity_history", history)
    assert _opening(db, broker, mandate, close)["status"] == "verified"
    return broker, mandate, close


def _following(broker, previous, target, *, rotate=False, band=False, overweight="D"):
    day = broker.session
    cal = closing_calendar(day)
    opening = cal.next_session(day).date()
    reading = replace(previous.reading, session=day, next_open=opening, exposure=previous.reading.target,
                      target=target)
    book = previous.portfolio.book
    lots = [lot.model_copy(update=dict(age=lot.age + 1)) for lot in book.holdings if not lot.exit_reason]
    for entry in book.entries:
        lots.append(lots[0].model_copy(update=dict(slot=entry.slot, security_id=entry.security_id,
                                                  issuer_id=entry.issuer_id, age=0)))
    entries = ()
    if rotate:
        lots[0] = lots[0].model_copy(update=dict(exit_reason="stop"))
        entries = (Entry(slot=2, security_id="C", issuer_id="C", intended=500),)
    prices = {lot.security_id: D(100) for lot in (*lots, *entries)}
    if band:
        prices[overweight] = D(400)
    marks = {sid: mark.model_copy(update=dict(session=day, raw_close=prices.get(sid, D(100))))
             for sid, mark in previous.marks.items() if sid in prices or sid == "BIL"}
    market = previous.market.model_copy(update=dict(session=day, securities={
        s: previous.market.securities[s].model_copy(update=dict(raw_close=p)) for s, p in prices.items()}))
    history = tuple(item.model_copy(update=dict(session=str(stamp.date()))) for item, stamp in zip(
        book.history, cal.sessions_window(day, -4), strict=True))
    book = book.model_copy(update=dict(session=day, cash=D(2000), holdings=tuple(lots), entries=entries,
                                       cooling=(), claims=(), history=history))
    nav = book.cash + sum(lot.shares * prices[lot.security_id] for lot in lots)
    band = testudo_band.propose(book, market.securities, nav, previous.portfolio.elapsed)
    p = previous.portfolio.model_copy(update=dict(book=book, band=band))
    return replace(previous, reading=reading, portfolio=p, market=market, marks=marks, nav=nav,
                   lineage=f"{day.toordinal():064x}", parent=previous.lineage)


def _advance(broker, monkeypatch, *, preflight=False):
    broker.history[broker.session] = broker.snapshot().activity
    cal = closing_calendar(broker.session)
    broker.session = cal.next_session(broker.session).date()
    opening = cal.session_open(broker.session).to_pydatetime()
    now = opening + timedelta(minutes=-20 if preflight else 2)
    broker.timestamp = now.isoformat()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)

    def send(path, **kwargs):
        if path == "/v2/clock":
            return dict(is_open=not preflight, timestamp=broker.timestamp, next_open=opening.isoformat(),
                        next_close=cal.session_close(broker.session).isoformat())
        assert not (preflight and kwargs.get("order"))
        result = Offline.request(broker, path, **kwargs)
        if path == "/v2/orders":
            # This double multiplies units by price without posting to cents.
            broker.cash = round(broker.cash, 2)
        return result

    monkeypatch.setattr(broker, "request", send)


def test_verified_continuation_quiet_resize_and_return(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    assert len(broker.accepted) == 4
    for target, fills in ((.375, 0), (0., 4), (0., 0), (.47291666666666665, 4), (.47291666666666665, 0)):
        previous, _ = _latest(journal, broker)
        close = _following(broker, close, target)
        _advance(broker, monkeypatch)
        before = len(broker.accepted)
        args = _args(journal, broker, mandate, close)
        assert engine.opening(*args) == dict(status="verified", opening=str(broker.session), filled=fills)
        result, key = _latest(journal, broker)
        terms = result.saved["proposal"]
        assert terms["aegis_parent"] == previous.saved["request_id"]
        assert terms["aegis_paper"] == "continuation/1" and D(terms["exposure"]) == D(str(target))
        assert not rc1_approval.pending(journal) and broker.cash >= 0
        assert set(broker.held) == ({"AAA", "BBB", "DDD", "BIL"} if target else {"BIL"})
        assert engine.opening(*args)["status"] == "verified" and engine.recover(*args)["filled"] == fills
        assert len(broker.accepted) == before + fills
        if not fills:
            assert journal.execute(f"""SELECT result->>'status' FROM {execution.PREFLIGHT}
                WHERE target_session=%s""", (broker.session,)).fetchone() == ("no_trade",)
        assert rc1_fractional_history.verified(journal, result, key) is None


def test_rotation_reserves_new_and_retained_issuers(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, .375, rotate=True)
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, close)["filled"] == 2
    assert set(broker.held) == {"BBB", "CCC", "DDD", "BIL"}
    assert [order["side"] for order in list(broker.accepted.values())[-2:]] == ["sell", "buy"]
    terms = _latest(journal, broker)[0].saved["proposal"]
    assert set(terms["issuer_admission"]["bindings"]) == {"AAA", "BBB", "CCC", "DDD"}


def test_conversion_keeps_distinct_episodes_but_sells_one_net_quantity(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch, duplicate=True)
    selected, _ = _latest(journal, broker)
    owner = selected.saved["proposal"]["ownership"]["AAA"]
    assert [e["slot"] for e in owner["episodes"]] == [0, 6]
    before = broker.held["AAA"]
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    first, *rest = close.portfolio.book.holdings
    ending = first.model_copy(update=dict(exit_reason="review"))
    book = close.portfolio.book.model_copy(update=dict(holdings=(ending, *rest)))
    close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)))
    assert _opening(journal, broker, mandate, close)["filled"] == 1
    assert before - broker.held["AAA"] == (before * 10**9 // 3).scaleb(-9)
    selected, _ = _latest(journal, broker)
    assert selected.saved["proposal"]["ownership"]["AAA"]["episodes"] == owner["episodes"][1:]


def test_full_size_native_observations_and_real_request_budget(journal, monkeypatch):
    """Nineteen equities plus a bill, next-day rotation and a full defensive resize."""
    observe = v3_broker.observe
    broker, mandate, close = case(monkeypatch, target=.55)
    monkeypatch.setattr(v3_broker, "observe", observe)
    broker.history = {}
    broker.cash = D("124999.68")
    broker.last_equity = str(broker.cash)
    mandate = replace(mandate, recurring=True, last=mandate.first + timedelta(days=14), cash=broker.cash)
    ids = tuple("ABCDEFGHIJKLMNOPQRS")
    broker.assets = {k * 3: UUID(int=i) for i, k in enumerate((*ids, "T"), 101)}
    broker.assets["BIL"] = mandate.bill
    reference(monkeypatch, broker.assets, paper_morning.utcnow())
    book = close.portfolio.book
    lots = tuple(book.holdings[0].model_copy(update=dict(security_id=k, issuer_id=k, slot=i))
                 for i, k in enumerate(ids))
    book = book.model_copy(update=dict(cash=D(1000), holdings=lots, cooling=(), claims=(), entries=()))
    marks = {k: close.marks["A"].model_copy(update=dict(symbol=k * 3, raw_close=D(100),
                                                      asset_id=broker.assets[k * 3])) for k in (*ids, "T")}
    rows = {k: close.market.securities["A"].model_copy(update=dict(ticker=k * 3, issuer_id=k, raw_close=D(100)))
            for k in (*ids, "T")}
    instruments = {s: (asset(s, number=uid.int), COMMON, book.session)
                   for s, uid in broker.assets.items() if s != "BIL"}
    close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)), nav=D(20000),
                    market=close.market.model_copy(update=dict(securities={k: rows[k] for k in ids})),
                    marks={k: marks[k] for k in ids} | {"BIL": close.marks["BIL"]}, instruments=instruments)
    calls = []

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return paper_morning.utcnow().astimezone(tz)

    def local(path, *, order, allow_missing):
        calls.append(path)
        if path == "/v2/account":
            return dict(id=str(broker.account_id), currency="USD", cash=str(broker.cash), equity=broker.last_equity,
                        status="ACTIVE", last_equity=broker.last_equity, trading_blocked=False, account_blocked=False,
                        trade_suspended_by_user=False, buying_power=str(broker.cash), multiplier="1")
        if path == "/v2/positions":
            return [dict(symbol=s, qty=str(q), asset_id=str(broker.assets[s]), side="long")
                    for s, q in broker.held.items()]
        if path.startswith("/v2/orders?status=open"):
            return []
        if path.startswith("/v2/account/activities?date="):
            day = date.fromisoformat(path.split("=")[1].split("&")[0])
            items = broker.snapshot().activity if day == broker.session else broker.history.get(day, ())
            return [json.loads(item.content) for item in items]
        return broker.request(path, order=order, allow_missing=allow_missing)

    client = PaperClient("offline", "offline", broker.account_id)
    monkeypatch.setattr(client, "_request", local)
    monkeypatch.setattr(v3_broker, "datetime", Frozen)
    monkeypatch.setattr(rc1_budget.OpeningBudget, "pace", lambda *_: None)

    def run(close, fills):
        calls.clear()
        assert _opening(journal, client, mandate, close)["filled"] == fills
        assert calls.count("/v2/orders") == fills and len(calls) < rc1_budget.LIMIT

    run(close, 20)
    close = _following(broker, close, .55)
    first, *rest = close.portfolio.book.holdings
    book = close.portfolio.book.model_copy(update=dict(
        holdings=(first.model_copy(update=dict(exit_reason="stop")), *rest),
        entries=(Entry(slot=19, security_id="T", issuer_id="T", intended=1000),)))
    close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)),
                    marks=close.marks | {"T": marks["T"].model_copy(update=dict(session=book.session))},
                    market=close.market.model_copy(update=dict(securities=rows)))
    _advance(broker, monkeypatch)
    run(close, 2)
    assert [row["symbol"] for row in list(broker.accepted.values())[-2:]] == ["AAA", "TTT"]
    for target in (0., 1., .55):
        close = _following(broker, close, target)
        _advance(broker, monkeypatch)
        run(close, 20)
        assert broker.cash >= 0


def test_band_trims_use_proceeds_and_do_not_spend_old_cash(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    cash = broker.cash
    close = _following(broker, close, .375, band=True)
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, close)["filled"] == 3
    assert broker.cash >= cash + 2
    assert [row["side"] for row in list(broker.accepted.values())[-3:]] == ["sell", "buy", "buy"]
    selected, key = _latest(journal, broker)
    assert set(selected.saved["proposal"]["testudo_band"]) == {"AAA", "BBB"}
    assert rc1_fractional_history.verified(journal, selected, key) is None


def test_band_age_uses_book_start_after_epoch_warmup():
    args = inputs(band=True)
    portfolio = args["snapshot"].portfolio
    day = date(2016, 11, 11)
    opening = closing_calendar(day).next_session(day).date()
    book = portfolio.book.model_copy(update=dict(session=day))
    early = portfolio.model_copy(update=dict(book=book, band=None))
    values = (opening, args["market"].model_copy(update=dict(session=day)),
              {sid: m.model_copy(update=dict(session=day)) for sid, m in args["marks"].items()},
              args["account"].model_copy(update=dict(session=opening, price_session=day)), args["shadow_nav"])
    testudo_execution._validate_book(early, *values, max_episodes=True)
    ready = early.model_copy(update=dict(band=portfolio.band))
    testudo_execution._validate_book(ready, *values)
    with pytest.raises(ValueError):
        testudo_execution._validate_book(ready, *values, max_episodes=True)


def test_band_defers_previous_budget_and_admits_missing_lot(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch, target=.003)
    prior, key = _latest(journal, broker)
    carry = rc1_fractional_history.verified(journal, prior, key)
    assert carry["remaining"] == {"DDD": "1.5"} and "DDD" not in broker.held
    cash = broker.cash
    close = _following(broker, close, .003, band=True, overweight="B")
    _advance(broker, monkeypatch)
    broker.price = D(400)
    assert _opening(journal, broker, mandate, close)["filled"] == 3
    assert broker.cash >= cash + 2 and broker.held["DDD"] > 0
    selected, key = _latest(journal, broker)
    terms = selected.saved["proposal"]
    assert set(terms["issuer_admission"]["bindings"]) == {"AAA", "BBB", "DDD"}
    held = rc1_fractional_history.verified(journal, selected, key)
    assert held["remaining"] == carry["remaining"] and held["approval_id"] == key
    assert held["ownership"] == carry["ownership"]
    altered = dict(terms, max_band_basis=dict(terms["max_band_basis"], weights=[.1, .5, .15]))
    with pytest.raises(ValueError):
        testudo_posted.validate(altered)
    close = _following(broker, close, .003)
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    latest, _ = _latest(journal, broker)
    assert latest.plan.buys == {"DDD": D("1.50")}


def test_band_carry_reduces_only_the_overweight_base():
    from stocker_batch import testudo_funding

    band = testudo_band.Band(order=("A", "B", "C"), weights=(.5, .125, .125))
    # A is twice the mean. Its unpaid $123.45 is cut in half, flooring the half cent.
    carry = dict(A=D("123.45"), B=D(140), BIL=D(50))
    assert testudo_funding.deferred(band, carry) == dict(A=D("61.72"), B=D(140), BIL=D(50))
    assert testudo_funding.deferred(band, dict(A=D(".01"))) == dict(A=0)


def test_band_with_only_unfunded_overweights_cannot_spend_old_cash(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch, target=.003)
    cash = broker.cash
    close = _following(broker, close, .003, band=True)
    _advance(broker, monkeypatch)
    with pytest.raises(ValueError, match="unverified Testudo opening evidence"):
        _opening(journal, broker, mandate, close)
    assert broker.cash == cash and not paper_coordination.find_session_approval(journal, broker.account_id, broker.session)


def test_evening_verifies_the_previous_opening_only(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, .375)
    cal = closing_calendar(broker.session)
    now = cal.session_close(broker.session).to_pydatetime() + timedelta(minutes=1)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    opening = close.reading.next_open

    def request(path, **kwargs):
        assert not kwargs.get("order")
        if path == "/v2/clock":
            return dict(is_open=False, timestamp=now.isoformat(), next_open=cal.session_open(opening).isoformat(),
                        next_close=cal.session_close(opening).isoformat())
        return Offline.request(broker, path, **kwargs)

    monkeypatch.setattr(broker, "request", request)
    args = _args(journal, broker, mandate, close)
    assert engine.preflight(*args) == dict(status="ready", opening=str(opening),
                                           exposure="0.375", sales=0, proposed=0)
    broker.cash += D(".01")
    with pytest.raises(PaperReadBlocked):
        engine.preflight(*args)
    assert not paper_coordination.find_session_approval(journal, broker.account_id, opening)


def test_variable_budget_requires_same_lot_episode(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch, target=.0001)
    assert len(broker.accepted) == 1 and set(broker.held) == {"BIL"}
    result, key = _latest(journal, broker)
    carry = rc1_fractional_history.verified(journal, result, key)
    assert carry["exposure"] == "0.0001" and carry["policy"] == "max-recurring/1"
    with pytest.raises(ValueError):
        rc1_fractional_history.carried(carry, carry["ownership"], "0.55")
    close = _following(broker, close, .0001)
    _advance(broker, monkeypatch)
    lot, *rest = close.portfolio.book.holdings
    broken = close.portfolio.book.model_copy(update=dict(holdings=(lot.model_copy(update=dict(age=0)), *rest)))
    with pytest.raises(ValueError):
        _opening(journal, broker, mandate, replace(close, portfolio=close.portfolio.model_copy(update=dict(book=broken))))
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    assert _latest(journal, broker)[0].saved["proposal"]["account"]["fractional_history"] == carry
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, close)["filled"] == 4


def test_premarket_never_binds_a_second_approval(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, 0.)
    _advance(broker, monkeypatch, preflight=True)
    report = engine.preflight(*_args(journal, broker, mandate, close))
    assert report == dict(status="ready", opening=str(broker.session), exposure="0", sales=3, proposed=1)
    assert not paper_coordination.find_session_approval(journal, broker.account_id, broker.session)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fault", ["one-shot", "prior", "parent", "series", "cash", "holding", "activity",
                                   "attestation", "receipt", "power", "expired"])
def test_predecessor_and_mandate_are_mandatory(journal, monkeypatch, fault):
    broker, mandate, close = _start(journal, monkeypatch, recurring=fault != "one-shot")
    close = _following(broker, close, 0.)
    _advance(broker, monkeypatch)
    if fault == "one-shot":
        mandate = replace(mandate, recurring=True, last=broker.session)
    if fault == "series":
        mandate = replace(mandate, cash=mandate.cash + 1)
    if fault == "expired":
        mandate = replace(mandate, last=broker.session - timedelta(days=1))
    if fault == "prior":
        close = replace(close, reading=replace(close.reading, exposure=.374999999))
    if fault == "parent":
        close = replace(close, parent="a" * 64)
    if fault == "cash":
        broker.cash += D(".01")
    if fault == "holding":
        broker.held["AAA"] += D(".000000001")
    if fault == "activity":
        broker.history[mandate.first] = ()
    if fault == "attestation":
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_verified_at=NULL")
    if fault == "receipt":
        journal.execute(f"DELETE FROM {execution.INTENTS} WHERE security_id='AAA'")
    if fault == "power":
        broker.multiplier = "2"
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4


def test_sell_unknown_has_only_one_claim_and_lookup(journal, monkeypatch):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, 0.)
    _advance(broker, monkeypatch)
    args = _args(journal, broker, mandate, close)
    broker.interrupt = 5
    with pytest.raises(SystemExit):
        engine.opening(*args)
    oid = list(broker.accepted)[-1]
    assert broker.accepted[oid]["side"] == "sell"
    assert engine.recover(*args, held=True)["unknown_orders"] == 1
    assert engine.recover(*args)["status"] == "reconciled"
    for worker in (engine.opening, engine.recover):
        with pytest.raises(PaperReadBlocked):
            worker(*args)
    assert broker.lookups == [oid, oid] and len(broker.accepted) == 5


@pytest.mark.parametrize("fault", ["clock", "time", "identity", "cash", "positions"])
def test_sell_prefix_prevents_more_dispatches(journal, monkeypatch, fault):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, 0.)
    _advance(broker, monkeypatch)
    original = broker.request

    def send(path, **kwargs):
        response = original(path, **kwargs)
        if len(broker.accepted) == 5:
            if fault == "clock" and path == "/v2/clock":
                response["timestamp"] = (paper_morning.utcnow() + timedelta(seconds=4)).isoformat()
            elif path == "/v2/orders" and fault == "time":
                response["filled_at"] = (paper_morning.utcnow() + timedelta(minutes=3)).isoformat()
            elif path == "/v2/orders" and fault == "cash":
                broker.cash += D(".01")
            elif path == "/v2/orders" and fault == "positions":
                broker.held["BIL"] += D(".01")
        if len(broker.accepted) == 6 and path == "/v2/orders" and fault == "identity":
            response["id"] = list(broker.accepted.values())[4]["id"]
        return response

    monkeypatch.setattr(broker, "request", send)
    result = _opening(journal, broker, mandate, close)
    assert result["status"] in ("unknown", "blocked")
    assert len(broker.accepted) == (6 if fault == "identity" else 5)
