"""Max-only payment, fee and structural evidence across adjacent journal approvals."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_delivery as delivery, aegis_paper, aegis_payments as pay, execution
from stocker_batch import rc1_resolution, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _args, _following, _latest, _opening, _start
from test_aegis_delivery import _event
from test_aegis_settlement import _credit, _earned, _observe
from test_rc1_approval import journal
from test_rc1_delayed_fees import fee


def _next(broker, close, patch, rows):
    day = broker.session
    close = replace(_following(broker, close, .375), notices=(), dividends=())
    _advance(broker, patch)
    broker.history[day] += v3_broker.capture(day, rows)
    rows.clear()
    return close


def _verified(db, broker, mandate, close):
    before = broker.cash, len(broker.accepted)
    assert _opening(db, broker, mandate, close)["status"] == "verified"
    assert aegis_paper.recover(*_args(db, broker, mandate, close))["status"] == "verified"
    assert before == (broker.cash, len(broker.accepted))
    return _latest(db, broker)[0].saved["proposal"]["account"]


def _tax(right, day, **overrides):
    return _credit(right, day, id="tax", activity_type="DIVFT", net_amount="-0.14") | overrides


def test_tax_after_an_already_verified_payment_on_the_same_statement(journal, monkeypatch):
    broker, mandate, close, right = _earned(journal, monkeypatch)
    rows = []
    _observe(broker, monkeypatch, rows)
    close = _next(broker, close, monkeypatch, rows)
    paid = broker.session
    rows.append(_credit(right, paid))
    broker.cash += right.gross
    _verified(journal, broker, mandate, close)
    rows.append(_tax(right, paid))
    broker.cash -= D(".14")
    close = _next(broker, close, monkeypatch, rows)
    original = broker.history[paid]
    broker.history[paid] = original[1:]
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    broker.history[paid] = original
    account = _verified(journal, broker, mandate, close)
    link, = account["cash_review"]["links"]
    assert link["max_gross"]["posted"] == link["posted"] == str(paid)
    assert link["identifier"] == "tax" and link["max_gross"]["identifier"] == "payment"
    close = _next(broker, close, monkeypatch, rows)
    rows.append(_tax(right, broker.session, id="duplicate"))
    broker.cash -= D(".14")
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)


def test_older_gross_must_still_match_on_authorization_and_reentry(journal, monkeypatch):
    broker, mandate, close, right = _earned(journal, monkeypatch)
    rows = []
    _observe(broker, monkeypatch, rows)
    close = _next(broker, close, monkeypatch, rows)
    paid = broker.session
    rows.append(_credit(right, paid))
    broker.cash += right.gross
    _verified(journal, broker, mandate, close)
    close = _next(broker, close, monkeypatch, rows)
    _verified(journal, broker, mandate, close)
    close = _next(broker, close, monkeypatch, rows)
    rows.append(_tax(right, broker.session))
    broker.cash -= D(".14")
    original = broker.history[paid]
    broker.history[paid] = ()
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    broker.history[paid] = original
    _verified(journal, broker, mandate, close)
    broker.history[paid] = v3_broker.capture(paid, [_credit(right, paid, net_amount="0.01")])
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*_args(journal, broker, mandate, close))
    broker.history[paid] = original
    _verified(journal, broker, mandate, close)


def test_two_dividends_for_one_asset_need_identified_withholding(journal, monkeypatch):
    broker, mandate, close, first = _earned(journal, monkeypatch)
    rows = []
    _observe(broker, monkeypatch, rows)
    close = _next(broker, close, monkeypatch, rows)
    term = pay.Dividend(symbol=first.symbol, asset=first.asset, session=str(broker.session),
                        payable=str(_following(broker, close, .375).reading.next_open),
                        fingerprint="a"*64, action=UUID(int=8302), rate="1")
    rows.append(_credit(first, broker.session))
    broker.cash += first.gross
    _verified(journal, broker, mandate, replace(close, dividends=(term,)))
    second, = pay.outstanding(_latest(journal, broker)[0])
    close = _next(broker, close, monkeypatch, rows)
    rows.extend([_credit(second, broker.session, id="second"), _tax(first, broker.session)])
    broker.cash += second.gross - D(".14")
    del rows[1]["corporate_action_id"]
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    rows[1] = _tax(first, broker.session)
    account = _verified(journal, broker, mandate, close)
    assert {v["identifier"]: v["claim"]["action"] for v in account["cash_review"]["links"]} == {
        "second": str(second.action), "tax": str(first.action)}
    close = _next(broker, close, monkeypatch, rows)
    rows.append(_tax(second, broker.session, id="second-tax"))
    broker.cash -= D(".14")
    _verified(journal, broker, mandate, close)


@pytest.mark.parametrize("mode", ["delivery", "supplement", "combined"])
def test_terminal_dividend_keeps_its_independent_receipt(journal, monkeypatch, mode):
    broker, mandate, close, rows = _event(journal, monkeypatch, "cash", extra="2", companion=mode != "supplement")
    term, = close.notices
    vendor = "5966c1ca-75d7-42ec-bbe6-e9ec55cffbcf"
    bonus = round(-D(rows[0]["qty"]) * 2, 2)
    if mode == "delivery":
        rows.append(dict(rows[0], id="second", qty="0", activity_type="DIV", activity_sub_type="CDIV",
                         net_amount=str(bonus), corporate_action_id=vendor))
        broker.cash += bonus
    if mode == "combined":
        rows[0]["net_amount"] = str(D(rows[0]["net_amount"]) + bonus)
        broker.cash += bonus
    account = _verified(journal, broker, mandate, close)
    assert ("dividend_id" in account["max_delivery"]) == (mode == "delivery")
    book = close.portfolio.book
    book = book.model_copy(update=dict(holdings=tuple(v for v in book.holdings if v.security_id != "A")))
    close = replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)))
    close = _next(broker, close, monkeypatch, rows)
    if mode == "supplement":
        ex = str(term.session)
        row = dict(symbol="AAA", cusip=term.cusip, process_date=ex, ex_date=ex, record_date=ex,
                   rate=D("2"), special=True, foreign=False, id=vendor)
        close = replace(close, supplements=(row,))
        right, = (pay.Right.model_validate(row) for row in account["max_rights"])
        rows.append(_credit(right, broker.session, id="second", corporate_action_id=vendor))
        broker.cash += bonus
        account = _verified(journal, broker, mandate, close)
        link, = account["cash_review"]["links"]
        assert link["max_provider"] == vendor != link["claim"]["action"] == str(right.action)
        close = replace(_next(broker, close, monkeypatch, rows), supplements=())
    rows.append(dict(id="tax", activity_type="DIVNRA", date=str(broker.session), status="executed", currency="USD",
                     asset_id=str(term.asset), symbol="AAA", net_amount="-0.14", corporate_action_id=str(UUID(int=12))))
    broker.cash -= D(".14")
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    rows[0]["corporate_action_id"] = vendor
    if mode == "combined":
        with pytest.raises(PaperReadBlocked):
            _opening(journal, broker, mandate, close)
    else:
        account = _verified(journal, broker, mandate, close)
        assert account["cash_review"]["links"][0]["max_gross"]["identifier"] == "second"


@pytest.mark.parametrize("weekend", [False, True])
def test_fee_instrument_and_order_must_describe_the_same_fill(journal, monkeypatch, weekend):
    broker, mandate, close = _start(journal, monkeypatch)
    prior = broker.session
    key = _latest(journal, broker)[0].saved["request_id"]
    order, = journal.execute(f"""
        SELECT result->>'broker_order_id' FROM {execution.INTENTS}
        WHERE plan_request_id=%s AND security_id='AAA'
    """, (key,)).fetchone()
    assert order
    rows = []
    _observe(broker, monkeypatch, rows)
    close = _next(broker, close, monkeypatch, rows)
    day = prior + timedelta(days=1) if weekend else broker.session
    good = dict(fee("CAT", trade=prior, posted=day), account_id=str(broker.account_id), order_id=order,
                symbol="AAA", asset_id=str(broker.assets["AAA"]))
    broker.cash -= D(".01")

    def observe(row):
        if weekend:
            broker.history[day] = v3_broker.capture(day, [row])
        else:
            rows[:] = [row]

    for change in (dict(symbol="BBB"), dict(asset_id=str(broker.assets["BBB"])),
                   dict(symbol="BBB", asset_id=str(broker.assets["BBB"])),
                   dict(order_id=None, asset_id=str(broker.assets["BBB"]))):
        observe(good | change)
        with pytest.raises(PaperReadBlocked):
            _opening(journal, broker, mandate, close)
    observe(good)
    account = _verified(journal, broker, mandate, close)
    matched, = account["cash_review"]["fees"]
    assert matched["max_symbol"] == "AAA" and matched["max_asset"] == good["asset_id"]


def test_reverse_split_exact_thirds_and_conflicting_explicit_action():
    day = date(2026, 12, 28)
    asset, action = UUID(int=82), UUID(int=79)
    marks = {s: NS(asset_id=k, symbol=s, session=date(2026, 12, 24))
             for s, k in (("AAA", asset), ("BIL", UUID(int=12)))}
    row = dict(symbol="AAA", ex_date=str(day), process_date=str(day), old_rate=D(3), new_rate=D(1),
               cusip="037833100", id=str(action))
    capture = NS(groups={"reverse_splits": [row]})
    term, = delivery.notices(capture, day, marks, {"AAA": {"cusip": row["cusip"]}})
    assert term.action == action and term.old_rate == 3 and term.new_rate == 1
    split = dict(id="one", symbol="AAA", date=str(day), status="executed", asset_id=str(asset),
                 activity_type="SPLIT", activity_sub_type="RSPLIT", currency="USD", qty="-2", net_amount="0",
                 corporate_action_id=str(action))

    def check(**changes):
        return delivery._match(term, D(3), None, v3_broker.capture(day, [split | changes]))[3]

    assert check() == check(old_rate="3", new_rate="1") == D(1)
    for bad in (dict(qty="-2.000000001"), dict(old_rate="4"), dict(corporate_action_id=str(UUID(int=47)))):
        with pytest.raises(PaperReadBlocked):
            check(**bad)
    legacy = term.model_dump(mode="json", exclude={"action", "old_rate", "new_rate"}) | {"rate": "2"}
    assert delivery.Notice.model_validate(legacy).model_dump(mode="json") == legacy


def test_delivery_resolves_the_verified_close_and_ordinary_rights_once(journal, monkeypatch):
    broker, mandate, close, _ = _event(journal, monkeypatch, "split")
    from stocker_batch import aegis_continuation

    selected, key = aegis_continuation._latest(journal, mandate, close)
    observed = v3_broker.observe(broker)
    calls = []

    def trace(module, name):
        original = getattr(module, name)

        def traced(*args, **kwargs):
            calls.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, traced)

    trace(pay, "earn")
    trace(rc1_resolution, "closing")
    carry = {}
    delivery.prove(journal, broker, observed, close, selected, key, carry=carry)
    assert calls == ["closing", "earn"] and carry["max_rights"] == ()
